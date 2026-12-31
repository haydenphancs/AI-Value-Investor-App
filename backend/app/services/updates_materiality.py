"""
Materiality predicate for the Updates-screen AI Insights card.

PURE MODULE — no network, no Supabase, no Gemini, no wall-clock reads except
through the injected ``now``. Everything here is a deterministic function of its
arguments, which is what makes it exhaustively testable (see
``backend/tests/test_updates_materiality.py``).

WHY THIS EXISTS
---------------
The Insights card is a Gemini roll-up of the articles already cached in
``ticker_news_cache``. A fixed TTL is the wrong refresh primitive:

  * On a quiet ticker the article set is unchanged, so the LLM is paid to emit a
    byte-identical card. Roughly 60% of scope-days look like this.
  * On the day that actually matters — a −12% collapse at 09:35 — a 3h TTL is
    still up to 3 hours late.

So we regenerate on EVIDENCE instead of on a clock:

  1. **Fingerprint** — sha256 over the sorted article ids plus the price band,
     the prompt version and the model id. Identical inputs cannot produce a
     different card, so an unchanged fingerprint is a *proof* that regenerating
     is wasted spend, not a heuristic.
  2. **Price band crossing** — thresholds taken from the SEC Limit Up-Limit Down
     Plan tiers (±5% for Tier-1 / large-cap names, ±10% otherwise), plus a
     softer ±2% "notable" band. Crossing a band re-keys the fingerprint, so a
     big move refreshes the card even before the news wires catch up.
  3. **Close-cycle ceiling** — one guaranteed evaluation per *trading* day via
     ``current_close_cycle_start()``, so nothing can go stale forever. This is a
     ceiling, not a trigger: when the fingerprint is unchanged it re-stamps
     freshness for $0 rather than calling Gemini.

Anti-stampede: on a market-wide dislocation (|S&P| ≥ MWCB Level-1 = 7%) every
per-ticker scope is suspended and only the market card regenerates — otherwise
one macro event would fan out into hundreds of near-identical LLM calls.

The MARKET card is paced as well: its wire never goes quiet, so there is evidence for a
rewrite at every sweep, and evidence alone had the day's allowance gone by lunch.
`market_hold_reason` shares it out over the day and keeps two rewrites for after the close.

Every branch returns a REASON STRING that the caller persists on the state row,
so "why didn't AAPL refresh at 14:32?" is answerable with one SELECT rather than
log archaeology (a CLAUDE.md debuggability requirement).
"""

from __future__ import annotations

import hashlib
import logging
import math
import statistics
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, Optional, Sequence

# Constants only — never the clock-reading `session_phase()` helper itself. The
# caller injects the phase, exactly as it injects `now`, so this module stays
# pure and exhaustively testable.
from app.utils.market_hours import (
    ET,
    SESSION_AFTERHOURS,
    SESSION_CLOSED,
    SESSION_PREMARKET,
    SESSION_REGULAR,
    US_MARKET_EARLY_CLOSES,
    is_trading_day,
)
# Volatility-relative tier vocabulary + the pure z→tier map, shared with the
# report's "Recent Price Movement" section (single source of truth). This is a
# PURE leaf module (stdlib only) so importing it keeps this gate pure/testable.
from app.services.price_volatility import (
    TIER_EXTREME,
    TIER_NOTABLE,
    TIER_TYPICAL,
    TIER_UNUSUAL,
    _tier_for_z,
)
# The move-card contract (2026-11-27): the tag vocabulary, `MoveTag` and the market bases.
# Stdlib only, so this module stays pure and no import cycle is possible.
from app.services.insight_move import (
    KIND_MARKET,
    KIND_COMPANY,
    KIND_NONE,
    MARKET_BASIS_BREADTH,
    MARKET_BASIS_INDEX,
    MOVE_DIRECTIONS,
    MOVE_KINDS,
    MoveTag,
    direction_of,
    parse_move_tag,
)
from app.services.asset_class import detect_asset_class

logger = logging.getLogger(__name__)


# ── Versioning ────────────────────────────────────────────────────────

# Bump when the prompt or the output contract changes. It is part of the
# fingerprint, so a bump invalidates every cached card exactly once.
# v2: the price signal changed from a FIXED band (flat/notable/extreme) to a
# VOLATILITY-RELATIVE tier (Typical/Notable/Unusual/Extreme vs the ticker's own
# σ). The vocabulary is part of the fingerprint, so the bump makes the switch a
# single controlled regen wave (bounded by the per-cycle + global caps) instead
# of an uncontrolled band↔tier flip.
# v3: the sentiment instruction was retuned to commit to the NET lean instead of
# defaulting to neutral (the market roll-up read "Neutral" on genuinely-mixed but
# net-directional days). Prompt-output contract changed → one controlled regen wave.
# v4: the "why it moved" catalyst is now handed TO the roll-up prompt, which is
# told the line is already shown to the reader and must not restate it. Before
# this the bullets and the catalyst were two independent model calls over the same
# day's evidence with no shared context, so on an earnings day both wrote the same
# story and the user read it twice. Every cached card predates the instruction and
# still carries the duplicate bullets, so the bump is what actually ships the fix.
# v5: the FINAL bullet's lead-in transition ("The takeaway," / "In short," /
# "Ultimately,") is banned outright — the iOS card now marks the conclusion with an
# icon, so the words were pure scaffolding in front of the point. Prompt-output
# contract changed → one controlled regen wave. NOTE this lever only reaches the
# INSIGHTS card; the per-article enrichment prompt in news_cache_service has no
# version at all, which is why iOS also strips the phrase at display time.
# v6: the conclusion became its OWN model field (`points[]` + `conclusion`, stored
# as `bullets = points + [conclusion]`) that must be built only from the points —
# TestFlight ETHUSD, 2026-09-10: the "conclusion" was a fourth unrelated fact (a
# "$5,000 dividend"). The prompt also gained a Now line, ET article stamps and the
# ticker's EARNINGS status (ORCL the same evening read "set to report" after the
# release), dropped "why an everyday investor should care" (which the model echoed
# as "Investors should care because…"), and bans people-framed openers.
# v7: no prompt-text change of its own — an owner-approved (2026-10-03) ONE-TIME
# regeneration for the Google Search grounding retirement. Since v4 the roll-up prompt was
# handed the "why it moved" catalyst, which came from the retired grounded search
# (price_catalyst_service), so a card's headline and bullets can restate grounded research
# even after migrations 188/189 cleared its `price_move` block — and the pre-retirement
# code kept writing such cards after 188 was applied. The bump changes every fingerprint,
# so each card is rewritten once (bounded by the usual per-cycle + global caps) from
# licensed inputs only.
# v8: ticker cards state NO price (owner, 2026-10-09; TestFlight CRWV 2026-10-06: a +6.3% chip
# over "shares experienced a 2.2% slip" and "recent price declines", written that same session
# with the "Price context" line in the prompt). Every scope but the market card loses that line
# and gains a PRICE rule — no move, no level, no record high — and `_generate_card` drops or
# repairs what slips through (`insight_conclusion.price_claims`). The market card's prompt is
# byte-identical (tests/data/insight_market_prompt_golden.json). The read-time floor
# (`_MIN_SERVABLE_PROMPT_VERSION`) stays at 7: v7 cards keep serving through the price net in
# `_row_to_card` until this wave rewrites them.
PROMPT_VERSION = 8


# ── Thresholds ────────────────────────────────────────────────────────
# Fractions, not percentages: 0.05 == 5%.

# SEC Limit Up-Limit Down Plan: Tier-1 NMS stocks get ±5% bands, everything
# else ±10%. We approximate "Tier 1" with a market-cap floor because FMP does
# not expose the tier directly.
_LULD_TIER1_PCT = 0.05
_LULD_TIER2_PCT = 0.10
_LULD_TIER1_MIN_MARKET_CAP = 10_000_000_000.0

# A softer band below LULD. Two percent on a single session is a move a retail
# investor notices and asks about, which is exactly when the card should be current.
_NOTABLE_PCT = 0.02

# Index / general-market scopes move on a much tighter scale — a 5% S&P day is a
# historic event, not a "notable" one. Calibrated against the SEC market-wide
# circuit-breaker ladder (7% / 13% / 20%).
_INDEX_NOTABLE_PCT = 0.01
_INDEX_EXTREME_PCT = 0.03

# Market-Wide Circuit Breaker Level 1. Above this the whole tape is moving, so a
# per-ticker card would just restate the macro story N times.
_MWCB_L1_PCT = 0.07

# Debounce. Session cooldown is short enough to track a developing story,
# long enough that a stock oscillating around a band edge cannot bill us twice
# a minute.
COOLDOWN_SESSION_SECONDS = 900     # 15 min while the market is active
# 60 min overnight / weekend. Live, not just the 04:00 straddle: the crypto-only
# off-hours pass evaluates coins in `closed`, and this is what paces a coin whose
# wire never stops to at most one regeneration an hour between sessions.
COOLDOWN_CLOSED_SECONDS = 3600

# Max-staleness floor for the MARKET card: even when the fingerprint is unchanged,
# regenerate once the card is older than this so the default tab is never stale-
# looking during a session. Evidence-based regen (a fingerprint change) still fires
# sooner; this is only the ceiling on how old a quiet-market card may get. MARKET
# ONLY (see `_decide_inner`) — a universe-wide forced regen would fight the anti-
# stampede design and the per-ticker daily cap. Inert overnight (the sweeper sleeps),
# which is intended. Comfortably under PER_SCOPE_DAILY_CAP_MARKET (~5 forced/16h day).
MAX_STALENESS_SECONDS = 3 * 3600   # 3h

# Per-scope caps. `regen_count_today` counts SUCCESSES only; `attempts_today`
# absorbs failures so a run of transient Gemini 429s cannot pin a scope for the
# rest of the day.
#
# 6 → 10 on 2026-09-20. Measured live on an ORDINARY Friday (2026-09-18): ORCL,
# BTCUSD, ETHUSD and SOLUSD all read `daily_cap` 6/6 by 10:23–10:59 ET — two in
# pre-market plus four at the 15-minute session cooldown lands at ~10:30 for ANY
# scope whose corpus churns every cycle, which is every actively-covered name.
# The card then froze for the whole session (TestFlight: "Updated 2 hours ago" on
# ORCL at 12:46). Ten buys those names roughly two more hours before the
# earnings-window boost below takes over on the days that matter most.
PER_SCOPE_DAILY_CAP = 10

# The market card is read by every user on every visit — it backs the default
# tab — and the general news wire never goes quiet, so it is the one scope where
# the ticker cap is visibly too few. It is a single scope, so the extra spend is
# ~10 Flash-Lite calls a day in total, not per ticker. ALSO the allowance a
# ticker gets inside its earnings window (see `daily_cap_for`).
PER_SCOPE_DAILY_CAP_MARKET = 16

# Failures a scope may absorb ON TOP of its success ceiling before the attempt
# cap holds it for the day. The attempt cap is derived, never a flat number:
# `PER_SCOPE_ATTEMPT_CAP = 10` sat BELOW the market's daily cap of 16, so
# `__MARKET__` could never spend its allowance — measured live 2026-09-18:
# `regen_count_today = 10`, `attempts_today = 10`, `last_skip_reason =
# attempt_cap` at 10:38 ET, six cards short of the ceiling the constant above
# promised. A cap that cannot be reached is not a cap; it is a smaller cap.
PER_SCOPE_FAILURE_ALLOWANCE = 4
# The ticker default, kept as a name for tests and back-compat only; every
# production caller that knows the scope uses `attempt_cap_for`.
PER_SCOPE_ATTEMPT_CAP = PER_SCOPE_DAILY_CAP + PER_SCOPE_FAILURE_ALLOWANCE

# Share of a scope's daily allowance that may be spent BEFORE the opening bell.
#
# The sweeper wakes at 04:00 ET, and the news wire is busiest overnight-into-
# morning, so without this the whole budget was gone before 09:30: observed
# live, `__MARKET__` generated for the 6th and last time at 05:49 ET and then
# sat frozen through the entire regular session with
# `last_skip_reason = "daily_cap"`. Reserving two thirds for 09:30-16:00 puts
# the spend where people are actually reading.
#
# Deliberately NOT applied to after-hours (16:00-20:00 ET): that window is when
# earnings land, which is the single most material news event a ticker has all
# quarter. Since 2026-09-20 it IS applied to the small hours before 04:00 on a
# trading day — the crypto-only off-hours pass evaluates coins in `closed`, and
# without it a coin's wire could spend the whole allowance before the open —
# and never on a weekend or holiday. See `reserve_applies`.
#
# This ceiling only measures the right thing because `regen_count_today` is
# keyed on the ET TRADING DATE (see `_decide_inner`), which rolls at ET midnight
# — outside the 04:00-20:00 sweep window. Keyed on the UTC date it rolled at
# 19:00 ET under EST, an hour INSIDE the window, so the previous evening's
# after-hours spend was billed to the next morning and pre-consumed this
# reserve. If you ever change the day key, change it in
# `claim_updates_insight_scope` (migration 089) too — they must agree.
PREMARKET_CAP_DIVISOR = 3

# Extra successes a ticker gets on its REPORT DAY, spendable only once the
# results can exist. TestFlight (ORCL, Thu 2026-09-10): the card was written that
# morning — accurate then — and froze on `daily_cap` before the 16:10 ET release,
# so the evening read "Oracle is set to report" over a completed report. Measured
# 2026-09-25: busy tickers still hit their cap around noon ET, earnings-window
# ones included, because nothing was held back for after the close.
#
# ADDED to the cap rather than carved out of it: carving six out of 16 left five
# regular-session slots, gone by ~10:45 ET, and froze the card from then until
# 16:00 on the most-read day of the quarter. While the report is still pending
# (`earnings_pending_today`), the regular session is held at the ordinary cap
# (`earnings_reserved`); after the close — or the moment the results appear —
# the extra six are spendable. Same `daily_cap_for` feeds the gate AND the
# claim RPC, so the two ceilings still agree.
AFTER_CLOSE_EARNINGS_RESERVE = 6

# Cooldown for a report-day ticker in after-hours. At the 15-minute session
# cooldown the six extra slots would be gone by ~17:20 ET, before the call and
# the first analyst notes; 30 minutes spreads them over ~16:05-18:35.
REPORT_DAY_AFTERHOURS_COOLDOWN_SECONDS = 1800

# ── The market card's pace (2026-12-30) ──
# The general wire brings new stories on every news pass, so the market card was rewritten
# every 15 minutes and its sixteen were gone by lunch: five before the bell, the other eleven
# by 12:45-12:59 ET (production, 12-28, 12-29 and 12-30). From then on it stood still through
# the afternoon, the close and the evening: on 12-30 the market still "awaited Fed clues"
# hours after the minutes had come out at 14:00. The same sixteen, spread over the day
# (`market_hold_reason`, the market scope only):
#
#   * THE PACE. A rewrite waits until the rest of the day, up to 20:00 ET, is shared evenly by
#     the rewrites left: last + (20:00 - last) / (left + 1). On a busy day that is about one an
#     hour from 04:00 to 19:05. Nothing is scheduled: every sweep derives it again from the
#     state row, so rewrites the pre-market did not use, or a sweeper that was down all
#     morning, only make the rest of the day denser. It is never denser than the cooldown.
#   * THE RESERVE. This many successes AND attempts are kept until the regular close (16:00,
#     13:00 on an early-close day). The pace alone leaves about four for after the close; the
#     reserve is what still holds when big moves or failures spent more than their share. Two:
#     the first then goes out at the close, and the pace puts the second halfway to 20:00,
#     after the closing reports (they reached `ticker_news_cache` 38-52 minutes after the close).
#   * A BIG MOVE skips the pace, never the reserve or the cooldown (`_market_move_outranks`).
#     Not just any change of class: a market hovering on the edge between two of them crosses
#     it every few sweeps, and would have the budget gone by noon again.
#
# In the gate ONLY. The claim RPC keeps getting `daily_cap_for` / `attempt_cap_for` (16 / 20):
# a gate stricter than the RPC only claims less often, while a looser one re-trips the scope on
# every sweep with nothing logged (see `daily_cap_for`).
AFTER_CLOSE_MARKET_RESERVE = 2
REASON_MARKET_PACED = "market_paced"
REASON_AFTER_CLOSE_RESERVED = "after_close_reserved"
# The hour the market card's day ends: the last full sweep of a trading day
# (`market_hours.is_market_active`), and of the off-hours passes that take the card along on an
# early-close day (`updates_insight_sweeper._market_rides_along`).
MARKET_DAY_END_HOUR_ET = 20

# Extra successes a ticker gets while it is JUMPING (see `jump_band`): an
# Unusual/Extreme move in the current session. TestFlight (ORCL, Wed 2026-10-28):
# the card spent its tenth refresh at 13:24 ET on ordinary news, the stock jumped
# ~12% from ~14:15 on its Investor Day, the press release reached
# `ticker_news_cache` at 14:37 and Reuters/CNBC at 15:01 — and the card could not
# refresh for the rest of the day (`daily_cap`). That same day 17 of the 39 swept
# scopes were capped by early afternoon. ADDED to the cap like the report-day
# reserve, never to the market scope. A per-ET-DAY allowance: once a scope has jumped,
# the sweeper keeps passing `jumping=True` for the rest of the day in its process
# (`InsightSweeper._reserve_jumpers`) — read off the live move, a pending reporter that
# faded before the close lost its after-close six to its own jump cards (review
# 2026-10-29). Never "fix" the latch back to the live set. Same `daily_cap_for` feeds
# the gate AND the claim RPC (`claim_updates_insight_scope` takes the integers, so a
# change here needs no migration).
#
# 6 → 10 on 2026-11-27 (move cards). Six at the 15-minute cooldown covered about the
# first 90 minutes of a jump, but a big mover's card is now meant to be REPLACED once the
# cause appears: on 2026-11-23 the explaining articles for CRWV landed about 2.5 hours
# after the jump, and a held no-cause or market card breaks on fresh news or a new page
# set (each at most once per 45-60 minutes, see the move-card section below). Ten keeps
# the afternoon's upgrade within reach; a jumping ticker's ceilings are 20 successes and
# 24 attempts.
JUMP_RESERVE = 10

# ── Web-only cards (2026-11-12) ──
# JOBY, Wed 2026-11-12: −8% as an Unusual mover, but its newest FMP story was 66 h old,
# so the 48 h corpus window was empty, the gate said `no_corpus`, the jump's web search
# was never bought and the Updates screen showed no Insight card. Owner: "web search
# fills it". A LIVE equity jumper (the sweeper decides who — `web_only_ok`) whose window
# is empty may now be written from the jump's web pages alone.
#
# The reason tag every such decision carries — ALWAYS, cold start and band change
# included, never `new_articles (0)`. It is the write-time mark the read side keys on
# (`news_insight_service.is_web_only_row`), so it must equal
# `news_insight_service.WEB_ONLY_REASON`. Defined here, not imported:
# `news_insight_service` imports this module (a test pins the two equal).
WEB_ONLY_REASON = "web_only"
# Web-only failures (any failure, conservatively: the state row has no per-kind
# failure counter, so `attempts_today - regen_count_today` is read) a scope may absorb
# in one ET day before the web-only path stops for that day. Well under the
# `PER_SCOPE_FAILURE_ALLOWANCE` (4), so a real FMP story that lands later the same
# day still has attempts left for the article path, which this bound never gates.
# That difference counts every claimed attempt that did not end in a card, not only
# real generation failures: an article-path failure, a claim given back because the
# global budget was spent (`_release_claim` records no outcome but the claim already
# counted the attempt), a deploy's cancellation (`error="cancelled"`) and a web-only
# refusal that made no model call all count. Conservative by design — it can only
# close the web-only path sooner, never open it — and two such non-failures on one
# day therefore end that scope's web-only cards for the day.
WEB_ONLY_FAILURE_CAP = 2

# ── Move cards (2026-11-27) ──
# CRWV, Mon 2026-11-23: a Bullish card written at 09:50 for a +20% move was replaced at
# 10:07 by a plain `new_articles` regeneration over a 72 h corpus — the window re-keyed
# and fresh wire ids arrived, nothing explained the move better. A MOVE CARD (a card
# whose stored reason LEADS with `insight_move`'s ``move:<direction>:<kind>`` tag, read
# by the caller through `insight_move.held_move`) is therefore HELD for its ET day: a
# changed fingerprint alone no longer regenerates it. Only a BREAKER does, and every
# breaker but the reversal is measured against the EVIDENCE FLOOR — the later of the
# last success and the last failure — so one piece of new evidence buys one attempt:
#
#   * a REVERSAL: the live move turned the other way and is at least Notable (or the
#     ≥10% floor). Checked BEFORE the fingerprint short-circuit, because the fingerprint
#     is sign-blind (`canonical_band`). Reason ``reversal <old>-><new>``.
#   * a NEW WEB PAGE SET found after the floor (the jump search: Brave or the fallback).
#   * EARNINGS landing after the floor.
#   * FRESH NEWS: the caller's newest news-bearing move-corpus row published after the
#     floor, at most once per `MOVE_HOLD_COMPANY_NEWS_SPACING_SECONDS` (60 min) for a
#     company card and `MOVE_HOLD_NEWS_SPACING_SECONDS` (45 min) for a market or
#     no-cause card, counted from the floor — so a run of kept or refused attempts
#     cannot spend the reserve at the 15-minute failure cooldown. The fresh-news stamp
#     is when the row reached the corpus as much as when it was published (the caller's
#     `_newest_arrival`): FMP delivers stories after their publication time.
#
# Only a JUDGED attempt moves the floor: a written card, a kept card or a content
# refusal. An attempt that judged nothing — a model, judge or storage outage, a raise, a
# shutdown — is recorded by the sweeper with `last_error` led by
# `UNJUDGED_FAILURE_PREFIX`, and the floor is then the last success alone, so the
# evidence that bought that attempt keeps its claim. The failure cooldown and the
# attempt cap still bound the retries, exactly as before move cards.
#
# Never a breaker: a band change, a window re-key, fresh FMP ids that are not newer
# than the floor, or the cooldown ending. While the live move is NOT material (below
# Notable and below the floor, flat, or an unusable quote — the direction is unknown),
# only earnings breaks a hold: move mode needs a live class ≥ Notable, so any other
# regeneration could only write a general card, which the writer refuses as a downgrade
# of the held one (`insight_move.is_move_downgrade`) after paying for the model call.
# The market scope never holds. Caps, the pre-market reserve, MWCB and the cooldowns
# bind every breaker exactly as they bind any other regeneration.
#
# A held card that no breaker moves is skipped with one of two reasons:
REASON_MOVE_HELD = "move_card_held"          # a company or market card: verified current
# A no-cause card while the search for a cause goes on: NOT current (the footer keeps
# reading "checking for updates"). The caller decides when the search is over and then
# passes ``move_search_exhausted=True``, which turns it into `REASON_MOVE_HELD`.
REASON_NO_CAUSE_WAITING = "no_cause_waiting"
MOVE_HOLD_NEWS_SPACING_SECONDS = 45 * 60
MOVE_HOLD_COMPANY_NEWS_SPACING_SECONDS = 60 * 60
# The lead of a state row's `last_error` when its last attempt judged nothing (see above).
# Written by the sweeper (`updates_insight_sweeper._finish_claim`'s caller), read here only.
UNJUDGED_FAILURE_PREFIX = "unjudged: "

# Attempts a day a hidden no-cause card from an earlier ET day may buy on its own: one, and
# one more only when the first met an outage (`_no_cause_card_expired`).
AGED_NO_CAUSE_TRIES = 2
# A fresh-news stamp further in the future than this is a bad clock, never fresh news
# (it would otherwise break the hold after every attempt). Mirrors `insight_move`.
_FRESH_NEWS_FUTURE_SKEW_SECONDS = 5 * 60
# The canonical classes that make a live move material for a hold (`canonical_band`).
_MOVING_CLASSES = frozenset({"notable", "unusual", "extreme"})

# ── Market confirmation (2026-11-27, owner: "Yes, when code confirms it") ──
# A big mover's card may blame the market only when the CODE confirms the move was
# market- or group-wide (`market_confirmation`). Never for the market scope or a coin.
#   * INDEX: the S&P 500 (SPY, a session-stamped row) moved the same way by at least
#     1.5% — SPY's σ is about 0.83-1% a day and its Notable band is 1%, so 1.5% is a
#     top-decile session — and the stock moved at most 6x the index (a +25% name on a
#     +1.6% day is its own story). CRWV 2026-11-23: +22% on +4.7% = 4.7x.
#   * BREADTH: at least 6 OTHER live equity jumpers moved the same way, they are at
#     least 80% of the other live jumpers with a usable change, and the stock moved at
#     most 6x the median same-way peer. Breadth gives only the confirmed no-cause
#     wording: general news cannot be tied to a group of stocks (`MarketContext`).
MARKET_CONFIRM_INDEX_PCT = 1.5
MARKET_CONFIRM_MAX_MULTIPLE = 6.0
MARKET_CONFIRM_BREADTH_MIN = 6
MARKET_CONFIRM_BREADTH_SHARE = 0.8
# Float slack for the inclusive boundaries (1.5% exactly, 6.0x exactly confirm).
_CONFIRM_EPS = 1e-9


def daily_cap_for(
    is_market_scope: bool,
    *,
    earnings_window: bool = False,
    report_day: bool = False,
    jumping: bool = False,
) -> int:
    """The per-scope success ceiling for one day.

    A ticker inside its EARNINGS WINDOW (an earnings date within D-1..D+2 of
    today, resolved by `earnings_window_service`) gets the market-sized
    allowance: that is the one week a quarter its wire looks like the market's.
    TestFlight (ORCL, two days after its report): the card was two hours old and
    frozen on `daily_cap` while eight fresh sources sat beneath it.

    ⚠️ The daily cap is enforced TWICE — here (advisory, in `decide`) and
    authoritatively by the `claim_updates_insight_scope` RPC (`p_daily_cap`).
    Every caller MUST derive both numbers from this function with the SAME
    `earnings_window` AND `report_day`, or the DB silently overrules the gate and
    the scope re-trips every cycle with nothing logged (the 6-vs-16 market
    incident).

    ``report_day`` (the ticker's earnings date is TODAY, pending or reported)
    ADDS `AFTER_CLOSE_EARNINGS_RESERVE` on top — never to the market scope, and
    never below the ticker's ordinary cap, so a missing boost cannot shrink it.

    ``jumping`` (an Unusual/Extreme move in the current session, `jump_band`)
    ADDS `JUMP_RESERVE` the same way — never to the market scope. It stacks with
    the report-day reserve, so `earnings_reserved` still holds the after-close six
    back while a pending reporter jumps in the session.
    """
    if is_market_scope or earnings_window:
        cap = PER_SCOPE_DAILY_CAP_MARKET
    else:
        cap = PER_SCOPE_DAILY_CAP
    if report_day and not is_market_scope:
        cap += AFTER_CLOSE_EARNINGS_RESERVE
    if jumping and not is_market_scope:
        cap += JUMP_RESERVE
    return cap


def attempt_cap_for(
    is_market_scope: bool,
    *,
    earnings_window: bool = False,
    report_day: bool = False,
    jumping: bool = False,
) -> int:
    """The per-scope ATTEMPT ceiling for one day: successes + a failure allowance.

    Strictly above `daily_cap_for` for the same scope by construction, so the
    attempt cap can only ever bind when generations have FAILED — the job it
    exists for — and never silently shortens the success ceiling.
    """
    return daily_cap_for(
        is_market_scope, earnings_window=earnings_window, report_day=report_day,
        jumping=jumping,
    ) + PER_SCOPE_FAILURE_ALLOWANCE


def premarket_cap_for(is_market_scope: bool, *, earnings_window: bool = False) -> int:
    """The success ceiling that applies before 09:30 ET. Always >= 1 so a cold
    scope can still get its first card of the day in pre-market."""
    return max(
        1,
        daily_cap_for(is_market_scope, earnings_window=earnings_window)
        // PREMARKET_CAP_DIVISOR,
    )


def reserve_applies(now: datetime, session_phase: str) -> bool:
    """Is the pre-market reserve in force right now?

    The reserve keeps two thirds of a scope's daily allowance for the regular
    session (09:30–20:00 ET) of a TRADING day. That is the overnight-into-morning
    stretch BEFORE the bell: `premarket` (04:00–09:30) and, since the crypto-only
    off-hours pass started evaluating scopes in `closed`, the small hours before
    04:00 — a coin whose wire never stops could otherwise spend its whole
    allowance between midnight and the open and read `daily_cap` all session.

    NOT in force on a weekend or holiday (there is no session to reserve for;
    the closed cooldown paces the spend instead) and NOT after the close on a
    trading day (that is the earnings window — the most material news a ticker
    has all quarter, and the allowance is already counted against today).

    `session_phase` is the authority for `premarket` — the phase already means
    "a trading day, before 09:30" — and the clock is consulted only to tell the
    small hours of a trading day apart from the rest of `closed`. A naive `now`
    is read as UTC, matching every other clock in this module.
    """
    if session_phase == SESSION_PREMARKET:
        return True
    if session_phase != SESSION_CLOSED:
        return False
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    local = now.astimezone(ET)
    if not is_trading_day(local.date()):
        return False
    return (local.hour, local.minute) < (9, 30)


def earnings_reserve_applies(
    now: datetime, session_phase: str, earnings_pending_today: bool
) -> bool:
    """Is a report-day ticker's after-close allowance being held back right now?

    Only in the REGULAR session of a ticker whose report is due today and whose
    results have not appeared yet. Not in pre-market (the pre-market reserve
    already binds far lower), not after the close (that is what the allowance is
    FOR), and never on a half-day: `session_phase` reads CLOSED from 13:00 ET and
    the equity sweep stops, so an allowance held until the close could never be
    spent. A naive ``now`` is read as UTC.
    """
    if not earnings_pending_today or session_phase != SESSION_REGULAR:
        return False
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    local = now.astimezone(ET)
    return (local.year, local.month, local.day) not in US_MARKET_EARLY_CLOSES


# The canonical move classes (`canonical_band`) by size; "unknown" has no rank.
_MOVE_CLASS_RANK = {"flat": 0, "notable": 1, "unusual": 2, "extreme": 3}


def _market_move_outranks(band: Any, written_band: Any) -> bool:
    """Is the market's move in another league than the one its card was written for?

    A higher class (a calm market turns Notable, a Notable one Unusual), or a move of at least
    two classes more that has since faded. One class down is ordinary drift and waits for the
    pace: counted as well, a market hovering on a class edge would never have to wait. An
    unknown class, on either side, is no news (the gate repeats the last class when the quote
    is unusable).
    """
    now_rank = _MOVE_CLASS_RANK.get(canonical_band(band))
    written_rank = _MOVE_CLASS_RANK.get(canonical_band(written_band))
    if now_rank is None or written_rank is None:
        return False
    return now_rank > written_rank or now_rank <= written_rank - 2


def market_hold_reason(
    now: datetime,
    session_phase: str,
    *,
    successes: int,
    attempts: int,
    last_gen: Optional[datetime],
    band: Any,
    written_band: Any,
) -> Optional[str]:
    """Why the MARKET card waits right now, or None when it may be rewritten.

    The reserve and the pace described at `AFTER_CLOSE_MARKET_RESERVE`:

    * `REASON_AFTER_CLOSE_RESERVED` — the regular session is not over and only the after-close
      reserve is left. ``session_phase`` is the authority for "not over", early closes included.
    * `REASON_MARKET_PACED` — the next rewrite is not due yet.

    ``successes`` / ``attempts`` are today's counts; ``band`` is the move's class now and
    ``written_band`` the one the card on screen was written for. Trading days only: the sweeper
    does not evaluate the market on a weekend or a holiday. A naive ``now`` is read as UTC.
    """
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    today = now.astimezone(ET).date()
    if not is_trading_day(today):
        return None
    # What BOTH ceilings still allow: after a run of failures the attempts are the shorter one.
    left = max(0, min(daily_cap_for(True) - successes, attempt_cap_for(True) - attempts))
    if (
        session_phase in (SESSION_PREMARKET, SESSION_REGULAR)
        and left <= AFTER_CLOSE_MARKET_RESERVE
    ):
        return REASON_AFTER_CLOSE_RESERVED
    if last_gen is None or _market_move_outranks(band, written_band):
        return None
    day_end = datetime(
        today.year, today.month, today.day, MARKET_DAY_END_HOUR_ET, tzinfo=ET,
    )
    share = (day_end - last_gen).total_seconds() / (left + 1)
    return REASON_MARKET_PACED if (now - last_gen).total_seconds() < share else None


# ── Decision ──────────────────────────────────────────────────────────

ACTION_GENERATE = "generate"
ACTION_TOUCH = "touch"      # inputs unchanged but the daily ceiling fired: re-stamp, $0
ACTION_SKIP = "skip"


@dataclass(frozen=True)
class Decision:
    """The gate's verdict for one scope in one sweep."""

    action: str
    reason: str
    inputset_id: Optional[str] = None
    price_band: Optional[str] = None
    score: float = 0.0

    @property
    def should_generate(self) -> bool:
        return self.action == ACTION_GENERATE

    @property
    def should_touch(self) -> bool:
        return self.action == ACTION_TOUCH


# ── Numeric guards ────────────────────────────────────────────────────

def finite(value: Any) -> Optional[float]:
    """Coerce to a finite float, or ``None``.

    FMP returns ``NaN``/``Infinity`` JSON tokens on thinly-traded or
    just-listed symbols, and Python's ``json`` happily parses them into float
    NaN/inf. Feeding those into a comparison yields ``False`` for every branch
    (silently disabling the gate) and into a Pydantic response yields a 500
    under ``allow_nan=False``. Both failure modes are on record in this repo.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


# ── Price band ────────────────────────────────────────────────────────

BAND_FLAT = "flat"
BAND_NOTABLE = "notable"
BAND_EXTREME = "extreme"
BAND_UNKNOWN = "unknown"


# ── Canonical severity bucket ─────────────────────────────────────────
# `classify_move` speaks TWO vocabularies — the capitalized tier labels on the σ
# path (Typical/Notable/Unusual/Extreme) and the lowercase band labels on the
# fallback path (flat/notable/extreme) — which share ZERO string values. The
# regeneration fingerprint folds this label in, so a ticker whose σ merely
# APPEARS or DISAPPEARS between sweeps (a missed daily precompute, a 30-min mem-
# cache of one Supabase read blip, or the pre-first-precompute cold start) would
# flip e.g. `Typical`↔`flat` for an UNCHANGED move and re-key the digest — billing
# a byte-identical card, and a second time on the way back. Collapsing both
# vocabularies onto one canonical bucket BEFORE the fingerprint makes σ
# availability invisible to it, while a genuine severity change (notable→unusual)
# still re-keys. Note Unusual has no fixed-band equivalent, so a true 2–3σ move
# that is also ≥5/10% can still legitimately differ (unusual vs extreme) across
# the two methods — that residual is inherent, and bounded by the spend caps.
_CANONICAL_MOVE_CLASS = {
    TIER_TYPICAL: "flat", BAND_FLAT: "flat",
    TIER_NOTABLE: "notable", BAND_NOTABLE: "notable",
    TIER_UNUSUAL: "unusual",
    TIER_EXTREME: "extreme", BAND_EXTREME: "extreme",
    BAND_UNKNOWN: "unknown",
}


def canonical_band(band_or_tier: str) -> str:
    """Collapse the tier vocab (σ path) and band vocab (fallback) onto one
    canonical severity bucket for the regeneration fingerprint. Unknown labels
    map to ``"unknown"`` (neutral)."""
    return _CANONICAL_MOVE_CLASS.get(band_or_tier, "unknown")


def price_band(
    change_percent: Any,
    market_cap: Any = None,
    is_index: bool = False,
) -> str:
    """Bucket a session move into flat / notable / extreme.

    ``change_percent`` is FMP's ``changePercentage`` — a PERCENT (e.g. ``-2.14``),
    not a fraction. Returns ``BAND_UNKNOWN`` when the quote is unusable, which
    the caller treats as "no price signal" rather than as ``flat`` — an unknown
    move must not be mistaken for a calm one.

    Bucketing (rather than using the raw number) is deliberate: it keeps the
    fingerprint stable against tick-by-tick wiggle so we only pay for a
    regeneration when the move changes *category*.
    """
    pct = finite(change_percent)
    if pct is None:
        return BAND_UNKNOWN
    move = abs(pct) / 100.0

    if is_index:
        if move >= _INDEX_EXTREME_PCT:
            return BAND_EXTREME
        if move >= _INDEX_NOTABLE_PCT:
            return BAND_NOTABLE
        return BAND_FLAT

    cap = finite(market_cap) or 0.0
    extreme = _LULD_TIER1_PCT if cap >= _LULD_TIER1_MIN_MARKET_CAP else _LULD_TIER2_PCT
    if move >= extreme:
        return BAND_EXTREME
    if move >= _NOTABLE_PCT:
        return BAND_NOTABLE
    return BAND_FLAT


def volatility_tier(change_percent: Any, sigma_daily: Any, is_index: bool = False) -> str:
    """Bucket a SESSION move by how abnormal it is for THIS ticker — the report's
    method (price_volatility) applied to a 1-day move (√N = 1).

    ``z = |change%| / (σ_daily·100)`` → Typical / Notable (z≥1) / Unusual (z≥2) /
    Extreme (z≥3). Returns ``BAND_UNKNOWN`` when the move is unusable (so the gate
    treats it as "no signal", not a calm move); returns ``TIER_TYPICAL`` when σ is
    unusable (caller decides whether to fall back to the fixed band).

    ``is_index`` is accepted for signature symmetry but does not change the z math
    — σ already encodes how quiet the index is, so no separate index scale is
    needed on this path.
    """
    pct = finite(change_percent)
    if pct is None:
        return BAND_UNKNOWN
    sig = finite(sigma_daily)
    if sig is None or sig <= 0:
        return TIER_TYPICAL
    z = abs(pct) / (sig * 100.0)
    return _tier_for_z(z)


# The smallest σ_daily we will divide by, as a fraction (0.25%/day).
#
# Not a tuning knob — a correctness guard. σ comes from a 180-day baseline, and a
# ticker that barely trades (or was halted for most of the window) can produce a
# σ of 0.0001. Without a floor, `z = 0.02% / (0.0001·100)` = 2.0, so a two-basis-point
# twitch on a frozen ticker outranks a genuine 6% selloff and headlines the widget.
# 0.25%/day sits below any liquid instrument we rank — the calmest real thing in the
# universe is ^GSPC at ~0.83%/day, and even a short-duration bond ETF runs ~0.3%. It also
# binds on a cash-like fund (SGOV, BIL: ~0.075%/day), whose monthly ex-distribution step of
# ~0.33% read as a 4σ move; `jump_band` uses the floor for that reason.
_MIN_SIGMA_DAILY = 0.0025


def move_z(change_percent: Any, sigma_daily: Any) -> Optional[float]:
    """Continuous volatility-relative magnitude: how many daily σ this move is.

    ``volatility_tier`` computes this same z and then throws it away, keeping only
    a 4-bucket label. Ranking needs the number: buckets are coarse (z ≥ 1/2/3), and
    the obvious substitute — ``move_score`` — is **tier bucket + raw magnitude**, so
    a Notable +9% (z≈1.1, score 19.0) outranks an Unusual +3% (z≈2.4, score 18.0).
    That is raw-percentage ranking wearing a z-score hat, which is the opposite of
    "rank by how unusual this is for THIS ticker".

    Returns ``None`` — never 0.0 — when the move or σ is unusable, so a caller
    cannot accidentally rank an unknown alongside a genuinely calm move. Callers
    that must still order such rows should sort them last explicitly.

    Sign is dropped: a −4% and a +4% on the same ticker are equally unusual. Callers
    that need direction read it off ``change_percent``.
    """
    pct = finite(change_percent)
    if pct is None:
        return None
    sig = finite(sigma_daily)
    if sig is None or sig <= 0:
        return None
    return abs(pct) / (max(sig, _MIN_SIGMA_DAILY) * 100.0)


def classify_move(
    change_percent: Any,
    sigma_daily: Any,
    market_cap: Any = None,
    is_index: bool = False,
) -> str:
    """The gate's price-signal classifier: volatility-relative tier when σ is
    known, else the fixed price band (new/low-history tickers, or before the
    daily σ precompute has run).

    Returns the tier vocabulary (Typical/Notable/Unusual/Extreme) on the σ path
    and the band vocabulary (flat/notable/extreme) on the fallback path; both are
    opaque labels to the fingerprint and are handled by ``move_score``. An
    unusable ``change_percent`` returns ``BAND_UNKNOWN`` on either path.
    """
    if finite(change_percent) is None:
        return BAND_UNKNOWN
    sig = finite(sigma_daily)
    if sig is not None and sig > 0:
        return volatility_tier(change_percent, sig, is_index)
    return price_band(change_percent, market_cap, is_index)


def move_score(band_or_tier: str, change_percent: Any) -> float:
    """Priority score, used to order admission when the per-cycle/global budget
    binds. Abnormality-ranked: an Extreme/Unusual tier outranks a Notable one,
    and within a tier the raw magnitude breaks ties (an escalation −6% → −12%
    always outranks the move it replaces). Handles BOTH the tier vocabulary
    (σ path) and the fixed-band vocabulary (fallback).
    """
    pct = abs(finite(change_percent) or 0.0)
    if band_or_tier in (TIER_EXTREME, BAND_EXTREME):
        return 20.0 + pct
    # The ≥10% floor (`JUMP_FLOOR`, a `jump_band` label only) ranks like Unusual: a
    # +10% that is Typical for a σ-12% name is still a jump the owner wants explained.
    if band_or_tier in (TIER_UNUSUAL, JUMP_FLOOR):
        return 15.0 + pct
    if band_or_tier in (TIER_NOTABLE, BAND_NOTABLE):
        return 10.0 + pct
    return pct  # Typical / flat / unknown


# ── Jumps ─────────────────────────────────────────────────────────────

# The ≥10% session floor (owner 2026-11-27: "Also count 10% or more"). PLUG +8.9% on
# 2026-11-27 (σ ≈ 4.7%) was only Notable, so it got no search, no move mode and no
# reserve; a name whose own σ is 12% would read Typical at +11%. `jump_band` returns this
# label when — and only when — the σ class is not already a jump and the current
# session's move is at least `JUMP_FLOOR_SESSION_PCT` in either direction. It is a
# `jump_band` label ONLY: it never reaches `classify_move`, `canonical_band`, the
# fingerprint or `last_price_band`. On the fixed-band fallback (no σ — coins included) any
# ≥10% move is already `BAND_EXTREME`, so the floor is a no-op there. The report's own
# floor (`price_volatility.FLOOR_SESSION_MOVE_PCT`) is the same number, kept separate on
# purpose: the report section and the Updates gate change independently.
JUMP_FLOOR = "floor"
JUMP_FLOOR_SESSION_PCT = 10.0

# The move classes that make a ticker JUMPING: the jump reserve, the decoupled
# `ticker_move` alert, the faster news pass and the web search for the reason.
# Includes the fixed-band EXTREME so a thin-history name (no σ → fallback band),
# the population most prone to violent moves, is not treated as ordinary, and the
# ≥10% floor (2026-11-27), which "counts as a jump" for every one of those.
JUMP_TIERS = (TIER_UNUSUAL, TIER_EXTREME, BAND_EXTREME, JUMP_FLOOR)


def mwcb_in_force(market_change_percent: Any) -> bool:
    """True when the S&P has moved at least MWCB Level 1 (7%) this session: the
    whole tape is moving, so no per-ticker card regenerates and no ticker counts
    as jumping (one macro story, not N restatements of it)."""
    mkt = finite(market_change_percent)
    return mkt is not None and abs(mkt) / 100.0 >= _MWCB_L1_PCT


def jump_band(
    session_change_percent: Any,
    sigma_daily: Any,
    market_cap: Any = None,
    *,
    is_market_scope: bool,
) -> Optional[str]:
    """The move class when ``scope`` is JUMPING in the current session, else None.

    ``session_change_percent`` must be the CURRENT session's change (the caller
    reads it through `price_service.session_change_percent`, which blanks a change
    stamped with a prior session) — never the gate's band, which falls back to the
    STALE ``last_price_band`` when the quote is unusable and would make yesterday's
    move a jump this morning. A finite move that rounds to 0.00% is not a jump, the
    market scope never jumps, and the class must be in `JUMP_TIERS`.

    A move of at least `JUMP_FLOOR_SESSION_PCT` (10%) whose σ class is NOT a jump
    returns `JUMP_FLOOR` (2026-11-27); a σ jump keeps its own label (Unusual/Extreme).

    σ is floored at `_MIN_SIGMA_DAILY` HERE and not in `volatility_tier`: that one feeds the
    fingerprint, so flooring it would re-key (and re-bill) the cards of calm tickers.
    """
    if is_market_scope:
        return None
    pct = finite(session_change_percent)
    if pct is None or round(pct, 2) == 0.0:
        return None
    sig = finite(sigma_daily)
    if sig is not None and sig > 0:
        sigma_daily = max(sig, _MIN_SIGMA_DAILY)
    band = classify_move(pct, sigma_daily, market_cap=market_cap)
    if band in JUMP_TIERS:
        return band
    if abs(pct) >= JUMP_FLOOR_SESSION_PCT:
        return JUMP_FLOOR
    return None


def _plain_number(value: Any) -> Optional[float]:
    """A finite int/float (never a bool, a string or anything else), else None.

    Stricter than `finite`, which also parses numeric strings: the market confirmation
    is fed only by the sweeper's parsed quote rows, so a string there is junk."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def market_confirmation(
    change_percent: Any,
    index_change_percent: Any,
    peer_changes: Mapping,
    *,
    index_session_ok: bool = True,
    is_market_scope: bool = False,
    is_crypto: bool = False,
) -> Optional[str]:
    """Did the CODE confirm that this stock's move was market- or group-wide?

    Returns `insight_move.MARKET_BASIS_INDEX`, `insight_move.MARKET_BASIS_BREADTH` or
    None (owner decision 2026-11-27: a market cause only "when code confirms it"):

    * INDEX — ``index_session_ok`` is True (the caller holds a SPY row stamped with the
      CURRENT session), the index moved the same way by at least
      `MARKET_CONFIRM_INDEX_PCT`, and ``|stock| <= MARKET_CONFIRM_MAX_MULTIPLE x |index|``.
    * BREADTH — ``peer_changes`` maps the OTHER live equity jumpers to their session
      changes (the caller excludes the stock itself): at least
      `MARKET_CONFIRM_BREADTH_MIN` of them moved the same way, they are at least
      `MARKET_CONFIRM_BREADTH_SHARE` of every peer with a usable change, and
      ``|stock| <= MARKET_CONFIRM_MAX_MULTIPLE x`` the median same-way peer.

    The index wins when both hold. None for the market scope, a coin (SPY does not trade
    overnight and "other watched stocks" says nothing about a coin), a stock move that
    is unusable or rounds to 0.00%, and any junk input — NaN, inf, None, bools and
    strings never raise and never confirm. All arguments are percents (``4.7`` = 4.7%).
    """
    try:
        if is_market_scope or is_crypto:
            return None
        stock = _plain_number(change_percent)
        direction = direction_of(stock)
        if stock is None or direction is None:
            return None
        limit = abs(stock) - _CONFIRM_EPS

        index = _plain_number(index_change_percent)
        if (
            index_session_ok is True
            and index is not None
            and direction_of(index) == direction
            and abs(index) >= MARKET_CONFIRM_INDEX_PCT - _CONFIRM_EPS
            and limit <= MARKET_CONFIRM_MAX_MULTIPLE * abs(index)
        ):
            return MARKET_BASIS_INDEX

        if not isinstance(peer_changes, Mapping):
            return None
        usable = [v for v in (_plain_number(p) for p in peer_changes.values()) if v is not None]
        same_way = [abs(v) for v in usable if direction_of(v) == direction]
        if (
            len(same_way) >= MARKET_CONFIRM_BREADTH_MIN
            and len(same_way) >= MARKET_CONFIRM_BREADTH_SHARE * len(usable) - _CONFIRM_EPS
            and limit <= MARKET_CONFIRM_MAX_MULTIPLE * statistics.median(same_way)
        ):
            return MARKET_BASIS_BREADTH
        return None
    except Exception as e:  # defensive: a pure check must never raise (a broken Mapping)
        logger.exception(
            "market_confirmation raised (treated as unconfirmed): %s: %s",
            type(e).__name__, e,
        )
        return None


# ── Fingerprint ───────────────────────────────────────────────────────

def compute_inputset_id(
    article_ids: Iterable[Any],
    band: str,
    model: str,
    prompt_version: int = PROMPT_VERSION,
) -> str:
    """Stable digest of everything that can change the generated card.

    Sorted so that FMP reordering the same articles is not mistaken for new
    news. ``band`` is included because a band change is what regenerates a card on
    a big move — which is what sends the watchers' Unusual/Extreme alert — and
    because the MARKET prompt still embeds the price context (since v8 a ticker
    prompt does not). ``model`` / ``prompt_version`` because either changes the
    output for identical articles.
    """
    keys = sorted(str(a) for a in article_ids if a is not None and str(a) != "")
    payload = "\n".join(keys) + f"|band={band}|pv={prompt_version}|m={model}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def corpus_article_ids(corpus: Sequence[Dict[str, Any]]) -> list:
    """Extract the stable identity of each article in a corpus.

    Prefers ``external_id`` (the article URL — stable across cache cycles) over
    the DB ``id`` (a fresh UUID every time the 6h cache turns over, which would
    make the fingerprint change on every cycle and defeat the whole design).
    """
    ids = []
    for row in corpus:
        if not isinstance(row, dict):
            continue
        key = row.get("external_id") or row.get("article_url") or row.get("id")
        if key:
            ids.append(str(key))
    return ids


# ── The gate ──────────────────────────────────────────────────────────

def _cooldown_seconds(
    market_active: bool,
    *,
    report_day: bool = False,
    session_phase: str = SESSION_REGULAR,
) -> int:
    if report_day and session_phase == SESSION_AFTERHOURS:
        return REPORT_DAY_AFTERHOURS_COOLDOWN_SECONDS
    return COOLDOWN_SESSION_SECONDS if market_active else COOLDOWN_CLOSED_SECONDS


def _parse_ts(value: Any) -> Optional[datetime]:
    """Parse a Supabase timestamptz into an aware UTC datetime, or ``None``."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _valid_held(held_move: Any) -> Optional[MoveTag]:
    """The held move card when ``held_move`` is a `MoveTag` with a known kind and
    direction; None for anything else (a raw string, a dict, an unknown kind)."""
    if not isinstance(held_move, MoveTag):
        return None
    if held_move.kind not in MOVE_KINDS or held_move.direction not in MOVE_DIRECTIONS:
        return None
    return held_move


def failure_unjudged(last_error: Any) -> bool:
    """True when a state row's ``last_error`` says its last attempt judged nothing (it leads
    with `UNJUDGED_FAILURE_PREFIX`). Strict: anything but such a string is False."""
    return isinstance(last_error, str) and last_error.startswith(UNJUDGED_FAILURE_PREFIX)


def _evidence_floor(
    last_gen: Optional[datetime], last_failure: Optional[datetime],
) -> Optional[datetime]:
    """The later of the last success and the last JUDGED failure (None when neither is
    known): evidence older than this already had its attempt. The caller passes
    ``last_failure=None`` when the last failure judged nothing (`failure_unjudged`)."""
    stamps = [t for t in (last_gen, last_failure) if t is not None]
    return max(stamps) if stamps else None


def _fresh_news_breaks(
    fresh_news_at: Any, floor: Optional[datetime], now: datetime, kind: str,
) -> bool:
    """Does fresh news break a held move card? The newest news-bearing row must be newer
    than the evidence floor, and the floor at least the kind's spacing old (60 min for a
    company card, 45 min for a market or no-cause card), so fresh wire stories buy at
    most one attempt per spacing however the attempts end. A stamp beyond clock skew in
    the future is a bad clock, never fresh news."""
    fresh = _parse_ts(fresh_news_at)
    if fresh is None:
        return False
    if (fresh - now).total_seconds() > _FRESH_NEWS_FUTURE_SKEW_SECONDS:
        return False
    if floor is None:
        return True
    spacing = (
        MOVE_HOLD_COMPANY_NEWS_SPACING_SECONDS if kind == KIND_COMPANY
        else MOVE_HOLD_NEWS_SPACING_SECONDS
    )
    return fresh > floor and (now - floor).total_seconds() >= spacing


def decide(
    *,
    scope: str,
    corpus: Sequence[Dict[str, Any]],
    quote: Optional[Dict[str, Any]],
    state: Optional[Dict[str, Any]],
    market_change_percent: Any,
    close_cycle_start: datetime,
    now: datetime,
    model: str,
    market_active: bool,
    is_market_scope: bool,
    sigma_daily: Optional[float] = None,
    session_phase: str = SESSION_REGULAR,
    earnings_window: bool = False,
    report_day: bool = False,
    earnings_pending_today: bool = False,
    earnings_reported_at: Optional[datetime] = None,
    jumping: bool = False,
    web_refreshed_at: Optional[datetime] = None,
    web_result_count: int = 0,
    web_only_ok: bool = False,
    held_move: Optional[MoveTag] = None,
    fresh_news_at: Optional[datetime] = None,
    move_search_exhausted: bool = False,
    index_against_held: bool = False,
) -> Decision:
    """Decide whether ``scope``'s Insights card should be regenerated.

    Returns a :class:`Decision` whose ``reason`` is always populated. Never
    raises: any unexpected input degrades to ``skip("gate_error")`` so a single
    malformed FMP row cannot break the whole sweep or 500 the Updates screen.

    The MARKET scope is also held by `market_hold_reason`, which spreads its rewrites over the
    day and keeps two for after the close. It needs no input of its own: ``now``,
    ``session_phase`` and the counts on the state row are enough.

    The three earnings inputs come from `earnings_window_service` via the
    sweeper and are all no-ops at their defaults:

    * ``report_day`` — the ticker reports TODAY (pending or already reported):
      `AFTER_CLOSE_EARNINGS_RESERVE` extra successes, and a 30-minute cooldown
      in after-hours.
    * ``earnings_pending_today`` — reports today, results not in yet: the extra
      allowance is held back through the regular session (`earnings_reserved`).
    * ``earnings_reported_at`` — when THIS process first saw the results land.
      A card generated before that instant is regenerated once, even with an
      unchanged corpus and through both reserves (`earnings_reported`), but never
      past the daily cap, the attempt cap or the cooldown. Deliberately NOT a
      fingerprint input: a status in the fingerprint re-keyed every card on each
      calendar-fetch failure and whenever two instances disagreed.

    The jump inputs (2026-10-28) are no-ops at their defaults too:

    * ``jumping`` — whether this scope has jumped today (`jump_band`, latched for the ET
      day by the sweeper's `_reserve_jumpers`): adds `JUMP_RESERVE` successes (the claim
      RPC must get the same value).
    * ``web_refreshed_at`` / ``web_result_count`` — when this process's web search
      for the jump last found a NEW set of pages, and how many it kept. A card
      generated before that instant is regenerated once, like
      ``earnings_reported_at`` and for the same reason never via the fingerprint:
      the web results live in one process, and two instances holding different
      sets would re-key the shared state row against each other.
    * ``web_only_ok`` (2026-11-12) — the caller vouches that this scope is a LIVE
      equity jumper (never the reserve latch, never a coin/ETF/the market). Only then
      may an EMPTY corpus continue past `no_corpus`, and only with a kept page set
      (``web_result_count`` > 0 and a parseable ``web_refreshed_at``). Such a decision
      is always tagged `WEB_ONLY_REASON`; each page set is tried once (a failure at or
      after ``web_refreshed_at`` → `web_only_retried`; a held move card's outage gives it
      no turn) and at most
      `WEB_ONLY_FAILURE_CAP` failures a day are spent on it (`web_only_failure_cap`).
      The fingerprint stays `compute_inputset_id([], band, model)`: no web data in it.

    The move-card inputs (2026-11-27) are no-ops at their defaults too — with
    ``held_move=None`` every other input decides exactly as before:

    * ``held_move`` — the move card the scope holds TODAY, as
      `insight_move.held_move(state["last_trigger_reason"], state["last_generated_at"],
      now)` returns it (the caller restricts it to the current ET day). Anything but a
      `MoveTag` with a known kind and direction is read as None, and the market scope
      never holds. A held card is regenerated only by a breaker (see the move-card
      section above): a reversal (reason ``reversal <old>-><new>``), a new page set,
      earnings landing or fresh news — never past the caps, MWCB or the cooldowns. Held
      otherwise: `REASON_MOVE_HELD` (company / market) or `REASON_NO_CAUSE_WAITING`
      (a no-cause card).
    * ``fresh_news_at`` — when the newest NEWS-BEARING row of the scope's move corpus
      ARRIVED: the later of its publication and when it reached the corpus (price-only
      recaps excluded by the caller, `updates_insight_sweeper._newest_arrival`). Read only
      for a held card.

    A held card's floor ignores a failure whose ``state["last_error"]`` leads with
    `UNJUDGED_FAILURE_PREFIX` (an outage judged nothing, so it consumes no evidence).
    * ``move_search_exhausted`` — strictly True once the caller's search for a cause
      is over for this move; a held no-cause card then reads `REASON_MOVE_HELD`.
    * ``index_against_held`` — strictly True when the scope holds a MARKET card and the
      S&P 500's session-stamped change now has the other sign (the caller's rule): while
      the stock still moves materially that breaks the hold (reason ``market_turned``),
      so move mode can replace the market card.
    """
    try:
        return _decide_inner(
            scope=scope, corpus=corpus, quote=quote, state=state,
            market_change_percent=market_change_percent,
            close_cycle_start=close_cycle_start, now=now, model=model,
            market_active=market_active, is_market_scope=is_market_scope,
            sigma_daily=sigma_daily, session_phase=session_phase,
            earnings_window=earnings_window,
            report_day=report_day,
            earnings_pending_today=earnings_pending_today,
            earnings_reported_at=earnings_reported_at,
            jumping=jumping,
            web_refreshed_at=web_refreshed_at,
            web_result_count=web_result_count,
            web_only_ok=web_only_ok,
            held_move=held_move,
            fresh_news_at=fresh_news_at,
            move_search_exhausted=move_search_exhausted,
            index_against_held=index_against_held,
        )
    except Exception as e:  # pragma: no cover - defensive
        logger.exception(
            "Materiality gate raised for scope=%s: %s: %s",
            scope, type(e).__name__, e,
        )
        return Decision(action=ACTION_SKIP, reason="gate_error")


def _no_cause_card_expired(
    scope: str, state: Dict[str, Any], last_gen: Optional[datetime], now: datetime,
) -> bool:
    """The stored card is a "no news explains the move yet" one from an earlier ET day.

    The feed hides it from that midnight on (`news_insight_service.move_card_current`), so
    "unchanged inputs" would leave the scope with no card and nothing on its way. A coin's
    stays current for 24 hours across midnight, so coins keep the ordinary rule."""
    tag = parse_move_tag(state.get("last_trigger_reason"))
    if tag is None or tag.kind != KIND_NONE or last_gen is None:
        return False
    if detect_asset_class(scope) == "crypto":
        return False
    today = now.astimezone(ET).date()
    if last_gen.astimezone(ET).date() >= today:
        return False
    failed_at = _parse_ts(state.get("last_failure_at"))
    if failed_at is None or failed_at.astimezone(ET).date() < today:
        return True
    # One try per ET day: the same stories refused once are refused again, and a retry every
    # cooldown would spend the day's attempts before real news lands. An outage judged
    # nothing, so it alone buys a second try (failures = attempts minus successes).
    if not failure_unjudged(state.get("last_error")):
        return False
    same_day = str(state.get("regen_day") or "") == today.isoformat()
    attempts = int(state.get("attempts_today") or 0) if same_day else 0
    successes = int(state.get("regen_count_today") or 0) if same_day else 0
    return attempts - successes < AGED_NO_CAUSE_TRIES


def _decide_inner(
    *,
    scope: str,
    corpus: Sequence[Dict[str, Any]],
    quote: Optional[Dict[str, Any]],
    state: Optional[Dict[str, Any]],
    market_change_percent: Any,
    close_cycle_start: datetime,
    now: datetime,
    model: str,
    market_active: bool,
    is_market_scope: bool,
    sigma_daily: Optional[float] = None,
    session_phase: str = SESSION_REGULAR,
    earnings_window: bool = False,
    report_day: bool = False,
    earnings_pending_today: bool = False,
    earnings_reported_at: Optional[datetime] = None,
    jumping: bool = False,
    web_refreshed_at: Optional[datetime] = None,
    web_result_count: int = 0,
    web_only_ok: bool = False,
    held_move: Optional[MoveTag] = None,
    fresh_news_at: Optional[datetime] = None,
    move_search_exhausted: bool = False,
    index_against_held: bool = False,
) -> Decision:
    state = state or {}
    # A ticker-only concept: the market scope has no earnings date, never jumps and
    # never holds a move card.
    if is_market_scope:
        report_day = earnings_pending_today = False
        earnings_reported_at = None
        jumping = False
        web_refreshed_at = None
        web_only_ok = False
        held_move = None
    held = _valid_held(held_move)

    # The jump's kept web pages: when this process last found a NEW set, and how many.
    # Read BEFORE step 0, because a page set is what lets an empty corpus continue.
    web_at = _parse_ts(web_refreshed_at)
    web_count = int(finite(web_result_count) or 0)

    # ── 0. Empty corpus: never hand Gemini nothing ──
    # With no articles the model has no grounding and will confabulate a
    # plausible-sounding market summary. Silence beats a fabricated card.
    # The one exception (2026-11-12, JOBY): a LIVE equity jumper the caller vouches for
    # (`web_only_ok` — strictly True, never a truthy stand-in) that holds a kept page set.
    # Its card is written from those pages alone and tagged `WEB_ONLY_REASON`.
    web_only = False
    if not corpus:
        if not (
            web_only_ok is True
            and not is_market_scope
            and web_at is not None
            and web_count > 0
        ):
            return Decision(action=ACTION_SKIP, reason="no_corpus")
        web_only = True
        corpus = []

    quote = quote or {}
    change_pct = quote.get("changePercentage")
    # Volatility-relative tier vs the ticker's own σ (a 3% day is Extreme for a
    # utility, Typical for a meme stock); falls back to the fixed band when σ is
    # unavailable (new/low-history ticker, or before the daily precompute ran).
    band = classify_move(
        change_pct,
        sigma_daily,
        market_cap=quote.get("marketCap"),
        is_index=is_market_scope,
    )
    # A held move card reads the LIVE move — its class BEFORE the `last_price_band`
    # fallback below (a stale band must never look like a live move) and its sign, which
    # the fingerprint deliberately drops. Material = at least Notable, or the ≥10% floor.
    live_dir: Optional[str] = None
    moving = False
    if held is not None:
        live_pct = finite(change_pct)
        live_dir = direction_of(live_pct)
        moving = live_dir is not None and (
            canonical_band(band) in _MOVING_CLASSES
            or abs(live_pct) >= JUMP_FLOOR_SESSION_PCT
        )
    if band == BAND_UNKNOWN:
        # An ABSENT price signal must be neutral to the gate, not a change event.
        # The band feeds the fingerprint, so letting `flat -> unknown` through
        # re-keys the digest and reports a byte-identical corpus as
        # "new_articles" — then a second time on the way back to `flat`. A
        # universe-wide quote hiccup would cost ~2 x universe generations.
        band = state.get("last_price_band") or BAND_UNKNOWN

    # Fold the CANONICAL severity bucket (not the raw tier/band label) into the
    # fingerprint so σ availability toggling for an unchanged move does not re-key
    # the digest and bill a byte-identical card. `band` itself stays the raw label
    # for the price-context prompt line, `last_price_band`, and the catalyst gate.
    inputset_id = compute_inputset_id(
        corpus_article_ids(corpus), canonical_band(band), model
    )

    # Results landed after this card was written: the one change the corpus
    # fingerprint cannot see (the prompt's EARNINGS line flips to "reported").
    last_gen = _parse_ts(state.get("last_generated_at"))
    reported_at = earnings_reported_at
    if reported_at is not None and reported_at.tzinfo is None:
        reported_at = reported_at.replace(tzinfo=timezone.utc)
    earnings_trigger = reported_at is not None and (
        last_gen is None or last_gen < reported_at
    )

    # A jump's web search found a NEW set of pages after this card was written: the
    # other change the fingerprint cannot see (the web block is a generation input
    # held in one process, never part of the digest — see `decide`). A web-only card's
    # fingerprint is therefore `compute_inputset_id([], band, model)` above, unchanged.
    web_trigger = web_at is not None and web_count > 0 and (
        last_gen is None or last_gen < web_at
    )

    # A HELD move card (2026-11-27): which breakers apply. Each but the reversal is
    # measured against the EVIDENCE FLOOR — the later of the last success and the last
    # JUDGED failure — so a kept or refused attempt consumes the evidence that bought it
    # (the writer's downgrade refusal is recorded as a failure), while an outage (the
    # sweeper leads its `last_error` with `UNJUDGED_FAILURE_PREFIX`) consumes nothing: its
    # retry waits only for the failure cooldown below. The earnings and web triggers are
    # replaced by their floor-measured breakers, so the short-circuit below and the
    # reason text stay honest for a held card. Without a held card nothing here runs.
    reversal = False
    market_turned = False
    hold_broken = False
    if held is not None:
        judged_failure = (
            None if failure_unjudged(state.get("last_error"))
            else _parse_ts(state.get("last_failure_at"))
        )
        floor = _evidence_floor(last_gen, judged_failure)
        reversal = moving and live_dir != held.direction
        earnings_trigger = reported_at is not None and (floor is None or floor < reported_at)
        web_trigger = (
            moving and web_at is not None and web_count > 0
            and (floor is None or floor < web_at)
        )
        news_break = moving and _fresh_news_breaks(
            fresh_news_at, floor, now, held.kind,
        )
        # A held MARKET card whose S&P 500 has turned the other way (the sweeper's
        # ``index_against_held``, session-stamped SPY only): its "moves with the broader
        # market" sentence no longer holds while the stock still moves. A state, not an
        # event, so no evidence floor: the rewrite in move mode replaces the market card
        # (`insight_move.market_card_lost`), after which no market card is held.
        market_turned = (
            moving and held.kind == KIND_MARKET and index_against_held is True
        )
        hold_broken = (
            reversal or market_turned or earnings_trigger or web_trigger or news_break
        )

    aged_no_cause = not is_market_scope and _no_cause_card_expired(scope, state, last_gen, now)

    # ── 1. Fingerprint short-circuit — the money-saver ──
    # Checked BEFORE every other branch: if the inputs are identical the output
    # is provably identical, so there is nothing to buy at any price. The
    # exceptions are `earnings_trigger` — the inputs the fingerprint covers are
    # identical, but the prompt's EARNINGS line is not — `web_trigger`, whose
    # new pages are an input the fingerprint deliberately does not cover, a held
    # move card's `reversal`, whose sign the fingerprint deliberately drops, and
    # `aged_no_cause` — the stored card is hidden now, so there is no output to keep.
    stale_refresh = False
    if (
        inputset_id == state.get("last_inputset_id")
        and not earnings_trigger
        and not web_trigger
        and not reversal
        and not market_turned
        and not aged_no_cause
    ):
        # Max-staleness floor for the MARKET default tab: if the card is older
        # than MAX_STALENESS_SECONDS, DON'T short-circuit — fall through to the
        # cap/cooldown checks and regenerate so the tab is never stale-looking
        # during a session. Everything else keeps the $0 touch/skip. MARKET only.
        stale_refresh = (
            is_market_scope
            and last_gen is not None
            and (now - last_gen).total_seconds() > MAX_STALENESS_SECONDS
        )
        if not stale_refresh:
            prev_cycle = _parse_ts(state.get("close_cycle"))
            if prev_cycle is None or prev_cycle < close_cycle_start:
                # A new trading day settled. Re-stamp freshness so the card cannot
                # be flagged stale forever — costs $0, no LLM call.
                return Decision(
                    action=ACTION_TOUCH, reason="cycle_touch",
                    inputset_id=inputset_id, price_band=band,
                )
            return Decision(
                action=ACTION_SKIP, reason="fingerprint_unchanged",
                inputset_id=inputset_id, price_band=band,
            )

    # ── 2. Market-wide dislocation: one macro card, not N restatements ──
    if not is_market_scope and mwcb_in_force(market_change_percent):
        return Decision(
            action=ACTION_SKIP, reason="mwcb_market_only",
            inputset_id=inputset_id, price_band=band,
        )

    # ── 3. Per-scope daily cap (successes only) ──
    regen_day = str(state.get("regen_day") or "")
    # The ET trading date, NOT the UTC date. Under EDT the UTC day rolls at
    # 20:00 ET, exactly when the sweeper stops, so the two agreed by luck. Under
    # EST it rolls at 19:00 ET — one hour INSIDE the sweep window — so the
    # previous evening's after-hours generations landed on the same key as the
    # next morning's pre-market and pre-spent its reserve, starving the window
    # this budget exists to protect. An ET-keyed day rolls at ET midnight, far
    # outside 04:00-20:00, and is what "trading day" means anyway.
    # `claim_updates_insight_scope` must use the same key — migration 089.
    today = now.astimezone(ET).date().isoformat()
    same_day = regen_day == today
    successes = int(state.get("regen_count_today") or 0) if same_day else 0
    attempts = int(state.get("attempts_today") or 0) if same_day else 0

    daily_cap = daily_cap_for(
        is_market_scope, earnings_window=earnings_window, report_day=report_day,
        jumping=jumping,
    )
    if successes >= daily_cap:
        return Decision(
            action=ACTION_SKIP, reason="daily_cap",
            inputset_id=inputset_id, price_band=band,
        )
    # Reserve the bulk of the allowance for the regular session. Skipping here
    # is not a loss: the scope re-trips the moment the bell rings, and the
    # articles that drove it are still in the corpus. `reserve_applies` covers
    # pre-market AND the small hours before it on a trading day (the crypto
    # off-hours pass evaluates coins in `closed`), never a weekend or holiday.
    # A before-the-open report that just landed (`earnings_trigger`) is worth one
    # card now rather than at 09:30.
    if (
        not earnings_trigger
        and reserve_applies(now, session_phase)
        and successes >= premarket_cap_for(
            is_market_scope, earnings_window=earnings_window
        )
    ):
        return Decision(
            action=ACTION_SKIP, reason="premarket_reserved",
            inputset_id=inputset_id, price_band=band,
        )
    if attempts >= attempt_cap_for(
        is_market_scope, earnings_window=earnings_window, report_day=report_day,
        jumping=jumping,
    ):
        return Decision(
            action=ACTION_SKIP, reason="attempt_cap",
            inputset_id=inputset_id, price_band=band,
        )
    # Report day, results not in yet: hold the after-close allowance back through
    # the regular session so the card can still change once the report lands.
    # Checked AFTER the attempt cap so the reason that lasts all day is reported.
    if (
        not earnings_trigger
        and earnings_reserve_applies(now, session_phase, earnings_pending_today)
        and successes >= max(1, daily_cap - AFTER_CLOSE_EARNINGS_RESERVE)
    ):
        return Decision(
            action=ACTION_SKIP, reason="earnings_reserved",
            inputset_id=inputset_id, price_band=band,
        )
    # A held move card (2026-11-27) that no breaker moved: a changed fingerprint (fresh
    # ids, a window re-key, a band change) is not a reason to replace it. After the caps,
    # so the reason that lasts all day is still reported; before the cooldowns, which
    # would promise a retry that is not coming.
    if held is not None and not hold_broken:
        waiting = held.kind == KIND_NONE and move_search_exhausted is not True
        return Decision(
            action=ACTION_SKIP,
            reason=REASON_NO_CAUSE_WAITING if waiting else REASON_MOVE_HELD,
            inputset_id=inputset_id, price_band=band,
        )
    # Web-only bounds (2026-11-12). Neither ever gates a decision with articles.
    if web_only:
        # At most `WEB_ONLY_FAILURE_CAP` failures a day go to the web-only path, so a real
        # FMP story that lands later still has attempts for the article path. Failures are
        # read as attempts minus successes: the state row keeps no per-kind counter, so
        # this counts every failure of the day — conservative, it can only stop sooner.
        # The clamp is cosmetic (a negative count is never >= the cap); it only keeps
        # a counter skew (successes > attempts) from reading as a negative number.
        failures = max(0, attempts - successes)
        if failures >= WEB_ONLY_FAILURE_CAP:
            return Decision(
                action=ACTION_SKIP, reason="web_only_failure_cap",
                inputset_id=inputset_id, price_band=band,
            )
        # One try per page set: a failure at or after the set was found means this set
        # has had its turn (the failing attempt held the same pages). A NEW set — a later
        # `web_refreshed_at` — gets one try of its own. For a HELD move card an outage gave
        # the set no turn (the evidence floor above ignores it too); the failure cooldown and
        # `WEB_ONLY_FAILURE_CAP` still bound its retries. Untagged scopes are unchanged.
        failed_at = _parse_ts(state.get("last_failure_at"))
        if held is not None and failure_unjudged(state.get("last_error")):
            failed_at = None
        if failed_at is not None and web_at <= failed_at:
            return Decision(
                action=ACTION_SKIP, reason="web_only_retried",
                inputset_id=inputset_id, price_band=band,
            )

    # ── 3b. The market card's pace, and its after-close reserve ──
    # BEFORE the cooldown: "cooldown" tells the sweeper that a rewrite is minutes away, so the
    # card is left un-stamped and reads "checking for updates". A paced card's next rewrite may
    # be an hour away, and these two reasons are stamped (`_VERIFIED_CURRENT_REASONS`).
    if is_market_scope:
        hold = market_hold_reason(
            now, session_phase, successes=successes, attempts=attempts, last_gen=last_gen,
            band=band, written_band=state.get("last_price_band"),
        )
        if hold is not None:
            return Decision(
                action=ACTION_SKIP, reason=hold,
                inputset_id=inputset_id, price_band=band,
            )

    # ── 4. Cooldown ──
    cooldown = _cooldown_seconds(
        market_active, report_day=report_day, session_phase=session_phase,
    )
    if last_gen is not None:
        elapsed = (now - last_gen).total_seconds()
        # A negative elapsed means clock skew or a future timestamp; treat it as
        # "just generated" and wait, rather than regenerating in a tight loop.
        if elapsed < cooldown:
            return Decision(
                action=ACTION_SKIP, reason="cooldown",
                inputset_id=inputset_id, price_band=band,
            )
    # A generation that FAILED recently waits one cooldown too. Without this a
    # repeatable failure (a card the conclusion guard rejects twice for the same
    # corpus) re-trips every 5-minute cycle and spends the whole failure
    # allowance within the hour, freezing the scope for the day — the very
    # symptom the caps above exist to prevent. Only a failure NEWER than the last
    # success counts. Deliberately not a "verified current" reason: the scope
    # WILL retry within one cooldown.
    last_fail = _parse_ts(state.get("last_failure_at"))
    if (
        last_fail is not None
        and (last_gen is None or last_fail > last_gen)
        and (now - last_fail).total_seconds() < cooldown
    ):
        return Decision(
            action=ACTION_SKIP, reason="failure_cooldown",
            inputset_id=inputset_id, price_band=band,
        )

    # ── 5. Regenerate — describe WHY ──
    prev_band = state.get("last_price_band")
    reasons = []
    if state.get("last_inputset_id") is None:
        reasons.append("cold_start")
    if prev_band and prev_band != band and band != BAND_UNKNOWN:
        pct = finite(change_pct)
        reasons.append(
            f"band {prev_band}->{band}"
            + (f" ({pct:+.2f}%)" if pct is not None else "")
        )
    if stale_refresh:
        # Unchanged inputs, but the MARKET card aged past the staleness floor.
        reasons.append("stale_refresh")
    if earnings_trigger and state.get("last_inputset_id") is not None:
        reasons.append("earnings_reported")
    if reversal:
        # The held card's direction, then the live one: the reason the sweeper's
        # admission reads as urgent. With it, a moved fingerprint is not reported as
        # "new_articles" — the reversal is why this card is rewritten.
        reasons.append(f"reversal {held.direction}->{live_dir}")
    if market_turned and not reversal:
        reasons.append("market_turned")
    if aged_no_cause:
        reasons.append("aged_no_cause")
    # With the web trigger alone (an unchanged corpus), the new pages ARE the
    # reason; "new_articles" would claim a corpus change that did not happen.
    # A web-only card ALWAYS carries `WEB_ONLY_REASON` (cold start and band change
    # included): it is the mark the read side keys on. Never "new_articles (0)".
    fingerprint_moved = inputset_id != state.get("last_inputset_id")
    if web_only:
        reasons.append(WEB_ONLY_REASON)
    elif not reasons and (fingerprint_moved or not web_trigger):
        reasons.append(f"new_articles ({len(corpus)})")
    if web_trigger:
        reasons.append(f"web ({web_count})")
    if jumping and not is_market_scope and successes >= daily_cap - JUMP_RESERVE:
        # Past the ordinary allowance: this card is spent from the jump reserve,
        # so the state row says why a capped-looking scope regenerated.
        reasons.append("jump_reserve")

    return Decision(
        action=ACTION_GENERATE,
        reason=" + ".join(reasons),
        inputset_id=inputset_id,
        price_band=band,
        score=move_score(band, change_pct),
    )


__all__ = [
    "PROMPT_VERSION",
    "PER_SCOPE_DAILY_CAP",
    "PER_SCOPE_DAILY_CAP_MARKET",
    "PER_SCOPE_ATTEMPT_CAP",
    "PER_SCOPE_FAILURE_ALLOWANCE",
    "AFTER_CLOSE_EARNINGS_RESERVE",
    "REPORT_DAY_AFTERHOURS_COOLDOWN_SECONDS",
    "AFTER_CLOSE_MARKET_RESERVE",
    "REASON_MARKET_PACED",
    "REASON_AFTER_CLOSE_RESERVED",
    "MARKET_DAY_END_HOUR_ET",
    "market_hold_reason",
    "JUMP_RESERVE",
    "JUMP_TIERS",
    "JUMP_FLOOR",
    "JUMP_FLOOR_SESSION_PCT",
    "WEB_ONLY_REASON",
    "WEB_ONLY_FAILURE_CAP",
    "REASON_MOVE_HELD",
    "REASON_NO_CAUSE_WAITING",
    "MOVE_HOLD_NEWS_SPACING_SECONDS",
    "MOVE_HOLD_COMPANY_NEWS_SPACING_SECONDS",
    "UNJUDGED_FAILURE_PREFIX",
    "failure_unjudged",
    "MARKET_CONFIRM_INDEX_PCT",
    "MARKET_CONFIRM_MAX_MULTIPLE",
    "MARKET_CONFIRM_BREADTH_MIN",
    "MARKET_CONFIRM_BREADTH_SHARE",
    "market_confirmation",
    "jump_band",
    "mwcb_in_force",
    "daily_cap_for",
    "attempt_cap_for",
    "premarket_cap_for",
    "reserve_applies",
    "earnings_reserve_applies",
    "COOLDOWN_SESSION_SECONDS",
    "COOLDOWN_CLOSED_SECONDS",
    "MAX_STALENESS_SECONDS",
    "ACTION_GENERATE",
    "ACTION_TOUCH",
    "ACTION_SKIP",
    "BAND_FLAT",
    "BAND_NOTABLE",
    "BAND_EXTREME",
    "BAND_UNKNOWN",
    "TIER_TYPICAL",
    "TIER_NOTABLE",
    "TIER_UNUSUAL",
    "TIER_EXTREME",
    "Decision",
    "finite",
    "price_band",
    "volatility_tier",
    "classify_move",
    "canonical_band",
    "move_score",
    "compute_inputset_id",
    "corpus_article_ids",
    "decide",
]
