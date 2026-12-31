"""Plan entitlements — what each tier is allowed, in one place.

This is the app's FIRST tier-based feature gate. Everything monetised before it was
metered in credits (`credit_service`), where the tier only sets the monthly allocation
and the gate itself is a balance check. So there is no existing `require_pro` dependency
to copy, and this module exists to make sure the second gate does not invent its own
vocabulary.

WHY A TABLE AND NOT AN `if tier == "pro"` AT THE CALL SITE
----------------------------------------------------------
The same three failures the notification registry was built to prevent apply here:

  1. **A limit with no upgrade path.** A gate that only answers "allowed / not allowed"
     cannot tell the client WHICH plan lifts it, so the UI has to hardcode a second copy
     of the ladder. `required_tier_for_more_tickers` returns it, so the client renders
     the upsell from the same source that enforced the limit.
  2. **Silent drift between the gate and the paywall.** A number duplicated in an
     endpoint and in a marketing string diverges on the first pricing change.
  3. **Unknown tiers falling open.** `users.tier` is a Postgres enum today, but the
     value also arrives from identity dicts that hardcode `"free"` and, in principle,
     from a newer app version. Anything unrecognised must resolve to the LEAST
     privileged tier, never the most.

PURE DATA + PURE FUNCTIONS. No I/O, no Supabase, no service imports — so it is trivially
unit-testable and safe to import from an endpoint, a service, or a source-scan guard.
"""

from __future__ import annotations

from typing import Iterable, List, Optional

# Tier keys as stored in `public.users.tier` (enum `public.user_tier`) and mirrored by the
# iOS `UserTier` enum. "premium" is displayed as "Max" — see
# `subscription_service.TIER_DISPLAY_NAMES`; this module deals in keys only so it can stay
# free of the catalog's Supabase reads.
TIER_FREE = "free"
TIER_PRO = "pro"
TIER_MAX = "premium"

# Least → most privileged. Drives `required_tier_for_more_tickers`.
TIER_ORDER = (TIER_FREE, TIER_PRO, TIER_MAX)

# Anything not in TIER_ORDER resolves here. Falling open on an unrecognised tier would
# hand the paid surface to every guest and to every degraded identity dict.
DEFAULT_TIER = TIER_FREE

# ── Updates screen: how many ticker chips beside the always-free Market pill ─────────
#
# These are a PACKAGING decision, not a cost recovery one, and the distinction matters
# for anyone retuning them. The Updates AI insight cards are produced by a GLOBAL
# background sweeper over the top-200 most-watched tickers across all users
# (`updates_insight_sweeper._universe`), written to a SHARED cache, and hard-capped at
# `_GLOBAL_DAILY_CAP` generations per day. The read path (`GET /updates/tabs`,
# `/updates/feed`) never calls Gemini, and `/tabs` costs exactly one batch-quote call
# regardless of how many chips it returns. So one user showing 30 chips instead of 1
# costs essentially nothing extra — raising `_MAX_UNIVERSE` or `_GLOBAL_DAILY_CAP` is
# what costs money, and neither is per-user.
#
# Free is deliberately 1 rather than 0: the tab has to demonstrate what it does. Per-
# ticker news itself stays free on every ticker's detail News tab, so what is gated here
# is the aggregated feed and the AI insight card, not the content — which is what keeps
# App Store Guideline 5.1.1(v) reasoning intact (see auth.md §1a).
UPDATES_TICKER_LIMITS = {
    TIER_FREE: 1,
    TIER_PRO: 15,
    TIER_MAX: 30,
}

# ── Home screen: App-Exclusive Signals (the CAYDEX-badged card) ──────────────────────
#
# A FLOOR, not the next-rung ladder `required_tier_for_more_tickers` walks: every paid
# tier sees the same thing, so a free user is always pointed at Pro — the cheapest plan
# that unlocks — rather than at "whatever is one step up".
#
# What is gated is the TICKER, not the card. All three rows stay on screen with their
# icon, title, description and aggregate stat ("3 members disclosed buys"); only the symbol is
# withheld, and the drill-down leaders with it. That keeps the same 5.1.1(v) posture as
# the Updates limit above — the screen still demonstrates what it does. On a ticker's own
# Holders tab the Insider and Institutions data stay free; the CONGRESS segment (and the
# Congress rows in Recent Activities) take the same paid floor — see
# `CONGRESS_HOLDERS_UNLOCKED_TIERS` below. Until 2026-09-17 that tab served every
# congressional trade free while `/signals/{kind}/{ticker}` withheld the same rows.
SIGNALS_UNLOCKED_TIERS = frozenset({TIER_PRO, TIER_MAX})

# ── Whales: how many investors an account may TRACK ──────────────────────────────────
#
# ``None`` means unlimited (Max). A dict lookup that can legitimately return None is why
# this is NOT modelled on UPDATES_TICKER_LIMITS' plain-int table — callers must branch on
# None rather than compare against a sentinel like -1, which reads as a real limit.
#
# Browsing is deliberately NOT limited: all 53 whales stay listed, searchable and openable
# on every tier. What Free gets is one TRACKED whale, and the roster keeps demonstrating
# what tracking would do — the same 5.1.1(v) posture as the two gates above.
WHALE_FOLLOW_LIMITS = {
    TIER_FREE: 1,
    TIER_PRO: 10,
    TIER_MAX: None,
}

# Free's single slot is PRE-ASSIGNED rather than user-chosen, so every free account sees
# the same worked example and the marketing copy can name it. Matched case-insensitively
# against `whales.name`; resolution to a uuid lives in whale_service (this module stays
# I/O-free), which is why changing the free whale is a one-line edit with no migration.
FREE_TIER_WHALE_NAME = "Bill Gates"

# ── Whales: which profile sections are paid ──────────────────────────────────────────
#
# Same floor as signals, and deliberately the same frozenset so the two cannot drift into
# "Pro unlocks signals but only Max unlocks whales".
#
# FREE keeps: header, bio, risk badge, portfolio stats, and Sector Exposure — enough to
# judge an investor and to see the shape of their book.
# PAID:       13F picks (holdings + behaviour summary), Recent Trades (trade groups and
#             their drill-down), and the AI Sentiment Summary — the position-level detail.
WHALE_DETAIL_UNLOCKED_TIERS = SIGNALS_UNLOCKED_TIERS

# ── Congress trades are paid: the Holders tab's segment and the Tracking cards ───────
#
# Product decision (2026-09-17): "Congress is for the paid plan only (Pro and Max)".
# Deliberately the SAME frozenset as signals and whale detail, so the paid surfaces
# that show congressional trades cannot drift apart. Insider and Institutions on the
# same card stay free on every tier. Gated by `congress_holders_unlocked`: the Holders
# tab's Congress segment (`holders_service.get_holders_for_tier`; the chat ownership
# tool applies the same `redact_congress`) and the Tracking tab's "Whales Bought /
# Sold" cards, whose Congress items `GET /tracking/assets` withholds per request
# (`tracking_congress_gate`; ENT-1, 2026-12-21: they reached Free accounts with the
# member's name and range). The 13F items on those cards stay free. Also the AI report's
# Hidden Market Signals Congress block and the report chat grounded on it (owner
# 2026-12-21, "Gate it like Holders"): `report_congress_gate` withholds it per request on
# `GET /stocks/{ticker}/report`, `GET /research/reports/{id}/ticker-report`, the report PDF
# and the report chat's grounding; short selling on the same card stays free.
CONGRESS_HOLDERS_UNLOCKED_TIERS = SIGNALS_UNLOCKED_TIERS

# ── Analysis tab: the Caydex Fair Value Estimate is paid ─────────────────────────────
#
# Owner decision (2026-10-25): "for Analysis tab, lock caydex fair value estimate for free
# accounts, it should show for Pro and Max only." Enforced SERVER-side, like the Congress
# segment above: `GET /stocks/{ticker}/overview` withholds the estimate from a locked caller
# and raises `caydex_estimate_locked` (`valuation_snapshot_service.redact_caydex_estimate`),
# and the app draws its existing lock card over the slot.
#
# GATED: the estimate (range + point value) on the Analysis tab's Valuation card — and ONLY
# where an actual estimate exists (status "ok"). Owner, 2026-10-25: "Lock only real estimates
# (Recommended)": on a stock the model refuses, a free account sees "Not modelled" + the
# reason (and "temporarily unavailable" when it is), exactly as Pro does, so upgrading from
# the lock always reveals a number.
# FREE keeps: the valuation meter, the multiples and the peer comparisons on that card.
# NOT gated (owner, 2026-10-25: "Leave reports as is (Recommended)"): AI research reports —
# free to open from the shared cache, otherwise 20 credits — and Cay AI chat both still carry
# the estimate on every tier. A free account can therefore read the estimate in a cached
# report at no cost; known and accepted.
#
# DCF HARD RULE 1 still holds: the value is computed ONCE per (ticker, date, model) for
# everyone; this gate only decides who is SHOWN it, never what is computed.
#
# Same floor as the other paid surfaces, and deliberately the same frozenset so they cannot
# drift into "Pro unlocks one, Max another".
CAYDEX_FAIR_VALUE_UNLOCKED_TIERS = SIGNALS_UNLOCKED_TIERS

# ── Home: Trillion-Dollar Club Bets — the detail's depth is paid ─────────────────────
#
# Owner decision D3 (2026-09-24): cards are free, depth is Pro. FREE keeps every card, a
# company's top 3 holdings, the latest quarter's CHANGED rows and every stake (hand-kept, or
# found automatically from SEC filings).
# PAID adds the full holdings list and the earlier quarters — the same line the whale
# profile draws, and deliberately the same frozenset so the two 13F surfaces cannot drift.
# Applied by `trillion_club_service.redact_trillion_club_detail`, per request.
TRILLION_CLUB_DETAIL_UNLOCKED_TIERS = SIGNALS_UNLOCKED_TIERS

# ── Home: Emerging Frontiers themes — the full company list is paid ──────────────────
#
# Owner request (TestFlight 1.0 (11), 2026-10-04): "For Free tier, show the top 5 only.
# Blur the rest, clickable to upgrade to Pro/Max to see all." FREE keeps every theme card
# and, on the detail, the hero, the performance chart and the theme's first
# THEME_FREE_COMPANY_LIMIT companies in the list's own order (largest market cap first);
# "Why it's moving" reaches Free as written only when it names no withheld company
# (`theme_detail_redaction._prose_is_safe`, fail closed). PAID adds the rest of the list.
# Same floor as the other paid surfaces, and deliberately the same frozenset so they cannot
# drift into "Pro unlocks one, Max another".
#
# Applied per request by `theme_detail_redaction.redact_theme_detail`, on a COPY of the
# shared cached detail. iOS draws one blurred stand-in per withheld company from the COUNT
# it is sent; a locked caller never receives the withheld companies themselves.
THEME_COMPANIES_UNLOCKED_TIERS = SIGNALS_UNLOCKED_TIERS

# A QUANTITY, like UPDATES_TICKER_LIMITS: the paywall row states it (`plan_features`) and
# `PlanFeature.bundled` mirrors it on iOS, pinned by tests/test_paywall_copy_guards.py.
THEME_FREE_COMPANY_LIMIT = 5

# The first app version that can DRAW the locked theme list (blurred rows + the upgrade
# prompt). Build 1.0 has neither, so a caller saying it is older keeps the FULL list
# (`home.get_theme_detail`) and is not shown the paywall row that states the limit
# (`billing.get_plans`). One constant so both sunset together; SUNSET once most users run
# 1.1 — a free caller could send "X-App-Version: 1.0" by hand (decided 2026-10-05).
# The release after 1.0 is named "1.01" (owner, 2026-10-08): Apple and `parse_app_version` both read
# it as (1, 1, 0), so it is gated in. tests/test_app_version_release_parity.py pins that the version
# the app ships passes this gate (a "1.0.x" name would silently read as build 1.0).
THEME_LOCK_MIN_APP_VERSION = (1, 1, 0)

# ── Wiser (Learn): read free, listen with Pro — EXCEPT the Investor Journey ──────────
#
# TEXT is free on every tier — all 27 Journey lessons, 13 Money Moves articles and 10
# books stay fully readable, and so does progress tracking. What is paid is the produced
# NARRATION and the read-along highlighting it drives — for MONEY MOVES and BOOKS only.
#
# The line is drawn here for three reasons that all point the same way:
#   • Cost. Serving Learn is ~2 cached Supabase selects an hour for the entire user base;
#     the ONLY recurring cost is Storage egress, and narration is 100% of it. The gate
#     lands exactly on the spend.
#   • Category. Every comparable investing app gives education away (Investopedia,
#     Robinhood Learn, Stash); Morningstar and Seeking Alpha charge for ANALYSIS, which
#     this app already meters in credits. Meanwhile the book library is structurally a
#     Blinkist product, and Blinkist's free tier is text with no audio.
#   • 5.1.1(v). Keeping every word readable keeps the "not associated specifically to the
#     user" posture the auth rules rely on (auth.md §1a).
#
# Same floor as the other two gates, and deliberately the same frozenset so they cannot
# drift into "Pro unlocks signals but only Max unlocks narration".
LEARN_AUDIO_UNLOCKED_TIERS = SIGNALS_UNLOCKED_TIERS

# ── The Investor Journey is the deliberate exception: narration free on every tier ────
#
# 207 of the 230 clips are Journey. Freeing them inverts the Cost bullet above, and that
# is accepted on purpose: the Journey is the top of the funnel — the thing a stranger
# opens first — and a lesson that reads itself aloud is the product demo. The paid floor
# is RETAINED on Money Moves and the book library, where the same egress argument still
# holds and where the Blinkist comparison actually bites.
#
# Deliberately a real table over a real set rather than `return True`:
#   • it composes with `normalize_tier`, which folds garbage to "free" — and "free" is IN
#     this set, so this gate FAILS OPEN. That is the exact inversion of every other gate
#     in this module, and it is intentional: an unrecognised tier should hear the lesson,
#     not be refused. Do not "fix" it by reaching for LEARN_AUDIO_UNLOCKED_TIERS.
#   • re-gating the Journey later is a one-line edit here, not a route rewrite.
#
# NOT aliased to SIGNALS_UNLOCKED_TIERS — the divergence is the point, and
# tests/test_learn_audio_entitlement.py pins that these two are NOT the same object.
JOURNEY_AUDIO_UNLOCKED_TIERS = frozenset(TIER_ORDER)

# ── The weekly AI portfolio digest: Pro and Max only ────────────────────────────────
#
# Owner decision 2026-12-10: "Pro/Max only". A Free account gets a 200 `status: "locked"`
# with `required_tier` (no credits are charged on any tier — the weekly caps bound the
# cost instead). Applied by `GET`/`POST /portfolios/{id}/digest` before any read. The
# feature itself is built switched OFF (`PORTFOLIO_DIGEST_ENABLED`) until counsel approves.
#
# Same floor as the other paid surfaces, and deliberately the same frozenset so they
# cannot drift into "Pro unlocks one, Max another".
PORTFOLIO_DIGEST_UNLOCKED_TIERS = SIGNALS_UNLOCKED_TIERS

# The first app version that can DRAW the digest card. The shipped MARKETING_VERSION is 1.04
# (2026-12-10) and has no digest card; the card ships in the NEXT version, 1.05. Below this,
# `billing.get_plans` withholds the digest's paywall row (a per-request copy), so an app
# that cannot show the digest is never sold it. FAIL CLOSED (`client_is_at_least`): no
# `X-App-Version`, an unparseable one or an over-long one gets no row — unlike the theme
# gate above, which fails open, because withholding a row a newer client could show
# costs nothing, while selling a feature the caller cannot open is false copy.
# ⚠️ Owner check: the iOS digest card must ship in exactly this version (or this constant
# moves with it). A card shipped in 1.04 would only miss its paywall row; a constant
# lowered to 1.04 would sell the digest on a 1.04 build that has no card.
PORTFOLIO_DIGEST_MIN_APP_VERSION = "1.05"


def normalize_tier(tier: Optional[str]) -> str:
    """Pure: map any incoming tier value onto a known key, defaulting to the least privileged."""
    if not isinstance(tier, str):
        return DEFAULT_TIER
    key = tier.strip().lower()
    # Against TIER_ORDER, not one gate's limit table — there is more than one gate now,
    # and normalisation must not depend on which of them happens to list every tier.
    return key if key in TIER_ORDER else DEFAULT_TIER


def updates_ticker_limit(tier: Optional[str]) -> int:
    """Pure: how many watchlist chips this tier may see on the Updates screen."""
    return UPDATES_TICKER_LIMITS[normalize_tier(tier)]


def required_tier_for_more_tickers(tier: Optional[str]) -> Optional[str]:
    """Pure: the next tier up, or None when already on the most privileged one.

    Returned to the client so the upsell chip names the same plan the server enforced,
    instead of the view hardcoding a second copy of the ladder.
    """
    current = normalize_tier(tier)
    index = TIER_ORDER.index(current)
    if index + 1 >= len(TIER_ORDER):
        return None
    return TIER_ORDER[index + 1]


def signals_unlocked(tier: Optional[str]) -> bool:
    """Pure: may this tier see the App-Exclusive Signals tickers?

    False for Free, for guests (whose identity dict hardcodes ``"free"``), and for any
    unrecognised value — `normalize_tier` guarantees the unknown case degrades to the
    least privileged tier rather than falling open on the paid surface.
    """
    return normalize_tier(tier) in SIGNALS_UNLOCKED_TIERS


def required_tier_for_signals(tier: Optional[str]) -> Optional[str]:
    """Pure: the plan that unlocks the signals tickers, or None when already unlocked.

    Always Pro for a locked caller — see SIGNALS_UNLOCKED_TIERS on why this is a floor
    and not a ladder walk. Returned on the wire so the paywall names the same plan the
    server enforced.
    """
    return None if signals_unlocked(tier) else TIER_PRO


def whale_follow_limit(tier: Optional[str]) -> Optional[int]:
    """Pure: how many whales this tier may track. ``None`` means unlimited.

    Callers MUST branch on None rather than comparing it — ``count >= None`` raises, and a
    sentinel int would eventually be enforced as a real cap on the tier that has none.
    """
    return WHALE_FOLLOW_LIMITS[normalize_tier(tier)]


def whale_detail_unlocked(tier: Optional[str]) -> bool:
    """Pure: may this tier see a whale's holdings, trade groups and sentiment summary?

    False for Free, for guests (whose identity dict hardcodes ``"free"``), and for anything
    unrecognised — the unknown case must fall CLOSED onto the paid surface.
    """
    return normalize_tier(tier) in WHALE_DETAIL_UNLOCKED_TIERS


def required_tier_for_whales(tier: Optional[str]) -> Optional[str]:
    """Pure: the plan that unlocks whale detail + more follows, or None if already unlocked.

    A floor (always Pro), not a ladder walk: Pro already unlocks every gated section, so
    walking one rung would upsell Max to a Pro user who is not locked out of anything.
    """
    return None if whale_detail_unlocked(tier) else TIER_PRO


def congress_holders_unlocked(tier: Optional[str]) -> bool:
    """Pure: may this tier see the Congress segment of a ticker's Holders tab?

    False for Free, for guests (identity dict hardcodes ``"free"``), and for anything
    unrecognised — the unknown case must fall CLOSED onto the paid surface.
    """
    return normalize_tier(tier) in CONGRESS_HOLDERS_UNLOCKED_TIERS


def required_tier_for_congress_holders(tier: Optional[str]) -> Optional[str]:
    """Pure: the plan that unlocks the Congress segment, or None if already unlocked."""
    return None if congress_holders_unlocked(tier) else TIER_PRO


def caydex_fair_value_unlocked(tier: Optional[str]) -> bool:
    """Pure: may this tier see the Caydex Fair Value Estimate on the Analysis tab?

    False for Free, for guests (identity dict hardcodes ``"free"``), and for anything
    unrecognised — the unknown case must fall CLOSED onto the paid surface.
    """
    return normalize_tier(tier) in CAYDEX_FAIR_VALUE_UNLOCKED_TIERS


def required_tier_for_caydex_fair_value(tier: Optional[str]) -> Optional[str]:
    """Pure: the plan that unlocks the estimate, or None if already unlocked (a floor)."""
    return None if caydex_fair_value_unlocked(tier) else TIER_PRO


def trillion_club_detail_unlocked(tier: Optional[str]) -> bool:
    """Pure: may this tier see a Trillion-Dollar Club company's full holdings and history?

    False for Free, for guests (identity dict hardcodes ``"free"``), and for anything
    unrecognised — the unknown case must fall CLOSED onto the paid surface.
    """
    return normalize_tier(tier) in TRILLION_CLUB_DETAIL_UNLOCKED_TIERS


def required_tier_for_trillion_club_detail(tier: Optional[str]) -> Optional[str]:
    """Pure: the plan that unlocks the full detail, or None if already unlocked (a floor)."""
    return None if trillion_club_detail_unlocked(tier) else TIER_PRO


def theme_companies_unlocked(tier: Optional[str]) -> bool:
    """Pure: may this tier see every company in an Emerging Frontiers theme?

    False for Free, for guests (identity dict hardcodes ``"free"``), and for anything
    unrecognised — the unknown case must fall CLOSED onto the paid surface.
    """
    return normalize_tier(tier) in THEME_COMPANIES_UNLOCKED_TIERS


def theme_company_limit(tier: Optional[str]) -> Optional[int]:
    """Pure: how many of a theme's companies this tier is sent. ``None`` means all of them.

    Callers MUST branch on None rather than compare it (same contract as
    ``whale_follow_limit``): a sentinel int would eventually be enforced as a real cap.
    """
    return None if theme_companies_unlocked(tier) else THEME_FREE_COMPANY_LIMIT


def required_tier_for_theme_companies(tier: Optional[str]) -> Optional[str]:
    """Pure: the plan that shows the whole list, or None if already unlocked (a floor)."""
    return None if theme_companies_unlocked(tier) else TIER_PRO


def learn_audio_unlocked(tier: Optional[str]) -> bool:
    """Pure: may this tier hear MONEY MOVES / BOOK narration?

    False for Free, for guests (whose identity dict hardcodes ``"free"``), and for anything
    unrecognised — the unknown case must fall CLOSED onto the paid surface. Note this gates
    AUDIO only; the text of every lesson, article and book core is free at any tier.

    ⚠️ This does NOT cover the Investor Journey — that narration is free on every tier.
    Use ``journey_audio_unlocked`` there, which fails OPEN.
    """
    return normalize_tier(tier) in LEARN_AUDIO_UNLOCKED_TIERS


def journey_audio_unlocked(tier: Optional[str]) -> bool:
    """Pure: may this tier hear Investor Journey narration? Always yes.

    True for every tier including Free, for guests, and for anything unrecognised —
    ``normalize_tier`` folds garbage to "free", which is in the set, so this FAILS OPEN by
    construction. That inversion is deliberate; see JOURNEY_AUDIO_UNLOCKED_TIERS.

    Kept as a function rather than inlined so the Journey route reads like the other two
    and so re-gating is a single edit to the frozenset.
    """
    return normalize_tier(tier) in JOURNEY_AUDIO_UNLOCKED_TIERS


def portfolio_digest_unlocked(tier: Optional[str]) -> bool:
    """Pure: may this tier generate and read the weekly AI portfolio digest?

    False for Free, for guests (identity dict hardcodes ``"free"``), and for anything
    unrecognised — the unknown case must fall CLOSED onto the paid surface.
    """
    return normalize_tier(tier) in PORTFOLIO_DIGEST_UNLOCKED_TIERS


def required_tier_for_portfolio_digest(tier: Optional[str]) -> Optional[str]:
    """Pure: the plan that unlocks the digest, or None if already unlocked (a floor)."""
    return None if portfolio_digest_unlocked(tier) else TIER_PRO


def required_tier_for_learn_audio(tier: Optional[str]) -> Optional[str]:
    """Pure: the plan that unlocks narration, or None if already unlocked.

    A floor (always Pro), not a ladder walk — Pro already unlocks all of it.
    """
    return None if learn_audio_unlocked(tier) else TIER_PRO


def is_free_tier_whale(name: Optional[str]) -> bool:
    """Pure: is this the one whale a Free account may track?

    Case- and whitespace-insensitive because the comparison is against a display name that
    reaches us from a JSON registry and a Postgres column, not an id.
    """
    if not isinstance(name, str):
        return False
    return name.strip().casefold() == FREE_TIER_WHALE_NAME.casefold()


def covered_whale_follows(
    whale_ids: Iterable[str], tier: Optional[str], free_whale_id: Optional[str]
) -> List[str]:
    """Pure: which of an account's follows its plan covers, ids as strings.

    The rule of the Whales activity feed (`whale_service._build_activity_feed`): nothing is
    hidden until the count EXCEEDS the limit; then Free keeps the free whale alone and Pro a
    deterministic id-sorted prefix. A follow left out is kept in the table and comes back on
    upgrade. Pushes use it too (owner, 2026-12-19: "Stop those alerts"), so a phone is never
    told about an investor the app hides; `tests/test_whale_push_plan_limit.py` pins the two.
    """
    ids = list(dict.fromkeys(str(w) for w in whale_ids or [] if w))
    limit = whale_follow_limit(tier)
    if limit is None or len(ids) <= limit:
        return ids
    if normalize_tier(tier) == TIER_FREE:
        return [w for w in ids if free_whale_id and w == str(free_whale_id)]
    return sorted(ids)[:limit]


def select_visible_tickers(tickers: Iterable[str], limit: int) -> List[str]:
    """Pure: the first ``limit`` tickers in case-insensitive alphabetical order.

    Alphabetical rather than "the user's own group order" so the choice is DETERMINISTIC
    and explainable in one sentence: given BDU, DIF, BDX a one-chip plan shows BDU. Group
    order is user-mutable and would make the visible chip change for reasons the user did
    not connect to their plan.

    The trade-off to know about: adding a ticker that sorts earlier swaps which chip a
    Free user sees. That is the price of determinism, and it is why the rule is stated in
    the UI copy rather than left implicit.

    Blank/whitespace-only entries are dropped and duplicates collapse case-insensitively,
    so a limit of N always yields at most N DISTINCT chips. Returns [] for a non-positive
    limit rather than raising — an unknown tier must degrade, not 500 the tab bar.
    """
    if limit <= 0:
        return []

    seen: set[str] = set()
    cleaned: List[str] = []
    for raw in tickers or []:
        if not isinstance(raw, str):
            continue
        ticker = raw.strip()
        if not ticker:
            continue
        key = ticker.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(ticker)

    # Secondary key on the raw string so two spellings that casefold identically (already
    # deduped above, but a Unicode fold can still tie two distinct strings) order stably
    # instead of depending on Python's sort landing.
    cleaned.sort(key=lambda t: (t.casefold(), t))
    return cleaned[:limit]
