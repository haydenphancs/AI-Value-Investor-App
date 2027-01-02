"""The single price primitive, rebuilt on endpoints the FMP contract actually grants.

WHY THIS EXISTS
---------------
FMP enforced its Data Packages on 2026-09-03. "Real-time Market Data" — `quote`,
`batch-quote`, `batch-quote-short`, `stock-price-change`, `aftermarket-quote` — is not one
we bought, so all five answer `402 Restricted Endpoint`. Those two of them supplied every
price in the app, across 39 call sites in 27 files: Home tiles, the watchlist, Updates
pills, portfolio valuation, price alerts, the widget, the AI report's macro block.

WHAT REPLACES THEM
------------------
Two entitled endpoints, each covering half the problem:

===================  ==========================  ==========================================
                     ``/stable/profile`` (pkg 3)  ``/stable/company-screener``
===================  ==========================  ==========================================
symbols per call     ONE (``?symbol=A,B`` → [])   whole US universe, ~1 s
price                live                         live
change / change %    **yes**                      **NO — the field does not exist**
volume, marketCap    yes                          yes
===================  ==========================  ==========================================

So single-symbol quotes come from `profile` complete. A BATCH change% has no upstream
source at all, and is computed here against the previous official close held in
``market_close_snapshot`` (migration 157), refreshed daily from `/stable/batch-eod`.

THE CONTRACT THIS MODULE KEEPS
------------------------------
`get_quote` / `get_quotes` return **quote-shaped dicts** — the same keys the FMP
`quote` row carried, including the `changesPercentage` spelling alongside
`changePercentage`, because consumers read both. That is deliberate: it makes migrating 39
call sites a change of *which function they call*, not a rewrite of how each one reads its
fields, which is the difference between a mechanical diff and 27 chances to introduce a
subtle bug.

THE DAY CHANGE HAS ONE DEFINITION (owner, 2026-12-19: "Plain close")
--------------------------------------------------------------------
Price minus the PLAIN official close of the session before it, never a dividend-adjusted
one, whichever endpoint priced the symbol. `profile`'s own `change` is measured from the
dividend-ADJUSTED close on an ex-dividend day, so a single quote is re-anchored on the
stored close (`PriceService.with_plain_change`). Before that, SPY read +1.15% on Home and
+1.48% on its own page for 2026-12-18, and PCAR ($1.80 dividend) +0.34% against +2.12%.

TWO INVARIANTS, both learned the hard way in this repo
------------------------------------------------------
1. **An unknown number is ``None``, never ``0.0``.** A missing previous close means the
   day change is unknown; emitting ``0.00%`` invents a fact. The repo has shipped this bug
   more than once — the ETF "Well Diversified" badge on zero data, and `index_service`
   painting ``$0.00`` under a live market-status badge.
2. **Never persist a live price.** Only the settled close is written to Supabase. Anything
   with a price in it stays in the in-process tier, where staleness is bounded by the TTL.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import math
import time
from collections import OrderedDict
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, FrozenSet, Iterable, Iterator, List, Optional, Sequence, Tuple

import httpx

from app.database import get_supabase
from app.utils.inflight import fail_shared_future
from app.utils.supabase_errors import is_transient_supabase_error, retry_idempotent_sync
from app.integrations.fmp import (
    FMPNotEntitledException, FMPRateLimitException, FMPUnavailableException, get_fmp_client,
)
from app.config import settings
from app.integrations.fmp_entitlements import is_blocked_symbol
from app.services.asset_class import detect_asset_class, uses_coingecko_price
from app.services.company_shares_service import get_company_shares_service
from app.services.session_pricing import change_is_current, publish_priced_session
from app.services.split_day_closes import settled_previous_closes
from app.utils.depositary_shares import may_be_ads
from app.utils.market_hours import (
    SESSION_CLOSED,
    SESSION_PREMARKET,
    previous_trading_day,
    register_market_closure,
    session_phase,
    session_trading_date,
)

logger = logging.getLogger(__name__)

# ── Tiering ───────────────────────────────────────────────────────────────────────
# The screener sweep is ~1.5 s for ~8k rows, and every symbol on screen shares it, so a
# short TTL turns a burst of tile requests into one upstream call. 60 s matches the
# freshness a user perceives on a price and is what `home_dashboard_service` already
# assumed of batch-quote.
_UNIVERSE_TTL = 60.0
# ...except while no US session is trading. When both the entry's stamp AND the clock fall in
# `session_phase() == SESSION_CLOSED` (20:00-04:00 ET, weekends, holidays, a half-day after
# 13:00), equity and ETF prices cannot move, and the round-the-clock Home warmer would
# otherwise re-download the whole ~7,000-row screener page — the app's one large FMP
# response — about every 50 s for identical numbers (~1,700 sweeps a day; the FMP contract
# is priced on bandwidth, not only on calls). So such an entry stays fresh for 15 min.
# Honest, not merely cheap: the day change is computed at READ time (`_from_screener` and
# `market_movers_service.get_universe` use `batch_previous_closes` on the current close
# map and clock); only the frozen price comes from the sweep. A stamp from another phase
# follows the 60 s rule: an after-hours sweep is not stretched past 20:00, and a sweep from
# the night before never holds back the first pre-market prices at 04:00. No session fits
# inside 15 min, so "both CLOSED" always means "the same closed window". See
# `_universe_in_closed_window`; the warmer's matching refresh-ahead is in
# home_dashboard_service (`_UNIVERSE_CLOSED_REFRESH_AHEAD_MARGIN_SECONDS`).
_UNIVERSE_CLOSED_TTL = 900.0
# A failed/empty screener sweep is memoised this long so a blip is one upstream call per
# window, not one per request — but never as a `{}` universe (see `_get_universe`).
_UNIVERSE_DEGRADED_TTL = 15.0
_UNIVERSE_DEGRADED_KEY = "price:universe:degraded"

# A single profile is cheap; this only collapses the duplicate calls a single screen makes.
_QUOTE_TTL = 30.0
# ...except inside the one US closed window (L3, holdings-widget spec 2026-11-27). A
# single-symbol quote is the OFF-UNIVERSE path (a sub-$50M listing, a brand-new ticker, an
# OTC or foreign symbol — `get_quotes`' per-symbol fallback): one `/stable/profile` call per
# symbol per 30 s, and every closed-app Holdings tile build pays it for each such holding,
# all night and all weekend, for a price that cannot move. Same rule as
# `_UNIVERSE_CLOSED_TTL`: an entry is served up to 15 min only when its stamp AND the read
# both fall in `session_phase() == SESSION_CLOSED` (`_universe_in_closed_window`), so a read
# in pre-market, the regular session or after-hours always gets the 30 s rule — no
# app-visible freshness changes while any US session trades. Two more conditions, because a
# profile quote is not a universe row: the listing must be on a US exchange
# (`_CLOSED_WINDOW_QUOTE_EXCHANGES` — a London or Tokyo listing TRADES during the US closed
# window), and it must not carry FMP's "not actively trading" flag (its change is decided
# against a registry that can move overnight, `profile_change_is_current`). Anything else —
# an unknown or missing exchange included — keeps the 30 s rule (fail closed).
_QUOTE_CLOSED_TTL = _UNIVERSE_CLOSED_TTL
_CLOSED_WINDOW_QUOTE_EXCHANGES = frozenset({
    "NASDAQ", "NYSE", "AMEX", "NYSE AMERICAN", "NYSE ARCA", "NYSEARCA", "BATS", "CBOE",
})

# ── The plain-close rule for a single quote (`PriceService.with_plain_change`) ────────
# How far FMP's implied previous close (price - change) may sit from the stored plain close
# and still be the same close less a dividend. Further apart it is not a dividend: on a
# split day the stored close is still pre-split (a 5-for-4 split is already 20%), and
# dividing by it would print a fabricated crash, so FMP's own change stays.
_PLAIN_CLOSE_MAX_GAP = 0.15
# The stored-close read is one indexed lookup, cached for an hour. A slow database must not
# hold a price back: past this the quote keeps FMP's change.
_PLAIN_CLOSE_TIMEOUT = 1.5

# Crypto quotes come from CoinGecko, whose Basic plan is 100,000 calls/MONTH — a
# sustained 2.3/minute, not the 300/minute burst ceiling. That budget, not latency, is
# what sets this TTL: one `/coins/markets` call serves a batch of up to 250 coins (one more
# call per 250 past that), so 60s costs at most ~43k/month per call if something rebuilds
# every minute forever. In-process only, per
# invariant #2 — a live price is never written to Supabase.
_CRYPTO_QUOTE_TTL = 60.0
# `/coins/markets`' DEFAULT page (no `per_page` sent): it answers at most this many rows even
# when `ids` names more. A set within it keeps today's single request; a larger one is asked
# in pages of the largest page (`per_page` = `coingecko.MARKETS_MAX_PER_PAGE`), as the board
# does — 100-coin pages would cost up to 2.5x the calls of a 60 s loop's quota.
_CRYPTO_QUOTE_DEFAULT_PAGE = 100
_CRYPTO_QUOTE_PAGE = 250          # == coingecko.MARKETS_MAX_PER_PAGE (pinned by a test)
# A per-set crypto fetch that FAILED is marked this long (`_crypto_failed_key`), so
# `get_quotes_checked` can tell "CoinGecko was down" from "this coin has no price" — for
# the leader and for every joiner of that fetch. Cleared by the next success. A marker,
# never a cached answer: the failed set is still re-fetched on the next call.
_CRYPTO_FAILED_TTL = 60.0


def _crypto_batch_key(symbols: Iterable[str]) -> str:
    """`_crypto_quotes`' cache / in-flight key for a set of crypto symbols."""
    wanted = {(s or "").strip().upper() for s in symbols if s and str(s).strip()}
    return "price:crypto:" + ",".join(sorted(wanted))


def _crypto_failed_key(symbols: Iterable[str]) -> str:
    """The failure marker for the same set (a different prefix, never a quote key)."""
    return "price:crypto-failed:" + _crypto_batch_key(symbols)[len("price:crypto:"):]

# Previous closes move once per session. Held for an hour so a restart re-reads Supabase
# rather than the 11.7 MB bulk endpoint.
_CLOSES_TTL = 3600.0

# The $50M floor trims the long tail of shells and delisted husks; $50M keeps every symbol
# with a detail screen. For COMPANIES it is applied HERE, on each row's own `marketCap`,
# never sent as `marketCapMoreThan` (2026-10-08): FMP applies that filter to a server-side
# cap of its own and HIDES every row whose server-side cap is null, whatever cap the row
# itself carries. Measured that day, 261 rows of $50M+ by their own cap were missing from
# the >$50M sweep — VMRK (Vivmark Residential, the EQR + AVB merger, $22.5B), VYLR
# ($48.6B), SKYD (Skydance, $10.1B), LYNX, ADIG… — so they could never be a Home mover or
# Heavy Traffic row, were absent from the sector / industry averages and the widget, and
# were priced only through the per-symbol profile fallback.
_UNIVERSE_MIN_MARKET_CAP = 50_000_000
_UNIVERSE_EXCHANGES = "NASDAQ,NYSE,AMEX"

# `/stable/company-screener` hard-caps at 10,000 rows per call regardless of `limit`
# (verified: limit=20000 and limit=50000 both return exactly 10,000).
_SCREENER_PAGE_SIZE = 10_000

# The sweep is two COMPLETE one-page calls (probe 2026-10-08), never a paged walk:
#   * companies (`isEtf=false`) at EVERY cap, floored here: 6,073 rows;
#   * ETFs (`isEtf=true`) above the floor SENT to FMP: 2,361 rows.
# Not one all-cap call: that is 10,180 unique rows, over the page. Not paged either: page 1
# of that sweep repeated 738 of page 0's rows — a moved page boundary, which can as easily
# drop a row, and nothing on either page shows it. The ETF half keeps the server floor
# because the contract is priced on bandwidth (`_UNIVERSE_CLOSED_TTL`) and all-cap ETFs are
# 4,107 rows, while an ETF it hides costs no user anything: ETFs are excluded from every
# ranking this universe feeds (`_is_quality_company`, `_group_performance`), and the quote
# comes from `get_quotes`' profile fallback. The halves partition the sweep exactly (6,073
# + 4,107 = 10,180; no row had a null `isEtf`, which both halves would hide).
_UNIVERSE_SLICES: Tuple[Tuple[str, Dict[str, Any]], ...] = (
    ("companies", {"is_etf": False}),
    ("etfs", {"is_etf": True, "market_cap_more_than": _UNIVERSE_MIN_MARKET_CAP}),
)

# A holiday is a weekday with no session, so the ingest asks the data rather than
# carrying a calendar. Bounded so an upstream outage cannot spin: 5 steps covers the
# longest US market closure in living memory (Sandy, 2 sessions) with room to spare.
_MAX_SESSION_LOOKBACK = 5

# Two ~12 MB batch-eod calls back to back reliably trip FMP's burst limiter; measured,
# it clears within seconds. This is a once-daily background job, so waiting is free.
_RATE_LIMIT_RETRIES = 3
_RATE_LIMIT_BACKOFF_SECONDS = 10.0

# "Did the US market trade on this date?" cannot be answered by "did batch-eod return
# rows" — that endpoint is global, and on a US-only holiday the international exchanges
# still report. Measured on Labor Day 2026-09-07: `batch-eod?date=2026-09-07` returned
# 40,159 rows and AAPL was ABSENT from every one of them. A row-count check accepted that
# as a session, so the ingest wrote 37,695 international symbols and silently skipped the
# entire US universe.
#
# These three are the probe. They are the most liquid US listings there are: if a real US
# session happened, all three are in the payload. A quorum of two tolerates one symbol
# being halted or renamed without falsely rejecting a genuine session.
#: A healthy prior session covers nearly all of the latest one — both come from the same
#: whole-market `batch-eod` call. Well below this is a truncated response, and writing it
#: would null `previous_close` on every symbol it omits.
_MIN_PREV_SESSION_COVERAGE = 0.5

_US_SESSION_BELLWETHERS = ("AAPL", "MSFT", "SPY")
_US_SESSION_QUORUM = 2

# A batch-eod fetch that fails upstream (FMP slow / down, a 429 that outlasts the backoff)
# leaves the stored snapshot exactly as it was, and the hourly loop retries — so ONE
# failed cycle is a WARNING. On 2026-09-30 FMP sent nothing for 30 s on three cycles in a
# row, each a redundant refresh of a session already stored; logged at ERROR, a blip that
# healed itself at the next hour paged like a bug.
#
# Counted per CYCLE, not per call: a cycle fetches the latest session and then the prior
# one, and a per-call count reset by the latest's success would never escalate a prior-
# session outage. Three failed cycles (~3 h) is still ~5 h inside the window between the
# first ingest of a session (00:00 UTC, `_last_trading_day`) and the moment
# `_snapshot_is_current` stops accepting the previous one (04:00 ET). Reset only by a
# successful write.
#
# ⚠️ Process memory: a redeploy resets the count. The restart-proof alarm is the read
# side — `_report_stale_snapshots` logs ERROR once day changes have actually gone stale.
_EOD_FAILED_CYCLES_ESCALATE_AT = 3
_eod_failed_cycles = 0


def _record_failed_fetch_cycle(which: str, target: str) -> None:
    """One ingest cycle ended on a failed batch-eod fetch: WARNING, then ERROR once sustained."""
    global _eod_failed_cycles
    _eod_failed_cycles += 1
    log = (
        logger.error if _eod_failed_cycles >= _EOD_FAILED_CYCLES_ESCALATE_AT
        else logger.warning
    )
    log(
        "price_service: close snapshot NOT refreshed: %s batch-eod fetch for %s failed — "
        "stored snapshot kept, the hourly loop retries (failed cycle %d in a row)",
        which, target, _eod_failed_cycles,
    )


def _record_failed_write_cycle(target: str, exc: Exception) -> None:
    """One ingest cycle ended on a TRANSIENT write failure that outlived the chunk retries.

    The same streak as a failed fetch, so a one-off edge blip (the hourly loop is the next
    retry) stays a WARNING and only a sustained one reaches ERROR. The wording differs because
    a write can stop part-way: the chunks already written stand, on the new session.
    """
    global _eod_failed_cycles
    _eod_failed_cycles += 1
    log = (
        logger.error if _eod_failed_cycles >= _EOD_FAILED_CYCLES_ESCALATE_AT
        else logger.warning
    )
    log(
        "price_service: close upsert for %s stopped on a transient Supabase failure "
        "(%s: %s) — chunks already written stand, the rest keep their stored close, the "
        "hourly loop retries (failed cycle %d in a row)",
        target, type(exc).__name__, exc, _eod_failed_cycles,
    )


def _reset_failed_fetch_cycles() -> None:
    global _eod_failed_cycles
    _eod_failed_cycles = 0


#: "Not passed", where None is an answer ("unknown").
_UNSET: Any = object()

_cache: Dict[str, Tuple[float, Any]] = {}
_inflight: Dict[str, asyncio.Future] = {}


def _cache_get(key: str, ttl: float) -> Optional[Any]:
    entry = _cache.get(key)
    if entry is None:
        return None
    ts, value = entry
    if time.time() - ts > ttl:
        _cache.pop(key, None)
        return None
    return value


def _cache_set(key: str, value: Any) -> None:
    _cache[key] = (time.time(), value)


#: The screener universe's cache key. `home_dashboard_service._PRICE_UNIVERSE_KEY` mirrors
#: it (pinned by tests/test_home_dashboard_warmer.py).
_UNIVERSE_KEY = "price:universe"
#: The newest list again, for `peek_universe` alone: a stale one is dropped BEFORE its rebuild, and
#: during an outage no other comes.
_UNIVERSE_LAST_KEY = "price:universe:last"


def peek_universe() -> Optional[Dict[str, Dict[str, Any]]]:
    """The screener universe in memory, HOWEVER OLD, or None. Never a read and never a drop.

    For a reader of names and rough sizes only (`search_name_index`: finding a company by its
    name). Anything that shows a price goes through `get_quotes`, which checks the age.
    """
    entry = _cache.get(_UNIVERSE_KEY) or _cache.get(_UNIVERSE_LAST_KEY)
    return entry[1] if entry is not None else None


def _universe_in_closed_window(stamp: float, now: float) -> bool:
    """True when a universe entry stamped at ``stamp`` and read at ``now`` (epoch s) both
    fall in `session_phase() == SESSION_CLOSED` — the one closed window (see
    `_UNIVERSE_CLOSED_TTL`). The ONE rule: `_get_universe`'s freshness and the Home warmer's
    refresh-ahead (`home_dashboard_service`, the universe spec) both read it.

    An unreadable stamp (`fromtimestamp` refuses it) answers False with a WARNING: nothing
    writes one, so it is a bug, and the cautious answer is the short TTL — a re-sweep.
    """
    try:
        return (
            session_phase(datetime.fromtimestamp(stamp, tz=timezone.utc)) == SESSION_CLOSED
            and session_phase(datetime.fromtimestamp(now, tz=timezone.utc)) == SESSION_CLOSED
        )
    except (OverflowError, OSError, ValueError, TypeError) as e:
        logger.warning(
            "price_service: universe stamp %r / clock %r unreadable (%s: %s) — "
            "using the %.0fs TTL", stamp, now, type(e).__name__, e, _UNIVERSE_TTL,
        )
        return False


def _universe_ttl_for(stamp: float, now: float) -> float:
    """The TTL of a universe entry stamped at ``stamp``, read at ``now`` (both epoch s):
    `_UNIVERSE_CLOSED_TTL` inside one closed window, else `_UNIVERSE_TTL`."""
    return _UNIVERSE_CLOSED_TTL if _universe_in_closed_window(stamp, now) else _UNIVERSE_TTL


def _universe_is_fresh(stamp: float, now: Optional[float] = None) -> bool:
    """True while a universe entry stamped at ``stamp`` may be served (``now`` injectable).

    Fresh when younger than `_UNIVERSE_TTL`, or younger than `_UNIVERSE_CLOSED_TTL` with
    both ends in the same closed window. The short rule is checked first, so the session
    calendar is consulted only for an entry past 60 s.
    """
    now = time.time() if now is None else float(now)
    age = now - stamp
    if age < _UNIVERSE_TTL:
        return True
    return age < _universe_ttl_for(stamp, now)


def _closed_window_quote_eligible(quote: Any) -> bool:
    """May this single-symbol quote use `_QUOTE_CLOSED_TTL`? Only a US-exchange listing
    without FMP's "not actively trading" flag (see `_QUOTE_CLOSED_TTL`)."""
    if not isinstance(quote, dict) or quote.get("isActivelyTrading") is False:
        return False
    exchange = quote.get("exchange")
    return isinstance(exchange, str) and exchange.strip().upper() in _CLOSED_WINDOW_QUOTE_EXCHANGES


def _single_quote_hit(key: str, now: Optional[float] = None) -> Optional[Any]:
    """`get_quote`'s cache read: the 30 s rule, or the closed-window tier (`_QUOTE_CLOSED_TTL`).

    The 30 s branch is `_cache_get(key, _QUOTE_TTL)` exactly (expired once older than the
    TTL), so a read in any live phase behaves as before; only an entry past 30 s asks the
    session calendar. An expired entry is dropped, as `_cache_get` does.
    """
    entry = _cache.get(key)
    if entry is None:
        return None
    stamp, value = entry
    now = time.time() if now is None else float(now)
    age = now - stamp
    if age <= _QUOTE_TTL:
        return value
    if (
        age <= _QUOTE_CLOSED_TTL
        and _closed_window_quote_eligible(value)
        and _universe_in_closed_window(stamp, now)
    ):
        return value
    _cache.pop(key, None)
    return None


# ── Per-build upstream counters (the extension build's INFO line) ────────────────────
# A closed-app Holdings tile build (`widget_movers_service`, `for_extension=True`) logs ONE
# INFO line naming the upstream calls it caused — the numbers the owner reads for a week
# before widening the widget push (holdings-widget spec §6). A ContextVar, not a return
# value: the calls happen several layers down, inside `asyncio.gather` children and the
# board's refresh task, all of which copy the context at creation and so share the ONE
# mutable dict the build installed. Outside such a build the var is None and counting is a
# no-op, so no other caller pays anything or sees any change.
_UPSTREAM_COUNTERS: "contextvars.ContextVar[Optional[Dict[str, int]]]" = contextvars.ContextVar(
    "price_service_upstream_counters", default=None,
)


def count_upstream(name: str, n: int = 1) -> None:
    """Add `n` to counter `name` of the build in progress, if any (else a no-op)."""
    counters = _UPSTREAM_COUNTERS.get()
    if counters is not None:
        counters[name] = counters.get(name, 0) + n


@contextmanager
def counting_upstream_calls() -> Iterator[Dict[str, int]]:
    """Install a fresh counter dict for the calls made inside the block, and yield it.

    Use it around ONE coroutine's awaits (never across tasks): the reset needs the context
    the token was made in."""
    counters: Dict[str, int] = {}
    token = _UPSTREAM_COUNTERS.set(counters)
    try:
        yield counters
    finally:
        _UPSTREAM_COUNTERS.reset(token)


def _profile_refusal_is_permanent(err: BaseException) -> bool:
    """True when a profile read's exception is FMP's definite "no" for this symbol: a
    licence refusal (`FMPNotEntitledException`, a live 402) or another 4xx answer other
    than 408 / 429. Asking again gives the same answer, so it is "no quote", not an
    outage. A rate limit, a 5xx, a timeout, a dropped connection, a bad key
    (`FMPAuthException`) or anything unexpected is NOT permanent."""
    if isinstance(err, FMPNotEntitledException):
        return True
    if isinstance(err, httpx.HTTPStatusError):
        status = getattr(getattr(err, "response", None), "status_code", None)
        return isinstance(status, int) and 400 <= status < 500 and status not in (408, 429)
    return False


async def _empty_quote_map() -> Dict[str, Dict[str, Any]]:
    """An awaitable `{}` — `asyncio.gather` needs a coroutine, not a plain dict.

    Defined at module level rather than inlined as a lambda so it cannot be
    collaterally deleted by a block edit without `test_no_undefined_globals.py`
    catching it (see the `_empty_list` incident).
    """
    return {}


def _finite(value: Any) -> Optional[float]:
    """A float, or None for anything that is not a real finite number.

    FMP emits NaN and Infinity for thin or just-listed symbols. Those serialize to invalid
    JSON under `allow_nan=False` and 500 the screen, and NaN additionally defeats ordinary
    `<= 0` guards *and* `except (TypeError, ValueError)` — the trap recorded in
    `project_whale_tab_deep_check_2026_08`. Guard on `math.isfinite`, not on truthiness.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _positive_price(value: Any) -> Optional[float]:
    """A finite price strictly above zero, else None.

    FMP reports `price: 0` for a halted or delisted listing, and `_finite(0)` is a real
    0.0 — so `_from_screener` computed a -100.0% "day change" against the stored close,
    and `_from_profile` shipped `$0.00 +0.00%`, while `market_movers_service` dropped the
    same rows. An unknown price is None (invariant 1); consumers already skip None.
    """
    f = _finite(value)
    return f if f is not None and f > 0 else None


def parse_range_band(raw: Any) -> tuple[Optional[float], Optional[float]]:
    """Split FMP /stable's ``"low-high"`` 52-week band into ``(low, high)`` floats.

    `/stable` folds the 52-week band into a single string on `profile` (`"223.78-344.57"`)
    instead of the `yearHigh`/`yearLow` numbers the retired `quote` endpoint carried. Seven
    consumers still read those two keys — `etf_service:1024`, `index_service:1167-1169`,
    `commodity_service:1076-1078`, `chat_service:984-992`, `stock_overview_service:972`, and
    the report collector — so the band is parsed HERE, once, rather than at each of them.

    Returns ``(None, None)`` for anything unparseable: a missing band must leave the fields
    absent so callers show "—", never invent a number.
    """
    if not isinstance(raw, str):
        return (None, None)
    parts = raw.split("-")
    if len(parts) != 2:
        return (None, None)
    try:
        lo, hi = float(parts[0].strip()), float(parts[1].strip())
    except (TypeError, ValueError):
        return (None, None)
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return (None, None)
    return (min(lo, hi), max(lo, hi))


# ── Which session a change belongs to — for consumers that ACT on a move ─────
#
# A batch row's `change` / `changePercentage` is "the move of the most recent session
# that has one", and `changeSession` (stamped by `PriceService._change_session`) says
# WHICH session that is. Display surfaces (Home tiles, the widget, Top Movers) want the
# prior session's move pre-market and label it "Fri close" from the stamp. Anything that
# ACTS on a move as a live event — the Updates sweeper's price-move alert and catalyst,
# the daily `percent_move` price alert — must not: at 04:03 ET on a Tuesday the screener
# still carries Monday's close, so the row's change is Monday's whole session, and a
# consumer that reads it as "today" mints a second alert for a move that already fired.
#
# Observed in production (TestFlight, 2026-09-15): `move:TER:2026-09-15` "TER -13.3%"
# claimed at 08:03:56Z — Monday's full-day move, re-alerted at 4 AM Tuesday under a fresh
# per-day dedup key, carrying Monday's cached "why it moved" text under Tuesday's title.
#
# Fail OPEN on a missing or unreadable stamp: crypto rows (a rolling 24h change from
# CoinGecko, no session) and any older row shape carry none, and they keep today's
# behaviour. A stamp in the FUTURE is treated as current — a clock skew, not a stale move.


def _session_stamp_is_current(quote: Optional[Dict[str, Any]], now: Optional[datetime]) -> bool:
    """True unless the row is stamped with a session BEFORE the current one."""
    if not isinstance(quote, dict):
        return True
    raw = quote.get("changeSession")
    if not raw:
        return True
    try:
        stamped = date.fromisoformat(str(raw)[:10])
    except ValueError:
        return True
    return stamped >= session_trading_date(now)


def session_change_percent(
    quote: Optional[Dict[str, Any]], now: Optional[datetime] = None
) -> Optional[float]:
    """`changePercentage` ONLY when it describes the CURRENT session, else None.

    None is the same signal a consumer already handles for "no usable quote this cycle":
    the sweeper's notify/catalyst gates skip, and the percent-move alert holds with
    `no_percent_reading`. A prior session's move is not a current move.
    """
    if not isinstance(quote, dict):
        return None
    if not _session_stamp_is_current(quote, now):
        return None
    return _finite(quote.get("changePercentage"))


def profile_change_is_current(profile: Any, now: Optional[datetime] = None) -> bool:
    """May a `/stable/profile` row's `change` / `changePercentage` be read as the CURRENT
    session's move? No when FMP flags the listing `isActivelyTrading: false`.

    The profile carries no session stamp, so `_session_stamp_is_current` fails open on it.
    For an inactive listing FMP keeps serving the last session it priced. Measured
    2026-10-08: Energy Transfer, Dillard's and USA Compression moved from NYSE to the Texas
    Stock Exchange on 2026-10-05, and FMP has no TXSE prices. Their profiles still read
    exchange NYSE, `isActivelyTrading: false`, with price and change frozen at the 10-05
    close (no EOD row after 10-05, no intraday bar on 10-07 or 10-08). Since the screener
    universe asks for actively trading rows only, every quote for them took this path,
    and DDS's +6.30% from 10-05 read as "today's" move on Tracking, in the widget, the
    detail header, the percent-move alerts and the insight sweeper's materiality gate.

    Unknown beats a stale move labelled as today's. The flag is overruled only by
    evidence that the symbol trades NOW (`session_pricing.change_is_current`): it traded
    in the current session, or, while the registry is still a session behind, its price
    has moved off that session's stored close. That covers FMP's wrong "inactive" flags,
    and brings a moved listing's change back once FMP prices it again. A listing that
    stopped trading TODAY traded yesterday, so "traded in the latest session" alone would
    have shown its frozen move as today's (adversarial review, 2026-10-08). Without the
    evidence (no trade, or a registry still cold after a restart) the change stays
    unknown; the price is never withheld.
    """
    if not profile_says_inactive(profile):
        return True
    return change_is_current(profile.get("symbol"), profile.get("price"), now) is True


def profile_says_inactive(profile: Any) -> bool:
    """Does this row carry FMP's EXPLICIT "not actively trading" flag?

    Only an explicit ``False`` (or the string "false", any case or padding) counts; a missing,
    ``None``, ``0`` or unreadable flag is NOT inactive — unknown keeps today's behaviour. Reads a
    raw `/stable/profile` row or a quote shaped by `PriceService._from_profile`, which carries
    ``isActivelyTrading: False`` for exactly these rows. One predicate for both readers: the
    day-change rule above and `listing_status_service` (the "Delisted" label's condition (a)).
    """
    if not isinstance(profile, dict):
        return False
    flag = profile.get("isActivelyTrading")
    return flag is False or (isinstance(flag, str) and flag.strip().lower() == "false")


def current_session_quote(
    quote: Dict[str, Any], now: Optional[datetime] = None
) -> Dict[str, Any]:
    """The row unchanged, or a COPY with its change fields blanked when they describe a
    prior session. `price`, `previousClose` and the `changeSession` stamp are kept — the
    price is still the live price, and the stamp still says why the change is gone.

    The single choke point the sweeper applies to its batch, so the materiality gate,
    the market card prompt's "Price context" line (ticker prompts have none since v8) and
    both alert gates all see the same thing.
    """
    if _session_stamp_is_current(quote, now):
        return quote
    out = dict(quote)
    for key in ("change", "changePercentage", "changesPercentage"):
        if key in out:
            out[key] = None
    return out


class PriceService:
    """Quote-shaped prices from entitled endpoints. One instance per process."""

    # ── shaping ───────────────────────────────────────────────────────────────────

    @staticmethod
    def _shape(
        *,
        symbol: str,
        name: Optional[str],
        price: Optional[float],
        previous_close: Optional[float],
        change: Optional[float],
        change_pct: Optional[float],
        volume: Optional[float],
        avg_volume: Optional[float],
        market_cap: Optional[float],
        exchange: Optional[str],
        year_low: Optional[float] = None,
        year_high: Optional[float] = None,
        is_etf: bool = False,
        is_fund: bool = False,
    ) -> Dict[str, Any]:
        """Build one quote-shaped row.

        `changesPercentage` is emitted alongside `changePercentage` because consumers read
        BOTH spellings — 32 sites use one, 25 the other. Dropping either would silently
        blank a field on roughly half the screens.
        """
        row: Dict[str, Any] = {
            "symbol": symbol,
            "name": name,
            "price": price,
            "change": change,
            "changePercentage": change_pct,
            "changesPercentage": change_pct,   # legacy spelling, still widely read
            "previousClose": previous_close,
            "volume": volume,
            "avgVolume": avg_volume,
            "marketCap": market_cap,
            "exchange": exchange,
            # Always present, so a ranking can refuse an open-end fund (one NAV print a
            # day — never an intraday mover) or a leveraged ETF without a second lookup.
            # Both the screener and `/stable/profile` carry the flags.
            "isEtf": bool(is_etf),
            "isFund": bool(is_fund),
        }
        # 52-week band: OMITTED when unknown, never emitted as None.
        #
        # The distinction matters and it is the opposite of the `change` fields above. There,
        # `None` is meaningful — "unknown, and 0.0 would be a fabricated flat day" — and every
        # consumer guards for it. Here, consumers use `quote.get("yearHigh", 0)`, and
        # `dict.get` returns None for a PRESENT-but-None key, so emitting None would disarm
        # their default and hand a `None` to `f"{...:.2f}"`. Absent keeps the default reachable.
        if year_low is not None:
            row["yearLow"] = year_low
        if year_high is not None:
            row["yearHigh"] = year_high
        return row

    @classmethod
    def _from_profile(cls, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        symbol = (row.get("symbol") or "").upper()
        if not symbol:
            return None
        price = _positive_price(row.get("price"))
        # A change without a price describes nothing: FMP reports `price: 0, change: 0`
        # for a halted/delisted listing, and shipping `change 0.0` beside `price None`
        # rendered "$0.00 +0.00%" on the profile path. Both stay None together.
        # An inactive listing's change is its LAST session's, not today's: see
        # `profile_change_is_current`. The price stays (it is the last real print).
        has_change = price is not None and profile_change_is_current(row)
        change = _finite(row.get("change")) if has_change else None
        change_pct = _finite(row.get("changePercentage")) if has_change else None
        # profile has no previousClose; it is exactly price - change when both are real.
        prev = price - change if (price is not None and change is not None) else None
        # `/stable/profile` carries the 52-week band as a "low-high" string, which is the only
        # entitled source for it now that `quote` is 402. Parsed here so every consumer of a
        # single quote gets it back; the batch (screener) path has no band and omits both keys.
        year_low, year_high = parse_range_band(row.get("range"))
        out = cls._shape(
            symbol=symbol,
            name=row.get("companyName"),
            price=price,
            previous_close=prev,
            change=change,
            change_pct=change_pct,
            volume=_finite(row.get("volume")),
            avg_volume=_finite(row.get("averageVolume")),
            market_cap=_finite(row.get("marketCap")),
            exchange=row.get("exchange"),
            year_low=year_low,
            year_high=year_high,
            is_etf=bool(row.get("isEtf")),
            is_fund=bool(row.get("isFund")),
        )
        # The TRADING currency the price fields are in (`/stable/profile` carries it), present
        # only when it is a real ISO code — the fixed key set is unchanged otherwise, like
        # `yearLow`/`yearHigh`. Read by the chat's quote card and its LIVE QUOTE line, which
        # used to print "$" for every listing (final review 2026-10-09).
        from app.utils.currency import currency_code
        raw_code = row.get("currency")
        # London lists in PENCE: upper-cased, "GBp" became pounds and the price 100x too high.
        code = ("GBX" if isinstance(raw_code, str) and raw_code.strip() == "GBp"
                else currency_code(raw_code))
        if code is not None:
            out["currency"] = code
        # Carried only for an ADR, like the two around it: the Holders tab must not restate an
        # insider's ordinary shares for a split of the ADS, and asked the same profile again for it.
        if row.get("isAdr") is True:
            out["isAdr"] = True
        # FMP counts some foreign companies' US shares wrong, and does not mark every depositary one
        # as an ADR. The Holders tab finds the filing that counts them by these two.
        if may_be_ads(row):
            out["country"], out["cik"] = row.get("country"), row.get("cik")
        # FMP's "not actively trading" flag, carried ONLY for a profile that says so (absent
        # otherwise, so the fixed key set of every live quote is unchanged, like `currency`).
        # `listing_status_service` reads it from the quote a surface already holds: the
        # "Delisted" label's condition (a). Never emitted by the screener path — that universe
        # is actively-trading rows only.
        if profile_says_inactive(row):
            out["isActivelyTrading"] = False
        return out

    @staticmethod
    def _snapshot_is_current(snap: Optional[Dict[str, Any]], now: Optional[datetime] = None) -> bool:
        """Is this stored close recent enough to be the day change's denominator?

        ⚠️ The row is written by an HOURLY job that returns 0 on every abort path (rate
        limit after retries, a truncated prior session, the coverage guard, a Supabase
        failure) and leaves the previous row in place — which is correct for a holiday
        and wrong for a real session that was never ingested. Nothing on the read path
        checked, so after two missed sessions every batch day-change (Home tiles, Top
        Movers, the widget's "Down X% today", price alerts) was a multi-session move
        presented as today's. Migration 158 stored `trade_date` precisely "so a stale or
        skipped ingest is visible in the data"; this is the reader that looks.

        The rule: the stored close must be at least the session BEFORE the one the current
        numbers describe. `previous_trading_day` is holiday-aware, so the Tuesday after
        Labor Day still accepts Friday's close; one genuinely missed session does not.
        A row without a `trade_date` (a pre-158 shape) is trusted, as before.
        """
        if not snap:
            return False
        raw = snap.get("trade_date")
        if not raw:
            return True
        try:
            stored = date.fromisoformat(str(raw)[:10])
        except ValueError:
            return True
        return stored >= previous_trading_day(session_trading_date(now))

    @staticmethod
    def _no_session_since_close(
        snap: Optional[Dict[str, Any]], now: Optional[datetime] = None
    ) -> bool:
        """True when no regular session has opened since the stored close's `trade_date`.

        Then the live price cannot belong to a later session, whatever it reads.

        ⚠️ The screener price does not equal the official `batch-eod` close for about
        one symbol in seven. Measured 2026-09-30 21:29 ET, with Wednesday's close stored:
        1,051 of 7,071 rows differed (510 by under half a cent, e.g. ACWI 158.765 vs
        158.76, and some by much more, e.g. ABBV 261.79 vs 261.59). The test "has the
        price moved off the stored close" read that drift as a later session, so the
        row divided by its OWN session's close and showed about +0.00% instead of that
        session's move. Pre-market it was also stamped with the day that had not opened
        yet: the widget's "Nasdaq 0.00%" (ONEQ) beside SPY's "Tue close -0.18%" at
        06:50 ET Wednesday.

        Two windows count as "no later session":
        - the stored close IS the session the numbers describe (`session_trading_date`):
          from the close ingest until 04:00 ET, plus weekends and holidays;
        - PRE-MARKET, when `session_trading_date` already names today but its regular
          session has not opened. The screener still carries the previous close then
          (SPY's "Tue close" stamp at 06:50 means its price sat exactly on that close).
          The first window alone would have missed the reported case.

        A row without a readable `trade_date` (a pre-158 shape) answers False, which
        keeps the price comparison exactly as before.
        """
        if not snap:
            return False
        raw = snap.get("trade_date")
        if not raw:
            return False
        try:
            stored = date.fromisoformat(str(raw)[:10])
        except ValueError:
            return False
        current = session_trading_date(now)
        if stored >= current:
            return True
        return (
            session_phase(now) == SESSION_PREMARKET
            and stored >= previous_trading_day(current)
        )

    @classmethod
    def _change_session(
        cls, prev: Optional[float], snap: Optional[Dict[str, Any]],
        price: Optional[float] = None, now: Optional[datetime] = None,
    ) -> Optional[str]:
        """WHICH SESSION a change computed against `prev` describes (ISO date), or None.

        `_pick_denominator` already decides it: a price that has moved off the stored
        close belongs to a LATER session (so the change is the current one), while a
        price still equal to the stored close means the change is the one that close
        ENDED — `trade_date`. It matters premarket: at 07:00 ET on a Monday the screener
        still reports Friday's close, so the change is FRIDAY's move, and without the
        stamp the widget printed it as "Down 4.8% today" under a Monday date.

        The test is the SAME one `_pick_denominator` uses — did the PRICE move off the
        stored close — not `prev == close`. A row whose close equals its previous close
        (a name that did not trade, a halted stock, a $10.00 SPAC, a preferred at par)
        used to be stamped with the LIVE session while every other untraded row carried
        `trade_date`; `widget_movers.newest_session` takes the max stamp, so one flat
        row evicted every real prior-session mover from the pre-market tile.

        A price off the close counts only while a later session can exist
        (`_no_session_since_close`), the same gate `_pick_denominator` applies.
        """
        if prev is None or not snap:
            return None
        close = _finite(snap.get("close"))
        if (
            close is not None and price is not None
            and abs(price - close) > max(abs(close), 1.0) * 1e-9
            and not cls._no_session_since_close(snap, now)
        ):
            return session_trading_date(now).isoformat()
        return str(snap.get("trade_date") or "")[:10] or None

    _stale_snapshot_dates: set = set()
    # Above this share of a batch, stale rows are a MISSED INGEST, not a few illiquid
    # names whose last print was days ago (CCZ / FEMD-class rows are always a little
    # stale and are the normal case).
    _STALE_BATCH_WARN_SHARE = 0.5

    @classmethod
    def _report_stale_snapshots(cls, stale: Dict[str, str], total: int) -> None:
        """The read-side trace of a stale close map, per BATCH.

        `stale` maps symbol → its stale `trade_date`. A handful of stale rows in a batch
        is an INFO line (illiquid listings whose last close is old); a majority is the
        signature of an ingest that missed a session, and that is an ERROR — once per
        distinct newest stale date, so a missed session cannot page on every 30 s poll.

        ERROR because this is the moment users see it: every batch day change reads as
        unknown. It is the alarm that survives a restart — the ingest's own failure streak
        (`_record_failed_fetch_cycle`) lives in process memory and a redeploy resets it —
        and it catches every abort cause (fetch failure, coverage guard, upsert failure).
        """
        if not stale or total <= 0:
            return
        dates = sorted({d for d in stale.values() if d})
        sample = ", ".join(sorted(stale)[:5])
        share = len(stale) / total
        if share < cls._STALE_BATCH_WARN_SHARE:
            logger.info(
                "price: %d of %d symbols carry a stale close snapshot (trade_date %s; e.g. %s) "
                "— their day change reads as unknown",
                len(stale), total, "/".join(dates[-3:]), sample,
            )
            return
        newest = dates[-1] if dates else "?"
        if newest in cls._stale_snapshot_dates:
            return
        cls._stale_snapshot_dates.add(newest)
        logger.error(
            "price: market_close_snapshot is STALE for %d of %d symbols (newest trade_date=%s; "
            "e.g. %s) — every batch day change reads as unknown until the close-snapshot "
            "ingest catches up",
            len(stale), total, newest, sample,
        )

    @staticmethod
    def _stale_trade_date(snap: Optional[Dict[str, Any]]) -> Optional[str]:
        """The row's `trade_date` when it is too old to be a denominator, else None."""
        if not snap or PriceService._snapshot_is_current(snap):
            return None
        return str(snap.get("trade_date") or "")[:10] or "?"

    @staticmethod
    def _pick_denominator(
        price: Optional[float], snap: Optional[Dict[str, Any]],
        now: Optional[datetime] = None,
    ) -> Optional[float]:
        """The close of the session BEFORE the one this price belongs to.

        ⚠️ This choice is the whole point of migration 158, and getting it wrong is
        invisible. The live price is the price of the most recent session that has one:
        today while the market is open, and the last official close while it is shut. So
        using the latest stored close unconditionally makes `price == close` every night,
        every weekend and every holiday, and the day change collapses to exactly 0.00% —
        a fabricated flat market on every tile. Found by cross-checking the batch path
        against `profile`, which reported -2.51% for a symbol the batch path called flat.

        Deciding by comparing price to close, rather than by asking whether the market is
        open, keeps this correct across the open and the close with no dependency on
        session state, holiday calendars, or when the ingest job happened to run.
        """
        if snap is None or price is None:
            return None
        if not PriceService._snapshot_is_current(snap, now):
            # A stale row cannot be "yesterday's close". Unknown beats a multi-session
            # move labelled as today's (invariant 1). The batch callers count these and
            # report them (`_report_stale_snapshots`) — a majority of a batch being stale
            # is the read-side trace of a missed ingest, logged at ERROR there. The job's
            # own early warning (`_record_failed_fetch_cycle`) does not survive a restart.
            return None
        close = _finite(snap.get("close"))
        prev = _finite(snap.get("previous_close"))
        if close is None:
            return prev
        # A price that has moved off the stored close belongs to a LATER session, so that
        # close is the right denominator. Compared with a relative epsilon because these
        # are floats round-tripped through JSON and Postgres NUMERIC.
        #
        # But only while a later session can exist. Once the stored close's session is
        # the one the numbers describe (or pre-market, before the next one opens), a gap
        # is screener-vs-official drift, not a new session (`_no_session_since_close`).
        if (
            abs(price - close) > max(abs(close), 1.0) * 1e-9
            and not PriceService._no_session_since_close(snap, now)
        ):
            return close
        return prev

    async def batch_previous_closes(
        self, prices: Dict[str, Optional[float]], snaps: Dict[str, Dict[str, Any]],
    ) -> Dict[str, Optional[float]]:
        """{symbol: the close its day change is measured from, or None when unknown}.

        The ONE denominator of every batch reader (`get_quotes`, `market_movers_service`):
        `_pick_denominator`, then the split check on a change too large to pass unread
        (`split_day_closes`). On a split day the stored close can still be pre-split, and
        dividing by it printed a 3-for-1 split as -66%.
        """
        closes = {
            sym: self._pick_denominator(price, snaps.get(sym)) for sym, price in prices.items()
        }

        async def _quote(sym: str) -> Dict[str, Any]:
            return (await self._profile_quote(sym))[0]

        closes.update(await settled_previous_closes(
            {
                sym: (prices[sym], prev, (snaps.get(sym) or {}).get("trade_date"))
                for sym, prev in closes.items()
                if prev is not None and prev > 0 and (prices[sym] or 0) > 0
            },
            _quote,
        ))
        return closes

    @classmethod
    def _from_screener(
        cls, row: Dict[str, Any], snap: Optional[Dict[str, Any]], prev: Any = _UNSET,
    ) -> Optional[Dict[str, Any]]:
        """One batch row. ``prev`` is its `batch_previous_closes` answer (None = unknown);
        omitted, the stored close is used with no split check."""
        symbol = (row.get("symbol") or "").upper()
        if not symbol:
            return None
        price = _positive_price(row.get("price"))
        if prev is _UNSET:
            prev = cls._pick_denominator(price, snap)

        change = change_pct = None
        if price is not None and prev is not None and prev > 0:
            change = price - prev
            change_pct = (change / prev) * 100.0
        # else: left as None on purpose. No previous close means the day change is
        # genuinely unknown, and 0.00% would be a fabricated fact (invariant 1).

        out = cls._shape(
            symbol=symbol,
            name=row.get("companyName"),
            price=price,
            previous_close=prev,
            change=change,
            change_pct=change_pct,
            volume=_finite(row.get("volume")),
            avg_volume=_finite(row.get("avgVolume")),
            market_cap=_finite(row.get("marketCap")),
            exchange=row.get("exchangeShortName") or row.get("exchange"),
            is_etf=bool(row.get("isEtf")),
            is_fund=bool(row.get("isFund")),
        )
        if change_pct is not None:
            # Present only when there IS a change to describe, so the fixed key set
            # every consumer reads is unchanged (`yearLow`/`yearHigh` follow the same rule).
            session = cls._change_session(prev, snap, price)
            if session:
                out["changeSession"] = session
        return out

    # ── the plain-close rule for profile rows ─────────────────────────────────────

    @classmethod
    def _rebase_on_plain_close(
        cls, row: Dict[str, Any], snap: Optional[Dict[str, Any]],
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """`row` with its day change measured from the PLAIN previous close, or `row` itself.

        `row` is a `/stable/profile` row or a quote shaped from one. Never mutated: callers
        hold it in caches. The denominator is the batch path's own (`_pick_denominator`), so
        the two paths cannot disagree about which close it is. FMP's change is kept when
        there is nothing sound to replace it with:

        - no usable price or change (an inactive listing's change stays unknown);
        - no stored close, or one a session behind;
        - a live session with the price exactly ON the stored close: either a flat stock or
          a feed still carrying the last session, and only FMP's change tells which;
        - the two closes further apart than a dividend (`_PLAIN_CLOSE_MAX_GAP`): a split.
        """
        price = _positive_price(row.get("price"))
        change = _finite(row.get("change"))
        if price is None or change is None or not snap:
            return row
        prev = cls._pick_denominator(price, snap, now)
        if prev is None or prev <= 0:
            return row
        close = _finite(snap.get("close"))
        if (
            close is not None
            and abs(price - close) <= max(abs(close), 1.0) * 1e-9
            and not cls._no_session_since_close(snap, now)
        ):
            return row
        implied = price - change
        if abs(implied - prev) > prev * _PLAIN_CLOSE_MAX_GAP:
            logger.info(
                "price_service: %s — FMP's previous close %.4f and the stored close %.4f are "
                "too far apart for a dividend (a split?); keeping FMP's change",
                row.get("symbol"), implied, prev,
            )
            return row
        plain = price - prev
        pct = (plain / prev) * 100.0
        out = {**row, "change": plain, "changePercentage": pct}
        # Only where the row already carries them: a raw profile has neither key.
        if "changesPercentage" in row:
            out["changesPercentage"] = pct
        if "previousClose" in row:
            out["previousClose"] = prev
        return out

    async def with_plain_change(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """`_rebase_on_plain_close` with the stored close looked up. Never raises.

        US-listed stocks and ETFs only. The session rules behind the stored close are the US
        calendar's, so a London or Tokyo listing keeps FMP's change, as does a mutual fund
        (one NAV a day, published after the close ingest). An unknown exchange does too.
        """
        if not isinstance(row, dict):
            return row
        sym = str(row.get("symbol") or "").strip().upper()
        if (
            not sym
            or row.get("isFund")
            or str(row.get("exchange") or "").strip().upper() not in _CLOSED_WINDOW_QUOTE_EXCHANGES
            or _finite(row.get("change")) is None
        ):
            return row
        try:
            snaps = await asyncio.wait_for(
                self.get_close_snapshots([sym]), _PLAIN_CLOSE_TIMEOUT)
            return self._rebase_on_plain_close(row, snaps.get(sym))
        except Exception as e:
            logger.warning(
                "price_service: plain close for %s unavailable (%s: %s) — keeping FMP's "
                "change, dividend-adjusted on an ex-dividend day", sym, type(e).__name__, e,
            )
            return row

    # ── single symbol ─────────────────────────────────────────────────────────────

    async def get_quote(self, symbol: str) -> Dict[str, Any]:
        """One quote-shaped row, or ``{}``. Replaces `FMPClient.get_stock_price_quote`.

        Returns ``{}`` rather than ``None`` on a miss, deliberately: that is the exact
        contract the method it replaces had (`return data[0] if data else {}`), so all 20
        call sites keep working unchanged. Several of them sit inside `asyncio.gather(...)`
        lists where an `or {}` cannot be applied to a coroutine, so a `None` here would
        have meant restructuring those call sites — and every one of them would have been
        a chance to introduce an `AttributeError` on a degraded path that only fires when
        upstream is already unhappy. Callers test falsiness (`if not quote`), which is
        identical for both.
        """
        sym = (symbol or "").strip().upper()
        if not sym:
            return {}
        if self._crypto_quotes_enabled() and uses_coingecko_price(sym):
            # Crypto is blocked on FMP but licensed on CoinGecko. Route it rather than
            # returning {} — this is the path a single-symbol caller (a Tracking row, a
            # price-alert baseline at creation time) takes, and {} is what made a BTC
            # alert get created with a NULL baseline that could never trigger.
            rows = await self._crypto_quotes([sym])
            return rows.get(sym, {})
        if is_blocked_symbol(sym):
            # Index / commodity / FX. Empty so the caller hides the surface; raising
            # here would turn "not covered" into an error page.
            logger.debug("price_service: %s is outside the FMP licence", sym)
            return {}

        quote, _read_failed = await self._profile_quote(sym)
        return get_company_shares_service().quote_row(quote)

    async def _profile_quote(self, sym: str) -> Tuple[Dict[str, Any], bool]:
        """`get_quote`'s equity path for an already-normalised, licensed, non-crypto
        symbol: ``(quote or {}, read_failed)``. ``read_failed`` is True only when the
        profile READ raised for a reason that can pass (a 429 / 5xx / timeout / anything
        unexpected) — never for a symbol FMP simply has no price for, and never for a
        PERMANENT refusal (`_profile_refusal_is_permanent`: a 402 or another definite 4xx),
        which would otherwise read "try again" on every load though Retry can never
        succeed — so `get_quotes_checked` can tell an outage from a missing quote.
        Same cache key, TTLs, upstream counter and log line as before."""
        key = f"price:quote:{sym}"
        # The 30 s rule, or 15 min inside the US closed window (`_QUOTE_CLOSED_TTL`).
        hit = _single_quote_hit(key)
        if hit is not None:
            return hit, False

        count_upstream("fmp_profile")
        try:
            rows = await get_fmp_client().get_company_profile(sym)
        except Exception as e:
            logger.warning("price_service: profile failed for %s: %s: %s",
                           sym, type(e).__name__, e)
            return {}, not _profile_refusal_is_permanent(e)

        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list) or not rows:
            return {}, False
        quote = self._from_profile(rows[0])
        if quote is None:
            return {}, False
        quote = await self.with_plain_change(quote)
        _cache_set(key, quote)
        return quote, False

    async def get_quote_strict(self, symbol: str) -> Dict[str, Any]:
        """`get_quote`, but an UPSTREAM failure raises instead of reading as "no quote".

        `get_quote` folds a failed profile read into `{}` for callers that want a
        best-effort price. The chat card is not one of them: its `{}` became
        `{"error": "No quote data found"}`, indistinguishable from an unknown symbol —
        and the two must settle differently (an outage refunds the turn; a symbol the
        provider does not cover is the model's own miss and stays charged).
        """
        sym = (symbol or "").strip().upper()
        if not sym or uses_coingecko_price(sym) or is_blocked_symbol(sym):
            return await self.get_quote(symbol)
        key = f"quote:{sym}"
        hit = _cache_get(key, _QUOTE_TTL)
        if hit is not None:
            return get_company_shares_service().quote_row(hit)
        rows = await get_fmp_client().get_company_profile(sym)   # raises on an outage
        if isinstance(rows, dict):
            rows = [rows]
        if not isinstance(rows, list) or not rows:
            return {}
        quote = self._from_profile(rows[0])
        if quote is None:
            return {}
        quote = await self.with_plain_change(quote)
        _cache_set(key, quote)
        return get_company_shares_service().quote_row(quote)

    # ── batch ─────────────────────────────────────────────────────────────────────

    async def get_quotes(
        self,
        symbols: Sequence[str],
        *,
        crypto_max_age: Optional[float] = None,
        crypto_board_user: Optional[str] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """Quote-shaped rows keyed by UPPERCASE symbol. Replaces `get_batch_quotes_bulk`.

        Returns only the symbols it could resolve — a caller must treat a missing key as
        "no data" and drop the row, exactly as it did when batch-quote omitted a symbol.

        `crypto_max_age` (seconds) routes the crypto half through the shared widget crypto
        BOARD (`get_crypto_board_quotes`, on behalf of `crypto_board_user`) instead of the
        per-set `_crypto_quotes`: rows up to that old, and a coin the board does not carry
        is simply absent. Only the closed-app Holdings tile build passes it (owner
        2026-11-27, "Every 10 minutes"); every other caller omits it and is unchanged.
        """
        return await self._get_quotes(
            symbols, crypto_max_age=crypto_max_age, crypto_board_user=crypto_board_user,
            failed=None,
        )

    async def get_quotes_checked(
        self, symbols: Sequence[str],
    ) -> Tuple[Dict[str, Dict[str, Any]], FrozenSet[str]]:
        """`get_quotes`, plus the requested symbols that are absent BECAUSE their feed failed.

        `get_quotes` never raises for an upstream failure: a symbol it cannot price is
        absent whether the symbol simply has no quote (an index entered as a holding, a
        delisted ticker) or the read behind it failed (the screener universe, CoinGecko).
        Most callers want exactly that. A caller that must tell the two apart reads the
        second element: the UPPERCASE symbols missing from the map because their source
        failed on this call — the portfolio score refuses to describe a book whose holdings
        are missing to an outage (`portfolio_insights_service`).

        Same reads, caches and cost as `get_quotes` (the per-set crypto path; never the
        widget board). Counted as failed: every equity symbol while the screener universe
        is down; every coin of a batch whose CoinGecko read failed (this call's or the
        shared one it joined); and an off-universe symbol (a mutual fund, an OTC ADR, a
        foreign listing) whose profile READ raised — the universe can be cached and up
        while the profile endpoint answers 429 / 5xx. Never counted: a symbol whose
        profile answered with no price.
        """
        failed: set = set()
        quotes = await self._get_quotes(
            symbols, crypto_max_age=None, crypto_board_user=None, failed=failed,
        )
        return quotes, frozenset(s for s in failed if s not in quotes)

    async def _get_quotes(
        self,
        symbols: Sequence[str],
        *,
        crypto_max_age: Optional[float],
        crypto_board_user: Optional[str],
        failed: Optional[set],
    ) -> Dict[str, Dict[str, Any]]:
        """`get_quotes`' body. `failed`, when given, collects the symbols whose feed
        failed on this call (`get_quotes_checked`); ``None`` changes nothing."""
        wanted = {(s or "").strip().upper() for s in symbols if s and s.strip()}
        # SPLIT, don't just drop. `is_blocked_symbol` is about the FMP LICENCE, and it
        # is true for indices, commodities, FX *and* crypto alike — but crypto is the
        # one class with a licensed alternative source. Dropping it here is what made
        # crypto price alerts never fire (silently: no symbol, no observation, no log),
        # Tracking rows render $0.00, and the iOS widget blank a coin.
        #
        # This is the single choke point for all 18 `get_quotes_list` call sites, so
        # fixing it here fixes every surface at once and consistently, rather than
        # 18 partial migrations that drift apart.
        crypto = {
            s for s in wanted
            if self._crypto_quotes_enabled() and uses_coingecko_price(s)
        }
        wanted = {s for s in wanted if not is_blocked_symbol(s)} - crypto
        if not wanted and not crypto:
            return {}

        if not crypto:
            crypto_leg = _empty_quote_map()
        elif crypto_max_age is None and failed is not None:
            crypto_leg = self._crypto_quotes_noting_failure(crypto, failed)
        elif crypto_max_age is None:
            crypto_leg = self._crypto_quotes(crypto)
        else:
            # The board admits at most N coins per user in REQUEST order, so hand it the
            # caller's order, not the set's (which differs run to run).
            ordered = [
                s for s in dict.fromkeys((x or "").strip().upper() for x in symbols if x)
                if s in crypto
            ]
            crypto_leg = self.get_crypto_board_quotes(ordered, crypto_max_age, crypto_board_user)

        universe, closes, crypto_rows = await asyncio.gather(
            self._get_universe(),
            self.get_close_snapshots(wanted),
            crypto_leg,
            return_exceptions=True,
        )
        if isinstance(universe, Exception):
            logger.warning("price_service: universe unavailable: %s: %s",
                           type(universe).__name__, universe)
            universe = {}
        if isinstance(closes, Exception):
            logger.warning("price_service: previous closes unavailable: %s: %s",
                           type(closes).__name__, closes)
            closes = {}
        if isinstance(crypto_rows, Exception):
            # Degrade the crypto half only — an equity batch must not fail because
            # CoinGecko is down.
            logger.warning("price_service: crypto quotes unavailable: %s: %s",
                           type(crypto_rows).__name__, crypto_rows)
            crypto_rows = {}
            if failed is not None:
                failed.update(crypto)
        if failed is not None and wanted and not universe:
            # The screener universe failed (or the degraded memo held it off): every
            # equity symbol is missing to an outage, and the profile fallback is skipped.
            failed.update(wanted)

        out: Dict[str, Dict[str, Any]] = dict(crypto_rows or {})
        stale: Dict[str, str] = {}
        seen = 0
        previous = await self.batch_previous_closes(
            {s: _positive_price(universe[s].get("price")) for s in wanted if s in universe},
            closes,
        )
        for sym in wanted:
            row = universe.get(sym)
            if row is None:
                continue
            seen += 1
            snap = closes.get(sym)
            stale_date = self._stale_trade_date(snap)
            if stale_date:
                stale[sym] = stale_date
            quote = self._from_screener(row, snap, previous.get(sym))
            if quote is not None and quote.get("price") is not None:
                out[sym] = quote
        self._report_stale_snapshots(stale, seen)

        missing = wanted - set(out)   # `wanted` already excludes crypto
        if missing and not universe:
            # THE UNIVERSE ITSELF FAILED — every symbol is "missing", so the per-symbol
            # fallback below would issue one `/stable/profile` call PER REQUESTED SYMBOL,
            # per caller, for as long as the outage lasts. A cold Home is ~30 symbols and
            # the Tracking feed polls every 30 s, so a single screener 429 turns into
            # hundreds of profile calls a minute against the same rate-limited upstream —
            # the amplification that makes an outage self-sustaining. `get_universe`
            # already memoises its degraded state for 15 s so the next call retries; the
            # honest answer here is to serve what we have (nothing) and let the caller
            # degrade, exactly as it does for a symbol the screener genuinely omits.
            logger.warning(
                "price: universe unavailable and %d symbol(s) requested — skipping the "
                "per-symbol profile fallback rather than fanning out",
                len(missing),
            )
            missing = set()
        if missing:
            # The screener covers actively-traded US listings above the cap. Anything else
            # — a foreign listing, a sub-$50M microcap, a brand-new ticker — falls through
            # to the single-symbol path rather than being silently absent.
            ordered = sorted(missing)
            if failed is None:
                resolved = await asyncio.gather(
                    *(self.get_quote(s) for s in ordered),
                    return_exceptions=True,
                )
            else:
                # `get_quotes_checked`: the same profile read, but one that RAISED is an
                # outage for that symbol, not "no quote" (`_profile_quote`).
                outcomes = await asyncio.gather(
                    *(self._profile_quote(s) for s in ordered),
                    return_exceptions=True,
                )
                resolved = []
                for sym, outcome in zip(ordered, outcomes):
                    if isinstance(outcome, Exception):
                        logger.warning("price_service: profile fallback failed for %s: %s: %s",
                                       sym, type(outcome).__name__, outcome)
                        failed.add(sym)
                        continue
                    quote, read_failed = outcome
                    if read_failed:
                        failed.add(sym)
                    resolved.append(quote)
            for quote in resolved:
                if isinstance(quote, dict) and quote.get("symbol"):
                    out[quote["symbol"]] = quote

        # The caches keep FMP's rows as sent; a cap that leaves a share class out is put right
        # here, on the way out, from what is already known in memory.
        shares = get_company_shares_service()
        return {sym: shares.quote_row(quote, sym) for sym, quote in out.items()}

    @staticmethod
    def cached_price(symbol: str) -> Optional[float]:
        """The price of ``symbol`` already in memory, at most `_UNIVERSE_CLOSED_TTL` old, or None.
        Never a read: for valuing a share class that trades under its own ticker."""
        oldest = time.time() - _UNIVERSE_CLOSED_TTL
        stamp, universe = _cache.get(_UNIVERSE_KEY) or (0.0, {})
        if stamp >= oldest and symbol in universe:
            return _positive_price(universe[symbol].get("price"))
        stamp, quote = _cache.get(f"price:quote:{symbol}") or (0.0, {})
        return _positive_price(quote.get("price")) if stamp >= oldest else None

    # ── Crypto quotes (CoinGecko) ─────────────────────────────────────────

    @staticmethod
    def _crypto_quotes_enabled() -> bool:
        """False restores the pre-Phase-5 behaviour exactly: crypto is simply dropped.

        The FMP crypto paths are HIDDEN, not removed — set `CRYPTO_PRICE_SOURCE=fmp`
        and every call site here reverts to what it did before, so buying FMP's crypto
        package back is one environment variable plus its entitlement manifest entry.
        """
        return str(getattr(settings, "CRYPTO_PRICE_SOURCE", "coingecko") or "").lower() != "fmp"

    @classmethod
    def _quote_from_markets_row(cls, sym: str, row: Any) -> Optional[Dict[str, Any]]:
        """One `/coins/markets` row → the quote-shaped row for `sym`, or None (no price).

        The ONE mapping, shared by `_crypto_quotes` and the widget crypto board, so the two
        can never price the same coin differently.
        """
        if not isinstance(row, dict):
            return None
        price = _finite(row.get("current_price"))
        if price is None:
            # Unknown price → omit. Never a fabricated $0.00.
            return None
        change = _finite(row.get("price_change_24h"))
        change_pct = _finite(row.get("price_change_percentage_24h"))
        # previousClose is DERIVED, never defaulted: an absent 24h change means
        # the reference is unknown, and `price - 0` would put the dashed
        # reference line exactly on the last tick — plausible and wrong.
        previous_close = (price - change) if change is not None else None
        return cls._shape(
            symbol=sym,
            name=row.get("name"),
            price=price,
            previous_close=previous_close,
            change=change,
            change_pct=change_pct,
            volume=_finite(row.get("total_volume")),
            avg_volume=None,
            market_cap=_finite(row.get("market_cap")),
            exchange="CRYPTO",
            # 52-week band deliberately OMITTED. `/coins/markets` carries `atl`
            # and `ath`, which are ALL-TIME, not 52-week — labelling Bitcoin's
            # 2013 low as a "52-Week Low" is precisely the $67.81 bug this
            # rebuild removed. `_shape` omits the keys entirely when None, which
            # keeps each caller's `.get("yearLow", 0)` default reachable. The
            # real band comes from `crypto_service._cg_52_week_band` (/ohlc).
        )

    async def get_crypto_board_quotes(
        self,
        symbols: Sequence[str],
        max_age: float,
        user_id: Optional[str],
    ) -> Dict[str, Dict[str, Any]]:
        """Crypto quotes from the shared widget crypto BOARD, keyed by the requested symbol.

        For the closed-app Holdings tile only (`get_quotes(crypto_max_age=)`): WidgetKit
        builds it ~35-47 times a day per tile, and the per-set `_crypto_quotes` path would
        cost one CoinGecko credit per build for every coin holder — over the 100k/month
        Basic quota at ~100 users (holdings-widget spec §6). The board is one process-local
        table of up to `WIDGET_CRYPTO_BOARD_MAX_COINS` coins, refreshed in ONE
        `/coins/markets` call (≤250 ids, `per_page=250`) at most once per `max_age` for
        every user together. Owner decision 2026-11-27 ("Every 10 minutes"): rows up to
        `max_age` old, and a coin past this user's first `WIDGET_CRYPTO_BOARD_PER_USER`
        coins (request order) is left unpriced — the tile counts it "no price". Absent from
        the answer, never `{}`-valued, never a fabricated price (invariant #1).

        Never raises for an upstream failure: the coins it cannot price are absent, exactly
        as `_crypto_quotes` omits them.
        """
        return await _crypto_board_quotes(symbols, max_age, user_id)

    async def _crypto_quotes_noting_failure(
        self, symbols: Sequence[str], failed: set,
    ) -> Dict[str, Dict[str, Any]]:
        """`_crypto_quotes`, adding the batch to `failed` when its CoinGecko read failed.

        The failure mark is read the moment THIS call's fetch (or the shared one it
        joined) ends — not after the rest of the batch: by then another caller of the same
        coin set may have re-fetched successfully and cleared it. `_crypto_quotes` sets the
        mark before resolving its shared future, and a new fetch cannot finish without a
        network round trip, so the leader and every joiner read it before it can change."""
        wanted = [(s or "").strip().upper() for s in symbols if s and str(s).strip()]
        rows = await self._crypto_quotes(wanted)
        if wanted and _cache_get(_crypto_failed_key(wanted), _CRYPTO_FAILED_TTL) is not None:
            failed.update(wanted)
        return rows

    async def _crypto_quotes(self, symbols: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        """Quote-shaped rows for crypto pairs, keyed by the symbol the caller asked for.

        ONE `/coins/markets` request covers the whole batch — price, 24h change, volume,
        market cap and the 52-week band — so a six-coin watchlist costs one credit, not
        six. That matters: the monthly budget is the binding constraint, not the rate
        limit.

        Three things here are load-bearing:

        * **Rows are keyed by COIN ID, never by `row["symbol"]`.** MATIC and POL both
          resolve to `polygon-ecosystem-token` and CoinGecko answers with one canonical
          symbol, so keying by symbol drops the other. `/coins/markets` also sorts by
          market cap rather than request order, so positional zipping is wrong too.
        * **Every row goes out through `_shape`**, so both the `changePercentage` and
          `changesPercentage` spellings exist. Consumers are split roughly evenly
          between them, and a hand-rolled dict silently never fires a price alert.
        * **A missing price OMITS the row** rather than emitting 0.0 (invariant #1).
          Callers already treat an absent symbol as "no data" and hide the surface.
        """
        wanted = [(s or "").strip().upper() for s in symbols if s and str(s).strip()]
        if not wanted:
            return {}

        key = _crypto_batch_key(wanted)
        failed_key = _crypto_failed_key(wanted)
        hit = _cache_get(key, _CRYPTO_QUOTE_TTL)
        if hit is not None:
            return hit
        if key in _inflight:
            # Shielded: a caller that times out must not cancel the shared fetch and
            # leave every other awaiter with a CancelledError.
            return await asyncio.shield(_inflight[key])

        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _inflight[key] = future
        try:
            from app.integrations.coingecko import get_coingecko_client
            from app.services.coingecko_adapter import (
                crypto_base_symbol,
                markets_rows_by_id,
            )

            client = get_coingecko_client()
            # Resolve first so we can map the response back by id. Tier 1 is a free
            # dict lookup for the ~110 symbols we ship, so this is normally free.
            id_by_symbol: Dict[str, str] = {}
            # A coin whose id LOOKUP failed (a `/search` 429 / 5xx for a coin outside the
            # shipped map) is missing to an outage, not "no such coin" — the batch is
            # marked failed for `get_quotes_checked`, and the other coins still priced.
            lookup_failed: List[str] = []
            for sym in dict.fromkeys(wanted):
                try:
                    coin_id = await client.resolve_coin_id(crypto_base_symbol(sym), strict=True)
                except Exception as e:  # noqa: BLE001 — recorded as an outage, logged
                    logger.warning(
                        "price_service: crypto id lookup failed for %s (%s: %s) — "
                        "unpriced as an outage, not as an unknown coin",
                        sym, type(e).__name__, e,
                    )
                    lookup_failed.append(sym)
                    continue
                if coin_id:
                    id_by_symbol[sym] = coin_id
            if not id_by_symbol:
                if lookup_failed:
                    # An outage answers nothing: never cached as "these coins have no
                    # price", marked before the joiners wake (as the `except` arm below).
                    _cache_set(failed_key, True)
                else:
                    _cache_set(key, {})
                    _cache.pop(failed_key, None)
                if not future.done():
                    future.set_result({})
                return {}

            fetched_at = _board_clock()
            # A set within CoinGecko's default page keeps today's exact single request; a
            # larger one is asked in full pages instead of being cut at row 100 (the rest read
            # as "no price"). A page that fails — or answers rows naming no coin — leaves ITS
            # coins unpriced as an outage (marked below); every page failing is the outage arm.
            bases = [crypto_base_symbol(s) for s in id_by_symbol]
            if len(bases) <= _CRYPTO_QUOTE_DEFAULT_PAGE:
                pages, per_page = [bases], None
            else:
                pages = [
                    bases[i:i + _CRYPTO_QUOTE_PAGE]
                    for i in range(0, len(bases), _CRYPTO_QUOTE_PAGE)
                ]
                per_page = _CRYPTO_QUOTE_PAGE
            answers = await asyncio.gather(
                *(
                    client.get_markets(page, strict=True)
                    if per_page is None
                    else client.get_markets(page, strict=True, per_page=per_page)
                    for page in pages
                ),
                return_exceptions=True,
            )
            rows: List[Any] = []
            page_failed = False
            for page, answer in zip(pages, answers):
                if isinstance(answer, BaseException):
                    if not isinstance(answer, Exception) or len(pages) == 1:
                        raise answer
                    page_failed = True
                    logger.warning(
                        "price_service: a crypto quotes page of %d coin(s) failed (%s: %s) — "
                        "those coins unpriced as an outage",
                        len(page), type(answer).__name__, answer,
                    )
                    continue
                if len(pages) > 1 and answer and not markets_rows_by_id(answer):
                    page_failed = True
                    logger.warning(
                        "price_service: a crypto quotes page of %d coin(s) answered %d row(s), "
                        "none with a coin id — those coins unpriced as an outage",
                        len(page), len(answer),
                    )
                    continue
                rows.extend(answer)
            if page_failed and not rows:
                raise RuntimeError(f"every crypto quotes page failed ({len(pages)} pages)")
            by_id = markets_rows_by_id(rows)
            if rows and not by_id:
                # Rows came back but not one names a coin: a malformed answer, not "these
                # coins have no price" (the board's rule). Raised into the outage arm below:
                # marked failed, nothing cached. An EMPTY list stays "no price" — it is
                # CoinGecko's real answer for an id it no longer knows.
                raise ValueError(f"coins/markets: {len(rows)} row(s), none with a coin id")

            out: Dict[str, Dict[str, Any]] = {}
            for sym, coin_id in id_by_symbol.items():
                quote = self._quote_from_markets_row(sym, by_id.get(coin_id))
                if quote is not None:
                    out[sym] = quote

            _cache_set(key, out)
            if lookup_failed or page_failed:
                # Set AFTER the quote cache entry (same 60 s TTL), so a cache hit on this
                # partial answer still reads the mark for as long as it is served.
                _cache_set(failed_key, True)
            else:
                _cache.pop(failed_key, None)
            # Write-through to the widget crypto board: a priced row this call just fetched
            # is as good as one the board would fetch, so a coin the app priced is already
            # there when a closed-app tile asks (never a no-price marker: a row missing
            # here may be a page CoinGecko cut, not a coin without a price).
            _write_through_crypto_board(out, fetched_at)
            if not future.done():
                future.set_result(out)
            return out
        except asyncio.CancelledError:
            # CancelledError is a BaseException, so it SKIPS `except Exception` below.
            # A joiner is parked on `asyncio.shield(_inflight[key])`, and `finally` has
            # already popped the key — so if the leader dies without resolving the
            # future, that joiner waits forever with nothing able to recover it. Resolve
            # it with an exception (never a result: a cancelled fetch produced no data,
            # and handing back `{}` would look like "this coin has no price").
            fail_shared_future(future, RuntimeError("shared crypto fetch was cancelled"))
            raise
        except Exception as e:
            # Never let a CoinGecko failure break the equity path that shares the batch.
            # Deliberately a RESULT, not an exception: the caller's contract is "a symbol
            # I could not price is absent", and `get_quotes` gathers this leg with
            # `return_exceptions=True` alongside the equity legs.
            logger.warning(
                "price_service: crypto quotes unavailable for %d symbol(s) (%s: %s)",
                len(wanted), type(e).__name__, e,
            )
            # Marked BEFORE the joiners wake, so each of them can tell this `{}` is an
            # outage (`get_quotes_checked`), not "these coins have no price".
            _cache_set(failed_key, True)
            if not future.done():
                future.set_result({})
            return {}
        finally:
            _inflight.pop(key, None)

    async def get_quotes_list(
        self,
        symbols: Sequence[str],
        *,
        crypto_max_age: Optional[float] = None,
        crypto_board_user: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """`get_quotes` as a LIST — the drop-in shape for `get_batch_quotes_bulk`.

        Every one of the 19 former batch-quote call sites iterates the result and builds
        its own `{symbol: row}` map, so returning a list keeps each migration a one-line
        change instead of a restructure. Prefer `get_quotes` in new code: it hands back
        the map those callers were building by hand.

        Rows come back in the ORDER THE SYMBOLS WERE ASKED FOR, which `batch-quote` also
        did. That is load-bearing, not cosmetic: callers such as
        `portfolio_insights_service` rank straight off this list, so returning
        `dict.values()` silently reordered their output. Caught by a ranking test.

        Symbols that could not be resolved are ABSENT, exactly as `batch-quote` omitted
        them — callers already skip a missing symbol rather than rendering a zero.

        `crypto_max_age` / `crypto_board_user`: see `get_quotes`. Forwarded only when set,
        so a caller that omits them makes exactly today's call.
        """
        if crypto_max_age is None:
            resolved = await self.get_quotes(symbols)
        else:
            resolved = await self.get_quotes(
                symbols, crypto_max_age=crypto_max_age, crypto_board_user=crypto_board_user,
            )
        out: List[Dict[str, Any]] = []
        seen: set = set()
        for raw in symbols:
            sym = (raw or "").strip().upper()
            if sym in resolved and sym not in seen:
                seen.add(sym)
                out.append(resolved[sym])
        return out

    async def _get_universe(self) -> Dict[str, Dict[str, Any]]:
        """The screener sweep, keyed by symbol. One upstream call shared by every caller.

        An EMPTY sweep is a failure, not an answer (`company-screener` has ~7,000 rows
        above the cap), and it is never cached: the old writer memoised `{}` for
        `_UNIVERSE_TTL`, so one `[]` blip blanked every equity quote — Home tiles,
        Tracking, the widget, the alert sweep — for a full minute. Failures are instead
        memoised for `_UNIVERSE_DEGRADED_TTL` so a blip does not become one screener call
        per request either.

        Freshness is session-aware (`_universe_is_fresh`): 60 s, or 15 min inside a closed
        window, where prices cannot move. A stale entry is dropped exactly as the plain
        `_cache_get` dropped it, so nothing ever serves it.
        """
        entry = _cache.get(_UNIVERSE_KEY)
        if entry is not None:
            if _universe_is_fresh(entry[0]):
                return entry[1]
            _cache.pop(_UNIVERSE_KEY, None)
        return await self._lead_or_join_universe()

    async def refresh_universe(self) -> Dict[str, Dict[str, Any]]:
        """Rebuild the screener universe NOW, however fresh the cached one is.

        For warmers (the Home boot warm and the refresh-ahead loop), so a request finds a
        fresh universe instead of paying the ~1.5 s sweep inline. It skips ONLY the
        freshness check: a build already in flight is joined, the degraded memo still
        holds a recent failure off, and the writer guards are `_get_universe`'s own (the
        same code) — an empty or failed sweep is never cached as good.
        """
        return await self._lead_or_join_universe()

    async def _lead_or_join_universe(self) -> Dict[str, Dict[str, Any]]:
        """The universe writer shared by `_get_universe` and `refresh_universe`."""
        key = _UNIVERSE_KEY
        if _cache_get(_UNIVERSE_DEGRADED_KEY, _UNIVERSE_DEGRADED_TTL) is not None:
            raise FMPUnavailableException(
                "screener universe degraded (memoised for %ds)" % int(_UNIVERSE_DEGRADED_TTL)
            )

        if key in _inflight:
            # Shielded so a caller that times out cannot cancel the shared fetch and leave
            # every other awaiter with a CancelledError.
            return await asyncio.shield(_inflight[key])

        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _inflight[key] = future
        # Stamped when the sweep is REQUESTED, not when it lands: the rows' prices are as of
        # roughly that moment, and FMP's read timeout is per chunk with no total bound. A
        # start stamp keeps a slow sweep's duration inside its own TTL, so a sweep requested
        # just before the 09:30 open can never be judged post-open by the Home grace
        # (`home_dashboard_service._SESSION_GRACE_SECONDS`), and a sweep requested in
        # after-hours keeps the 60 s rule even if it lands after 20:00.
        started = time.time()
        try:
            rows = await self._fetch_universe_pages()
            universe = {}
            for row in rows:
                sym = (row.get("symbol") or "").upper()
                if sym and not is_blocked_symbol(sym):
                    universe[sym] = row
            if not universe:
                # The WRITER refuses the empty answer (a cached `[]` failure is
                # indistinguishable from a real empty answer downstream).
                _cache_set(_UNIVERSE_DEGRADED_KEY, True)
                logger.error(
                    "price_service: screener universe returned NO usable rows (%d raw) — "
                    "not caching; equity quotes degrade for up to %ds",
                    len(rows), int(_UNIVERSE_DEGRADED_TTL),
                )
                raise FMPUnavailableException("screener universe returned no rows")
            _cache[key] = _cache[_UNIVERSE_LAST_KEY] = (started, universe)
            _cache.pop(_UNIVERSE_DEGRADED_KEY, None)
            if not future.done():
                future.set_result(universe)
            return universe
        except asyncio.CancelledError:
            # CancelledError is a BaseException, so it skips `except Exception`
            # below. Without this arm the future is never settled and every joiner
            # parked on `asyncio.shield(...)` waits for the life of the process —
            # while `finally` has already popped the key, so nothing can recover it.
            fail_shared_future(future, RuntimeError("shared fetch was cancelled"))
            raise
        except Exception as e:
            _cache_set(_UNIVERSE_DEGRADED_KEY, True)
            fail_shared_future(future, e)
            raise
        finally:
            _inflight.pop(key, None)

    async def _fetch_universe_pages(self) -> List[Dict[str, Any]]:
        """The universe's rows: one page per `_UNIVERSE_SLICES` slice, in parallel, each
        row kept only when its OWN `marketCap` clears `_UNIVERSE_MIN_MARKET_CAP`.

        Both slices or nothing: a slice that fails or comes back empty raises, because half
        a universe would rank Home's movers on half the market and send every symbol of the
        other half through the per-symbol profile fallback — the fan-out `get_quotes`
        refuses on a failed universe. A FULL page is logged at ERROR and served: it can
        only cut the tail of one slice (those quotes take the profile fallback), and
        blanking every equity quote over it would be worse.
        """
        fmp = get_fmp_client()
        batches = await asyncio.gather(*(
            fmp.get_company_screener(
                exchange=_UNIVERSE_EXCHANGES,
                actively_trading=True,
                # Open-end mutual funds are not a market universe: one NAV print a day,
                # `volume: 0`, an AUM masquerading as `marketCap`. Without this filter the
                # sweep carried 3,719 of them (GOLDX headed the widget's prior-session
                # drop every cycle) and overflowed the 10,000-row page.
                is_fund=False,
                limit=_SCREENER_PAGE_SIZE,
                **filters,
            )
            for _name, filters in _UNIVERSE_SLICES
        ), return_exceptions=True)
        rows: List[Dict[str, Any]] = []
        for (name, _filters), batch in zip(_UNIVERSE_SLICES, batches):
            if isinstance(batch, BaseException):
                logger.warning("price_service: screener universe slice %r failed: %s: %s",
                               name, type(batch).__name__, batch)
                raise batch
            if not isinstance(batch, list) or not batch:
                logger.error("price_service: screener universe slice %r answered %s — the "
                             "whole sweep fails rather than serve half a market",
                             name, "[]" if isinstance(batch, list) else type(batch).__name__)
                raise FMPUnavailableException(f"screener universe slice {name!r} returned no rows")
            if len(batch) >= _SCREENER_PAGE_SIZE:
                logger.error(
                    "price_service: screener universe slice %r filled its %d-row page — rows "
                    "past it are missing (their quotes take the profile fallback, and they "
                    "drop out of movers); split `_UNIVERSE_SLICES` further",
                    name, len(batch),
                )
            for row in batch:
                if not isinstance(row, dict):
                    continue
                cap = _finite(row.get("marketCap"))
                if cap is None or cap < _UNIVERSE_MIN_MARKET_CAP:
                    continue
                rows.append(row)
        return rows

    # ── previous closes ───────────────────────────────────────────────────────────

    async def get_close_snapshots(
        self, symbols: Iterable[str]
    ) -> Dict[str, Dict[str, Any]]:
        """Stored close AND previous close per symbol. Missing symbols are simply absent.

        Both are needed: which one is the day-change denominator depends on whether the
        live price has moved past the stored close — see `_pick_denominator`.
        """
        wanted = sorted({(s or "").upper() for s in symbols if s})
        if not wanted:
            return {}

        out: Dict[str, Dict[str, Any]] = {}
        lookup: List[str] = []
        for sym in wanted:
            hit = _cache_get(f"price:close:{sym}", _CLOSES_TTL)
            if hit is not None:
                out[sym] = hit
            else:
                lookup.append(sym)
        if not lookup:
            return out

        try:
            rows = await asyncio.to_thread(self._select_closes, lookup)
        except Exception as e:
            # Until migration 157 is applied this is a missing relation. Degrade to "no
            # change %" rather than failing the whole screen.
            logger.warning("price_service: close lookup failed: %s: %s",
                           type(e).__name__, e)
            return out

        for row in rows:
            sym = (row.get("symbol") or "").upper()
            if not sym:
                continue
            snap = {"close": _finite(row.get("close")),
                    "previous_close": _finite(row.get("previous_close")),
                    "trade_date": str(row.get("trade_date") or "")[:10] or None}
            if snap["close"] is None and snap["previous_close"] is None:
                continue
            out[sym] = snap
            _cache_set(f"price:close:{sym}", snap)
        return out

    @staticmethod
    def _select_closes(symbols: List[str]) -> List[Dict[str, Any]]:
        """Synchronous Supabase read — call via `asyncio.to_thread`.

        Chunked because a very long `in_` list becomes a URL longer than PostgREST will
        accept, which fails the whole lookup rather than the tail of it.
        """
        supabase = get_supabase()
        rows: List[Dict[str, Any]] = []
        CHUNK = 200
        for i in range(0, len(symbols), CHUNK):
            chunk = symbols[i:i + CHUNK]
            resp = (
                supabase.table("market_close_snapshot")
                .select("symbol,close,previous_close,trade_date")
                .in_("symbol", chunk)
                .execute()
            )
            rows.extend(resp.data or [])
        return rows

    # ── daily ingest ──────────────────────────────────────────────────────────────

    async def refresh_close_snapshot(self, trade_date: Optional[str] = None) -> int:
        """Ingest the two most recent sessions' official closes. Returns rows written.

        TWO sessions, not one. The day-change denominator is the close of the session
        BEFORE the one the live price belongs to, and while the market is shut the live
        price already IS the latest close — so storing only that one makes every change %
        read 0.00% overnight and at weekends (migration 158).

        🔴 Index, commodity, crypto and FX symbols are DROPPED here, deliberately.
        `batch-eod` includes `^GSPC`, `GCUSD`, `BTCUSD` and `EURUSD` even though the
        per-symbol `historical-price-eod/full` answers 402 for every one of them — FMP
        enforces the symbol block on one endpoint and not the other. Ingesting them would
        be taking data we did not buy through a gap in the vendor's enforcement, which is
        what ToS §2.10 (monitor and terminate) is written for. Do not remove this filter to
        make an index chart work; buy the package instead.
        """
        latest_date, latest = await self._fetch_latest_session(trade_date)
        if latest is None:
            # A FAILED fetch, not an absent session — the stored snapshot stays as it was.
            _record_failed_fetch_cycle("latest", latest_date)
            return 0
        if not latest:
            logger.warning("price_service: no batch-eod session found to ingest")
            return 0
        # Which symbols traded in this session (`session_pricing`), for search liveness and
        # the inactive-profile change rule. Published BEFORE the write and its abort paths:
        # a missing prior session or a coverage skip does not make these prices less real.
        # Best effort: the registry only ADDS liveness, so it must never cost the ingest.
        try:
            publish_priced_session(latest_date, latest)
        except Exception as e:
            logger.warning(
                "price_service: priced-session registry not updated for %s (%s: %s) — "
                "readers keep FMP's flag", latest_date, type(e).__name__, e, exc_info=True,
            )

        # The session before it. Walking back from `latest_date` rather than from today,
        # so a holiday run does not silently pair two non-adjacent sessions.
        prev_date, prev_rows = await self._fetch_latest_session(
            self._step_back(latest_date)
        )
        if prev_rows is None:
            # Skipped for the same reason as the empty-prior abort below — writing without
            # the prior session nulls `previous_close` on every row — but this one is an
            # upstream failure the next cycle retries, so its severity follows the streak.
            _record_failed_fetch_cycle("prior", prev_date)
            return 0
        prev_by_symbol = {
            (r.get("symbol") or "").upper(): _finite(r.get("close"))
            for r in prev_rows
        }
        # ⚠️ COVERAGE, not just emptiness. The guard below used to fire only when the prior
        # session was FULLY empty; a truncated one (say 500 of 65,000 rows) passed it, and
        # every symbol missing from it was then written with `previous_close = NULL` — the
        # same destructive partial write, just quieter. `batch-eod` is one call for the
        # whole market, so a healthy prior session covers most of the latest one; anything
        # far below that is a truncated response, not a real session.
        #
        # Measured over the ENTITLED UNIVERSE (NASDAQ/NYSE/AMEX, the screener's rows) when
        # it is known, not over the global row count. `batch-eod` is worldwide, and the
        # prior session can be a day most non-US exchanges were shut while the US traded
        # (1 May, Whit Monday, Boxing Day observed…): a prior payload that is US-only
        # would then be a fraction of a full global latest and trip the floor — aborting
        # a perfectly good US ingest for the whole day. The global ratio is the fallback
        # when the universe is unavailable, so a truncated prior session is still caught.
        universe = await self._universe_symbols_for_coverage()
        if universe:
            latest_us = [r for r in latest if (r.get("symbol") or "").upper() in universe]
            prev_us = [sym for sym in prev_by_symbol if sym in universe]
            coverage = (len(prev_us) / len(latest_us)) if latest_us else 0.0
        else:
            coverage = (len(prev_by_symbol) / len(latest)) if latest else 0.0
        if prev_by_symbol and coverage < _MIN_PREV_SESSION_COVERAGE:
            logger.error(
                "price_service: prior session %s covers only %.1f%% of the %d symbols in "
                "%s (%d rows) — SKIPPING the write rather than nulling previous_close on "
                "the rest",
                prev_date, coverage * 100, len(latest), latest_date, len(prev_by_symbol),
            )
            return 0

        if not prev_by_symbol:
            # 🔴 ABORT rather than write. This upsert replaces the whole row, so writing
            # here would set `previous_close = NULL` on every symbol and DESTROY a good
            # denominator that is still perfectly valid.
            #
            # Not hypothetical: observed in production 2026-09-07. The hourly loop ran a
            # build without the rate-limit backoff, the second (prior-session) batch-eod
            # call was rejected by FMP's burst limiter, and the job cheerfully nulled
            # `previous_close` across all 63,394 rows — turning a working day-change into
            # "unknown" app-wide, hours after a successful ingest had populated it.
            #
            # Skipping is always safe: the stored pair (close, previous_close) stays
            # internally consistent, and yesterday's close is still yesterday's close.
            # The loop retries within the hour.
            logger.error(
                "price_service: prior session before %s unavailable — SKIPPING the write "
                "to avoid nulling previous_close on %d existing rows",
                latest_date, len(latest),
            )
            return 0

        payload: List[Dict[str, Any]] = []
        skipped_blocked = 0
        for row in latest:
            sym = (row.get("symbol") or "").upper()
            if not sym:
                continue
            if is_blocked_symbol(sym):
                skipped_blocked += 1
                continue
            close = _finite(row.get("close"))
            if close is None or close <= 0:
                continue
            volume = _finite(row.get("volume"))
            prev_close = prev_by_symbol.get(sym)
            payload.append({
                "symbol": sym,
                "trade_date": row.get("date") or latest_date,
                "close": close,
                "previous_close": prev_close if (prev_close or 0) > 0 else None,
                # Same condition as `previous_close` above. They used to differ — `> 0` vs
                # truthiness — so a NEGATIVE prior close wrote `previous_close = NULL`
                # beside a non-null `previous_trade_date`: a row claiming we have
                # yesterday's session while holding no usable denominator from it.
                "previous_trade_date": prev_date if (prev_close or 0) > 0 else None,
                "volume": int(volume) if volume is not None else None,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            })

        if not payload:
            logger.warning("price_service: nothing to write for %s", latest_date)
            return 0

        try:
            written = await asyncio.to_thread(self._upsert_closes, payload)
        except Exception as e:
            if is_transient_supabase_error(e):
                _record_failed_write_cycle(latest_date, e)
            else:
                logger.error("price_service: close upsert failed for %s: %s: %s",
                             latest_date, type(e).__name__, e, exc_info=True)
            return 0

        _reset_failed_fetch_cycles()        # only a successful write ends a failure streak

        with_prev = sum(1 for r in payload if r["previous_close"] is not None)
        logger.info(
            "price_service: stored %d closes for %s (prev session %s on %d of them; "
            "%d unlicensed symbols skipped)",
            written, latest_date, prev_date, with_prev, skipped_blocked,
        )
        # The movers close map (`market_movers_service`, `movers:closes`) is deliberately
        # NOT dropped here: dropping it put an 11-14 s sweep in front of the next request.
        # `main._run_close_snapshot_loop` rebuilds it and swaps it in right after this.
        for key in [k for k in _cache if k.startswith("price:close:")]:
            _cache.pop(key, None)
        return written

    async def _universe_symbols_for_coverage(self) -> Optional[set]:
        """The screener universe's symbols for the coverage ratio, or None if unavailable.

        Best effort: the ingest must never fail because the screener did. One cached
        call (60 s TTL) inside an hourly job.
        """
        try:
            rows = await self._get_universe()
        except Exception as e:                      # noqa: BLE001 — degrade to the global ratio
            logger.warning("price_service: universe unavailable for the coverage ratio "
                           "(%s: %s) — falling back to the global row count",
                           type(e).__name__, e)
            return None
        syms = {str(k).upper() for k in (rows or {}).keys()}
        return syms or None

    async def _fetch_latest_session(
        self, start_date: Optional[str] = None
    ) -> Tuple[str, Optional[List[Dict[str, Any]]]]:
        """Walk back from `start_date` to the first date `batch-eod` actually has rows for.

        Weekday arithmetic alone is not enough: a market holiday is a weekday with no
        session, and today — Labor Day — is exactly that. Rather than carry a holiday
        calendar, ask the data. Bounded so a persistent upstream outage cannot spin.

        Rows are None when the FETCH failed (already logged), and `[]` when no US session
        was found inside the lookback — the caller logs those two differently.
        """
        target = start_date or self._last_trading_day()
        fmp = get_fmp_client()
        for _ in range(_MAX_SESSION_LOOKBACK):
            rows = await self._batch_eod_with_backoff(fmp, target)
            if rows is None:
                return target, None        # fetch failed, already logged
            if self._is_us_session(rows):
                return target, rows
            logger.info(
                "price_service: %s is not a US session (%d rows, bellwethers missing) "
                "— stepping back", target, len(rows or []),
            )
            # Teach the calendar. An UNSCHEDULED closure otherwise reads as a missed
            # ingest the next morning: `previous_trading_day` lands on the closure, the
            # stored close (the day before it) is judged stale, and every day change is
            # None until ~20:00 ET (`_snapshot_is_current`).
            try:
                register_market_closure(date.fromisoformat(str(target)[:10]))
            except ValueError:
                pass
            target = self._step_back(target)
        return target, []

    @staticmethod
    async def _batch_eod_with_backoff(fmp: Any, target: str) -> Optional[List[Dict[str, Any]]]:
        """`batch-eod` for one date, retrying a rate limit. None means give up.

        ⚠️ The retry is not optional. A full ingest makes TWO of these calls back to back —
        the latest session and the one before it — and each pulls ~12 MB / ~65k rows. FMP's
        burst limiter rejects the second almost every time, and the observed failure was
        silent in the worst way: the first call succeeded, so 62,893 closes were written
        correctly while EVERY `previous_close` came back NULL, leaving the day change
        unknown across the whole app. Measured: the limit clears in seconds, so a short
        backoff turns a guaranteed daily failure into a non-event.

        A TRANSIENT give-up (a 429 that outlasts the backoff, `FMPUnavailableException`) is
        a WARNING here: nothing is written and the hourly loop retries, and the caller's
        `_record_failed_fetch_cycle` escalates a sustained run to ERROR. Anything else is
        unexpected and stays ERROR with its stack.
        """
        delay = _RATE_LIMIT_BACKOFF_SECONDS
        for attempt in range(_RATE_LIMIT_RETRIES + 1):
            try:
                return await fmp.get_batch_eod(target)
            except FMPRateLimitException as e:
                if attempt == _RATE_LIMIT_RETRIES:
                    logger.warning(
                        "price_service: batch-eod for %s still rate-limited after %d "
                        "retries: %s", target, _RATE_LIMIT_RETRIES, e,
                    )
                    return None
                logger.warning(
                    "price_service: batch-eod for %s rate-limited, retrying in %.0fs "
                    "(attempt %d/%d)", target, delay, attempt + 1, _RATE_LIMIT_RETRIES,
                )
                await asyncio.sleep(delay)
                delay *= 2
            except FMPUnavailableException as e:
                # No retry here: the client already made its attempts, and an FMP slowdown
                # outlasts any in-process wait (2026-09-30: ~2 h). The hourly loop retries.
                logger.warning(
                    "price_service: batch-eod for %s unavailable (%s: %s) — stored snapshot "
                    "kept, the hourly loop retries", target, type(e).__name__, e,
                )
                return None
            except Exception as e:
                logger.error("price_service: batch-eod failed for %s: %s: %s",
                             target, type(e).__name__, e, exc_info=True)
                return None
        return None

    @staticmethod
    def _is_us_session(rows: Optional[List[Dict[str, Any]]]) -> bool:
        """Did the US market actually trade on the date these rows came from?

        NOT "are there any rows". `batch-eod` is global, so a US-only holiday still
        returns tens of thousands of international rows — see `_US_SESSION_BELLWETHERS`.
        """
        if not rows:
            return False
        symbols = {(r.get("symbol") or "").upper() for r in rows}
        return sum(1 for b in _US_SESSION_BELLWETHERS if b in symbols) >= _US_SESSION_QUORUM

    @staticmethod
    def _step_back(iso_date: str) -> str:
        """The previous weekday before `iso_date` (holidays are handled by the caller)."""
        d = date.fromisoformat(iso_date) - timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d.isoformat()

    @staticmethod
    def _upsert_closes(payload: List[Dict[str, Any]]) -> int:
        supabase = get_supabase()
        written = 0
        CHUNK = 1000
        for i in range(0, len(payload), CHUNK):
            chunk = payload[i:i + CHUNK]
            # Per chunk: a whole-market write is ~74 POSTs, and one Cloudflare 502 on one of
            # them used to drop every later chunk until the next hourly cycle (PYTHON-FASTAPI-54).
            # Safe to replay: keyed on `symbol`, so a chunk that did commit converges.
            retry_idempotent_sync(
                lambda: supabase.table("market_close_snapshot").upsert(
                    chunk, on_conflict="symbol", returning="minimal",
                ).execute(),
                what=f"close upsert chunk at row {i}",
                logger=logger,
            )
            written += len(chunk)
        return written

    @staticmethod
    def _last_trading_day(today: Optional[date] = None) -> str:
        """Most recent weekday on or before yesterday, as YYYY-MM-DD.

        Weekday-only. A market holiday simply yields a date `batch-eod` has no rows for,
        which is logged and leaves the previous snapshot in place — correct, because the
        last real close IS still the previous session's. Callers that need true session
        state use `/stable/exchange-market-hours`, which does account for holidays (it
        reported `isMarketOpen: false` on Labor Day 2026-09-07 while a weekday check
        would have said open).
        """
        d = (today or datetime.now(timezone.utc).date()) - timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d.isoformat()


# ── The widget crypto board (holdings-widget spec §3 "Budget levers", lever L1) ──────────
#
# WHY: a closed-app Holdings tile is built by WidgetKit ~35 times a weekday (+ ≤12 pushes),
# per tile, and each build used to price its coins through `_crypto_quotes`, whose cache is
# keyed by the SORTED SYMBOL SET for 60 s — two users rarely share a set, so every build
# was one CoinGecko credit: ~141k a month at 100 coin-holding users against the Basic
# plan's 100k (spec §6). The board is one table of coins for EVERY extension build,
# refreshed at most once per `max_age` in ONE `/coins/markets` call: ≤144 calls a day at
# the 600 s default, whatever the number of users (owner 2026-11-27, "Every 10 minutes").
#
# THE RULES, each with its reason:
#   * Per-SYMBOL entries, so {BTC, ETH} and {BTC} share BTC's row.
#   * A refresh covers EVERY admitted coin, chunked at `_BOARD_CHUNK_IDS` ids with
#     `per_page` set to it: `/coins/markets`' default page is 100 rows, and a 101-coin call
#     without `per_page` silently lost the rest.
#   * Every coin a refresh asked about gets a stamped answer — its quote, or the NO_PRICE
#     marker (`None`) when CoinGecko listed no price or the symbol resolves to no coin — and
#     both count as hits within `max_age`. Without the marker a coin with no price looked
#     stale on every build and asked again.
#   * The GATE: a refresh starts only when some requested coin is stale AND the last one
#     STARTED at least `max_age` ago (success or failure — an outage is not retried faster).
#     So a coin admitted mid-window waits for the next window (or a write-through) — the
#     price of a hard ≤1-call-per-window budget.
#   * Admission: at most `WIDGET_CRYPTO_BOARD_PER_USER` coins per request, in REQUEST order
#     (one user cannot fill the board), and least-recently-requested coins are evicted past
#     `WIDGET_CRYPTO_BOARD_MAX_COINS`. A coin outside the board is never fetched for an
#     extension build: it is absent, which the tile counts "no price" (owner decision 6).
#   * ONE shared refresh in flight, as a task a cancelled caller cannot kill.
#   * `_crypto_quotes` (every app path) WRITES THROUGH its priced rows, so a coin the app
#     priced in the window is served at once — the first closed-app build after a grant is
#     minted (with the app open) does not wait a window for a coin new to the board.
#   * Process memory only (invariant #2: a live price is never persisted). A restart starts
#     empty and the first build refreshes.

_BOARD_CHUNK_IDS = 250          # == coingecko.MARKETS_MAX_PER_PAGE (pinned by a test)
_BOARD_DEFAULT_MAX_AGE = 600.0  # == Settings.WIDGET_CRYPTO_MAX_AGE_SECONDS' default
_BOARD_MAX_AGE_CEILING = 86_400.0
_BOARD_DEFAULT_MAX_COINS = 250  # == Settings.WIDGET_CRYPTO_BOARD_MAX_COINS' default
_BOARD_DEFAULT_PER_USER = 20    # == Settings.WIDGET_CRYPTO_BOARD_PER_USER' default


def _board_clock() -> float:
    """The board's clock (monotonic seconds). A seam, so a test can step time."""
    return time.monotonic()


def _positive_int_setting(value: Any, default: int, name: str) -> int:
    """`value` when it is a real int >= 1, else `default` with a WARNING (Settings bounds it
    already; this only stops a hand-patched or garbage value from disabling the bound)."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    logger.warning(
        "price_service: %s=%r is not a positive int — the crypto board uses %d",
        name, value, default,
    )
    return default


def _crypto_board_limits() -> Tuple[int, int]:
    """(max coins on the board, coins one request may admit), read at call time."""
    return (
        _positive_int_setting(
            settings.WIDGET_CRYPTO_BOARD_MAX_COINS, _BOARD_DEFAULT_MAX_COINS,
            "WIDGET_CRYPTO_BOARD_MAX_COINS",
        ),
        _positive_int_setting(
            settings.WIDGET_CRYPTO_BOARD_PER_USER, _BOARD_DEFAULT_PER_USER,
            "WIDGET_CRYPTO_BOARD_PER_USER",
        ),
    )


def _board_max_age(value: Any) -> float:
    """A usable `max_age`: finite, > 0, at most a day. Anything else → the default + WARNING
    (a NaN would make every entry stale AND every gate open — one call per build)."""
    try:
        age = float(value)
    except (TypeError, ValueError):
        age = math.nan
    if isinstance(value, bool) or not math.isfinite(age) or age <= 0:
        logger.warning(
            "price_service: crypto board max_age %r is unusable — using %.0fs",
            value, _BOARD_DEFAULT_MAX_AGE,
        )
        return _BOARD_DEFAULT_MAX_AGE
    if age > _BOARD_MAX_AGE_CEILING:
        logger.warning(
            "price_service: crypto board max_age %.0fs is over a day — capped at %.0fs",
            age, _BOARD_MAX_AGE_CEILING,
        )
        return _BOARD_MAX_AGE_CEILING
    return age


class _CryptoBoard:
    """The board's process-local state. ONE instance, `_CRYPTO_BOARD`.

    * `members` — the admitted coins (request symbols), least-recently REQUESTED first.
    * `entries` — symbol → (stamp, quote or None). None is the NO_PRICE marker. Holds the
      members and recent non-members (a write-through, an evicted coin), at most twice the
      board — so a coin evicted and re-admitted inside its window keeps its row.
    * `last_refresh_at` — when the last refresh STARTED: the gate.
    * `refresh_task` — the one shared refresh in flight.
    """

    def __init__(self) -> None:
        self.members: "OrderedDict[str, None]" = OrderedDict()
        self.entries: "OrderedDict[str, Tuple[float, Optional[Dict[str, Any]]]]" = OrderedDict()
        self.last_refresh_at: Optional[float] = None
        self.refresh_task: Optional[asyncio.Task] = None

    def admit(
        self, symbols: Sequence[str], *, per_user: int, max_coins: int,
    ) -> Tuple[List[str], int, int]:
        """Admit / touch this request's first coins. Returns (eligible, past the per-user
        cap, evicted). The eligible coins are the most recent after this, so the eviction
        that follows can never drop one of them."""
        eligible = list(symbols[: max(0, min(per_user, max_coins))])
        for sym in eligible:
            self.members[sym] = None
            self.members.move_to_end(sym)
        evicted = 0
        while len(self.members) > max_coins:
            self.members.popitem(last=False)
            evicted += 1
        return eligible, len(symbols) - len(eligible), evicted

    def fresh_entry(
        self, sym: str, now: float, max_age: float,
    ) -> Optional[Tuple[float, Optional[Dict[str, Any]]]]:
        """The entry for `sym` when it is at most `max_age` old, else None (stale / none)."""
        entry = self.entries.get(sym)
        if entry is None or now - entry[0] > max_age:
            return None
        return entry

    def write(self, sym: str, stamp: float, quote: Optional[Dict[str, Any]]) -> None:
        """Store an answer unless a NEWER one is already held (a write-through can land
        while a refresh that started earlier is still out)."""
        held = self.entries.get(sym)
        if held is not None and held[0] > stamp:
            return
        self.entries[sym] = (stamp, quote)
        self.entries.move_to_end(sym)

    def prune(self, max_coins: int) -> None:
        """Hold at most twice the board: drop the oldest-written NON-member entries."""
        cap = 2 * max_coins
        if len(self.entries) <= cap:
            return
        for sym in list(self.entries):
            if len(self.entries) <= cap:
                break
            if sym not in self.members:
                del self.entries[sym]


_CRYPTO_BOARD = _CryptoBoard()


def crypto_board_size() -> int:
    """How many coins the widget crypto board carries (for the extension build's INFO line)."""
    return len(_CRYPTO_BOARD.members)


def _reset_crypto_board() -> None:
    """Forget the board (tests; never called in production)."""
    global _CRYPTO_BOARD
    _CRYPTO_BOARD = _CryptoBoard()


def _write_through_crypto_board(rows: Dict[str, Dict[str, Any]], stamp: float) -> None:
    """Store `_crypto_quotes`' freshly FETCHED priced rows on the board (never a cache hit's,
    which would re-stamp an old row as new). Best-effort: the app's own answer never
    depends on it."""
    if not rows:
        return
    try:
        max_coins, _ = _crypto_board_limits()
        board = _CRYPTO_BOARD
        for sym, quote in rows.items():
            if isinstance(quote, dict) and quote.get("price") is not None:
                board.write(sym, stamp, quote)
        board.prune(max_coins)
    except Exception as e:
        logger.warning(
            "price_service: crypto board write-through skipped for %d row(s) (%s: %s) — "
            "the caller's quotes are unaffected",
            len(rows), type(e).__name__, e,
        )


async def _refresh_crypto_board(board: _CryptoBoard, symbols: List[str]) -> None:
    """Fetch every coin in `symbols` (the board, snapshot when the refresh was started) and
    stamp each with its quote or the NO_PRICE marker. Never raises for an upstream failure:
    a coin it could not ask about stays unstamped (stale) until the next window."""
    from app.integrations.coingecko import get_coingecko_client
    from app.services.coingecko_adapter import crypto_base_symbol, markets_rows_by_id

    started = _board_clock()
    try:
        max_coins, _ = _crypto_board_limits()
        client = get_coingecko_client()
        # Coin id → the request symbols on it (MATIC and POL share one id; BTC and BTCUSD
        # too). Each id is asked about ONCE, then every symbol on it is answered.
        syms_by_id: "OrderedDict[str, List[str]]" = OrderedDict()
        unresolved: List[str] = []
        resolve_failed: List[str] = []
        for sym in symbols:
            try:
                coin_id = await client.resolve_coin_id(crypto_base_symbol(sym))
            except Exception as e:
                # Not an answer ("no such coin"): leave it unstamped, never NO_PRICE.
                resolve_failed.append(sym)
                logger.warning(
                    "price_service: crypto board could not resolve %s (%s: %s) — left "
                    "unpriced until the next refresh window",
                    sym, type(e).__name__, e,
                )
                continue
            if coin_id:
                syms_by_id.setdefault(str(coin_id), []).append(sym)
            else:
                unresolved.append(sym)
        for sym in unresolved:
            board.write(sym, started, None)

        ids = list(syms_by_id)
        chunks = [ids[i:i + _BOARD_CHUNK_IDS] for i in range(0, len(ids), _BOARD_CHUNK_IDS)]

        async def _fetch(chunk: List[str]) -> List[Dict[str, Any]]:
            count_upstream("coingecko")
            return await client.get_markets(
                [crypto_base_symbol(syms_by_id[cid][0]) for cid in chunk],
                per_page=_BOARD_CHUNK_IDS,
            )

        results = await asyncio.gather(*(_fetch(c) for c in chunks), return_exceptions=True)
        priced = no_price = unstamped = 0
        for chunk, rows in zip(chunks, results):
            chunk_syms = sum(len(syms_by_id[cid]) for cid in chunk)
            if isinstance(rows, BaseException):
                if not isinstance(rows, Exception):
                    raise rows
                unstamped += chunk_syms
                logger.warning(
                    "price_service: crypto board fetch of %d coin(s) failed (%s: %s) — "
                    "they stay as they were until the next refresh window",
                    len(chunk), type(rows).__name__, rows,
                )
                continue
            by_id = markets_rows_by_id(rows)
            if not by_id:
                # Not ONE row for a page that named coins is no answer (a malformed or
                # refused body): marking every coin NO_PRICE on it would hide them all for
                # a whole window. Left unstamped; the gate still holds the next try.
                unstamped += chunk_syms
                logger.warning(
                    "price_service: crypto board fetch of %d coin(s) returned no rows — "
                    "treated as no answer, coins left as they were",
                    len(chunk),
                )
                continue
            for cid in chunk:
                row = by_id.get(cid)
                for sym in syms_by_id[cid]:
                    quote = PriceService._quote_from_markets_row(sym, row)
                    board.write(sym, started, quote)
                    if quote is None:
                        no_price += 1
                    else:
                        priced += 1
        board.prune(max_coins)
        logger.info(
            "price_service: crypto board refreshed — %d coin(s): %d priced, %d no price, "
            "%d unresolved, %d unstamped (failed fetch or resolve) in %d call(s), %.2fs",
            len(symbols), priced, no_price, len(unresolved),
            unstamped + len(resolve_failed), len(chunks), _board_clock() - started,
        )
    except Exception:
        logger.exception(
            "price_service: crypto board refresh of %d coin(s) failed unexpectedly — "
            "rows stay as they were until the next refresh window",
            len(symbols),
        )


async def _crypto_board_quotes(
    symbols: Sequence[str], max_age: Any, user_id: Optional[str],
) -> Dict[str, Dict[str, Any]]:
    """`PriceService.get_crypto_board_quotes` (see there and the block above)."""
    if isinstance(symbols, str):
        symbols = [symbols]
    wanted = [
        s for s in dict.fromkeys(str(x or "").strip().upper() for x in (symbols or [])) if s
    ]
    if not wanted:
        return {}
    age_limit = _board_max_age(max_age)
    max_coins, per_user = _crypto_board_limits()
    board = _CRYPTO_BOARD
    eligible, past_cap, evicted = board.admit(wanted, per_user=per_user, max_coins=max_coins)
    if past_cap:
        count_upstream("off_board", past_cap)
        logger.debug(
            "price_service: crypto board serves %d of %d coin(s) for user=%s — %d past the "
            "per-user cap of %d stay unpriced",
            len(eligible), len(wanted), user_id, past_cap, per_user,
        )
    if evicted:
        logger.info(
            "price_service: crypto board full (%d coins) — evicted %d least-recently-"
            "requested coin(s) for user=%s",
            max_coins, evicted, user_id,
        )

    now = _board_clock()
    stale = [s for s in eligible if board.fresh_entry(s, now, age_limit) is None]
    if stale:
        await _join_or_start_board_refresh(board, now, age_limit)
        now = _board_clock()

    out: Dict[str, Dict[str, Any]] = {}
    unpriced = 0
    for sym in eligible:
        entry = board.fresh_entry(sym, now, age_limit)
        if entry is not None and entry[1] is not None:
            out[sym] = entry[1]
        elif entry is None:
            unpriced += 1
    if unpriced:
        count_upstream("board_stale", unpriced)
    return out


async def _join_or_start_board_refresh(board: _CryptoBoard, now: float, max_age: float) -> None:
    """Join the refresh in flight, or start one if the gate is open; else return at once."""
    loop = asyncio.get_running_loop()
    task = board.refresh_task
    if task is not None and (task.done() or task.get_loop() is not loop):
        board.refresh_task = task = None
    if task is None:
        if board.last_refresh_at is not None and now - board.last_refresh_at < max_age:
            # The gate: one board refresh per window. A coin admitted since the last one
            # waits for the next (or for an app write-through).
            return
        board.last_refresh_at = now
        task = loop.create_task(_refresh_crypto_board(board, list(board.members)))
        board.refresh_task = task
    try:
        # Shielded: a caller that is cancelled (a WidgetKit request dropped mid-build) must
        # not cancel the refresh every other build is waiting on.
        await asyncio.shield(task)
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if not task.cancelled() or (current is not None and current.cancelling()):
            raise
        logger.warning(
            "price_service: the crypto board refresh was cancelled — serving the rows "
            "already held"
        )


_price_service: Optional[PriceService] = None


def get_price_service() -> PriceService:
    global _price_service
    if _price_service is None:
        _price_service = PriceService()
    return _price_service


def price_source(owner: Any = None) -> Any:
    """The price primitive for `owner`, honouring an injected stand-in.

    Services hold their upstream as `self.fmp`, and dozens of tests drive them by
    assigning a fake to it. Prices no longer come from that client, so those tests need a
    seam of their own — this is it: set `svc.price` and every price read on that instance
    goes through it.

    An explicit, documented seam rather than monkeypatching a module global, because the
    fakes in question are built inside helper functions where `monkeypatch` is not in
    scope, and an instance attribute needs no teardown to stay isolated between tests.
    Production never sets `price`, so `owner` falls through to the singleton.
    """
    injected = getattr(owner, "price", None)
    return injected if injected is not None else get_price_service()
