"""Price alerts — storage, CRUD and the 60-second evaluation loop.

The decision math lives in `price_alert_engine` (pure, exhaustively tested). This module
is the I/O half: which tickers to quote, which rules to load, and what to write back.

WHY A SEPARATE LOOP RATHER THAN FOLDING INTO THE UPDATES SWEEPER
----------------------------------------------------------------
The sweeper already pulls batch quotes every five minutes, so reusing it looks free.
Three reasons it is not:

  1. Its universe is `get_top_watchlist_tickers` capped at 200. An alerted ticker is
     frequently outside that — alerts skew toward the specific names a user is waiting
     on, not the popular ones — so the rule would simply never be evaluated.
  2. Five minutes is a poor latency for a threshold the user typed in themselves. This
     is the one notification with genuine time pressure, which is also why it is the one
     kind that ships `time-sensitive` and skips quiet hours.
  3. The sweeper's 150-second startup stagger and jitter are tuned for its own Gemini
     budget. Coupling the two makes both harder to reason about.

Cost is one `batch-quote` call per cycle over the DISTINCT alerted tickers, which is a
short list. `PRICE_ALERT_INTERVAL_SECONDS` is the single knob. A ticker that is a CONFIRMED
delisting (`listing_status_service.peek_delisted`) is left out of that call and its rules are
PAUSED — skipped with no state write, nothing deleted — until it trades again (Phase 2,
owner 2026-11-13); the alert list says so per row (`paused_reason`).

NO CROSS-INSTANCE CLAIM, deliberately. Two instances both evaluating is harmless: the
dedup key in `notification_events` is the lock, so the second instance's claim conflicts
and nothing is sent twice. The state writes (`last_price`, `armed`) are last-writer-wins
over near-identical values read microseconds apart.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.utils.postgrest_paging import fetch_all_rows
from app.config import settings
from app.database import get_supabase
from app.integrations.fmp import get_fmp_client
from app.integrations.fmp_entitlements import is_blocked_symbol
from app.services.notification_kinds import (
    KIND_PRICE_ALERT,
    KIND_PRICE_ALERT_SPLIT,
    ticker_route,
)
from app.services.price_alert_engine import (
    KIND_ABOVE,
    KIND_BELOW,
    KIND_PERCENT,
    VALID_KINDS,
    VALID_REPEAT_MODES,
    AlertDecision,
    evaluate_alert,
    finite_percent,
    finite_price,
)
from app.services.price_alert_splits import (
    HOLD,
    SAME_DAY,
    SMALL_READ_SECONDS,
    SPLIT,
    Verdict,
    convert_price,
    could_be_a_split,
    created_on,
    judge,
    moved_enough,
    read_bars,
    read_on,
    small_split,
    split_title,
    without_series,
)
from app.services.push_dispatch_service import (
    OUTCOME_CAP_REACHED,
    OUTCOME_CLAIMED,
    OUTCOME_DUPLICATE,
    OUTCOME_PREFERENCE_OFF,
    OUTCOME_SENT,
)
from app.services.push_dispatch_service import TABLE as NOTIFICATION_LEDGER
from app.services.push_dispatch_service import get_push_dispatch_service, trading_date_et
from app.utils.market_hours import session_phase, session_trading_date
from app.services.asset_class import uses_coingecko_price
from app.services.listing_status_service import get_delisted_many, peek_delisted
from app.services.price_service import price_source, session_change_percent

logger = logging.getLogger(__name__)

TABLE = "price_alerts"

# Bound on the tickers quoted per ONE cycle. Past it the universe is evaluated in a
# ROTATING window (a different slice every cycle), never a fixed prefix: the old
# `tickers[:MAX_UNIVERSE]` over an id-ordered read dropped the same newest tickers every
# minute, forever — the "silently never evaluated" defect the paged read fixed, one layer
# up. The round-the-clock (crypto) filter is applied BEFORE the cap for the same reason.
MAX_UNIVERSE = 500

# Bound on rules loaded per cycle.
MAX_RULES = 5_000

# How long a single-symbol quote asked for by the split check is kept.
_SINGLE_QUOTE_SECONDS = 600.0

# Dispatcher outcomes that mean "the user was deliberately not told": the only ones that
# may advance a fired rule's baseline without recording a trigger.
_SUPPRESSED_OUTCOMES = frozenset({OUTCOME_PREFERENCE_OFF, OUTCOME_CAP_REACHED})
# Outcomes with a ledger row behind them: the alert is in the inbox, so the fire is spent.
_CLAIMED_OUTCOMES = frozenset({OUTCOME_SENT, OUTCOME_CLAIMED, OUTCOME_DUPLICATE})


def format_alert_price(price: float) -> str:
    """"$1,234.50" from $1 up; below it up to 6 significant digits, never fewer than two
    decimals and never scientific ("$0.50", "$0.0042", "$0.00002").

    Two fixed decimals announced a SHIB alert as "above $0.00". Mirrored by iOS
    `PriceAlertDTO.thresholdLabel`, so the push and the rule's row name one number.
    """
    if not 0 < price < 1:
        return f"${price:,.2f}"
    places = min(max(5 - math.floor(math.log10(price)), 2), 18)
    whole, _, decimals = f"{price:.{places}f}".partition(".")
    return f"${whole}.{decimals.rstrip('0').ljust(2, '0')}"


def _format_move(move: float, threshold: float) -> str:
    """The move's size to one decimal, with more only where rounding would print a figure
    below the threshold it just passed."""
    size = abs(move)
    for places in (1, 2, 3):
        text = f"{size:.{places}f}"
        if float(text) >= threshold:
            return text
    return f"{size:g}"


def _trigger_count(rule: dict) -> int:
    """The rule's claimed-fire count as a non-negative int (0 for a missing/garbage value).

    ONE reader for both the one-shot dedup key and the `+1` the state write records, so
    the two can never disagree about which arming a fire belongs to.
    """
    try:
        return max(0, int(rule.get("trigger_count") or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


class PriceAlertLimitReached(Exception):
    """The user is at their alert quota."""


class PriceAlertInvalid(Exception):
    """The submitted rule is not usable."""


class PriceAlertUnavailable(Exception):
    """Storage could not be read or written.

    Raised rather than returning empty, for the same reason the settings and inbox
    services do: "you have no alerts" and "we could not read your alerts" look identical
    in the UI, and the second silently rendered as the first is a failure nobody reports.
    """


class PriceAlertService:
    def __init__(self) -> None:
        self.supabase = get_supabase()

    # ── CRUD ─────────────────────────────────────────────────────────

    def list_for_user(self, user_id: str, ticker: Optional[str] = None) -> List[dict]:
        """EVERY active rule, then the newest switched-off ones, each newest first.

        Only the off rows are bounded. Bounding the mix by date alone dropped an older
        active rule out of the app while it kept sending pushes nobody could turn off.
        """
        try:
            query = (
                self.supabase.table(TABLE)
                .select("*")
                .eq("user_id", user_id)
                .order("is_active", desc=True)
                .order("created_at", desc=True)
                .limit(1000)
            )
            if ticker:
                query = query.eq("ticker", ticker.upper())
            rows = query.execute().data or []
            active = [r for r in rows if r.get("is_active")]
            off = [r for r in rows if not r.get("is_active")]
            return active + off[:settings.PRICE_ALERT_MAX_PER_USER * 2]
        except Exception as e:
            logger.error(
                "price alerts: list failed for user=%s (%s: %s)",
                user_id, type(e).__name__, e, exc_info=True,
            )
            raise PriceAlertUnavailable(str(e)) from e

    def _count_for_user(self, user_id: str, ticker: Optional[str] = None) -> int:
        query = (
            self.supabase.table(TABLE)
            .select("id")
            .eq("user_id", user_id)
            .eq("is_active", True)
            .limit(settings.PRICE_ALERT_MAX_PER_USER + 5)
        )
        if ticker:
            query = query.eq("ticker", ticker.upper())
        return len(query.execute().data or [])

    def get_for_user(self, user_id: str, alert_id: str) -> Optional[dict]:
        """One rule, or None when the id is not this user's. Scoped like `update`."""
        try:
            rows = (
                self.supabase.table(TABLE)
                .select("*")
                .eq("id", alert_id)
                .eq("user_id", user_id)
                .limit(1)
                .execute()
                .data
                or []
            )
            return rows[0] if rows else None
        except Exception as e:
            logger.error(
                "price alerts: read failed for user=%s id=%s (%s: %s)",
                user_id, alert_id, type(e).__name__, e, exc_info=True,
            )
            raise PriceAlertUnavailable(str(e)) from e

    def _require_activatable(self, user_id: str, symbol: str) -> None:
        """Refuse a rule that could never fire, or one past the caps on ACTIVE rules.

        One gate for both ways a rule becomes active (create and re-enable), so switching
        fired rules back on cannot walk past a limit the create door enforces.
        """
        # Indexes, commodity codes and FX pairs: outside the FMP licence, and CoinGecko
        # has no price for them either, so every cycle would hold with `no_price`.
        if is_blocked_symbol(symbol) and not uses_coingecko_price(symbol):
            logger.info(
                "price alerts: refused for user=%s: no live price source for %s",
                user_id, symbol,
            )
            raise PriceAlertInvalid(
                f"Price alerts aren't available for {symbol}. "
                "We don't have a live price to watch for it."
            )
        try:
            if self._count_for_user(user_id) >= settings.PRICE_ALERT_MAX_PER_USER:
                raise PriceAlertLimitReached(
                    f"You can track up to {settings.PRICE_ALERT_MAX_PER_USER} price alerts."
                )
            if self._count_for_user(user_id, symbol) >= settings.PRICE_ALERT_MAX_PER_TICKER_PER_USER:
                raise PriceAlertLimitReached(
                    f"You can track up to {settings.PRICE_ALERT_MAX_PER_TICKER_PER_USER} "
                    f"alerts per ticker."
                )
        except PriceAlertLimitReached:
            raise
        except Exception as e:
            logger.error(
                "price alerts: quota check failed for user=%s (%s: %s)",
                user_id, type(e).__name__, e, exc_info=True,
            )
            raise PriceAlertUnavailable(str(e)) from e

    def create(
        self,
        user_id: str,
        *,
        ticker: str,
        kind: str,
        threshold: Any,
        asset_type: str = "stock",
        repeat_mode: str = "once",
        note: Optional[str] = None,
        seed_price: Optional[float] = None,
    ) -> dict:
        """Create one rule.

        `seed_price` is the live quote at creation time and it is LOAD-BEARING, not a
        nicety. With `last_price` NULL the engine seeds on the first evaluation and stays
        silent — correct, but it means an alert created at "above $250" on a stock
        already at $260 sits inert until the price dips below $250 and comes back. Seeding
        here makes that state explicit from the first cycle, and lets the endpoint tell
        the user "AAPL is already above $250 — this fires on the next crossing" instead of
        leaving them to wonder.
        """
        symbol = (ticker or "").strip().upper()
        if not symbol:
            raise PriceAlertInvalid("A ticker is required.")
        if kind not in VALID_KINDS:
            raise PriceAlertInvalid(f"Unknown alert type {kind!r}.")
        if repeat_mode not in VALID_REPEAT_MODES:
            raise PriceAlertInvalid(f"Unknown repeat mode {repeat_mode!r}.")

        # Validate the threshold through the SAME finite guards the evaluator uses, so a
        # value that would silently never fire is refused at creation instead of becoming
        # a row that does nothing forever.
        limit = finite_percent(threshold) if kind == KIND_PERCENT else finite_price(threshold)
        if limit is None or limit <= 0:
            raise PriceAlertInvalid("Enter a positive number.")
        if kind == KIND_PERCENT and limit > 100:
            raise PriceAlertInvalid("Percent moves above 100% aren't supported.")

        self._require_activatable(user_id, symbol)

        row = {
            "user_id": user_id,
            "ticker": symbol,
            "asset_type": (asset_type or "stock").strip().lower() or "stock",
            "kind": kind,
            "threshold": limit,
            "repeat_mode": repeat_mode,
            "note": (note or None),
            "last_price": finite_price(seed_price),
        }
        try:
            result = self.supabase.table(TABLE).insert(row).execute()
            return (result.data or [row])[0]
        except Exception as e:
            if getattr(e, "code", None) == "23505" or "duplicate key" in str(e).lower():
                raise PriceAlertInvalid("You already have that alert.") from e
            logger.error(
                "price alerts: create failed for user=%s ticker=%s (%s: %s)",
                user_id, symbol, type(e).__name__, e, exc_info=True,
            )
            raise PriceAlertUnavailable(str(e)) from e

    def update(
        self,
        user_id: str,
        alert_id: str,
        patch: Dict[str, Any],
        seed_price: Optional[float] = None,
    ) -> Optional[dict]:
        """Patch a rule. Returns None when the id is not this user's.

        `seed_price` is the live quote, and it becomes the new baseline whenever the old
        one is dropped (a new threshold, or a rule switched back on) — load-bearing for the
        same reason as in `create`: with none, the next cycle only seeds, so a gap over the
        next open is never a crossing. None keeps that behaviour.

        ⚠️ SCOPED ON user_id IN ADDITION TO id. Filtering on `id` alone is a textbook
        IDOR — one user editing another's alerts — and because the backend holds the
        service-role key, this in-code filter is the effective wall rather than RLS.
        """
        allowed = {"threshold", "is_active", "repeat_mode", "note"}
        clean: Dict[str, Any] = {}
        for key, value in (patch or {}).items():
            if key not in allowed:
                continue
            if key == "threshold":
                limit = finite_price(value)
                if limit is None:
                    raise PriceAlertInvalid("Enter a positive number.")
                clean["threshold"] = limit
                # A new threshold invalidates the latch AND the baseline: the old
                # `last_price` was measured against a different line, and leaving the
                # latch down would keep a re-armed rule silent.
                clean["armed"] = True
                clean["last_price"] = finite_price(seed_price)
            elif key == "repeat_mode":
                if value not in VALID_REPEAT_MODES:
                    raise PriceAlertInvalid(f"Unknown repeat mode {value!r}.")
                clean["repeat_mode"] = value
            elif key == "is_active":
                clean["is_active"] = bool(value)
                if clean["is_active"]:
                    # Re-enabling a fired one-shot rule must re-arm it, or it would be
                    # active and permanently silent.
                    clean["armed"] = True
                    clean["last_price"] = finite_price(seed_price)
            else:
                clean["note"] = (value or None)

        if not clean:
            raise PriceAlertInvalid("Nothing to update.")

        if clean.get("is_active"):
            row = self.get_for_user(user_id, alert_id)
            if row is None:
                return None
            if not row.get("is_active", True):
                self._require_activatable(user_id, str(row.get("ticker") or "").upper())
            elif "threshold" not in clean:
                # Already on: nothing to re-arm, and replacing the baseline here would
                # swallow a crossing the next cycle is about to see.
                clean.pop("armed")
                clean.pop("last_price")

        clean["updated_at"] = datetime.now(timezone.utc).isoformat()

        try:
            result = (
                self.supabase.table(TABLE)
                .update(clean)
                .eq("id", alert_id)
                .eq("user_id", user_id)
                .execute()
            )
            rows = result.data or []
            return rows[0] if rows else None
        except Exception as e:
            logger.error(
                "price alerts: update failed for user=%s id=%s (%s: %s)",
                user_id, alert_id, type(e).__name__, e, exc_info=True,
            )
            raise PriceAlertUnavailable(str(e)) from e

    def delete(self, user_id: str, alert_id: str) -> bool:
        """Delete a rule. Same user-scoping requirement as `update`."""
        try:
            result = (
                self.supabase.table(TABLE)
                .delete()
                .eq("id", alert_id)
                .eq("user_id", user_id)
                .execute()
            )
            return bool(result.data)
        except Exception as e:
            logger.error(
                "price alerts: delete failed for user=%s id=%s (%s: %s)",
                user_id, alert_id, type(e).__name__, e, exc_info=True,
            )
            raise PriceAlertUnavailable(str(e)) from e

    # ── evaluation ───────────────────────────────────────────────────

    def _active_universe(self, only_round_the_clock: bool = False) -> List[str]:
        try:
            # PAGED. `.limit(MAX_RULES)` did not lift PostgREST's ~1,000-row server cap
            # (it clamps whatever you ask for), so every active rule past row 1,000 was
            # silently never evaluated — and because the read SUCCEEDS there was nothing
            # to see. The `.order("id")` the old comment relied on made the truncation
            # DETERMINISTIC, which is worse: the same users' alerts fell off the end of
            # every cycle, forever.
            rows = fetch_all_rows(
                lambda: self.supabase.table(TABLE).select("ticker").eq("is_active", True),
                order_by="id",
                what="price alerts: active rules",
                max_pages=max(1, MAX_RULES // 1000),
            )
        except Exception as e:
            logger.warning(
                "price alerts: universe read failed (%s: %s) — no evaluation this cycle",
                type(e).__name__, e,
            )
            return []
        tickers = list(dict.fromkeys(str(r["ticker"]).upper() for r in rows if r.get("ticker")))
        if only_round_the_clock:
            # SOURCE, not classification: a bare BTC/LTC row is the ETF/REIT and closes
            # with the equity session; only a CoinGecko-priced pair moves overnight.
            # Filter BEFORE the cap, or a coin past the 500th equity is never quoted.
            tickers = [t for t in tickers if uses_coingecko_price(t)]
        if len(tickers) > MAX_UNIVERSE:
            start = getattr(self, "_universe_cursor", 0) % len(tickers)
            window = (tickers[start:] + tickers[:start])[:MAX_UNIVERSE]
            self._universe_cursor = (start + MAX_UNIVERSE) % len(tickers)
            logger.warning(
                "price alerts: %d distinct alerted tickers exceeds the %d cap — "
                "evaluating a rotating window (offset %d) this cycle",
                len(tickers), MAX_UNIVERSE, start,
            )
            tickers = window
        return tickers

    def _active_rules(self, tickers: List[str]) -> List[dict]:
        try:
            # PAGED, same reason as `_alerted_tickers` above: a rule past row 1,000 is
            # never evaluated, and the `.order("id")` made that deterministic — the same
            # users' alerts silently dropped off every cycle.
            return fetch_all_rows(
                lambda: self.supabase.table(TABLE)
                .select("id, user_id, ticker, asset_type, kind, threshold, repeat_mode, "
                        "armed, last_price, trigger_count, updated_at, created_at")
                .eq("is_active", True)
                .in_("ticker", tickers),
                order_by="id",
                what="price alerts: rules for the evaluated tickers",
                max_pages=max(1, MAX_RULES // 1000),
            )
        except Exception as e:
            logger.warning(
                "price alerts: rule read failed (%s: %s) — no evaluation this cycle",
                type(e).__name__, e,
            )
            return []

    def _persist(self, rule: dict, decision: AlertDecision) -> None:
        """Write the rule's new state. Best-effort but LOUD.

        A lost state write is not a duplicate notification — the dedup claim already
        blocks that — but a lost `armed=False` means the latch never drops, so the next
        oscillation fires again. Worth a warning every time.
        """
        patch: Dict[str, Any] = {
            "last_price": decision.new_last_price,
            "armed": decision.new_armed,
            "last_evaluated_at": datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        if decision.fire:
            patch["last_triggered_at"] = datetime.now(timezone.utc).isoformat()
            patch["trigger_count"] = _trigger_count(rule) + 1
        if decision.deactivate:
            patch["is_active"] = False
        try:
            self.supabase.table(TABLE).update(patch).eq("id", rule["id"]).execute()
        except Exception as e:
            logger.warning(
                "price alerts: state write failed for id=%s (%s: %s) — the latch may "
                "re-fire on the next crossing",
                rule.get("id"), type(e).__name__, e,
            )

    @staticmethod
    def fire_copy(
        rule: dict, price: float, decision: AlertDecision, change_percent: Any = None,
    ) -> Tuple[str, str]:
        """Copy for a fired alert.

        Purely factual — the user set this threshold themselves, so restating it and the
        current price is the entire useful content. No suggestion about what to do next.

        A percent rule states the REAL move and its direction (`change_percent`), never the
        threshold as if it were the move: "moved 5%" was sent for a 12.3% fall.
        """
        symbol = str(rule.get("ticker") or "").upper()
        kind = rule.get("kind")
        threshold = finite_price(rule.get("threshold")) or 0.0
        if kind == KIND_PERCENT:
            move = finite_percent(change_percent)
            if not move:
                return (
                    f"{symbol} moved {threshold:g}%",
                    f"{symbol} is at {format_alert_price(price)} — past your {threshold:g}% alert.",
                )
            # CoinGecko's change is a rolling 24-hour figure, not the session's.
            window = "in 24 hours" if uses_coingecko_price(symbol) else "today"
            return (
                f"{symbol} is {'up' if move > 0 else 'down'} "
                f"{_format_move(move, threshold)}% {window}",
                # A percent rule can fire on a quote with no usable price.
                (f"Now {format_alert_price(price)} — past" if price > 0 else "Past")
                + f" your {threshold:g}% alert.",
            )
        direction = "above" if kind == "price_above" else "below"
        return (
            f"{symbol} is {direction} {format_alert_price(threshold)}",
            f"{symbol} is trading at {format_alert_price(price)}.",
        )

    def dedup_key(self, rule: dict, repeat_mode: str) -> str:
        """One-shot rules key on the alert id plus the rule's PRE-FIRE `trigger_count`
        (once per ARMING). Daily rules add the ET trading date, so a re-armed rule can
        fire again tomorrow but not twice today.

        ⚠️ Once per arming, NOT once ever. The key used to be `pa:{id}` alone, and a
        user may turn a fired one-shot rule back on (`update()` re-arms it). Its next
        crossing then claimed the SAME key, hit the `UNIQUE (user_id, dedup_key)` row the
        first fire left behind, and was dropped as a duplicate — no push, no inbox row —
        while the rule was still switched off again with a fresh trigger. `trigger_count`
        only moves when a fire was claimed (see `evaluate_once`), so:

          * a re-enabled rule gets a new key (its count moved on the first fire);
          * two instances evaluating the same row read the same count and share one key,
            so cross-instance dedup still holds;
          * a fire whose state write was lost keeps the old count and dedups against its
            own earlier claim instead of buzzing twice.

        The first arming keeps the legacy `pa:{id}` form, so a rule that fired under the
        old key and lost its state write cannot buzz again across the deploy.
        """
        base = f"pa:{rule.get('id')}"
        if repeat_mode != "once":
            return f"{base}:{trading_date_et()}"
        armings = _trigger_count(rule)
        return base if armings == 0 else f"{base}:n{armings}"

    def _was_claimed(self, user_id: str, dedup_key: str) -> Optional[bool]:
        """Did the dispatcher write a ledger row for this key? None = could not tell.

        Only for a dispatch that reported no outcome. A row means the alert is in the inbox
        and the fire is spent. NO row proves nothing: a suppressed alert and one whose claim
        failed on a database error both leave none, so the caller holds on it.
        """
        try:
            rows = (
                self.supabase.table(NOTIFICATION_LEDGER)
                .select("dedup_key")
                .eq("user_id", user_id)
                .eq("dedup_key", dedup_key)
                .limit(1)
                .execute()
                .data
                or []
            )
            return bool(rows)
        except Exception as e:
            logger.warning(
                "price alerts: ledger read failed for user=%s key=%s (%s: %s) — holding "
                "the rule's state so the next cycle retries under the same key",
                user_id, dedup_key, type(e).__name__, e,
            )
            return None

    def _note_paused(self, evaluated: List[str], paused: Dict[str, Any]) -> None:
        """INFO on each pause/resume TRANSITION only (a 60 s loop must not log every cycle).

        Scoped to the tickers evaluated this cycle, so a crypto-only overnight cycle or the
        universe cap's rotating window never reads as "resumed". A confirmed delisting is
        re-checked every ~6 h (the `peek_delisted` memo), which shows as one resume + pause
        pair per ticker — the rules are evaluated against the frozen close for that cycle,
        exactly as before Phase 2."""
        before = getattr(self, "_paused_tickers", frozenset())
        scope = set(evaluated)
        now_paused = set(paused) & scope
        for sym in sorted(now_paused - before):
            hit = paused[sym]
            logger.info(
                "price alerts: pausing the rules on %s — a confirmed delisting (%s, %s); no "
                "quote and no state write until it trades again",
                sym, getattr(hit, "exchange", None), getattr(hit, "delisted_date", None),
            )
        for sym in sorted((before & scope) - now_paused):
            logger.info(
                "price alerts: %s no longer reads as a confirmed delisting this cycle (it "
                "trades again, or the 6 h confirmation is being re-checked) — its rules are "
                "evaluated", sym,
            )
        self._paused_tickers = frozenset((before - scope) | now_paused)

    # ── stock splits ─────────────────────────────────────────────────

    async def _split_verdicts(
        self, rules: List[dict], by_symbol: Dict[str, Dict[str, Any]],
    ) -> Dict[str, Verdict]:
        """{rule id: verdict} for the price-level rules whose price jumped like a split since the
        last reading (`price_alert_splits`). A rule that is absent did not. Never raises: a rule
        that could not be judged is held, never evaluated against two share counts."""
        jumped: List[Tuple[dict, str, float, float]] = []
        for rule in rules:
            symbol = str(rule.get("ticker") or "").upper()
            quote = by_symbol.get(symbol) or {}
            last, price = finite_price(rule.get("last_price")), finite_price(quote.get("price"))
            if (rule.get("kind") in (KIND_ABOVE, KIND_BELOW) and last is not None
                    and price is not None and not uses_coingecko_price(symbol)
                    and could_be_a_split(last, price, finite_price(quote.get("previousClose")))):
                jumped.append((rule, symbol, last, price))
        before: Dict[str, Verdict] = getattr(self, "_last_verdicts", {})
        if not jumped:
            self._last_verdicts = {}
            return {}
        try:
            session = session_trading_date()
            seen: Dict[str, Any] = {}
            for rule, symbol, _last, _price in jumped:
                day = read_on(rule, session)
                seen[symbol] = min(day, seen.get(symbol, day))
            closes = {s: await self._previous_close(s, by_symbol[s]) for s in seen}
            series = await read_bars(seen, session)
            out: Dict[str, Verdict] = {}
            for rule, symbol, last, price in jumped:
                bars = series.get(symbol)
                out[str(rule.get("id"))] = verdict = (
                    without_series(symbol, last, closes[symbol]) if bars is None else judge(
                        last=last, price=price, previous_close=closes[symbol], bars=bars,
                        seen_on=read_on(rule, session), session=session))
                if verdict != before.get(str(rule.get("id"))):      # once, not every minute
                    logger.info(
                        "price alerts: id=%s %s jumped %.6g -> %.6g (previous close %s): %s (%s)",
                        rule.get("id"), symbol, last, price, closes[symbol], verdict.kind,
                        verdict.why,
                    )
            self._last_verdicts = out
            return out
        except Exception as e:
            logger.exception(
                "price alerts: split check failed for %d rule(s) (%s: %s) — holding them",
                len(jumped), type(e).__name__, e,
            )
            return {str(r.get("id")): Verdict(HOLD, why="check_failed") for r, *_ in jumped}

    async def _small_split_verdicts(
        self, rules: List[dict], by_symbol: Dict[str, Dict[str, Any]],
    ) -> Dict[str, Verdict]:
        """{rule id: SPLIT} for the price-level rules on a ticker whose rule is about to fire on
        what FMP CONFIRMS is a small split (`small_split`). Never raises and never holds: whatever
        cannot be confirmed in `SMALL_READ_SECONDS` is absent, and fires as usual."""
        try:
            session = session_trading_date()
            level: Dict[str, List[Tuple[dict, float, float]]] = {}
            firing: set = set()
            for rule in rules:
                symbol = str(rule.get("ticker") or "").upper()
                quote = by_symbol.get(symbol)
                last = finite_price(rule.get("last_price"))
                price = finite_price((quote or {}).get("price"))
                if (rule.get("kind") not in (KIND_ABOVE, KIND_BELOW) or last is None
                        or price is None or uses_coingecko_price(symbol)):
                    continue
                level.setdefault(symbol, []).append((rule, last, price))
                if moved_enough(last, price) and self._decide(rule, quote).fire:
                    firing.add(symbol)
            if not firing:
                return {}
            series = await read_bars(
                {s: min(read_on(r, session) for r, *_ in level[s]) for s in firing}, session,
                wait_seconds=SMALL_READ_SECONDS, otherwise="evaluated without the split check",
            )
            out: Dict[str, Verdict] = {}
            for symbol in sorted(firing):
                for rule, last, price in level[symbol] if series.get(symbol) else ():
                    verdict = small_split(
                        last=last, price=price, bars=series[symbol] or [],
                        seen_on=read_on(rule, session), created_on=created_on(rule, session),
                        session=session)
                    if verdict is None:
                        continue
                    if verdict.why == SAME_DAY:
                        # A price that slips back to the old share count after the conversion
                        # looks the same. Converted here, or the user already told: not again.
                        if (rule.get("id"), verdict.since) in self.__dict__.get("_converted", ()):
                            continue
                        if await asyncio.to_thread(self._was_claimed, str(rule["user_id"]),
                                                   self.split_key(symbol, verdict)) is not False:
                            continue
                        verdict = replace(verdict, why="small_split")
                    out[str(rule.get("id"))] = verdict
            logger.info("price alerts: %d ticker(s) about to fire checked for a small split, %d "
                        "rule(s) are one", len(firing), len(out))
            return out
        except Exception as e:
            logger.exception("price alerts: small-split check failed (%s: %s) — the rules are "
                             "evaluated without it", type(e).__name__, e)
            return {}

    async def _previous_close(self, symbol: str, quote: Dict[str, Any]) -> Optional[float]:
        """The quote's previous close, else the single-symbol quote's when its price is on the
        same share count. A stock with no stored close has none on the batch row."""
        known = finite_price(quote.get("previousClose"))
        if known is not None:
            return known
        # One call per ticker per 10 minutes: a held rule asks every cycle.
        asked: Dict[str, Tuple[float, Optional[dict]]] = self.__dict__.setdefault("_single", {})
        at, single = asked.get(symbol, (0.0, None))
        if not at or time.monotonic() - at > _SINGLE_QUOTE_SECONDS:
            try:
                single = await price_source(self).get_quote(symbol)
            except Exception as e:
                logger.warning("price alerts: previous close of %s unavailable (%s: %s)",
                               symbol, type(e).__name__, e)
                single = None
            asked.pop(symbol, None)
            asked[symbol] = (time.monotonic(), single)
            while len(asked) > MAX_UNIVERSE:
                asked.pop(next(iter(asked)))
        single_price = finite_price((single or {}).get("price"))
        price = finite_price(quote.get("price"))
        if not single_price or not price or not 0.85 <= single_price / price <= 1 / 0.85:
            return None
        return finite_price(single.get("previousClose"))

    @staticmethod
    def split_copy(symbol: str, moved: List[Tuple[dict, float]], multiplier: float) -> Tuple[str, str]:
        """The notice for the rules of one user a split moved: ``moved`` = (rule, its new line)."""
        title = split_title(symbol, multiplier)

        def _side(rule: dict) -> str:
            return "above" if rule.get("kind") == KIND_ABOVE else "below"

        def _line(rule: dict) -> str:
            return format_alert_price(finite_price(rule.get("threshold")) or 0.0)

        if len(moved) == 1:
            rule, new = moved[0]
            return title, (f"Your alert moved from {_side(rule)} {_line(rule)} to "
                           f"{_side(rule)} {format_alert_price(new)}.")
        parts = "; ".join(f"{_side(r)} {_line(r)} is now {format_alert_price(n)}" for r, n in moved)
        return title, f"Your {len(moved)} alerts moved with it: {parts}."

    @staticmethod
    def split_key(symbol: str, verdict: Verdict) -> str:
        """One notice per user, ticker and split."""
        return f"pa-split:{symbol}:{verdict.since}:{verdict.multiplier:.6g}"

    async def _apply_split(self, rules: List[dict], verdict: Verdict, dispatcher: Any) -> int:
        """Convert one user's rules on one ticker to the new share count and tell them once.
        Returns how many moved.

        The notice goes FIRST, under a key that is the same every time, and an unrecorded one holds
        the rules: converting first and losing the notice would change what the user typed without
        a word. A conversion that then fails is made again next cycle, and the key keeps the
        notice single.
        """
        symbol, user = str(rules[0].get("ticker") or "").upper(), str(rules[0]["user_id"])
        moved = [(r, convert_price(finite_price(r["threshold"]), verdict.multiplier))
                 for r in rules if finite_price(r.get("threshold"))]
        if not moved:
            return 0
        key = self.split_key(symbol, verdict)
        title, body = self.split_copy(symbol, moved, verdict.multiplier)
        outcomes: Dict[str, str] = {}
        delivered = await dispatcher.notify_users(
            [user], kind=KIND_PRICE_ALERT_SPLIT, title=title, body=body, dedup_key=key,
            route=ticker_route(KIND_PRICE_ALERT_SPLIT, symbol,
                               asset_type=str(rules[0].get("asset_type") or "stock")),
            outcomes=outcomes,
        )
        outcome = outcomes.get(user)
        told = bool(delivered) or outcome in _CLAIMED_OUTCOMES or outcome in _SUPPRESSED_OUTCOMES
        if not told and outcome is None:
            told = bool(await asyncio.to_thread(self._was_claimed, user, key))
        if not told:
            logger.warning(
                "price alerts: split notice for user=%s %s was not recorded (outcome=%s) — its "
                "rules wait for the next cycle", user, symbol, outcome,
            )
            return 0
        done = [await asyncio.to_thread(self._convert_rule, r, new, verdict) for r, new in moved]
        return sum(done)

    def _convert_rule(self, rule: dict, threshold: float, verdict: Verdict) -> bool:
        """Write one converted rule. Fenced on the line it was computed from, so a second instance
        or an edit made meanwhile is never converted again."""
        now = datetime.now(timezone.utc).isoformat()
        for line in (threshold, threshold * (1 + 1e-6)):
            # The second try is for a twin: the user already has a rule at the new line (UNIQUE on
            # user, ticker, kind, threshold). The nudge is far below what any screen shows.
            try:
                rows = (
                    self.supabase.table(TABLE)
                    .update({
                        "threshold": line,
                        "last_price": finite_price(rule["last_price"]) / verdict.multiplier,
                        "last_evaluated_at": now,
                        "updated_at": now,
                    })
                    .eq("id", rule["id"])
                    .eq("threshold", rule["threshold"])
                    .execute()
                    .data
                )
            except Exception as e:
                if getattr(e, "code", None) == "23505" or "duplicate key" in str(e).lower():
                    continue
                logger.warning(
                    "price alerts: split conversion failed for id=%s %s (%s: %s) — tried again "
                    "next cycle", rule.get("id"), rule.get("ticker"), type(e).__name__, e,
                )
                return False
            logger.info(
                "price alerts: id=%s %s converted for a split (x%.6g): %s -> %.6g%s",
                rule.get("id"), rule.get("ticker"), verdict.multiplier, rule["threshold"], line,
                "" if rows else " (already changed, left alone)",
            )
            if rows:
                self.__dict__.setdefault("_converted", set()).add((rule.get("id"), verdict.since))
            return bool(rows)
        logger.warning("price alerts: id=%s %s could not be converted for a split: both lines are "
                       "taken", rule.get("id"), rule.get("ticker"))
        return False

    @staticmethod
    def _decide(rule: dict, quote: Optional[Dict[str, Any]]) -> AlertDecision:
        return evaluate_alert(
            kind=rule.get("kind") or "",
            threshold=rule.get("threshold"),
            repeat_mode=rule.get("repeat_mode") or "once",
            armed=bool(rule.get("armed", True)),
            last_price=rule.get("last_price"),
            price=(quote or {}).get("price"),
            # Session-aware, NOT the raw field. A `daily` percent_move rule keys its
            # dedup on the ET date, and pre-market — before the ticker's first print
            # — the batch row still carries YESTERDAY's whole-session change (the
            # screener price is yesterday's close). Read raw, that re-fired the rule
            # at 04:00 ET for a move that already fired the day before. A prior
            # session's change reads as None here → `no_percent_reading` → hold.
            # Price-level rules are untouched: `price` is the live price either way.
            change_percent=session_change_percent(quote),
            rearm_pct=settings.PRICE_ALERT_REARM_PCT,
        )

    async def evaluate_once(self, *, only_round_the_clock: bool = False) -> Dict[str, int]:
        """One evaluation cycle. Never raises.

        `only_round_the_clock` narrows the universe to assets that trade when the US
        equity session is closed — crypto today. The loop passes it outside 04:00-20:00
        ET so a Bitcoin alert can still fire at 3am, which is most of the time a 24/7
        asset actually moves. It defaults to False so every existing caller (and test)
        keeps its exact previous behaviour and stays independent of wall-clock time.
        """
        # `paused`: rules skipped because their ticker is a CONFIRMED delisting (below).
        # `held` / `converted`: price rules a possible / a confirmed stock split kept from firing.
        stats = {"tickers": 0, "rules": 0, "fired": 0, "sent": 0, "paused": 0,
                 "held": 0, "converted": 0}

        tickers = await asyncio.to_thread(self._active_universe, only_round_the_clock)
        if only_round_the_clock:
            # Belt: `_active_universe` already filtered before its cap; this keeps a
            # patched/foreign universe honest too.
            tickers = [t for t in tickers if uses_coingecko_price(t)]
        if not tickers:
            # Short-circuit BEFORE the quote call. Outside market hours with no crypto
            # alert on file this is the common case, and CoinGecko's budget is
            # 100,000 calls/MONTH — a wasted call per minute overnight is 14% of it.
            return stats
        stats["tickers"] = len(tickers)

        # ── PAUSED: a CONFIRMED delisting (Phase 2, owner 2026-11-13). FMP keeps a delisted
        #    company's last price for months, so polling it buys nothing — and nothing about
        #    the rule may change while it is frozen. `peek_delisted` is sync and free (memory
        #    only) and re-reads the price registry, so a ticker that trades again (registry
        #    True) is quoted and evaluated again on the next cycle with no other step. Paused
        #    rules are neither quoted nor persisted: their baseline and latch stay as they were.
        paused = {t: hit for t in tickers if (hit := peek_delisted(t)) is not None}
        quoted = [t for t in tickers if t not in paused]

        by_symbol: Dict[str, Dict[str, Any]] = {}
        if quoted:
            try:
                quotes = await price_source(self).get_quotes_list(quoted)
            except Exception as e:
                logger.warning(
                    "price alerts: batch quote failed for %d ticker(s) (%s: %s) — "
                    "skipping this cycle",
                    len(quoted), type(e).__name__, e,
                )
                return stats

            by_symbol = {
                str(q.get("symbol") or "").upper(): q
                for q in (quotes or [])
                if isinstance(q, dict) and q.get("symbol")
            }
            # Learn delistings from the quotes already in hand, WITHOUT waiting (`wait=0`):
            # free for every ticker that traded in the latest session; for a candidate the
            # lookup runs in the background and `peek_delisted` pauses it from the next cycle.
            # One already known in memory pauses this cycle. (A dict merge, not `.update(`:
            # the off-the-loop scanner reads that name as the sync Supabase `update` helper.)
            paused = {**paused, **(await get_delisted_many(by_symbol, wait=0))}
        self._note_paused(tickers, paused)

        rules = await asyncio.to_thread(self._active_rules, tickers)
        stats["rules"] = len(rules)
        dispatcher = get_push_dispatch_service()

        # ── SPLITS, before any rule is evaluated: a split never fires a price rule.
        live = [r for r in rules if str(r.get("ticker") or "").upper() not in paused]
        verdicts = await self._split_verdicts(live, by_symbol)
        verdicts = {**verdicts, **(await self._small_split_verdicts(
            [r for r in live if str(r.get("id")) not in verdicts], by_symbol))}
        splits: Dict[Tuple[Any, ...], List[dict]] = {}
        for rule in rules:
            verdict = verdicts.get(str(rule.get("id")))
            if verdict is not None and verdict.kind == SPLIT:
                splits.setdefault(
                    (rule["user_id"], str(rule["ticker"]).upper(), verdict), []).append(rule)
        for (_user, _symbol, verdict), same in splits.items():
            stats["converted"] += await self._apply_split(same, verdict, dispatcher)

        for rule in rules:
            symbol = str(rule.get("ticker") or "").upper()
            if symbol in paused:
                stats["paused"] += 1
                continue                  # no quote, no decision, no state write
            verdict = verdicts.get(str(rule.get("id")))
            if verdict is not None and verdict.kind in (HOLD, SPLIT):
                # Held: no state write, so the next cycle judges the same jump again. Converted:
                # evaluated on its new line from the next cycle.
                stats["held"] += verdict.kind == HOLD
                continue
            quote = by_symbol.get(symbol)
            # A ticker missing from the bulk response (delisted mid-session, halted, or
            # simply not returned) yields no observation. `evaluate_alert` holds the
            # baseline rather than clobbering it — see the engine's decision 4.
            decision = self._decide(rule, quote)

            if not decision.fire:
                # Nothing was read, so nothing is written: `updated_at` dates the last reading,
                # and the split check needs to know how old that is.
                if decision.reason != "no_price":
                    await asyncio.to_thread(self._persist, rule, decision)
                continue
            stats["fired"] += 1

            # A FIRE IS PERSISTED ONLY AFTER DISPATCH, and only as a fire when the
            # dispatcher claimed it. Persisting first consumed the rule whatever became of
            # the notification: a one-shot rule suppressed by the daily `price_alert` cap
            # (10/day against 20 rules a user may hold — a gap day does it) or by the
            # user's own toggle was switched off and counted as triggered, with no push
            # and no inbox row to show for it.
            key = self.dedup_key(rule, rule.get("repeat_mode") or "once")
            price = finite_price((quote or {}).get("price")) or 0.0
            title, body = self.fire_copy(
                rule, price, decision, session_change_percent(quote)
            )
            outcomes: Dict[str, str] = {}
            delivered = await dispatcher.notify_users(
                [rule["user_id"]],
                kind=KIND_PRICE_ALERT,
                title=title,
                body=body,
                dedup_key=key,
                route={
                    # From the ROW, not hardcoded: a crypto alert must open the crypto
                    # screen. The old tap handler hardcoded `.stock` for everything.
                    **ticker_route(
                        KIND_PRICE_ALERT,
                        symbol,
                        asset_type=str(rule.get("asset_type") or "stock"),
                    ),
                    # Not read by the client yet; carried so a future tap can open the
                    # rule that fired rather than just the ticker.
                    "alert_id": str(rule.get("id") or ""),
                },
                outcomes=outcomes,
            )
            stats["sent"] += delivered

            outcome = outcomes.get(rule["user_id"])
            claimed = bool(delivered) or outcome in _CLAIMED_OUTCOMES
            if not claimed and outcome is None:
                claimed = bool(await asyncio.to_thread(
                    self._was_claimed, str(rule["user_id"]), key
                ))
            if not claimed and outcome not in _SUPPRESSED_OUTCOMES:
                # A failed claim, or no answer at all. Write nothing: the next cycle sees
                # the same crossing and re-dispatches under the SAME key, which the claim
                # makes harmless. Advancing the baseline here lost the crossing for good.
                logger.warning(
                    "price alerts: id=%s user=%s key=%s fired (%s) but was not recorded "
                    "(outcome=%s) — holding the rule's state so the next cycle retries",
                    rule.get("id"), rule.get("user_id"), key, decision.reason, outcome,
                )
                continue
            if not claimed:
                # Suppressed (preference off or daily cap). Keep the rule live: advance
                # the baseline, leave the latch up, record no trigger and do not switch
                # a one-shot rule off — its next crossing can still reach the user.
                logger.info(
                    "price alerts: id=%s user=%s fired (%s) but was not delivered — "
                    "suppressed by preference or the daily cap; the rule stays active and "
                    "no trigger is recorded",
                    rule.get("id"), rule.get("user_id"), decision.reason,
                )
                decision = replace(
                    decision, fire=False, new_armed=True, deactivate=False,
                    reason=f"suppressed:{decision.reason}",
                )
            await asyncio.to_thread(self._persist, rule, decision)

        if stats["fired"] or stats["converted"]:
            logger.info("price alerts: %s", stats)
        return stats


_service: Optional[PriceAlertService] = None


def get_price_alert_service() -> PriceAlertService:
    global _service
    if _service is None:
        _service = PriceAlertService()
    return _service


async def run_price_alert_loop() -> None:
    """Background loop: evaluate every active rule on a short cadence.

    Inside 04:00-20:00 ET (`session_phase() != "closed"`) every rule is evaluated — the
    extended session, not just regular hours, because a threshold crossed in pre-market
    is exactly the kind of move a user set an alert for.

    OUTSIDE that window the cycle still runs, narrowed to round-the-clock assets. Crypto
    trades 24/7, so gating it on the NYSE calendar meant a Bitcoin alert could not fire
    overnight or at any point over a weekend — the majority of the hours the asset
    actually moves. An alert that cannot fire on a 24/7 asset is worse than not offering
    one, so the gate is lifted for exactly those symbols and no others.

    The narrowed cycle costs one batched CoinGecko call per interval, and only when a
    crypto rule exists — `evaluate_once` returns before the quote call otherwise.
    Measured against the 100,000/month budget: ~14,400/month at the 60s default.
    """
    await asyncio.sleep(30)
    interval = max(settings.PRICE_ALERT_INTERVAL_SECONDS, 15)
    while True:
        try:
            await get_price_alert_service().evaluate_once(
                only_round_the_clock=(session_phase() == "closed"),
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(
                "Price alert cycle failed (%s: %s)", type(e).__name__, e, exc_info=True
            )
        await asyncio.sleep(interval)
