"""
Updates-screen AI Insight sweeper.

Runs inside the FastAPI lifespan (registered in ``app/main.py``). Three passes:

  * PRICE pass  (every 5 min, while ``is_market_active()``)  — one ``batch-quote``
    call for the whole universe, then re-evaluate the materiality gate for every
    scope. Catches a big move before any headline lands.
  * NEWS pass   (every 15 min, while ``is_market_active()``) — force-refresh recent
    articles from FMP into ``ticker_news_cache`` (bypassing its 6h read TTL), then
    re-evaluate. Catches a breaking story.
  * CRYPTO pass (every 30 min, while the market is CLOSED) — the same sweep
    restricted to the coins in the universe, news refresh included. Coins trade
    and make news around the clock; before this pass a coin's card was frozen
    from Friday 20:00 ET to Monday 04:00 ET while its timeline stayed fresh
    (TestFlight, ETH, 2026-09-02). Runs with closed-market semantics (1h
    cooldown, 4h soft TTL) so it can never trip ``is_stale``. On an early-close
    day it takes the MARKET card along from the close to 20:00 ET
    (``_market_rides_along``): the two passes above stop at 13:00 there.

WHY A BACKGROUND SWEEPER RATHER THAN A REQUEST-TIME GATE
--------------------------------------------------------
1. Freshness does not depend on someone having the app open. A −12% collapse at
   09:35 refreshes the card whether or not anyone is looking.
2. The read path stays a pure cache read — no HTTP handler can ever reach Gemini,
   so the Updates tab is sub-100 ms regardless of LLM latency.
3. Decisions are traceable. One loop, one cadence, one structured log line per
   sweep, plus a persisted skip reason per scope — so "why didn't AAPL refresh
   at 14:32?" is answerable without having logged every user request.

SPEND CEILINGS (defence in depth)
---------------------------------
  per-scope cooldown  (updates_materiality.COOLDOWN_*)
  per-scope daily cap (updates_materiality.daily_cap_for — 16 for the market
                      scope and for a ticker inside its EARNINGS WINDOW
                      (earnings_window_service, D-1..D+2), 10 per ticker
                      otherwise; enforced BOTH in the pure gate and,
                      authoritatively, by `claim_updates_insight_scope`. Feed
                      both from `daily_cap_for` with the SAME `earnings_window`
                      or the DB silently overrules the gate.)
  per-scope attempt cap (updates_materiality.attempt_cap_for — the daily cap plus
                      a failure allowance; derived, so it can never sit below the
                      success ceiling it is meant to protect)
  pre-market reserve  (updates_materiality.premarket_cap_for — keeps two thirds
                      of the allowance for the rest of the trading day, 09:30-
                      20:00 ET; also holds in the small hours before a session,
                      where the crypto pass runs)
  market pace         (updates_materiality.market_hold_reason — the market card's
                      sixteen are shared out evenly up to 20:00 ET, and two of
                      them are kept until the close. In the gate only: the claim
                      RPC keeps the full 16 / 20)
  report-day allowance (updates_materiality.AFTER_CLOSE_EARNINGS_RESERVE — +6 on
                      a ticker's earnings date, held back through the regular
                      session while the results are pending, 30-minute cooldown
                      after the close; the same `daily_cap_for(report_day=…)`
                      feeds the gate AND the claim RPC)
  failure cooldown    (a scope whose last generation FAILED waits one cooldown,
                      so a repeatable rejection cannot spend the failure
                      allowance within the hour)
  per-cycle cap       (_PER_CYCLE_REGEN_CAP, priority-ordered by move size)
  concurrency         (_GEN_CONCURRENCY)
  durable global cap  (_GLOBAL_DAILY_CAP, enforced in Postgres)
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from app.database import get_supabase
from app.integrations.fmp import get_fmp_client
from app.services.coingecko_adapter import crypto_base_symbol
from app.services.crypto_names import display_name_for_row
from app.services.earnings_window_service import (
    earnings_gate_inputs,
    earnings_is_hot,
    earnings_statuses_for,
    et_date,
    symbols_in_earnings_window,
)
from app.services.news_cache_service import (
    MARKET_SCOPE,
    get_news_cache_service,
    is_crypto_scope,
)
from app.services.news_insight_service import (
    INSIGHT_MODEL,
    get_news_insight_service,
    remember_subject_names,
    select_market_items,
    select_move_corpus,
    select_recent_corpus,
)
from app.services.insight_move import (
    BASIS_BAND,
    BASIS_FLOOR,
    BASIS_HELD,
    BASIS_REVERSAL,
    BASIS_SIGMA,
    KIND_COMPANY,
    KIND_MARKET,
    KIND_NONE,
    MOVE_KEPT,
    MOVE_KINDS,
    MarketContext,
    MoveContext,
    MoveOutcome,
    MoveTag,
    direction_of,
    format_move_tag,
    held_move,
    parse_move_tag,
    with_move_tag,
)
from app.services.asset_class import resolve_asset_class
from app.services.corporate_actions_service import corporate_actions_source
from app.services.jump_web_search_service import (
    JumpCandidate,
    get_jump_web_search_service,
)
from app.services.ticker_report_cache import current_close_cycle_start
from app.services.volatility_cache_service import get_volatility_cache_service
from app.config import settings
from app.services.updates_materiality import (
    ACTION_GENERATE,
    ACTION_TOUCH,
    BAND_EXTREME,
    JUMP_FLOOR,
    JUMP_FLOOR_SESSION_PCT,
    JUMP_TIERS,
    MARKET_DAY_END_HOUR_ET,
    REASON_AFTER_CLOSE_RESERVED,
    REASON_MARKET_PACED,
    REASON_MOVE_HELD,
    REASON_NO_CAUSE_WAITING,
    UNJUDGED_FAILURE_PREFIX,
    WEB_ONLY_REASON,
    Decision,
    attempt_cap_for,
    canonical_band,
    classify_move,
    daily_cap_for,
    decide,
    jump_band,
    finite,
    market_confirmation,
    move_score,
    mwcb_in_force,
)
from app.utils.market_hours import (
    ET,
    SESSION_AFTERHOURS,
    SESSION_CLOSED,
    SESSION_PREMARKET,
    is_market_active,
    session_phase,
    session_trading_date,
)
from app.utils.period_labels import _MONTHS_SHORT
from app.utils.postgrest_paging import fetch_all_rows
from app.utils.supabase_errors import retry_idempotent_sync
from app.services.price_service import (
    current_session_quote,
    price_source,
    session_change_percent,
)

logger = logging.getLogger(__name__)

# The market instrument whose move drives the market card and the anti-stampede guard.
#
# ⚠️ RE-ARMS THE MWCB GUARD. `^GSPC` is outside the FMP licence, so `market_change` was
# permanently `None` — and the Market-Wide Circuit Breaker check in
# `updates_materiality._decide_inner` reads `mkt is not None and abs(mkt)/100 >= 0.07`,
# which fails OPEN. That guard exists so a ≥7% market crash produces ONE macro card
# instead of N per-ticker restatements of the same story; disarmed, a real crash day
# would emit up to `_PER_CYCLE_REGEN_CAP` (8) Gemini cards per cycle. A live cost AND
# quality regression that no test could see, because "no card" and "guard never fired"
# look identical on a calm tape.
#
# Also the symbol the daily σ precompute writes (`main.py`), which the same gate reads
# for its volatility-relative move tier.
MARKET_INDEX_SYMBOL = "SPY"

# How many watchlist tickers to sweep. Ordered by watcher count, so the cap
# drops the least-watched names first.
_MAX_UNIVERSE = 200

# Most regenerations allowed in a single cycle. Bounds the blast radius of a
# broad market event; anything not admitted re-trips next cycle.
_PER_CYCLE_REGEN_CAP = 8
_GEN_CONCURRENCY = 3

# Hard daily ceiling across ALL scopes, enforced by an atomic Postgres RPC so two
# Railway instances cannot both slip past it. At Flash-Lite pricing this caps
# spend at roughly $17/month.
_GLOBAL_DAILY_CAP = 1500

# A claim older than this is assumed orphaned (the holder crashed / was
# redeployed mid-generation) and may be stolen. Same two-threshold pattern as
# ``processing_started_at`` in research_reconciliation_service.
_CLAIM_STALE_SECONDS = 120

# The move tiers that earn a price-move ALERT, the jump reserve and the jump's web
# search: `updates_materiality.JUMP_TIERS` (Unusual, Extreme and the fixed-band
# BAND_EXTREME, so a thin-history / newly-listed name — σ unavailable → fallback
# band, precisely the population most prone to violent moves — is not silently
# treated as ordinary). Which scopes are jumping is decided ONCE per sweep by
# `jump_band` from the current-session quote, never from `decision.price_band`
# (a stale `last_price_band` when the quote is unusable, None on `no_corpus`).
# Since 2026-11-27 it includes the ≥10% `JUMP_FLOOR`, a `jump_band` label only: a floor
# jumper's gate band is its σ class, so `_run` alerts it with the live jump band.
_CATALYST_TIERS = JUMP_TIERS

# Skip reasons after which the card is "as current as policy allows": the sweeper
# HAS evaluated the scope and no later cycle will regenerate it until a KNOWN
# boundary — the ET day roll for `daily_cap` / `attempt_cap`, the 09:30 bell for
# `premarket_reserved` (which the crypto pass can now trip from midnight, so a coin
# could otherwise read "checking for updates" for the whole pre-market). Re-stamping
# them (`mark_verified_current`) is what stops such a scope promising a refresh that
# policy has already ruled out (TestFlight, ORCL 2026-09-11: capped at 10:46 ET,
# "checking" at 12:46). `cooldown` is deliberately ABSENT: that scope WILL
# regenerate within 15 minutes, so the flag is telling the truth there. `no_corpus`
# / `mwcb_market_only` / `gate_error` are not verdicts about the card at all.
#
# `earnings_reserved` joins them for the same reason as `premarket_reserved`: a
# report-day ticker held at its ordinary cap through the regular session has been
# checked, and policy has ruled out a refresh until a known moment (the close, or
# the results landing). `failure_cooldown` is ABSENT like `cooldown`: that scope
# WILL retry within one cooldown.
#
# The market card's own two (2026-12-30), `market_paced` and `after_close_reserved`, join
# them: its next rewrite is up to about an hour away, or not before the close.
#
# Move cards (2026-11-27): `move_card_held` joins them — a held company or market cause
# card (or a no-cause card whose search is over) is the card policy keeps until a breaker.
# `no_cause_waiting` is deliberately ABSENT: the search for a cause is still running, so
# "checking for updates" is the truth. One exception is applied per scope
# (`_stamp_current`): a held NO-CAUSE card is current only once its search is over — and
# never for a cap or a reserve, which says nothing about the cause. A card the stock now
# contradicts is stamped like any other: the gate will not rewrite it on such a skip.
_VERIFIED_CURRENT_REASONS = frozenset({
    "fingerprint_unchanged", "daily_cap", "attempt_cap", "premarket_reserved",
    "earnings_reserved", REASON_MARKET_PACED, REASON_AFTER_CLOSE_RESERVED, REASON_MOVE_HELD,
})
# The verified reasons that are a cap, a reserve or a pace, not a check of the card's content.
_CAP_REASONS = frozenset({
    "daily_cap", "attempt_cap", "premarket_reserved", "earnings_reserved",
    REASON_MARKET_PACED, REASON_AFTER_CLOSE_RESERVED,
})

# ── Proactive per-article enrichment (news pass) ──────────────────────
# After building each scope's windowed corpus for the card, the news pass also
# AI-enriches those individual articles (bullets + sentiment) so the whole 24h/48h
# feed shows summaries on scroll — not just the top few. Shared cache: enriching a
# scope's window also pre-summarises its detail News tab for every user.
_ENRICH_CONCURRENCY = 4          # simultaneous Gemini batch calls (cf. _refresh_news' Semaphore(5))
_ENRICH_SCOPES_PER_CYCLE = 40    # per-news-pass blast-radius bound (cf. _PER_CYCLE_REGEN_CAP)
_ENRICH_WINDOW_CAP = 25          # per scope; == news get_cached_bulk(scopes, 25) window
# In-process ET-day ceiling on enrichment BATCH CALLS (defense-in-depth vs a runaway
# news day). Self-limiting already bounds this — a fully-enriched scope makes zero
# calls — so this only bites on a broad, sustained influx. In-process v1 (2× across
# two Railway instances); a durable RPC is a follow-up.
_ENRICH_DAILY_CAP = 1200

# ── Jump mode (2026-10-28) ────────────────────────────────────────────
# A JUMPER (an Unusual/Extreme move in the current session, `jump_band`) gets its
# FMP news pulled on every 5-minute price tick instead of every third — at most
# this many extra pulls per scope per ET day (one `news/stock` call each: about
# the first hour of a jump).
_JUMP_EXTRA_NEWS_PER_DAY = 12
# All jumpers together, per ET day, biggest move first: a broad sell-off makes most watched
# names jumpers at once, and these pulls are only a head start on the regular news pass (the
# plan's cost bound, +60 FMP calls a day, review 2026-10-29).
_JUMP_EXTRA_NEWS_TOTAL_PER_DAY = 60
# One `ticker_move` alert attempt per jumper per this many seconds in a process
# (`_alert_jumper`); the dispatcher's per-user, per-ET-day dedup is the real
# once-a-day guarantee.
_ALERT_MEMO_SECONDS = 1800
# A coin's change is a rolling 24 h figure, so the same drop still reads the same after the
# dedup key rolls at ET midnight: nobody is told of one coin's same direction twice inside it.
_COIN_REPEAT_WINDOW = timedelta(hours=24)
# Split-day guard (`_split_explains`). Only a move this large is looked at, only when it sits
# this close to a simple ratio, and only for this long: two price series per candidate.
_SPLIT_DROP_PCT, _SPLIT_RISE_PCT = -33.0, 50.0
_SPLIT_RATIO_TOLERANCE = 0.10
_SPLIT_LOOKBACK_DAYS = 10
_SPLIT_CHECK_SECONDS = 10.0
# Gate verdicts after which a web search could not reach a card today, so none is bought.
# The rest (GENERATE, fingerprint_unchanged, cycle_touch, cooldown, failure_cooldown) can:
# a NEW set of pages is the gate's one-shot trigger once the cooldown has passed.
#
# Since 2026-11-12 (JOBY) the pre-check asks with `web_only_ok=True`, so an EMPTY corpus
# no longer answers `no_corpus` there: a live equity jumper with no FMP news is searched
# and may get a web-only card. `no_corpus` stays listed for the scopes the gate still
# refuses that way (no page input, or the market). `web_only_failure_cap` joins it: the
# web-only path has spent its failures for the ET day, so pages could not reach a card.
# `web_only_retried` is deliberately ABSENT: it means "this page set already had its
# try", and a NEW set is exactly what a search buys (the pre-check's `web_refreshed_at=now`
# never trips it anyway). Neither web-only reason is in `_VERIFIED_CURRENT_REASONS`: like
# `no_corpus` they are not verdicts about the card, and a real FMP story can still
# regenerate the scope the same day.
#
# The two move-card holds (2026-11-27) are listed as a belt: the pre-check asks with
# `web_refreshed_at=now`, which breaks a hold whenever the live move is material (and
# every candidate's is), so neither should ever answer it.
_WEB_NOT_ELIGIBLE = frozenset({
    "daily_cap", "attempt_cap", "premarket_reserved", "earnings_reserved",
    "mwcb_market_only", "gate_error", "no_corpus", "web_only_failure_cap",
    REASON_MOVE_HELD, REASON_NO_CAUSE_WAITING,
})

# ── Move cards (2026-11-27) ───────────────────────────────────────────
# A big mover's card states what caused the move, or honestly that no news explains it yet
# (owner decisions: "Say so honestly", "Yes, when code confirms it", "Also count 10% or
# more", "Yes, judge the cause"). The sweeper decides which scopes are in MOVE MODE, builds
# their move corpus once, confirms a market-wide move, and hands the writer an
# `insight_move.MoveContext`. MOVE MODE = the live jumpers, the reversal scopes (a held
# move card whose stock now moves the other way, at least Notable) and the held scopes whose
# live move is still material — never the market scope, an MWCB day, or a ticker's report
# day after the close (its earnings card must be free to replace the move card), unless its
# held card was written after the results landed. On a report day after the close the card
# stays HELD while the results are pending, and is released once they land after it.
#
# A live move is MATERIAL at a canonical class of at least Notable or at the ≥10% floor:
# the gate's own rule for a held card (`updates_materiality._decide_inner`), so the two
# never disagree on which held scope may still be rewritten.
_MATERIAL_CLASSES = frozenset({"notable", "unusual", "extreme"})
# The move basis of a live jumper, by its `jump_band` label (the prompt says "a large
# move" for the floor, "an unusually large move" otherwise).
_JUMP_BASIS = {JUMP_FLOOR: BASIS_FLOOR, BAND_EXTREME: BASIS_BAND}
# How long the shutdown waits for the jump search's fallback lookups to unwind.
_WEB_CLOSE_SECONDS = 5.0
# A move-mode scope's corpus is watched sweep to sweep for rows that ARRIVE late
# (`InsightSweeper._first_seen_rows`). A row first seen while the scope was watched within
# this many seconds (three 5-minute ticks) arrived at that sweep; after a longer gap — a
# restart, the scope out of move mode, the off-hours — it cannot be placed, so it counts
# from its publication time, as before.
_ARRIVAL_GAP_SECONDS = 15 * 60
# The loop's start delay (behind the 30/45/120 s pre-warmers); a module value so a test can
# drive the loop without waiting.
_START_DELAY_SECONDS = 150


class _MarkedRead(dict):
    """A Supabase read's answer as a plain dict plus ``complete``: False when the read
    FAILED (an empty answer from a good read is complete). `_company_names` and
    `_load_state` return it; same protocol as `news_cache_service.BulkCorpus`; read
    through `_read_is_complete`."""

    __slots__ = ("complete",)

    def __init__(self, *args: Any, complete: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.complete = complete is True


def _read_is_complete(answer: Any) -> bool:
    """True only when a read says, strictly, that it is complete. A missing flag (a plain
    dict, a rebuilt mapping) is INCOMPLETE: this vouches for an empty corpus being "no
    news", and a failed read must never pass for that (2026-11-12)."""
    return getattr(answer, "complete", False) is True


def _move_direction(quote: Optional[Dict[str, Any]], now: datetime) -> Optional[str]:
    """"up" / "down" — the sign of the current session's move, as the jump search names it
    (`JumpWebSearchService.context`) — or None when there is no usable move."""
    change = session_change_percent(quote, now)
    if change is None or round(change, 2) == 0.0:
        return None
    return "up" if change > 0 else "down"


def _live_move(quote: Any, sigma: Any, now: datetime) -> Tuple[Optional[str], bool, str]:
    """``(direction, material, move class)`` of the CURRENT session's move: the direction as
    `_move_direction` reads it; whether the move is material — a canonical class of at least
    Notable or at least the ≥10% floor, the gate's own rule for a held move card; and the
    `classify_move` label (for `move_score`). ``(None, False, "unknown")`` without a usable
    move. Never raises: one bad row is not material."""
    direction = _move_direction(quote if isinstance(quote, dict) else None, now)
    if direction is None:
        return None, False, "unknown"
    change = session_change_percent(quote, now)
    try:
        band = classify_move(change, sigma, market_cap=quote.get("marketCap"))
    except Exception as e:  # noqa: BLE001 — one bad row must not stop the sweep
        logger.warning(
            "Move class check failed (%s: %s) — read as not material", type(e).__name__, e,
        )
        return direction, False, "unknown"
    material = (
        canonical_band(band) in _MATERIAL_CLASSES
        or abs(change) >= JUMP_FLOOR_SESSION_PCT
    )
    return direction, material, band


def _aware_ts(value: Any) -> Optional[datetime]:
    """An aware datetime from a datetime or an ISO string (naive read as UTC), else None.
    Never raises."""
    # `date` with a `tzinfo` attribute is a datetime (a bare date has none); read through
    # `date` because the suite pins this module's `datetime` name to a clock subclass.
    if isinstance(value, date) and hasattr(value, "tzinfo"):
        when = value
    elif isinstance(value, str) and value.strip():
        try:
            when = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return when if when.tzinfo is not None else when.replace(tzinfo=timezone.utc)


def _card_postdates_results(tag: Optional[MoveTag], row: Any, reported_at: Any) -> bool:
    """On a report day: was the held move card written AFTER this process saw the results
    land (a before-the-open reporter's card, written in the session)? Then it already
    tells them and stays held, in move mode, after the close (review 2026-11-27: a plain
    card replaced such a card every evening). False without a held card, or when either
    time is unknown — a landing this process never saw (a restart after it) cannot be
    placed before the card, so the card is released as before."""
    if tag is None or not isinstance(row, dict):
        return False
    landed = _aware_ts(reported_at)
    written = _aware_ts(row.get("last_generated_at"))
    return landed is not None and written is not None and landed <= written


def _released_after_close(
    after_close_report: bool, gate_inputs: Tuple[Any, ...], card_tells_results: bool,
) -> bool:
    """Is a held move card released after the close of its report day, so the earnings
    card is free to replace it? Only once the results are no longer pending: while they
    are, the card stays held (review 2026-11-27: releasing it at 16:00 re-keyed the
    fingerprint and paid for a general card before the release, whose 30-minute report-day
    cooldown then delayed the earnings card). A card written after the results is never
    released (`_card_postdates_results`)."""
    pending = len(gate_inputs) > 1 and bool(gate_inputs[1])
    return after_close_report and not pending and not card_tells_results


@dataclass
class _MovePlan:
    """Which scopes are in move mode this sweep, decided once (`InsightSweeper._plan_moves`)."""

    #: Every same-ET-day move tag in state (never the market scope): what each card IS.
    held: Dict[str, MoveTag] = field(default_factory=dict)
    #: The tags the gate holds — all of ``held`` but a report-day ticker after the close
    #: whose results landed after its card, or at a time unknown (`_released_after_close`).
    gate_held: Dict[str, MoveTag] = field(default_factory=dict)
    #: Move-mode scopes → their `MoveContext` basis, and their live direction.
    basis: Dict[str, str] = field(default_factory=dict)
    direction: Dict[str, str] = field(default_factory=dict)
    #: Move-mode scopes whose held card the live move contradicts → the live move class.
    reversals: Dict[str, str] = field(default_factory=dict)

    def drop(self, scope: str) -> None:
        """Take ``scope`` out of move mode (its corpus or context could not be built)."""
        self.basis.pop(scope, None)
        self.direction.pop(scope, None)
        self.reversals.pop(scope, None)


def _stamped_this_session(quote: Any, now: datetime) -> bool:
    """True only when the row carries a readable ``changeSession`` stamp for the CURRENT
    session. The market confirmation's index basis needs it (an UNSTAMPED row cannot say
    which session its change describes; `current_session_quote` already blanked a row
    stamped with an earlier one). Never raises."""
    if not isinstance(quote, dict):
        return False
    raw = quote.get("changeSession")
    if not raw:
        return False
    try:
        stamped = date.fromisoformat(str(raw)[:10])
    except ValueError:
        return False
    return stamped >= session_trading_date(now)


# How far the S&P 500 must have moved the OTHER way before a held market card's "moves with
# the broader market" stops holding (review 2026-11-27). A sign flip of a few basis points is
# noise; half a percent is a turn a reader would notice.
_INDEX_AGAINST_MIN_PCT = 0.5


def _index_against(held: Optional[MoveTag], market_quote: Any, market_change: Any,
                   now: datetime) -> bool:
    """True when ``held`` is a MARKET card and the session-stamped S&P 500 change now has the
    other sign, by at least `_INDEX_AGAINST_MIN_PCT`. False for any other card, an unstamped
    or unusable index row, or junk. Never raises."""
    try:
        if held is None or held.kind != KIND_MARKET:
            return False
        if not _stamped_this_session(market_quote, now):
            return False
        direction = direction_of(market_change)
        if direction is None or direction == held.direction:
            return False
        return abs(float(market_change)) >= _INDEX_AGAINST_MIN_PCT
    except Exception as e:  # noqa: BLE001 — a bookkeeping input must never break a sweep
        logger.warning("index_against check failed (%s: %s)", type(e).__name__, e)
        return False


def _row_key(row: Dict[str, Any]) -> Optional[str]:
    """A corpus row's stable identity, as the gate's fingerprint reads it
    (`updates_materiality.corpus_article_ids`): the article URL before the DB id."""
    key = row.get("external_id") or row.get("article_url") or row.get("id")
    return str(key) if key else None


def _newest_arrival(
    rows: Sequence[Any], first_seen: Optional[Mapping[str, datetime]] = None,
) -> Optional[datetime]:
    """When the newest row of a move corpus ARRIVED (aware), or None: per row the latest of
    its ``published_at``, its ``cached_at`` when the read carries it, and ``first_seen``
    (the sweep this process first saw it in, `InsightSweeper._first_seen_rows`). A move
    corpus holds only news-bearing, subject-led rows, so this is the gate's
    ``fresh_news_at``. Arrival, not publication alone (review 2026-11-27): FMP delivers a
    story after its publication time, and a story published before the card's last attempt
    but delivered after it was never read by any attempt — it must still be able to break
    the hold. A row whose ``published_at`` is unreadable is skipped. Never raises."""
    seen = first_seen if isinstance(first_seen, Mapping) else {}
    newest: Optional[datetime] = None
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        published = _aware_ts(row.get("published_at"))
        if published is None:
            continue
        key = _row_key(row)
        stamps = [published, _aware_ts(row.get("cached_at")), _aware_ts(seen.get(key))]
        when = max(t for t in stamps if t is not None)
        if newest is None or when > newest:
            newest = when
    return newest


def _is_kept(error: Any) -> bool:
    """A kept attempt: the writer refused to replace a better same-day move card (failure
    reason ``move_kept: <held>-><new>``, `insight_move.MOVE_KEPT`)."""
    return isinstance(error, str) and error.startswith(MOVE_KEPT)


def _kept_held_kind(error: Any) -> Optional[str]:
    """The held kind of a kept attempt's failure reason (``move_kept: <held>-><new>``), or
    None for any other reason or an unknown kind."""
    if not _is_kept(error):
        return None
    held = error[len(MOVE_KEPT):].lstrip(": ").split("->", 1)[0].strip()
    return held if held in MOVE_KINDS else None


def _kept_tag(error: Any, direction: Any) -> Optional[MoveTag]:
    """The STORED move card a kept attempt left in place: its kind from the failure reason
    and the attempt's own direction — the writer keeps only a card for the direction it was
    writing (`insight_move.is_move_downgrade`, and the judge-outage keep checks the same) —
    or None for any other attempt."""
    return parse_move_tag(format_move_tag(direction, _kept_held_kind(error)))


# The `MoveOutcome.why` codes (set by `news_insight_service`) of a move-mode attempt that
# JUDGED NOTHING: the model call failed or answered out of shape, the stored card could not
# be read, the cause judge was unavailable or out of time (the held card was kept unjudged),
# or the card could not be written. Pinned against the writer's source by a test.
_UNJUDGED_MOVE_WHYS = frozenset({
    "model_unavailable", "stored_unreadable", "judge_unavailable", "judge_budget",
    "write_failed",
})
# The failure reasons (`pop_failure_reason`) of an ORDINARY attempt that judged its evidence
# and refused it: a guard, the web-only judge's ruling, pages that cannot be cited or say
# nothing, nothing to summarise, a kept move card. Any other reason (a model or storage
# failure, "web_only_judge: unavailable" / "budget") judged nothing. Pinned by a test.
_JUDGED_FAILURE_PREFIXES = (
    "price_guard", "web_only_guard", "conclusion_guard", "web_only_no_source",
    "web_only_no_content", "web_only_judge: headline=", "empty corpus", MOVE_KEPT,
)


def _attempt_unjudged(error: Any, outcome: Any) -> bool:
    """Did an attempt that wrote no card end with NO judgement of its evidence (review
    2026-11-27)? Then it must not consume that evidence: the sweeper leads its `last_error`
    with `UNJUDGED_FAILURE_PREFIX` and the gate's evidence floor ignores it, so the page
    set, the earnings landing or the fresh news that bought the attempt is retried after
    the failure cooldown. A move-mode attempt is read from its `MoveOutcome`; an ordinary
    one from its failure reason. A raise or a shutdown is decided by the caller."""
    if isinstance(outcome, MoveOutcome):
        return outcome.why in _UNJUDGED_MOVE_WHYS
    return not (isinstance(error, str) and error.startswith(_JUDGED_FAILURE_PREFIXES))


def _mark_unjudged(error: Any) -> str:
    """``error`` led by `UNJUDGED_FAILURE_PREFIX` (once)."""
    text = error if isinstance(error, str) and error else "generation returned no card"
    return text if text.startswith(UNJUDGED_FAILURE_PREFIX) else UNJUDGED_FAILURE_PREFIX + text


def _without_unjudged(error: Any) -> Any:
    """``error`` without a leading `UNJUDGED_FAILURE_PREFIX` (anything else unchanged)."""
    if isinstance(error, str) and error.startswith(UNJUDGED_FAILURE_PREFIX):
        return error[len(UNJUDGED_FAILURE_PREFIX):]
    return error


def _is_reversal(reason: Any) -> bool:
    """A GENERATE decision the gate took for a reversal (``reversal <old>-><new>`` part)."""
    return isinstance(reason, str) and any(
        part.startswith("reversal ") for part in reason.split(" + ")
    )


_STATE_TABLE = "updates_insight_state"


class InsightSweeper:
    def __init__(self) -> None:
        self.supabase = get_supabase()
        self.fmp = get_fmp_client()
        self.news = get_news_cache_service()
        self.insights = get_news_insight_service()
        self.vol = get_volatility_cache_service()
        # The jump search (2026-10-28). Read with `getattr(self, "web", None)`: the suite's
        # sweeper stubs never run this `__init__`, so they can never reach Brave.
        self.web = get_jump_web_search_service()
        # In-process ET-day cap on proactive enrichment batch calls.
        self._enrich_day = None
        self._enrich_count = 0
        # True once a COMPLETE names read over the equities reached the subject-name memo
        # (a market pass, or the off-hours seed). Read with getattr: the suite's stubs
        # never run this `__init__`.
        self._equity_names_seeded = False

    # ── Universe ──────────────────────────────────────────────────────

    async def _universe(self) -> List[str]:
        """Scopes to sweep: the market feed plus the most-watched tickers."""
        def _query() -> List[str]:
            try:
                result = self.supabase.rpc(
                    "get_top_watchlist_tickers", {"n": _MAX_UNIVERSE}
                ).execute()
                return [
                    str(r["ticker"]).upper()
                    for r in (result.data or [])
                    if r.get("ticker")
                ]
            except Exception as e:
                logger.warning(
                    "Insight sweeper could not read the watchlist universe: %s: %s",
                    type(e).__name__, e,
                )
                return []

        tickers = await asyncio.to_thread(_query)
        # MARKET_SCOPE first: it backs the Updates screen's default tab, so it
        # must never be the one dropped by a cap.
        return [MARKET_SCOPE] + [t for t in tickers if t != MARKET_SCOPE]

    def _company_names(self, scopes: List[str]) -> Dict[str, str]:
        """``{TICKER: company name}`` for the swept universe, best-effort.

        Feeds ``select_recent_corpus(company_name=…)``, which decides whether an
        article is ABOUT this ticker. Without a name the subject filter can only
        match the literal SYMBOL in a headline — and headlines print "Oracle", not
        "ORCL" — so the parameter existed, was unit-tested, and was passed by NO
        production caller. Every article about a company whose name is not its
        ticker leaned entirely on FMP's tag ordering.

        ``watchlist_items`` is the right source because it is where the universe
        itself comes from (``get_top_watchlist_tickers``), so a swept ticker always
        has a row. Rows repeat per watcher; the first REAL name wins — a stored
        name that merely echoes the symbol (``"ETHUSD"``, from rows starred before
        the coin-name fix) is replaced by the coin's name or skipped, because a
        symbol as a "name" produced a variant nothing could match and starved the
        corpus to empty. Never raises: a missing name degrades the filter to
        symbol + tag order, which is exactly the pre-existing behaviour.
        """
        symbols = [s for s in scopes if s != MARKET_SCOPE]
        if not symbols:
            return _MarkedRead(complete=True)
        try:
            # Paged: one row per WATCHER, and the server cuts a plain read at ~1,000 rows
            # without saying so. `id` is the unique key, so "first real name" is also stable.
            rows = fetch_all_rows(
                lambda: self.supabase.table("watchlist_items")
                .select("ticker, company_name")
                .in_("ticker", symbols),
                order_by="id", what="insight sweeper company names",
            )
        except Exception as e:
            logger.warning(
                "Insight sweeper could not read company names (%s: %s) — the subject "
                "filter falls back to symbol + tag order for this sweep",
                type(e).__name__, e,
            )
            # Marked incomplete: without names the subject filter may thin a corpus to
            # empty, so the sweep must not read that as "no news" (web-only cards).
            return _MarkedRead(complete=False)
        names: Dict[str, str] = {}
        for row in rows:
            ticker = str(row.get("ticker") or "").strip().upper()
            if not ticker:
                continue
            # A symbol is not a name. Rows starred before the coin-name fix
            # (2026-09-11) persisted the ticker itself as `company_name`
            # ("ETHUSD"), and `setdefault` took whichever watcher's row came
            # first — so `company_name_variants` became ["ethusd"], nothing in
            # any headline matched, the coin's whole corpus filtered to EMPTY
            # and the card was never generated. `display_name_for_row` swaps a
            # coin's echo for its real name; an equity echo is skipped outright
            # so another watcher's real name can win.
            name = display_name_for_row(
                ticker, str(row.get("company_name") or "").strip()
            )
            if not name or name.upper() in {ticker, crypto_base_symbol(ticker)}:
                continue
            names.setdefault(ticker, name)
        return _MarkedRead(names, complete=True)

    async def _seed_equity_subject_names(self, universe: List[str]) -> None:
        """Off-hours: put the EQUITIES' names in the subject-name memo once per process.

        Only the market pass windows equities, so after a restart outside the session
        (20:00-04:00 ET, a weekend) `subject_name_for(<equity>)` stayed None until 04:00
        ET on the next trading day — up to ~54 h — and the Updates endpoint windowed
        ORCL without "Oracle", widening the badge past the 24 h its card summarised.
        One paged `watchlist_items` read (no FMP, no model call), equities only (the
        crypto pass records its coins itself), and no read on the /updates/feed path. A
        failed read records nothing new and is retried on the next crypto pass; a
        complete one, here or in a market pass, ends the seeding. Never raises."""
        if getattr(self, "_equity_names_seeded", False):
            return
        equities = [s for s in universe if s != MARKET_SCOPE and not is_crypto_scope(s)]
        if not equities:
            return
        try:
            names = await asyncio.to_thread(self._company_names, equities)
        except Exception as e:                    # `_company_names` never raises; belt only
            logger.warning(
                "Insight sweeper could not seed equity subject names off-hours (%s: %s) — "
                "the Updates badge windows equities by symbol + tag until the next pass",
                type(e).__name__, e,
            )
            return
        complete = _read_is_complete(names)
        remember_subject_names(equities, names, complete=complete)
        if complete:
            self._equity_names_seeded = True
            logger.info(
                "Insight sweeper: seeded %d of %d equity subject names off-hours",
                len(names), len(equities),
            )
        # Incomplete: `_company_names` already logged the failure; the next pass retries.

    # ── State ─────────────────────────────────────────────────────────

    def _load_state(self, scopes: List[str]) -> Dict[str, Dict[str, Any]]:
        try:
            result = (
                self.supabase.table(_STATE_TABLE)
                .select("*")
                .in_("scope", scopes)
                .execute()
            )
            return _MarkedRead(
                {r["scope"]: r for r in (result.data or []) if r.get("scope")},
                complete=True,
            )
        except Exception as e:
            logger.warning(
                "Insight state load failed: %s: %s", type(e).__name__, e
            )
            # Marked incomplete: an unread state hides the web-only bounds (the day's
            # failures, the last failure time), so no web-only card this sweep.
            return _MarkedRead(complete=False)

    def _record_skips(
        self, skips: List[Tuple[str, Decision]], now: datetime
    ) -> None:
        """Persist why each scope was NOT regenerated, in ONE upsert.

        Batched deliberately: at ~200 scopes, a write per skip was ~200
        sequential round-trips per 5-minute sweep, and a slow-DB day could push
        a sweep past `_CLAIM_STALE_SECONDS`, letting another instance steal a
        live claim.

        Best-effort and explicitly non-fatal, but never silent: without these
        rows the only record of a skip is a log line nobody kept.
        """
        if not skips:
            return
        rows = [
            {
                "scope": scope,
                "last_skip_reason": decision.reason,
                "last_evaluated_at": now.isoformat(),
                "updated_at": now.isoformat(),
            }
            for scope, decision in skips
        ]
        try:
            self.supabase.table(_STATE_TABLE).upsert(
                rows, on_conflict="scope"
            ).execute()
        except Exception as e:
            logger.warning(
                "Could not persist %d skip reasons: %s: %s",
                len(rows), type(e).__name__, e,
            )

    def _claim(
        self,
        scope: str,
        now: datetime,
        is_market_scope: bool,
        earnings_window: bool = False,
        report_day: bool = False,
        jumping: bool = False,
    ) -> bool:
        """Atomically claim the right to generate ``scope``'s card.

        Delegates to a single Postgres statement (`claim_updates_insight_scope`,
        migration 088) which performs the day roll, both cap checks, the
        stale-claim steal, and the attempt increment under one row lock.

        ``is_market_scope`` MUST be threaded through: the daily cap is enforced
        TWICE — once in the pure gate (`decide`) and once here, authoritatively,
        inside the RPC. Passing a flat `PER_SCOPE_DAILY_CAP` while the gate used
        `daily_cap_for()` made the raised market cap inert AND silent: the gate
        admitted `__MARKET__` at 6/16, the RPC's `regen_count_today < p_daily_cap`
        predicate matched no row, and the whole sweep returned False with nothing
        logged and no state row written — so the scope re-tripped every 5 minutes
        forever, burning a per-cycle admission slot each time, and the one
        diagnostic that explained the freeze (`last_skip_reason = 'daily_cap'`)
        disappeared. The two ceilings must be fed from the same function — and
        with the same ``earnings_window``, ``report_day`` and ``jumping`` (the
        jump reserve, 2026-10-28), which is why all three are threaded here.

        This CANNOT be done client-side. Read-then-write has an ABA bug that
        silently defeats the daily cap: another instance can complete a whole
        claim→generate→release cycle while we are in Gemini, and because
        `claim_at` returns to NULL our conditional write still matches and
        stamps stale counters over its increment. PostgREST also cannot express
        a column-relative update (`attempts_today = attempts_today + 1`).

        The claim is taken BEFORE the Gemini call: losing it costs one missed
        cycle (≤5 min); winning it twice costs a duplicate paid call — so we
        fail toward the cheaper error.
        """
        # Stamp claim_at + evaluate stale-steal with a FRESH timestamp, NOT the
        # sweep-start `now`. A slow pre-claim phase (news refresh of ~200 scopes,
        # gate eval) can exceed _CLAIM_STALE_SECONDS; reusing the stale sweep-start
        # time would stamp claim_at in the past, so a second instance sees this
        # just-taken claim as already-stale and steals it → duplicate paid
        # generation + an under-counted daily cap. (The sweep-start `now` is still
        # used for gate consistency elsewhere; the claim clock must be real-time.)
        claim_now = datetime.now(timezone.utc)
        daily_cap = daily_cap_for(
            is_market_scope, earnings_window=earnings_window, report_day=report_day,
            jumping=jumping,
        )
        attempt_cap = attempt_cap_for(
            is_market_scope, earnings_window=earnings_window, report_day=report_day,
            jumping=jumping,
        )
        try:
            result = self.supabase.rpc(
                "claim_updates_insight_scope",
                {
                    "p_scope": scope,
                    "p_now": claim_now.isoformat(),
                    "p_stale_seconds": _CLAIM_STALE_SECONDS,
                    "p_attempt_cap": attempt_cap,
                    "p_daily_cap": daily_cap,
                },
            ).execute()
            granted = result.data
            if isinstance(granted, list):
                granted = granted[0] if granted else False
            granted = bool(granted)
            if not granted:
                # The gate already said GENERATE, so a denial here is the
                # authoritative ceiling (or a live claim on another instance)
                # overruling it. Never silent: this is the difference between
                # "capped as designed" and "the two caps disagree", and without
                # the line the second is invisible — no state row is written on
                # this path either.
                logger.info(
                    "Insight claim denied for %s (daily_cap=%d attempt_cap=%d "
                    "earnings_window=%s report_day=%s jumping=%s) — already at "
                    "ceiling, or claimed by another instance",
                    scope, daily_cap, attempt_cap, earnings_window, report_day, jumping,
                )
            return granted
        except Exception as e:
            # Fail CLOSED: without a claim we might double-bill a Gemini call
            # across instances. Skipping costs at most one 5-minute cycle.
            logger.warning(
                "Insight claim RPC failed for %s (%s: %s) — skipping this cycle. "
                "Is migration 088 applied?",
                scope, type(e).__name__, e,
            )
            return False

    def _finish_claim(
        self,
        scope: str,
        now: datetime,
        decision: Decision,
        success: bool,
        error: Optional[str] = None,
    ) -> None:
        """Release the claim and record the outcome.

        On success ``decision.reason`` is stored as ``last_trigger_reason``: `_run` passes the
        decision with the reason the WRITER stored (``card["stored_reason"]``), so a move
        card's tag leads the state row exactly as it leads the cache row — the gate reads the
        held card from here (`insight_move.held_move`), the reserve is rebuilt from it after
        a restart, and a tag that is not the leading text is no tag at all.

        A KEPT attempt (failure reason ``move_kept: …``: the writer refused to replace a
        better same-day move card) is a failure — ``last_failure_at`` moves the gate's
        evidence floor, so the evidence that bought it is consumed — and ALSO advances
        ``last_inputset_id`` / ``last_price_band``: the corpus was read and judged, and
        without that the unchanged corpus would re-trip ``new_articles`` every cooldown.

        An attempt that judged nothing arrives with ``error`` led by
        `UNJUDGED_FAILURE_PREFIX` (`_attempt_unjudged`): stored as is, it leaves the gate's
        evidence floor where it was, and it advances no fingerprint, kept or not.

        A failed attempt whose ``decision.reason`` LEADS with a move tag (only `_run` makes
        one: ``<tag> + move_kept``) kept a stored move card the state row does not name — a
        state write that failed after the card was stored, say. That tag becomes
        ``last_trigger_reason`` (no success is counted, ``last_generated_at`` is untouched),
        so the gate holds the card that IS stored instead of reading the live move as a
        reversal of a stale tag on every failure cooldown until the attempt cap.
        """
        patch: Dict[str, Any] = {
            "claim_at": None,
            "last_evaluated_at": now.isoformat(),
            "updated_at": now.isoformat(),
        }
        if success:
            patch.update({
                "last_inputset_id": decision.inputset_id,
                "last_price_band": decision.price_band,
                "last_trigger_reason": decision.reason,
                "last_skip_reason": None,
                "last_generated_at": now.isoformat(),
                "close_cycle": current_close_cycle_start(now).isoformat(),
                "last_error": None,
            })
        else:
            patch.update({
                "last_failure_at": now.isoformat(),
                "last_error": (error or "generation returned no card")[:500],
            })
            if _is_kept(error) and decision.inputset_id is not None:
                patch.update({
                    "last_inputset_id": decision.inputset_id,
                    "last_price_band": decision.price_band,
                })
            if (
                parse_move_tag(decision.reason) is not None
                and _is_kept(_without_unjudged(error))
            ):
                patch["last_trigger_reason"] = decision.reason
        try:
            self.supabase.table(_STATE_TABLE).upsert(
                {"scope": scope, **patch}, on_conflict="scope"
            ).execute()
            if success:
                # regen_count_today must be incremented from the CURRENT value,
                # not from the stale read taken before the Gemini call.
                res = self.supabase.rpc(
                    "increment_updates_insight_success", {"p_scope": scope}
                ).execute()
                count = res.data[0] if isinstance(res.data, list) and res.data else res.data
                if not count:
                    # 0 means the state row vanished between the upsert above and
                    # this call — the success is now uncounted, so the daily cap
                    # is running loose for this scope. Never let that be silent.
                    logger.warning(
                        "Insight success counter did not increment for %s "
                        "(state row missing) — daily cap may under-count", scope,
                    )
        except Exception as e:
            logger.warning(
                "Could not finalise insight claim for %s: %s: %s",
                scope, type(e).__name__, e,
            )

    def _mark_cycle_touched(
        self, scopes: List[str], now: datetime
    ) -> None:
        """Advance close_cycle for scopes whose card was re-stamped, not regenerated."""
        try:
            self.supabase.table(_STATE_TABLE).update({
                "close_cycle": current_close_cycle_start(now).isoformat(),
                "last_skip_reason": "cycle_touch",
                "last_evaluated_at": now.isoformat(),
                "updated_at": now.isoformat(),
            }).in_("scope", scopes).execute()
        except Exception as e:
            logger.warning(
                "Could not advance close_cycle for %d touched scopes: %s: %s",
                len(scopes), type(e).__name__, e,
            )

    async def _notify_watchers(
        self,
        scope: str,
        decision: "Decision",
        card: Optional[Dict[str, Any]],
        now: datetime,
        quote: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Push a fresh insight to the people holding this ticker in their ACTIVE portfolio
        (`notify_watchers`, owner 2026-12-03 — never the whole master watchlist).

        ``card`` is None when the price guard refused the card — the alert never reads it
        (the body is the move itself, see `_alert_body`).

        Gated on the Unusual/Extreme materiality tiers (`_CATALYST_TIERS`). That is deliberate: a routine 0.4% drift already
        regenerates a card, and notifying on those would train users to ignore the app
        within a week. Only Unusual/Extreme earns an interruption.

        Dedup is per (user, ticker, ET trading date), so revisiting a scope later the
        same day — a re-trip, a retry, a second Railway instance — cannot buzz anyone
        twice.

        Never raises. A push failure must not turn a successfully generated card into
        a failed sweep.
        """
        if decision.price_band not in _CATALYST_TIERS:
            return
        # The move must be measurable IN THE CURRENT QUOTE. When the quote is
        # unusable, `decision.price_band` carries a STALE σ-tier (last_price_band),
        # so without this a ticker that moved 9% yesterday and has no quote today
        # would interrupt someone about a move that isn't happening — and the dedup
        # key is per DAY, so it would land as a genuinely new alert.
        #
        # Session-aware (`session_change_percent`): a change stamped with a PRIOR
        # session is None. Without this the 04:00 ET pre-market pass read yesterday's
        # whole-session move off a row whose price was still yesterday's close, and —
        # because the dedup key is per ET DAY — minted a second alert for a move that
        # had already fired: TER -10.4% at 09:57 Monday, then "TER -13.3%" at 04:03
        # Tuesday, both the same session (TestFlight, 2026-09-15). `run_sweep` blanks
        # such rows before they reach here; this is the direct-call guard.
        cp = session_change_percent(quote, now)
        if cp is None or round(cp, 2) == 0.0:
            return
        try:
            from app.services.notification_kinds import KIND_TICKER_MOVE, ticker_route
            from app.services.push_dispatch_service import (
                get_push_dispatch_service,
                trading_date_et,
            )

            # THE BODY MUST NEVER CONTRADICT THE MOVE THAT TRIGGERED THE ALERT.
            #
            # This used to send `card["headline"]` — a Gemini one-line synthesis of the
            # ticker's whole 24-48h news corpus — which has no connection to why the
            # price moved. Two failures came out of that, both observed in production:
            #
            #   * PLUG: "Plug Power beats Q2 estimates, raises revenue outlook" sent as
            #     a price-move alert. True of REVENUE (+5.4%), while EPS missed by 80%,
            #     so it read as a flat contradiction of the app's own earnings chart.
            #   * PLUG again: a card built from ONE article — "FuelCell Energy Sinks 8%,
            #     Bloom Energy Falls 3%, Plug Power Drops 3%..." — yielding the headline
            #     "Hydrogen Stocks Face Selloff" on a day the trigger recorded PLUG
            #     **up 4.16%**. A bearish sector claim attached to a bullish move.
            #
            # It then carried the grounded web-search catalyst, which was retired on
            # 2026-10-02 with Google Search grounding (its terms forbid caching a grounded
            # answer and sending it to anyone but the user who asked). The body is now
            # DETERMINISTIC and always true: the size and direction of the move plus a
            # pointer to the ticker, where the news card holds the coverage.
            body = self._alert_body(scope, cp, self._move_session(quote, now))
            dispatcher = get_push_dispatch_service()
            dedup_key = f"move:{scope}:{trading_date_et()}"
            if is_crypto_scope(scope):
                told = await asyncio.to_thread(
                    self._coin_told, scope, cp, date.fromisoformat(trading_date_et()), now,
                )
                if told:
                    holders = await asyncio.to_thread(dispatcher.portfolio_holders_of, scope)
                    users = [u for u in holders if u not in told]
                    logger.info(
                        "ticker_move %s: %d of %d holder(s) were told of the same move inside "
                        "24 h", dedup_key, len(holders) - len(users), len(holders),
                    )
                    if users:
                        await dispatcher.notify_users(
                            users, kind=KIND_TICKER_MOVE,
                            title=f"{scope} {cp:+.1f}%", body=body, dedup_key=dedup_key,
                            route=ticker_route(KIND_TICKER_MOVE, scope),
                            collapse_id=f"{KIND_TICKER_MOVE}:{scope}:{trading_date_et()}",
                        )
                    return

            await dispatcher.notify_watchers(
                ticker=scope,
                # The MOVE goes in the title, not just the ticker.
                #
                # A TestFlight tester read two CRM alerts on consecutive days as one
                # duplicate. They were not: the dedup key is `move:{TICKER}:{ET-date}`,
                # so those were two separate >=2-sigma sessions. What made them look
                # identical is that the title was the bare ticker on both, while the
                # bodies were two paraphrases of the same earnings story (the grounded
                # catalyst of the time, since retired).
                #
                # The percentage is the one field that always differs between two
                # distinct moves, and it is the fact the alert is actually about. It
                # also makes the lock-screen banner answer "how much?" without opening
                # the app. `cp` is validated non-None and non-zero above.
                title=f"{scope} {cp:+.1f}%",
                # NOT truncated here. This same string becomes `notification_events.body`,
                # which the Activity detail screen shows in full — a slice at the sender made
                # every stored body exactly 180 characters, ending mid-word. The lock-screen
                # bound is applied at the APNs boundary instead (`truncate_for_banner`).
                body=body,
                dedup_key=dedup_key,
                preference_key="notify_watchlist_changes",
                # Routes the tap straight to this ticker (AppDelegate → deep link).
                #
                # Through `ticker_route`, like every other sender. This used to be a
                # hand-written `{"kind", "ticker"}` dict with NO `route` key at all, so the
                # tap only landed correctly because `NotificationRouter` defaults the family
                # to "ticker" — the app's most common notification working by client
                # accident. The old comment here also claimed `asset_type` was backfilled
                # from `watchlist_items`; that backfill was DELETED (the column is
                # client-writable and cross-tenant), so it was describing a rescue that no
                # longer existed.
                data=ticker_route(KIND_TICKER_MOVE, scope),
            )
        except Exception as e:
            logger.warning(
                "Push notify failed for %s (%s: %s) — the card outcome is unaffected",
                scope, type(e).__name__, e,
            )

    @staticmethod
    def _move_session(quote: Optional[Dict[str, Any]], now: Optional[datetime]) -> date:
        """The ET session a move belongs to: the quote's own stamp, else the current one."""
        try:
            return date.fromisoformat(str((quote or {}).get("changeSession"))[:10])
        except ValueError:
            return session_trading_date(now)

    @staticmethod
    def _alert_body(scope: str, cp: float, session: date) -> str:
        """The `ticker_move` alert text for a move of `cp` percent: the move plus a
        pointer to the ticker. Never a cause — nothing deterministic knows one, and the
        news card is where the coverage lives. Pure, so testable without a dispatcher.

        Names the session, never "today": quiet hours can hold the row into the next day
        and the inbox keeps it. A coin has no session, its figure is a rolling 24 hours.
        """
        over = (
            "over 24 hours" if is_crypto_scope(scope)
            else f"in the {_MONTHS_SHORT[session.month - 1]} {session.day} session"
        )
        move = f"{'Up' if cp > 0 else 'Down'} {abs(cp):.1f}% {over}"
        return f"{move}. Open {scope} for the latest coverage."

    def _coin_told(
        self, scope: str, cp: float, today: date, now: Optional[datetime],
    ) -> frozenset:
        """The users alerted on this coin, in this direction, inside `_COIN_REPEAT_WINDOW`
        under an EARLIER day's key (today's is the dispatcher's own dedup; two days back,
        because the spring clock change makes a 23-hour Sunday). Sync; RAISES on a
        failed read, and `_notify_watchers` then sends nothing: a repeat is the worse
        mistake. A `failed` row reached nobody, so it does not count."""
        since = (now or datetime.now(timezone.utc)) - _COIN_REPEAT_WINDOW
        keys = [f"move:{scope}:{(today - timedelta(days=d)).isoformat()}" for d in (1, 2)]
        rows = retry_idempotent_sync(
            lambda: fetch_all_rows(
                lambda: self.supabase.table("notification_events")
                .select("id, user_id, title, push_state")
                .in_("dedup_key", keys)
                .gte("claimed_at", since.isoformat()),
                order_by="id", what=f"who was told of {keys[0]}",
            ),
            what=f"who was told of {keys[0]}", logger=logger,
        )
        # The stored title is the one written above: "BTCUSD -11.0%".
        same_way = f"{scope} {'+' if cp > 0 else '-'}"
        return frozenset(
            r["user_id"] for r in rows
            if r.get("user_id") and r.get("push_state") != "failed"
            and str(r.get("title") or "").startswith(same_way)
        )

    async def _split_explains(
        self, scope: str, quote: Optional[Dict[str, Any]], now: datetime,
    ) -> bool:
        """Is this "move" a stock split read against the close from before it?

        On a 10-for-1 morning the live price is on the new share count and the stored close
        on the old one, so the change reads −90%. Asked only for a move that is large AND
        near a simple ratio, and believed only when FMP's own price series show a split
        effective in this session that explains most of it: a real −50% looks the same.
        Never raises, and any doubt sends the alert."""
        cp = session_change_percent(quote, now)
        if cp is None or _SPLIT_DROP_PCT < cp < _SPLIT_RISE_PCT or cp <= -100.0:
            return False
        ratio = 1.0 / (1.0 + cp / 100.0)        # the share multiplier that would explain it
        size = max(ratio, 1.0 / ratio)
        simple = max(1.5, round(size * 2) / 2)  # 3:2, 2:1, 5:2, 3:1 …
        if abs(size / simple - 1.0) > _SPLIT_RATIO_TOLERANCE:
            return False
        session = self._move_session(quote, now)
        try:
            events = await asyncio.wait_for(
                corporate_actions_source(self).get_adjustment_events(
                    scope, (session - timedelta(days=_SPLIT_LOOKBACK_DAYS)).isoformat(),
                    session.isoformat(),
                ),
                timeout=_SPLIT_CHECK_SECONDS,
            )
            for ev in events:
                split = finite(ev.ratio)
                if (
                    ev.date == session.isoformat() and split is not None and split > 0
                    and abs(math.log(ratio / split)) < abs(math.log(ratio))
                ):
                    logger.warning(
                        "ticker_move for %s NOT sent: %+.1f%% is its %s:%s split of %s read "
                        "against the close before it",
                        scope, cp, ev.numerator, ev.denominator, ev.date,
                    )
                    return True
        except Exception as e:  # noqa: BLE001 — an unconfirmed split never silences a move
            logger.warning(
                "Split check failed for %s at %+.1f%% (%s: %s) — alerting as usual",
                scope, cp, type(e).__name__, e,
            )
        return False

    def _extra_news_due(self, scopes: List[str], now: datetime) -> List[str]:
        """The jumpers whose news may be pulled on this price-only tick, in the order given
        (biggest move first), counted per scope per ET day (at most
        `_JUMP_EXTRA_NEWS_PER_DAY` each, and `_JUMP_EXTRA_NEWS_TOTAL_PER_DAY` across stocks).
        A coin keeps its own 12 but never draws the stocks' pool: before the bell coins are
        the only jumpers, and their pulls used to leave nothing for the stock that jumped at
        14:15 (review 2026-10-29, round 2). The counter is created lazily: the suite's
        sweeper stubs never run `__init__`."""
        ledger = self.__dict__.setdefault("_jump_news_ledger", {"day": None, "counts": {}})
        day = et_date(now)
        if ledger["day"] != day:
            ledger["day"] = day
            ledger["counts"] = {}
        counts = ledger["counts"]
        stock_total = sum(n for s, n in counts.items() if not is_crypto_scope(s))
        due = []
        for scope in scopes:
            coin = is_crypto_scope(scope)
            if not coin and stock_total >= _JUMP_EXTRA_NEWS_TOTAL_PER_DAY:
                continue
            if counts.get(scope, 0) < _JUMP_EXTRA_NEWS_PER_DAY:
                counts[scope] = counts.get(scope, 0) + 1
                stock_total += 0 if coin else 1
                due.append(scope)
        return due

    def _reserve_jumpers(
        self, jumpers: Dict[str, str], now: datetime, held: Iterable[str] = (),
    ) -> frozenset:
        """Every scope that has jumped today: the ones whose caps carry the jump reserve, in
        the gate AND the claim.

        The reserve is a per-ET-day allowance, so it outlives the move: read off the live
        set, a pending reporter that jumped in the session and then faded before the close
        dropped back to its plain cap, and its in-session jump cards ate the after-close
        six — the release card was lost (review 2026-10-29; the ORCL 2026-09-10 failure
        `AFTER_CLOSE_EARNINGS_RESERVE` exists for). The alert, the faster news, the search
        and move mode follow the LIVE set (and the held move cards). Created lazily: the
        suite's sweeper stubs never run `__init__`.

        ``held`` — the scopes whose state row holds a move card written today (its leading
        tag, `insight_move.held_move`): a move card is only ever written for a scope that
        jumped today, and the tag is durable, so a restart or a second instance rebuilds the
        latch from it (2026-11-27) instead of dropping a faded jumper back to its plain cap.
        """
        latch = self.__dict__.setdefault("_jump_reserve_latch", {"day": None, "scopes": set()})
        day = et_date(now)
        if latch["day"] != day:
            latch["day"] = day
            latch["scopes"] = set()
        latch["scopes"].update(jumpers)
        latch["scopes"].update(s for s in held if s != MARKET_SCOPE)
        return frozenset(latch["scopes"])

    def _first_seen_rows(
        self, scope: str, rows: Sequence[Any], now: datetime,
    ) -> Dict[str, datetime]:
        """``{row key: when this process first saw the row}`` in ``scope``'s move corpus, for
        `_newest_arrival`. The read carries no ingestion time, so a row first seen while the
        scope was watched in the previous few sweeps (`_ARRIVAL_GAP_SECONDS`) arrived at this
        sweep (``now``, the sweep clock an attempt's state stamps use); one first seen after
        a longer gap is given its publication time, since it may have arrived at any point of
        the gap. Per ET day, in-process, created lazily (the suite's stubs never run
        `__init__`). Never raises: a bad row is skipped."""
        memo = self.__dict__.setdefault("_move_rows_seen", {"day": None, "scopes": {}})
        day = et_date(now)
        if memo["day"] != day:
            memo["day"] = day
            memo["scopes"] = {}
        entry = memo["scopes"].setdefault(scope, {"at": None, "seen": {}})
        last = _aware_ts(entry["at"])
        current = _aware_ts(now)
        watched = (
            last is not None and current is not None
            and 0 <= (current - last).total_seconds() <= _ARRIVAL_GAP_SECONDS
        )
        seen: Dict[str, datetime] = entry["seen"]
        for row in rows or ():
            if not isinstance(row, dict):
                continue
            key = _row_key(row)
            if key is None or key in seen:
                continue
            published = _aware_ts(row.get("published_at"))
            if watched:
                seen[key] = current
            elif published is not None:
                seen[key] = published
        entry["at"] = current
        return dict(seen)

    async def _alert_jumper(
        self,
        scope: str,
        decision: "Decision",
        band: str,
        now: datetime,
        quote: Optional[Dict[str, Any]],
    ) -> bool:
        """Send a jumper's `ticker_move` alert whatever happened to its card.

        The alert used to be sent only from inside a regeneration, so a scope that
        could not regenerate never alerted: ORCL rose ~12% on 2026-10-28 behind a spent
        daily cap and its watchers heard nothing. The body never reads the card (it is
        the move itself), so the card is not needed. The decision carries the LIVE jump
        band, because a skip carries None (`no_corpus`) or a stale band.

        At most one attempt per scope per `_ALERT_MEMO_SECONDS` in this process: the
        dispatcher's per-user, per-ET-day dedup key is the real once-a-day guarantee,
        and `notify_watchers` cannot tell "deduped" from "lookup failed", so the memo
        must expire rather than last the day. Never raises (`_notify_watchers` does not).
        """
        if not self._alert_due(scope, now):
            return False
        if await self._split_explains(scope, quote, now):
            return False
        await self._notify_watchers(
            scope, replace(decision, price_band=band), None, now, quote=quote,
        )
        return True

    def _alert_due(self, scope: str, now: datetime) -> bool:
        """Claim this process's alert attempt for ``scope`` (see `_alert_jumper`)."""
        memo = self.__dict__.setdefault("_jump_alert_memo", {"day": None, "seen": {}})
        day = et_date(now)
        if memo["day"] != day:
            memo["day"] = day
            memo["seen"] = {}
        last = memo["seen"].get(scope)
        clock = time.monotonic()
        if last is not None and clock - last < _ALERT_MEMO_SECONDS:
            return False
        memo["seen"][scope] = clock
        return True

    def _jump_candidates(
        self,
        jumpers: Dict[str, str],
        quotes_by_symbol: Dict[str, Dict[str, Any]],
        corpora: Dict[str, List[Dict[str, Any]]],
        states: Dict[str, Dict[str, Any]],
        sigmas: Dict[str, Any],
        market_change: Any,
        cycle_start: datetime,
        now: datetime,
        market_active: bool,
        phase: str,
        earnings_scopes: frozenset,
        gate_inputs: Dict[str, Tuple[bool, bool, Optional[datetime]]],
        *,
        web_only_ok: bool,
        reversals: Optional[Mapping[str, str]] = None,
        held: Optional[Mapping[str, MoveTag]] = None,
    ) -> List[JumpCandidate]:
        """The jumpers worth a web search this tick, biggest move first.

        Equities only: a coin's change is a rolling 24 h window, and an ETF, fund,
        commodity or index moves on macro news the market card already carries. And
        only a scope that can still REGENERATE today — the gate is asked first, as if a
        new page set had just arrived (so an unchanged fingerprint cannot hide the caps);
        a cap, a reserve, an MWCB day or a spent web-only failure allowance means a search
        could never reach a card. An EMPTY corpus is searched since 2026-11-12 (JOBY: a
        −8% mover whose newest FMP story was 66 h old never got its search): the gate is
        asked with `web_only_ok` — every scope here is a LIVE equity jumper, which is what
        that flag vouches for, and the caller passes False when a read behind the corpus
        failed this sweep (then an empty corpus is `no_corpus` and buys no search). The company name is the FMP screener's (the quote row), never the
        client-writable watchlist name: it becomes the search query.

        Move cards (2026-11-27): ``reversals`` (``{scope: live move class}``) adds the
        scopes whose held move card the stock now contradicts — a latched jumper that turned
        the other way is searched at once in the new direction (``live=False`` when it is not
        a live jumper). ``held`` (the gate's held move cards) reaches the pre-check, and each
        candidate carries ``held_kind`` — the held card's kind, only when it is for the move
        the stock makes NOW (a company cause for the other direction never stops this one's
        search). ``corpora`` is the move corpus for move-mode scopes, as the gate sees it.
        """
        held = held or {}
        out: List[JumpCandidate] = []
        bands: Dict[str, str] = dict(jumpers)
        for scope, live_class in (reversals or {}).items():
            bands.setdefault(scope, live_class)
        for scope, band in bands.items():
            quote = quotes_by_symbol.get(scope) or {}
            if not self._searchable_equity(scope, quote):
                continue
            change = session_change_percent(quote, now)
            if change is None:
                continue
            tag = held.get(scope)
            pre = decide(
                scope=scope, corpus=corpora.get(scope, []), quote=quote,
                state=states.get(scope), market_change_percent=market_change,
                close_cycle_start=cycle_start, now=now, model=INSIGHT_MODEL,
                market_active=market_active, is_market_scope=False,
                sigma_daily=sigmas.get(scope), session_phase=phase,
                earnings_window=scope in earnings_scopes,
                report_day=gate_inputs[scope][0],
                earnings_pending_today=gate_inputs[scope][1],
                earnings_reported_at=gate_inputs[scope][2],
                jumping=True,
                # "Could NEW pages regenerate the card now?" — without a web input the
                # fingerprint short-circuit answers `fingerprint_unchanged` before the caps
                # are read, and a capped jumper bought units that could never reach a card
                # (review 2026-10-29).
                web_refreshed_at=now,
                web_result_count=1,
                # A live equity jumper or a reversal (the filters above): an empty corpus may
                # be filled by the web pages alone (2026-11-12) — unless a read failed.
                web_only_ok=web_only_ok is True,
                held_move=tag,
            )
            if pre.reason in _WEB_NOT_ELIGIBLE:
                continue
            direction = direction_of(change)
            out.append(JumpCandidate(
                scope=scope, name=quote.get("name"), change_percent=float(change),
                score=move_score(band, change),
                live=scope in jumpers,
                held_kind=tag.kind if tag is not None and tag.direction == direction else None,
            ))
        return out

    @staticmethod
    def _searchable_equity(scope: str, quote: Any) -> bool:
        """An equity whose jump may be web-searched — and, since 2026-11-12, written as a
        web-only card: never a coin (a rolling 24 h change), an ETF, a fund, a commodity or
        an index (they move on the macro news the market card carries). One definition for
        the search's candidates AND the gate's `web_only_ok`, so the two cannot drift.
        Never raises: a malformed quote row is not searchable."""
        if scope == MARKET_SCOPE or is_crypto_scope(scope):
            return False
        if isinstance(quote, dict) and (quote.get("isEtf") or quote.get("isFund")):
            return False
        return resolve_asset_class(scope) == "stock"

    @staticmethod
    def _jump_set(
        scopes: List[str],
        quotes_by_symbol: Dict[str, Dict[str, Any]],
        sigmas: Dict[str, Any],
        now: datetime,
    ) -> Dict[str, str]:
        """``{scope: move class}`` for every scope JUMPING in the current session.

        One definition (`updates_materiality.jump_band`) read off the session-aware
        change (`session_change_percent`: a change stamped with a prior session is
        None), so yesterday's move can never make a jump this morning. A row with NO
        stamp (the per-symbol profile fallback: a foreign listing, a sub-$50M microcap,
        a new ticker) cannot say which session it describes, so before the bell its
        equity change is not a jump either — at best it is yesterday's (review
        2026-10-29; pre-market moves are not jumps in v1). Never raises: a malformed
        quote row drops that scope, never the sweep.
        """
        out: Dict[str, str] = {}
        premarket = session_phase(now) == SESSION_PREMARKET
        for scope in scopes:
            if scope == MARKET_SCOPE:
                continue
            quote = quotes_by_symbol.get(scope)
            if not isinstance(quote, dict):
                continue
            if premarket and not quote.get("changeSession") and not is_crypto_scope(scope):
                continue
            try:
                band = jump_band(
                    session_change_percent(quote, now),
                    (sigmas or {}).get(scope),
                    quote.get("marketCap"),
                    is_market_scope=False,
                )
            except Exception as e:  # noqa: BLE001 — one bad row must not stop the sweep
                logger.warning(
                    "Jump check failed for %s (%s: %s) — not treated as jumping",
                    scope, type(e).__name__, e,
                )
                continue
            if band is not None:
                out[scope] = band
        return out

    # ── Move cards (2026-11-27) ───────────────────────────────────────

    @staticmethod
    def _plan_moves(
        scopes: Sequence[str],
        jumpers: Mapping[str, str],
        quotes_by_symbol: Mapping[str, Any],
        sigmas: Mapping[str, Any],
        states: Mapping[str, Any],
        gate_inputs: Mapping[str, Tuple[bool, bool, Optional[datetime]]],
        phase: str,
        mwcb: bool,
        now: datetime,
    ) -> _MovePlan:
        """Decide, once per sweep, which scopes are in MOVE MODE and why.

        * HELD: a state row whose ``last_trigger_reason`` leads with a move tag written on
          today's ET date (`insight_move.held_move`). The gate holds it — on a ticker's
          report day after the close too, until its results land after the card
          (`_released_after_close`): then the earnings card must be free to replace it.
        * MOVE MODE: a live jumper (basis from its `jump_band` label: floor / band / sigma);
          else a held card whose live move is MATERIAL — "reversal" when the stock now moves
          the other way, "held" when it keeps the card's direction. Never the market scope,
          an MWCB day, or a move with no direction; on a report day after the close only for
          a held card written after its results landed (a before-the-open reporter's card
          already tells them, so nothing is waiting to replace it).

        Pure apart from logging; never raises for one bad row (`_live_move`)."""
        plan = _MovePlan()
        sigmas = sigmas or {}
        for scope in scopes:
            if scope == MARKET_SCOPE:
                continue
            row = states.get(scope) if isinstance(states, Mapping) else None
            tag = (
                held_move(row.get("last_trigger_reason"), row.get("last_generated_at"), now)
                if isinstance(row, dict) else None
            )
            direction, material, live_class = _live_move(
                quotes_by_symbol.get(scope), sigmas.get(scope), now,
            )
            inputs = gate_inputs.get(scope) or (False, False, None)
            after_close_report = bool(inputs[0]) and phase == SESSION_AFTERHOURS
            card_tells_results = after_close_report and _card_postdates_results(
                tag, row, inputs[2] if len(inputs) > 2 else None,
            )
            if tag is not None:
                plan.held[scope] = tag
                if not _released_after_close(after_close_report, inputs, card_tells_results):
                    plan.gate_held[scope] = tag
            if mwcb or direction is None or (after_close_report and not card_tells_results):
                continue
            if scope in jumpers:
                basis = _JUMP_BASIS.get(jumpers[scope], BASIS_SIGMA)
            elif tag is not None and material:
                basis = BASIS_REVERSAL if tag.direction != direction else BASIS_HELD
            else:
                continue
            plan.basis[scope] = basis
            plan.direction[scope] = direction
            if tag is not None and material and tag.direction != direction:
                plan.reversals[scope] = jumpers.get(scope) or live_class
        return plan

    def _market_contexts(
        self,
        plan: _MovePlan,
        jumpers: Mapping[str, str],
        quotes_by_symbol: Mapping[str, Any],
        market_quote: Any,
        market_change: Any,
        market_rows: Any,
        now: datetime,
    ) -> Dict[str, MarketContext]:
        """``{scope: MarketContext}`` for every move-mode EQUITY whose move the code confirms
        as market- or group-wide (owner: "Yes, when code confirms it";
        `updates_materiality.market_confirmation`): the index basis needs a SPY row stamped
        for the current session; the breadth basis reads the OTHER live searchable equity
        jumpers. Never a coin, a fund or the market scope. The context is passed whenever
        the move is confirmed, even with no market item (the confirmed no-cause wording).

        The market items — at most 5 licensed FMP general-news rows from the market scope's
        own corpus (`news_insight_service.select_market_items`) — are selected ONCE per sweep,
        and only when a first move is confirmed. ``card_headline`` stays None: the stored
        market card would cost a read and could only ever be context."""
        out: Dict[str, MarketContext] = {}
        if not plan.basis:
            return out
        peers = {
            s: session_change_percent(quotes_by_symbol.get(s), now)
            for s in jumpers
            if self._searchable_equity(s, quotes_by_symbol.get(s))
        }
        index_ok = _stamped_this_session(market_quote, now)
        items: Optional[Tuple[Dict[str, Any], ...]] = None
        for scope in plan.basis:
            quote = quotes_by_symbol.get(scope)
            if not self._searchable_equity(scope, quote):
                continue
            basis = market_confirmation(
                session_change_percent(quote, now), market_change,
                {s: c for s, c in peers.items() if s != scope},
                index_session_ok=index_ok, is_market_scope=False,
                is_crypto=is_crypto_scope(scope),
            )
            if basis is None:
                continue
            if items is None:
                try:
                    items = tuple(select_market_items(market_rows or [], now))
                except Exception as e:  # noqa: BLE001 — never raises by contract; belt
                    logger.warning(
                        "Market items unavailable this sweep (%s: %s) — a confirmed move is "
                        "passed with none", type(e).__name__, e, exc_info=True,
                    )
                    items = ()
            try:
                out[scope] = MarketContext(basis=basis, items=items)
            except (TypeError, ValueError) as e:
                logger.warning(
                    "Market context refused for %s (%s: %s) — no market context",
                    scope, type(e).__name__, e,
                )
        return out

    @staticmethod
    def _search_over(web: Any, web_on: bool, scope: str, now: datetime, direction: str) -> bool:
        """Is the search for this move's cause over (``decide(move_search_exhausted=)``)? True
        when nothing searches at all (no service, the switch off, the crypto pass); else the
        jump search's word (`episode_exhausted`). A failure reads as NOT over: a held no-cause
        card then keeps reading "checking for updates" rather than being called current."""
        if web is None or not web_on:
            return True
        try:
            return web.episode_exhausted(scope, now, direction=direction) is True
        except Exception as e:  # noqa: BLE001 — the service never raises; belt
            logger.warning(
                "Jump search exhaustion check failed for %s (%s: %s) — read as still searching",
                scope, type(e).__name__, e, exc_info=True,
            )
            return False

    @staticmethod
    def _stamp_current(
        reason: Optional[str],
        held: Optional[MoveTag],
        search_over: bool,
        index_against: bool = False,
    ) -> bool:
        """May a skipped scope be re-stamped verified current (`mark_verified_current`)?

        Its reason must be in `_VERIFIED_CURRENT_REASONS`, and when it holds a NO-CAUSE card
        its search must be over and the reason must not be a cap or a reserve — "No news yet
        explains …" capped at noon is not a card anyone checked.

        A card the live move now CONTRADICTS (the stock moves the other way) is stamped like
        any other (approved plan: `move_card_held` is verified current; review 2026-11-27):
        a skip with one of these reasons means the gate will not rewrite it — a contradiction
        that is material and uncapped is a reversal, which regenerates instead of skipping.
        Withholding the stamp brought back "checking for updates" for the rest of the
        session, a refresh that could not come (the ORCL 2026-09-11 bug)."""
        if reason not in _VERIFIED_CURRENT_REASONS:
            return False
        if held is None:
            return True
        if held.kind == KIND_NONE:
            return search_over is True and reason not in _CAP_REASONS
        if held.kind == KIND_MARKET and index_against is True:
            # Its "moves with the broader market" no longer holds (the S&P 500 turned):
            # never called up to date, whatever the reason it was skipped.
            return False
        return True

    def _take_move_outcome(self, scope: str, now: datetime, web: Any) -> Any:
        """Pop the writer's `MoveOutcome` for this attempt (set after every move-mode attempt,
        None after an ordinary one) and hand it to the jump search (its Claude trigger 3 and
        its company-cause skip). Never raises: bookkeeping must not fail a stored card."""
        pop = getattr(self.insights, "pop_move_outcome", None)
        if not callable(pop):
            return None
        try:
            outcome = pop(scope)
            if outcome is not None and web is not None:
                web.note_move_outcome(scope, now, outcome)
            return outcome
        except Exception as e:  # noqa: BLE001 — never fails the card
            logger.warning(
                "Move outcome bookkeeping failed for %s (%s: %s)",
                scope, type(e).__name__, e, exc_info=True,
            )
            return None

    def _release_claim(self, scope: str, now: datetime, reason: str) -> None:
        """Give the claim back without recording a generation.

        Used when we hold the claim but decide not to spend (global budget
        exhausted). Leaving it set would park the scope for the full 120s stale
        window for no reason.
        """
        try:
            self.supabase.table(_STATE_TABLE).update({
                "claim_at": None,
                "last_skip_reason": reason,
                "last_evaluated_at": now.isoformat(),
                "updated_at": now.isoformat(),
            }).eq("scope", scope).execute()
        except Exception as e:
            # Non-fatal: the claim self-heals after _CLAIM_STALE_SECONDS.
            logger.warning(
                "Could not release insight claim for %s: %s: %s",
                scope, type(e).__name__, e,
            )

    def _claim_enrich_budget(self, now: datetime) -> bool:
        """Take one unit of today's proactive-enrichment BATCH-CALL budget
        (in-process ET-day counter). Returns False once ``_ENRICH_DAILY_CAP`` batch
        calls are spent — the remaining scopes defer to the next day/cycle."""
        day = now.astimezone(ET).date()
        if self._enrich_day != day:
            self._enrich_day = day
            self._enrich_count = 0
        if self._enrich_count >= _ENRICH_DAILY_CAP:
            return False
        self._enrich_count += 1
        return True

    async def _enrich_windows(
        self,
        corpora: Dict[str, List[Dict[str, Any]]],
        scopes: List[str],
        now: datetime,
    ) -> Tuple[int, int]:
        """AI-enrich each scope's whole in-memory windowed corpus (bullets +
        sentiment on the individual articles) so the feed shows summaries on scroll,
        not just the top few. Returns ``(rows_enriched, scopes_deferred)``.

        Reuses the corpus the card already fetched/windowed (no extra read). It is
        SELF-LIMITING: a scope whose window is already fully enriched yields no ids
        and is never admitted, so a steady-state pass makes ~0 calls. Admission is
        bounded three ways — per-cycle scope cap, per-ET-day batch-call cap, and
        bounded concurrency — and prioritised MARKET-first (``scopes`` arrives in
        ``_universe`` order). Best-effort throughout: ``enrich_window`` swallows
        every ``Exception``, so only ``CancelledError`` (shutdown) propagates.
        """
        admitted: List[str] = []
        deferred = 0
        for scope in scopes:
            ids = self.news._enrichable_ids(
                corpora.get(scope) or [], _ENRICH_WINDOW_CAP
            )
            if not ids:
                continue
            if len(admitted) >= _ENRICH_SCOPES_PER_CYCLE or not self._claim_enrich_budget(now):
                deferred += 1
                continue
            admitted.append(scope)

        if not admitted:
            return 0, deferred

        sem = asyncio.Semaphore(_ENRICH_CONCURRENCY)

        async def _one(scope: str) -> int:
            async with sem:
                return await self.news.enrich_window(
                    scope, corpora.get(scope) or [], cap=_ENRICH_WINDOW_CAP
                )

        # No return_exceptions: enrich_window catches every Exception, so only a
        # shutdown CancelledError can propagate — which we WANT (it bubbles to the
        # loop's cancel handler and stops the sweeper). Enrichment holds no claim,
        # budget row-lock, or card-budget unit, so there is nothing to release.
        counts = await asyncio.gather(*[_one(s) for s in admitted])
        return sum(counts), deferred

    def _consume_global_budget(self, now: datetime) -> bool:
        """Atomically take one unit of today's global generation budget.

        Keyed on the ET trading date, matching the per-scope cap. A UTC key
        rolls at 19:00 ET under EST — inside the 04:00-20:00 sweep window — so
        the global ceiling handed itself a second full day's budget every winter
        evening. A spend ceiling that resets mid-session is not a ceiling. The
        day is a plain parameter here, so this needs no migration.
        """
        try:
            result = self.supabase.rpc(
                "increment_ai_insight_budget",
                {
                    "p_day": now.astimezone(ET).date().isoformat(),
                    "p_limit": _GLOBAL_DAILY_CAP,
                },
            ).execute()
            count = result.data
            if isinstance(count, list):
                count = count[0] if count else None
            if count is None:
                # RPC unavailable (migration not applied yet). Fail OPEN but say
                # so loudly — silently disabling the spend ceiling is worse than
                # a noisy log, and the per-scope caps still bound the damage.
                logger.error(
                    "Global insight budget RPC returned nothing — spend ceiling "
                    "NOT enforced this cycle. Is migration 088 applied?"
                )
                return True
            if int(count) < 0:
                logger.warning(
                    "Global insight budget exhausted for today (cap=%d) — "
                    "skipping remaining regenerations", _GLOBAL_DAILY_CAP,
                )
                return False
            return True
        except Exception as e:
            logger.error(
                "Global insight budget check failed (%s: %s) — spend ceiling NOT "
                "enforced this cycle", type(e).__name__, e,
            )
            return True

    # ── The sweep ─────────────────────────────────────────────────────

    async def run_sweep(
        self, refresh_news: bool, *, crypto_only: bool = False
    ) -> Dict[str, int]:
        """One pass. ``refresh_news=True`` also force-pulls recent FMP articles.

        ``crypto_only=True`` is the off-hours pass: the same sweep over just the
        coins in the universe. No MARKET scope, no equities, no index leg (so
        ``market_change`` is None and the equity-only MWCB guard is inert), no
        earnings lookup. Everything else — closed cooldown and TTLs, CoinGecko
        quotes, crypto-routed news refresh, claims, budgets — is the
        ordinary machinery reading ``is_market_active() == False``.

        One exception: from the close of an EARLY-CLOSE day to 20:00 ET the MARKET
        card rides along (`_market_rides_along`), judged on SPY's own row. The coins
        beside it are judged as on any night: ``market_change`` stays None.
        """
        now = datetime.now(timezone.utc)
        market_active = is_market_active()
        # Read ONCE per sweep so every scope in this pass is judged against the
        # same session, even if the pass straddles the 09:30 bell.
        phase = session_phase(now)
        market_rides = crypto_only and _market_rides_along(now, phase)
        scopes = await self._universe()
        if crypto_only:
            # BEFORE the coin filter (and before the empty-universe return): the equities'
            # names are recorded here once per process, or an off-hours restart leaves the
            # Updates badge without them until the next session opens (review F2).
            await self._seed_equity_subject_names(scopes)
            scopes = [
                s for s in scopes
                if is_crypto_scope(s) or (market_rides and s == MARKET_SCOPE)
            ]
        if not scopes:
            return {}
        # The scopes whose NEWS this sweep refreshes and enriches. A market card that rides
        # along reads the rows it finds: refreshing them asks a model about every new story,
        # and `main._run_news_pre_warmer` already does both every 2 hours, day and night.
        news_scopes = [s for s in scopes if not (market_rides and s == MARKET_SCOPE)]

        # 1. Quotes — ONE batch-quote call for the whole universe (plus the index,
        #    which the crypto pass has no use for: SPY does not print at 02:00).
        symbols = [s for s in scopes if s != MARKET_SCOPE]
        if not crypto_only or market_rides:
            symbols.append(MARKET_INDEX_SYMBOL)
        quotes_by_symbol: Dict[str, Dict[str, Any]] = {}
        prior_session = 0
        try:
            for row in await price_source(self).get_quotes_list(symbols):
                sym = row.get("symbol")
                if not sym:
                    continue
                # A change stamped with a PRIOR session is not a current move. Blanked
                # HERE, once, so the materiality gate, the card prompt's price line and
                # the alert gate all agree: pre-market, before a
                # ticker's first print, the screener still carries yesterday's close and
                # the row's change is yesterday's whole session. Read as "today" it
                # re-tripped the gate at 04:03 ET and minted a second `ticker_move`
                # alert for a move that fired the day before (TER, 2026-09-15). The
                # price stays — it is still the live price; only the move is unknown
                # until the session actually prints. Fails open when unstamped (crypto).
                current = current_session_quote(row, now)
                if current is not row:
                    prior_session += 1
                quotes_by_symbol[str(sym).upper()] = current
        except Exception as e:
            logger.warning(
                "Insight sweep quote fetch failed (%s: %s) — continuing with "
                "news-only signals", type(e).__name__, e,
            )
        market_quote = quotes_by_symbol.get(MARKET_INDEX_SYMBOL, {})
        # What the OTHER scopes are judged against. None in every off-hours pass, whether or
        # not the market card rides along (it reads `market_quote`).
        market_change = None if crypto_only else market_quote.get("changePercentage")

        # 1b. σ (daily-return volatility) for the volatility-relative move tier —
        #     read from the daily-precomputed cache (keyed on SPY for the market
        #     scope). Best-effort: a miss yields None → the gate falls back to the
        #     fixed band for that scope. get_sigmas_bulk never raises into the sweep.
        sigmas = await self.vol.get_sigmas_bulk(symbols)

        # 1c'. JUMPERS — decided ONCE per sweep from the current-session move (2026-10-28,
        #      ORCL +12% behind a spent daily cap). This live set feeds the decoupled alert,
        #      the faster news pass, the web search and move mode; the gate's and the
        #      claim's jump reserve read `reserve_jumpers` (latched for the ET day, and
        #      rebuilt from the held move tags once the state rows are read — 4'). None on
        #      an MWCB day: the whole tape is moving.
        mwcb = mwcb_in_force(market_change)
        jumpers = {} if mwcb else self._jump_set(scopes, quotes_by_symbol, sigmas, now)
        # Biggest move first wherever jumpers share an allowance: the faster news pass and the
        # decoupled alerts (a watcher gets a few watchlist alerts a day, and on a broad move
        # they must go to the biggest movers, not the most-watched names).
        jump_order = sorted(
            jumpers,
            key=lambda s: -move_score(
                jumpers[s], session_change_percent(quotes_by_symbol.get(s), now),
            ),
        )
        extra_news = 0

        # 1c. Earnings window — which tickers get the market-sized daily cap this
        #     ET day. ONE licensed calendar call per day, cached in the service;
        #     best-effort (an empty set boosts nobody). Through THIS sweeper's
        #     client, never the singleton: the suite's sweep stubs carry no client,
        #     and the hermetic guard fails the whole session on a real call.
        earnings_scopes: frozenset = frozenset()
        if not crypto_only:
            try:
                earnings_scopes = await symbols_in_earnings_window(now, fmp=self.fmp)
            except Exception as e:
                logger.warning(
                    "Earnings window unavailable this sweep (%s: %s) — no cap boost",
                    type(e).__name__, e,
                )
        boosted = sum(1 for s in scopes if s in earnings_scopes)

        # 1d. Earnings STATUS per equity ticker (reported / due today / upcoming) —
        #     the prompt's EARNINGS line, the report-day allowance and the one-shot
        #     "results just landed" trigger. Same snapshot as the boost; the hot
        #     refresh of today + the previous trading day only runs while a ticker
        #     in THIS universe still has results pending. Best-effort: a failure
        #     means no status, i.e. exactly the pre-2026-09-27 behaviour.
        statuses: Dict[str, Any] = {}
        if not crypto_only:
            equities = [
                s for s in scopes if s != MARKET_SCOPE and not is_crypto_scope(s)
            ]
            if equities:
                try:
                    statuses = await earnings_statuses_for(
                        now, fmp=self.fmp, symbols=equities,
                    )
                except Exception as e:
                    logger.warning(
                        "Earnings statuses unavailable this sweep (%s: %s) — no "
                        "earnings context", type(e).__name__, e,
                    )
                    statuses = {}
        today_et = et_date(now)
        gate_inputs = {
            scope: earnings_gate_inputs(statuses.get(scope), today_et)
            for scope in scopes
        }
        hot = {scope: earnings_is_hot(statuses.get(scope), today_et) for scope in scopes}

        # 2. News — force-refresh so a story that broke minutes ago is visible.
        #    The 6h read TTL on ticker_news_cache would otherwise hide it.
        if refresh_news:
            await self._refresh_news(news_scopes)
        elif not crypto_only and jumpers:
            # 2b. A JUMPER's news is pulled on every 5-minute tick, not every third: on
            #     2026-10-28 ORCL's press release sat in FMP for up to a news interval
            #     before the card could see it. Bounded per scope and in all per ET day,
            #     biggest move first.
            due = self._extra_news_due(jump_order, now)
            if due:
                extra_news = len(due)
                await self._refresh_news(due)

        # 3. Corpora — ONE Supabase query for every scope.
        corpora = await asyncio.to_thread(self.news.get_cached_bulk, scopes, 25)
        # Read BEFORE the windowing below rebuilds the dict (which drops the flag).
        corpus_read_complete = _read_is_complete(corpora)
        # Bound every scope's corpus to its DYNAMIC window (24h when it holds at
        # least MIN_CORPUS_ARTICLES stories about the scope, else widened to 48h —
        # and across a closed market to 72/96h — whenever widening adds articles)
        # via the shared selector. The window is applied HERE, before both the
        # materiality fingerprint (via `decide`) and generation (via
        # `generate_and_store`), so the card content matches the badge the
        # endpoint derives from the SAME selector: a well-covered scope summarises
        # just the 24h corpus and is badged "24h"; a thin one is badged with the
        # span it was really summarised over. A scope with no news in the widest
        # window yields an empty corpus → `no_corpus` → the deterministic "Latest
        # headlines" fallback, not an over-claiming AI card — EXCEPT a live equity
        # jumper holding kept web pages (2026-11-12, JOBY): the gate lets it through as
        # a web-only card (`WEB_ONLY_REASON`, see 4a and `web_only_ok` below).
        #
        # `scope=` opts each TICKER corpus into the subject filter, so a sector wrap led
        # by two peers can no longer be the sole input for this ticker's card. MARKET
        # passes None — market coverage is about the market by definition.
        #
        # `company_name` is what lets the filter recognise "Oracle" in a headline as
        # ORCL. One extra query per sweep, shared by every scope.
        #
        # Holdings filings and law-firm solicitations are out of every corpus here (the
        # bulk read skips them before its cap; the selector drops them again), so they
        # are never summarised, cited or proactively enriched (the feed enriches a
        # visible one on demand), and since the fingerprint is the corpus's article ids,
        # a new filler row never re-keys a card. Its first deploy re-keys, once, every
        # scope whose window held filler (each regenerates under the usual caps).
        names = await asyncio.to_thread(self._company_names, scopes)
        # The rows as read, for the move corpora and the market items (4'), which apply
        # their own windows. `corpora` below is the card window (and enrichment's, always).
        raw_corpora = corpora
        corpora = {
            scope: select_recent_corpus(
                rows, now,
                scope=None if scope == MARKET_SCOPE else scope,
                company_name=names.get(scope),
            )[0]
            for scope, rows in corpora.items()
        }
        # The Updates endpoint recomputes each card's badge window over the same rows and
        # must window with the SAME name, or its subject set is smaller and the badge
        # widens past what the card summarised. It reads this memo (no per-request I/O).
        # Every swept scope, not only those the bulk read had rows for: the endpoint's
        # feed can hold rows this sweep's corpus read did not (a later news refresh).
        remember_subject_names(
            list(scopes), names, complete=_read_is_complete(names),
        )
        if not crypto_only and _read_is_complete(names):
            # The full universe's names are in the memo: the off-hours seed is not needed.
            self._equity_names_seeded = True

        # 4. Evaluate the gate for every scope.
        states = await asyncio.to_thread(self._load_state, scopes)
        cycle_start = current_close_cycle_start(now)

        # Web-only cards (2026-11-12) turn an EMPTY corpus into a card, so they are
        # vouched for only when every read behind that emptiness succeeded: the bulk
        # corpus read (a failed or partial read drops scopes, and an article card would
        # be overwritten by a web-only one), the company names (without them the subject
        # filter can thin a corpus to empty) and the state rows (the web-only bounds read
        # the day's failures there). Any failed → no web-only card and no search for an
        # empty corpus this sweep, pre-check included; the article path is untouched.
        degraded = [
            label for label, ok in (
                ("corpus read incomplete", corpus_read_complete),
                ("company names unread", _read_is_complete(names)),
                ("state rows unread", _read_is_complete(states)),
            ) if not ok
        ]
        web_only_vouched = not degraded
        if degraded and jumpers and not crypto_only:
            logger.warning(
                "Insight sweep: web-only cards OFF this sweep (%s) — an empty corpus may "
                "be a failed read, not an absence of news; jumpers=%d",
                ", ".join(degraded), len(jumpers),
            )

        # 4'. Move cards (2026-11-27). Which scopes hold a move card written today (the
        #     durable tag leading `last_trigger_reason`), which are in MOVE MODE (live
        #     jumpers, reversals, held scopes still moving materially — `_plan_moves`), and
        #     the jump reserve: the latch plus every held scope, so a restart or a second
        #     instance keeps a faded jumper's reserve (both consumers, the gate and the
        #     claim, read it below).
        plan = self._plan_moves(
            scopes, jumpers, quotes_by_symbol, sigmas, states, gate_inputs, phase, mwcb, now,
        )
        reserve_jumpers = self._reserve_jumpers(jumpers, now, held=plan.held)
        # A market- or group-wide move the CODE confirmed (equities, outside the crypto pass).
        market_ctx: Dict[str, MarketContext] = (
            {} if crypto_only else self._market_contexts(
                plan, jumpers, quotes_by_symbol, market_quote, market_change,
                raw_corpora.get(MARKET_SCOPE), now,
            )
        )
        # ONE move corpus per move-mode scope (`select_move_corpus`: since the previous
        # regular close, at least 24 h; filler, other companies' stories and price recaps
        # out), used by the gate's fingerprint, the search's pre-check and the writer alike
        # — the same-corpus rule. Enrichment keeps the card window (`corpora`).
        card_corpora: Dict[str, List[Dict[str, Any]]] = dict(corpora)
        move_ctx: Dict[str, MoveContext] = {}
        # A held MARKET card whose S&P 500 has since turned the other way: the gate breaks
        # its hold, the writer replaces it, and it is never stamped current meanwhile.
        index_against: Dict[str, bool] = {
            s: True for s, tag in plan.held.items()
            if _index_against(tag, market_quote, market_change, now)
        }
        for scope in list(plan.basis):
            try:
                rows, recaps = select_move_corpus(
                    raw_corpora.get(scope) or [], now, scope, names.get(scope),
                )
                move_ctx[scope] = MoveContext(
                    direction=plan.direction[scope], basis=plan.basis[scope],
                    market=market_ctx.get(scope), recaps=tuple(recaps),
                    held=plan.held.get(scope), is_crypto=is_crypto_scope(scope),
                    index_against=index_against.get(scope, False),
                )
            except Exception as e:  # noqa: BLE001 — one scope's move corpus, not the sweep
                logger.warning(
                    "Move mode off for %s this sweep: its move corpus or context failed "
                    "(%s: %s) — written as an ordinary card", scope, type(e).__name__, e,
                    exc_info=True,
                )
                plan.drop(scope)
                market_ctx.pop(scope, None)
                move_ctx.pop(scope, None)
                continue
            card_corpora[scope] = list(rows)
        # When the newest news-bearing row of a held scope's move corpus ARRIVED: fresh news
        # may break a held card's hold (the gate spaces it, 60 min company / 45 min market or
        # none). Every move-mode scope's rows are watched, so a jumper is watched before its
        # first move card; only a held scope's arrival reaches the gate.
        fresh_news: Dict[str, Optional[datetime]] = {}
        for s in plan.basis:
            rows = card_corpora.get(s, [])
            arrived = _newest_arrival(rows, self._first_seen_rows(s, rows, now))
            if s in plan.gate_held:
                fresh_news[s] = arrived

        # 4a. The jump search (2026-10-28): for every EQUITY jumper that can still
        #     regenerate today, ask the web WHY it is moving. Its kept pages are a gate input
        #     (a new set is a one-shot trigger, never a fingerprint input) and a generation
        #     input (a fenced prompt block, and the first entries of the card's sources).
        #     After `_load_state`, so a capped scope is not searched; before the gate, so
        #     the gate sees this tick's pages. Brave is bounded at its timeout + 2 s.
        #     Since 2026-11-27 a REVERSAL (a held move card the stock now contradicts) is
        #     a candidate too, searched at once in the new direction.
        web = getattr(self, "web", None)
        web_on = web is not None and not crypto_only and web.enabled()
        web_counts: Dict[str, int] = {}
        if web_on and (jumpers or plan.reversals):
            candidates = self._jump_candidates(
                jumpers, quotes_by_symbol, card_corpora, states, sigmas, market_change,
                cycle_start, now, market_active, phase, earnings_scopes, gate_inputs,
                web_only_ok=web_only_vouched,
                reversals=plan.reversals, held=plan.gate_held,
            )
            if candidates:
                web_counts = await web.refresh(candidates, now)
        # Is the search for each held card's move over? Read AFTER this tick's search. A held
        # no-cause card reads `no_cause_waiting` (not current) until it is.
        search_over = {
            s: self._search_over(web, web_on, s, now, tag.direction)
            for s, tag in plan.held.items()
        }
        web_context: Dict[str, Tuple[Any, ...]] = {}
        web_refreshed: Dict[str, Optional[datetime]] = {}
        if web_on:
            for scope in scopes:
                if scope == MARKET_SCOPE:
                    continue
                # Pages explain a move in one direction: after a reversal they are not about
                # this move any more (review 2026-10-29).
                pages, refreshed_at = web.context(
                    scope, now,
                    direction=_move_direction(quotes_by_symbol.get(scope), now),
                )
                if pages:
                    web_context[scope] = pages
                    web_refreshed[scope] = refreshed_at

        pending: List[Tuple[str, Decision]] = []
        touches: List[str] = []
        skips: List[Tuple[str, Decision]] = []
        reasons: Counter = Counter()

        for scope in scopes:
            is_market = scope == MARKET_SCOPE
            held_tag = plan.gate_held.get(scope)
            decision = decide(
                scope=scope,
                # The move corpus for a move-mode scope (the same rows the writer gets).
                corpus=card_corpora.get(scope, []),
                quote=market_quote if is_market else quotes_by_symbol.get(scope),
                state=states.get(scope),
                market_change_percent=market_change,
                close_cycle_start=cycle_start,
                now=now,
                model=INSIGHT_MODEL,
                market_active=market_active,
                is_market_scope=is_market,
                sigma_daily=(
                    sigmas.get(MARKET_INDEX_SYMBOL) if is_market
                    else sigmas.get(scope)
                ),
                session_phase=phase,
                earnings_window=scope in earnings_scopes,
                report_day=gate_inputs[scope][0],
                earnings_pending_today=gate_inputs[scope][1],
                earnings_reported_at=gate_inputs[scope][2],
                jumping=scope in reserve_jumpers,
                web_refreshed_at=web_refreshed.get(scope),
                web_result_count=len(web_context.get(scope, ())),
                # The LIVE jump set, never `reserve_jumpers`: a move that faded keeps its
                # reserve for the day but no longer earns a card from web pages alone. And
                # only an equity the search may cover (`_searchable_equity`) — pages for a
                # coin or a fund never exist today, so this is the belt to that brace. A
                # REVERSAL (2026-11-27) is searched like a live jumper, so it may be too.
                web_only_ok=(
                    web_only_vouched
                    and (scope in jumpers or scope in plan.reversals)
                    and self._searchable_equity(scope, quotes_by_symbol.get(scope))
                ),
                # Move cards (2026-11-27): the card held today, the newest news in its move
                # corpus and whether the search for its cause is over — all no-ops without
                # a held card (the market scope never holds one).
                held_move=held_tag,
                fresh_news_at=fresh_news.get(scope) if held_tag is not None else None,
                move_search_exhausted=(
                    search_over.get(scope, False) if held_tag is not None else False
                ),
                index_against_held=(
                    index_against.get(scope, False) if held_tag is not None else False
                ),
            )
            reasons[decision.reason] += 1
            if decision.action == ACTION_GENERATE:
                pending.append((scope, decision))
            elif decision.action == ACTION_TOUCH:
                touches.append(scope)
            else:
                skips.append((scope, decision))

        await asyncio.to_thread(self._record_skips, skips, now)

        # A scope we just re-verified as unchanged is NOT stale — the card is
        # provably still correct. Extend its freshness so the UI doesn't flip to
        # "Catching up…" on every quiet ticker. Costs one batched UPDATE, no LLM.
        # A scope CAPPED for the day (or reserved until the bell) was checked too
        # and is final until a known boundary, so it is stamped as well (see
        # _VERIFIED_CURRENT_REASONS). A held no-cause card still being searched for (or
        # merely capped) is not (`_stamp_current`).
        verified = [
            scope for scope, d in skips
            if self._stamp_current(
                d.reason, plan.held.get(scope), search_over.get(scope, False),
                index_against=index_against.get(scope, False),
            )
        ]
        await self.insights.mark_verified_current(verified, market_active)

        # 5. Ceiling touches — free, no LLM.
        for scope in touches:
            await self.insights.touch(scope, market_active)
        if touches:
            # The state row's close_cycle MUST advance too. Without it the gate
            # re-reads the old cycle every pass and re-touches the same scopes
            # every 5 minutes forever — the "once per trading day" ceiling would
            # not actually exist, and the reasons histogram would be permanently
            # `cycle_touch`. One batched write, not one per scope.
            await asyncio.to_thread(self._mark_cycle_touched, touches, now)

        # 6. Admit by priority: the market card, then the URGENT scopes — tickers
        #    reporting today (or that reported on the previous trading day; the
        #    after-hours move of an after-close report is not in `changePercentage`,
        #    so `score` alone ranks the release behind every ordinary mover) AND big
        #    movers in a catalyst tier (a peak earnings day must not starve a -15%
        #    name) — each group by move size.
        def _urgent(scope: str, decision: Decision) -> bool:
            # The LIVE jump set, never `decision.price_band`: that is the stale
            # `last_price_band` when the quote is unusable, so a ticker that moved
            # yesterday used to be ranked urgent all morning. A REVERSAL (2026-11-27) is
            # urgent too: its card describes the move the stock no longer makes.
            return bool(hot.get(scope)) or scope in jumpers or _is_reversal(decision.reason)

        # Web-only decisions this sweep (counted before admission, like `reasons`).
        web_only = sum(1 for _, d in pending if WEB_ONLY_REASON in (d.reason or ""))
        pending.sort(key=lambda p: (p[0] != MARKET_SCOPE, not _urgent(*p), -p[1].score))
        admitted = pending[:_PER_CYCLE_REGEN_CAP]
        dropped = len(pending) - len(admitted)
        if dropped > 0:
            # Never silently truncate: a dropped scope re-trips next cycle, but
            # the operator must be able to see that the cap is binding.
            logger.warning(
                "Insight sweep per-cycle cap hit: %d/%d regenerations admitted, "
                "%d deferred to the next cycle", len(admitted), len(pending), dropped,
            )

        # 6b. A JUMPER's alert, BEFORE any card is written and whatever happens to its card —
        #     capped, cooling down, refused, claimed by another instance, out of budget, or not
        #     admitted this cycle. 2026-10-28: ORCL rose ~12% behind a spent daily cap and
        #     alerted nobody, because the alert was only ever sent from inside a regeneration.
        #     Here, one at a time and biggest move first: sent from the parallel generations, the
        #     day's few alerts went to whichever cards finished first, and two sends at once could
        #     both pass the per-user cap.
        #     Coins stay coupled to generation: their change is a rolling 24h window, so
        #     a decoupled alert would fire again after ET midnight for the same move.
        jump_alerts = 0
        if jumpers:
            decided: Dict[str, Decision] = dict(pending)
            decided.update(dict(skips))
            for scope in jump_order:
                band = jumpers[scope]
                if is_crypto_scope(scope):
                    continue
                decision = decided.get(scope) or Decision(
                    action=ACTION_TOUCH, reason="cycle_touch",
                )
                if await self._alert_jumper(
                    scope, decision, band, now, quotes_by_symbol.get(scope),
                ):
                    jump_alerts += 1

        sem = asyncio.Semaphore(_GEN_CONCURRENCY)
        # One coin alert at a time: each fan-out then reads a cap count the last one stamped.
        coin_alerts = asyncio.Lock()
        generated = 0
        # Move-card attempts this sweep, counts only (the sweep log).
        move_counts: Counter = Counter()

        async def _run(scope: str, decision: Decision) -> bool:
            async with sem:
                # Order matters: CLAIM FIRST, then spend budget.
                # The reverse leaks the global budget — every scope whose claim
                # is lost (another instance won it, a cap bound, or the RPC is
                # unavailable) would still have debited a generation it never
                # performed, so the daily ceiling would exhaust itself without
                # producing a single card.
                is_market = scope == MARKET_SCOPE
                if not await asyncio.to_thread(
                    self._claim, scope, now, is_market, scope in earnings_scopes,
                    gate_inputs.get(scope, (False, False, None))[0],
                    scope in reserve_jumpers,
                ):
                    return False
                # ACCEPTED (2026-11-12): a web-only decision whose pages are refused
                # before any model call (`web_only_no_source` / `web_only_no_content`)
                # still spends this unit. No refund: the budget has no decrement RPC (a
                # read-then-write would race another instance's increment and could only
                # LOOSEN the spend ceiling), and the same `web_only_no_source` text is also
                # written after a real model call (the source belt in `generate_and_store`),
                # so a refund keyed on the reason would give back a unit that was spent.
                # Bounded: one try per page set (`web_only_retried`) and
                # `WEB_ONLY_FAILURE_CAP` per scope per ET day, against `_GLOBAL_DAILY_CAP`.
                if not await asyncio.to_thread(self._consume_global_budget, now):
                    # Budget exhausted after we took the claim: release it so the
                    # scope isn't parked for the full stale window, and re-trip
                    # next cycle.
                    await asyncio.to_thread(
                        self._release_claim, scope, now, "global_budget_exhausted"
                    )
                    return False
                card = None
                error = None
                outcome = None
                # A raise or a shutdown judged nothing (`_attempt_unjudged`).
                raised = False
                # What `_finish_claim` stores: the decision, with the reason the WRITER
                # stored once a card is written (a move card's tag leads it).
                finished = decision
                move = move_ctx.get(scope)
                try:
                    # No "why it moved" block any more: it came from a grounded Google
                    # search, retired 2026-10-02 for the Grounding terms. `_store`
                    # writes NULL over any block a card still carries, so the next
                    # regeneration clears it.
                    pages = web_context.get(scope, ())
                    reason = decision.reason
                    if pages and "web (" not in reason:
                        reason = f"{reason} + web ({len(pages)})"
                    card = await self.insights.generate_and_store(
                        scope=scope,
                        # The move corpus in move mode: the rows the gate fingerprinted.
                        corpus=card_corpora.get(scope, []),
                        inputset_id=decision.inputset_id or "",
                        price_band=decision.price_band,
                        trigger_reason=reason,
                        quote=(
                            market_quote if scope == MARKET_SCOPE
                            else quotes_by_symbol.get(scope)
                        ),
                        market_active=market_active,
                        # The prompt's clock is the moment of generation, not the
                        # sweep start (a sweep can run for minutes).
                        now=datetime.now(timezone.utc),
                        earnings=statuses.get(scope),
                        # Lets the price guard read "CoreWeave Gains 4%" as CRWV's price.
                        company_name=names.get(scope),
                        web_context=pages,
                        # Move mode (2026-11-27), never a bare "jumping": the writer derives
                        # move mode from `jumping=True` alone, so a jumper kept out of it (a
                        # report day after the close) must not pass it.
                        jumping=move is not None,
                        move=move,
                    )
                    if card is None:
                        # "conclusion_guard: figure $5,000" is a very different
                        # diagnosis from a Gemini outage; both used to read
                        # "generation returned no card".
                        pop_reason = getattr(self.insights, "pop_failure_reason", None)
                        if callable(pop_reason):
                            error = pop_reason(scope)
                    else:
                        stored_reason = card.get("stored_reason") if isinstance(card, dict) else None
                        if isinstance(stored_reason, str) and stored_reason.strip():
                            finished = replace(decision, reason=stored_reason)
                        if (
                            move is not None and isinstance(card, dict)
                            and "move_tag" in card and card.get("move_tag") is None
                        ):
                            # A move-mode card stored with no tag cannot be held: the next
                            # plain regeneration would replace it (contract drift).
                            move_counts["untagged"] += 1
                            logger.warning(
                                "Insight move-mode card for %s was stored without a move tag "
                                "— it will not be held", scope,
                            )
                    outcome = self._take_move_outcome(scope, now, web)
                    if outcome is not None:
                        move_counts["attempts"] += 1
                    kept_tag = (
                        _kept_tag(error, move.direction)
                        if card is None and move is not None else None
                    )
                    if kept_tag is not None and kept_tag != plan.held.get(scope):
                        # The writer kept a stored move card the state row does not name (a
                        # state write that failed after it was stored, say): name it, or the
                        # gate reads the live move as a reversal of the stale tag on every
                        # failure cooldown until the attempt cap (`_finish_claim`).
                        finished = replace(
                            decision,
                            reason=with_move_tag(
                                MOVE_KEPT,
                                format_move_tag(kept_tag.direction, kept_tag.kind),
                            ),
                        )
                        logger.warning(
                            "Insight state for %s named another move card than the stored one "
                            "(state %s, stored %s %s) — the stored card's tag is recorded",
                            scope, plan.held.get(scope), kept_tag.kind, kept_tag.direction,
                        )
                except asyncio.CancelledError:
                    # A deploy/shutdown cancels the sweeper mid-generation.
                    # CancelledError is a BaseException, so `except Exception`
                    # missed it and the claim + one budget unit leaked until
                    # migration 088's 120s stale-claim steal reclaimed them.
                    # Release explicitly, then re-raise so cancellation still
                    # propagates and the loop actually stops.
                    error = "cancelled"
                    raised = True
                    logger.info("Insight generation cancelled for %s (shutdown)", scope)
                    raise
                except Exception as e:
                    error = f"{type(e).__name__}: {e}"
                    raised = True
                    logger.error(
                        "Insight generation raised for %s: %s",
                        scope, error, exc_info=True,
                    )
                finally:
                    if card is None and (raised or _attempt_unjudged(error, outcome)):
                        # An outage judged nothing: recorded as such, it consumes none of
                        # the evidence that bought it (the gate's floor ignores it), kept
                        # or not; the failure cooldown and the attempt cap bound the retry.
                        error = _mark_unjudged(error)
                        if outcome is not None:
                            move_counts["unjudged"] += 1
                    # `finally`, not the happy path: the claim must be released
                    # even when the generation is cancelled, or the scope stays
                    # locked for the full stale window after every deploy.
                    # Shielded so the release itself survives the cancellation
                    # that triggered it.
                    await asyncio.shield(
                        asyncio.to_thread(
                            self._finish_claim, scope, now, finished,
                            card is not None, error,
                        )
                    )
                if card is None and _is_kept(error):
                    # The writer kept today's better move card after JUDGING the new one
                    # (`_finish_claim` recorded the attempt as a failure that consumed its
                    # evidence; a keep that judged nothing is led by the unjudged mark and
                    # is retried instead). A kept COMPANY or MARKET cause is as current as
                    # policy allows: re-stamp it, as the `move_card_held` skip would have.
                    # A kept no-cause card is not.
                    move_counts["kept"] += 1
                    if _kept_held_kind(error) in (KIND_COMPANY, KIND_MARKET):
                        try:
                            await self.insights.mark_verified_current([scope], market_active)
                        except Exception as e:  # noqa: BLE001 — the card is unaffected
                            logger.warning(
                                "Could not re-stamp the kept move card for %s (%s: %s)",
                                scope, type(e).__name__, e, exc_info=True,
                            )
                # A jumping COIN's alert (a stock's went out in 6b, before any card).
                #
                # Deliberately NOT awaited into the sweep's critical path failure
                # modes: `_notify_watchers` never raises, and a push problem must not
                # mark a successfully generated card as failed.
                # Also after a price_guard rejection: a big mover's coverage is often
                # nothing BUT price talk, which is exactly the day the guard refuses the
                # card — and the alert never reads the card (its body is the move itself).
                price_refused = card is None and str(error or "").startswith("price_guard")
                if (
                    (card is not None or price_refused)
                    and is_crypto_scope(scope) and scope in jumpers
                ):
                    # The LIVE jump band, never `decision.price_band`: that one is the gate's
                    # class, which can be stale and does not floor σ.
                    async with coin_alerts:
                        await self._notify_watchers(
                            scope, replace(decision, price_band=jumpers[scope]), card, now,
                            quote=quotes_by_symbol.get(scope),
                        )

                return card is not None

        # The scopes whose card was STORED this pass (`_run` is True only then; a price-guard
        # refusal, a failure or a raise is not) — the only ones a widget wake concerns.
        stored: List[str] = []
        if admitted:
            results = await asyncio.gather(
                *[_run(s, d) for s, d in admitted], return_exceptions=True
            )
            generated = sum(1 for r in results if r is True)
            stored = [s for (s, _d), r in zip(admitted, results) if r is True]

        # 7. Proactive per-article enrichment (news pass only — new rows arrive
        #    only via _refresh_news). Enrich each scope's whole windowed corpus so
        #    the feed shows bullets + sentiment on scroll, not just the top few.
        #    After generation so card latency is untouched; self-limiting + bounded.
        enriched_rows = enrich_deferred = 0
        if refresh_news:
            enriched_rows, enrich_deferred = await self._enrich_windows(
                corpora, news_scopes, now
            )

        # 8. WidgetKit push wakes (iOS 26+) for the cards stored above — LAST, after the jump
        #    alerts and enrichment, so a slow APNs never delays a card or an alert, and bounded
        #    by WIDGET_PUSH_PASS_BUDGET_SECONDS so it never delays this summary or the next pass.
        #    `asyncio.wait`, not `wait_for`: on a timeout `wait_for` waits for the cancelled task
        #    to FINISH cancelling, so a wake that swallowed the cancellation would hold the pass.
        widget_push = "-"
        wake: Optional["asyncio.Task[Dict[str, Any]]"] = None
        try:
            budget = float(settings.WIDGET_PUSH_PASS_BUDGET_SECONDS)
            wake = asyncio.ensure_future(self._wake_widgets(stored, phase))
            done, _ = await asyncio.wait({wake}, timeout=budget)
            if wake in done:
                widget_push = self._widget_push_label(wake.result())
            else:
                self._park_widget_wake(wake)
                widget_push = "timeout"
                logger.warning(
                    "widget push wake exceeded its %.0fs budget — cancelled; cards are stored "
                    "and unsent wakes stay pending for the next pass", budget,
                )
        except asyncio.CancelledError:
            if wake is not None:
                wake.cancel()
            raise
        except Exception as e:
            if wake is not None and not wake.done():
                self._park_widget_wake(wake)
            widget_push = "error"
            logger.warning(
                "widget push wake failed (%s: %s) — cards are stored; tiles fall back to "
                "their timeline", type(e).__name__, e,
            )

        logger.info(
            "Insight sweep (%s) scopes=%d generated=%d touched=%d deferred=%d "
            "enriched=%d enrich_deferred=%d prior_session=%d earnings_boosted=%d "
            "earnings_status=%d earnings_hot=%d jumpers=%d jump_alerts=%d "
            "extra_news=%d web=%s web_only=%d mwcb=%s market=%s active=%s phase=%s "
            "widget_push=%s held=%d move_mode=%d reversals=%d market_confirmed=%d "
            "move_attempts=%d kept=%d untagged=%d unjudged=%d reasons=%s",
            ("crypto+market " if market_rides else "crypto " if crypto_only else "")
            + ("news+price" if refresh_news else "price"),
            len(scopes), generated, len(touches), dropped,
            enriched_rows, enrich_deferred, prior_session, boosted,
            len(statuses), sum(1 for v in hot.values() if v),
            len(jumpers), jump_alerts, extra_news, web_counts or "-", web_only, mwcb,
            f"{market_change:+.2f}%" if isinstance(market_change, (int, float)) else "n/a",
            market_active, phase, widget_push,
            # Move cards (2026-11-27) — counts only.
            len(plan.held), len(move_ctx), len(plan.reversals), len(market_ctx),
            move_counts["attempts"], move_counts["kept"], move_counts["untagged"],
            move_counts["unjudged"],
            dict(reasons.most_common(8)),
        )
        return {
            "scopes": len(scopes), "generated": generated,
            "touched": len(touches), "deferred": dropped,
            "enriched": enriched_rows, "enrich_deferred": enrich_deferred,
            "earnings_boosted": boosted,
            "earnings_status": len(statuses),
        }

    # ── WidgetKit push wakes (iOS 26+) ────────────────────────────────

    #: Wakes that outlived their budget: cancelled, never awaited, referenced here until they end
    #: so a wake that ignores its cancellation is neither garbage-collected mid-run nor waited on.
    _widget_wakes: "set[asyncio.Task[Any]]" = set()

    async def _wake_widgets(self, scopes: List[str], phase: str) -> Dict[str, Any]:
        """Wake the Movers widgets the cards stored this pass concern (spec §3 "Push").

        Returns before ANY import while `WIDGET_PUSH_ENABLED` is off, so a sweep with the switch
        off (and every test stub) touches neither APNs nor Supabase. Called once per pass — also
        with no stored scope, which flushes the wakes coalesced on earlier passes. This is the ONLY
        `generate_and_store` caller, so a card stored anywhere else would wake no widget.
        """
        if not settings.WIDGET_PUSH_ENABLED:
            return {}
        from app.services.widget_push_service import get_widget_push_service

        return await get_widget_push_service().wake(scopes, phase)

    @classmethod
    def _park_widget_wake(cls, task: "asyncio.Task[Any]") -> None:
        task.cancel()
        cls._widget_wakes.add(task)

        def _done(t: "asyncio.Task[Any]") -> None:
            cls._widget_wakes.discard(t)
            if not t.cancelled() and t.exception() is not None:
                logger.warning("widget push wake ended after its budget with %s: %s",
                               type(t.exception()).__name__, t.exception())

        task.add_done_callback(_done)

    @staticmethod
    def _widget_push_label(result: Any) -> str:
        """The sweep summary's `widget_push=` value: `-` (off), `skipped:<why>`, `error:<kind>`,
        or `<accepted>/<due>`."""
        if not isinstance(result, dict) or not result:
            return "-"
        if "skipped" in result:
            return f"skipped:{result['skipped']}"
        if "error" in result:
            return f"error:{result['error']}"
        return f"{result.get('accepted', 0)}/{result.get('due', 0)}"

    async def _refresh_news(self, scopes: List[str]) -> None:
        """Pull recent articles for every scope, bounded concurrency."""
        sem = asyncio.Semaphore(5)

        async def _one(scope: str) -> int:
            async with sem:
                try:
                    # Defaults on purpose: a narrower limit or lookback than the
                    # cold fetch makes the cache decay to today-only (see
                    # news_cache_service.refresh_scope_news).
                    return await self.news.refresh_scope_news(scope)
                except Exception as e:
                    logger.warning(
                        "News refresh failed for %s: %s: %s",
                        scope, type(e).__name__, e,
                    )
                    return 0

        results = await asyncio.gather(
            *[_one(s) for s in scopes], return_exceptions=True
        )
        written = sum(r for r in results if isinstance(r, int))
        logger.info(
            "Insight sweep refreshed news for %d scopes (%d rows written)",
            len(scopes), written,
        )


# ── Singleton + lifespan loop ─────────────────────────────────────────

_sweeper: Optional[InsightSweeper] = None


def get_insight_sweeper() -> InsightSweeper:
    global _sweeper
    if _sweeper is None:
        _sweeper = InsightSweeper()
    return _sweeper


PRICE_INTERVAL_SECONDS = 300      # 5 min
NEWS_EVERY_N_CYCLES = 3           # => news refresh every 15 min
# While the market is closed the loop still ticks every 5 min; the crypto-only
# pass runs on every tick that is at least this long after the previous one.
# 30 min, not 5: coins get the CLOSED cooldown (1h) anyway, so a faster tick
# would spend FMP calls on corpora that cannot regenerate yet.
CRYPTO_OFF_HOURS_INTERVAL_SECONDS = 1800


def _market_rides_along(now: datetime, phase: str) -> bool:
    """Does the off-hours pass take the MARKET card along? From the close of an EARLY-CLOSE
    day until 20:00 ET, and never otherwise.

    The phase reads ``closed`` from 13:00 ET on such a day, so the full sweeps stop there and
    the card could never be written after the close (2026-12-24: last one at 12:24 ET, while
    the closing reports came in from 14:34). ``session_trading_date`` is today only once
    today's session has happened, so nights, weekends and holidays stay coins-only; on an
    ordinary day the phase reads ``afterhours`` until 20:00. ``now`` is aware.
    """
    local = now.astimezone(ET)
    return (
        phase == SESSION_CLOSED
        and session_trading_date(now) == local.date()
        and local.hour < MARKET_DAY_END_HOUR_ET
    )


@dataclass
class _LoopState:
    """What the loop carries between ticks. A dataclass so a test can drive
    `_run_one_tick` directly instead of sleeping through the schedule."""
    cycle: int = 0
    # `time.monotonic()` of the last crypto pass START. -inf ⇒ the first tick
    # after boot that finds the market closed runs one immediately.
    last_crypto_pass: float = float("-inf")


async def _run_one_tick(
    sweeper: InsightSweeper, state: _LoopState, *, market_active: bool, monotonic: float
) -> Optional[str]:
    """One iteration of the loop body. Returns which pass ran ("market" /
    "crypto") or None when idle. Exceptions propagate to the loop's handler."""
    if market_active:
        await sweeper.run_sweep(refresh_news=(state.cycle % NEWS_EVERY_N_CYCLES == 0))
        state.cycle += 1
        return "market"
    if monotonic - state.last_crypto_pass >= CRYPTO_OFF_HOURS_INTERVAL_SECONDS:
        # Stamped BEFORE the sweep: a slow or raising pass must not re-trigger on
        # the very next 5-minute tick.
        state.last_crypto_pass = monotonic
        await sweeper.run_sweep(refresh_news=True, crypto_only=True)
        return "crypto"
    logger.debug("Insight sweeper idle — market closed")
    return None


async def run_insight_sweeper_loop() -> None:
    """Lifespan task. Cancelled on shutdown by ``app/main.py``.

    Ticks every ~5 min. While the market is active that is the price/news
    sweep; while it is closed every 30th minute is the crypto-only pass and the
    other ticks are idle. The equity cycle counter does not advance on a crypto
    pass, so the news cadence resumes exactly where it left off at 04:00 ET.
    """
    # Stagger behind the existing 30/45/120s pre-warmers so startup isn't a
    # thundering herd against FMP.
    await asyncio.sleep(_START_DELAY_SECONDS)
    sweeper = get_insight_sweeper()
    state = _LoopState()
    logger.info(
        "Insight sweeper started (price=%ds, news every %d cycles, crypto off-hours "
        "every %ds, model=%s)",
        PRICE_INTERVAL_SECONDS, NEWS_EVERY_N_CYCLES, CRYPTO_OFF_HOURS_INTERVAL_SECONDS,
        INSIGHT_MODEL,
    )
    try:
        while True:
            try:
                await _run_one_tick(
                    sweeper, state,
                    market_active=is_market_active(), monotonic=time.monotonic(),
                )
            except asyncio.CancelledError:
                logger.info("Insight sweeper cancelled")
                raise
            except Exception as e:
                logger.error(
                    "Insight sweep cycle failed: %s: %s", type(e).__name__, e,
                    exc_info=True,
                )
            # Jitter so multiple instances don't align their sweeps.
            await asyncio.sleep(PRICE_INTERVAL_SECONDS * random.uniform(0.85, 1.15))
    finally:
        # Most shutdowns land in the sleep above, outside the tick's handler.
        await _close_jump_search(sweeper)


async def _close_jump_search(sweeper: Any) -> None:
    """Cancel the jump search's fallback lookups at shutdown (2026-11-27). From the sweeper,
    never `main.py`: the sweeper is the only module allowed to import the jump search
    (`tests/test_brave_search_boundary.py`). Bounded by `_WEB_CLOSE_SECONDS`; never raises
    (a lookup it cannot stop dies with the process)."""
    web = getattr(sweeper, "web", None)
    close = getattr(web, "aclose", None)
    if not callable(close):
        return
    try:
        await asyncio.wait_for(close(), timeout=_WEB_CLOSE_SECONDS)
    except asyncio.TimeoutError:
        logger.warning(
            "Jump search fallback lookups did not stop within %.0fs at shutdown",
            _WEB_CLOSE_SECONDS,
        )
    except Exception as e:  # noqa: BLE001 — shutdown must go on
        logger.warning(
            "Jump search close failed at shutdown (%s: %s)", type(e).__name__, e,
            exc_info=True,
        )
