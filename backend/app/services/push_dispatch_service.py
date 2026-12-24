"""Push dispatch — deciding WHO gets an alert, and making sure they get it once.

`PushService` knows how to talk to APNs. This layer sits above it and owns the
decisions that determine whether a notification is welcome or an uninstall:

  1. **Who.** The kind's `audience` (owner, 2026-12-03): users whose ACTIVE portfolio
     holds the ticker (master-watchlist candidates via `idx_watchlist_items_ticker`,
     narrowed by `_active_holdings`; no active portfolio → nobody), the followers of a
     whale and no one else, or an explicit list of user ids for the senders that
     already know their recipients. The quiet-hours wake re-checks the first two.
  2. **Whether.** The user's own `notify_*` preference AND the group master, synced
     from the app into `user_settings.preferences`. Absent → the kind's declared iOS
     default (`notification_kinds.preference_defaults`).
  3. **How many.** A per-CATEGORY daily ceiling counted in the user's OWN timezone.
  4. **When.** Quiet hours DEFER a notification; they never drop it. The ledger row
     is written either way, so the inbox has it immediately and only the buzz waits. A
     kind with `night_hold_by_default` is deferred the same way for a user who never set
     them, across the default night on that user's clock, and its wake asks twice more
     what the landing could not know: the user's own clock, and the report as it stands.
     A held row the user has already opened in the inbox is not buzzed at its wake.
  5. **Once.** A unique claim in `notification_events` (migration 119) inserted BEFORE
     the send, so a retry, a re-trip of the same scope, or two overlapping Railway
     instances cannot produce a second buzz.

A duplicate cache write is invisible; a duplicate push is a buzz in someone's pocket,
and it cannot be taken back. That asymmetry is why the claim comes first and why
every failure path here declines to send rather than risking a repeat.

WHAT CHANGED IN THE OVERHAUL, AND WHAT DELIBERATELY DID NOT
-----------------------------------------------------------
Unchanged (each of these is a property with a test behind it):
  * the claim is INSERTed before the send, and a failed claim round-trip means DO NOT
    send — if we cannot prove an alert is unsent, we don't send it;
  * the volume cap is checked BEFORE the claim, so a suppressed alert does not burn
    that key's dedup slot and silently cost the user tomorrow's alert too (a night-hold
    kind held past the user's midnight is the exception: it buzzes on a later day, and the
    flush applies that day's cap — see `decide`);
  * a preference read failure fails OPEN to the declared default — a DB blip must not
    be indistinguishable from a broken feature (a night-hold kind then waits for the next
    flush's read rather than buzz on ET's clock, which may be the user's night, and if that
    read finds the kind turned off the flush makes such a row the kind sharing its key that the
    user takes, when its sender would start it, or else deletes it, freeing the key);
  * a count read failure fails OPEN — the dedup key still prevents real repeats;
  * one bad recipient never abandons the rest of the fan-out, and this module never
    raises into the sweep that called it, unless that caller asks to hear about a failed
    watcher read or claim (`notify_watchers(strict=True)`).

Changed:
  * the cap is PER CATEGORY, not global. It used to count every row in
    `push_send_log`, so the instant a second kind existed an earnings reminder and a
    price move competed for the same three slots.
  * the day boundary is the USER'S midnight, not ET. "3 per day" resetting at ET
    midnight resets at 2pm in Tokyo, which is not a day.
  * the per-recipient lookups are BATCHED. Four sequential Supabase round-trips per
    recipient × 500 recipients was 2,000 serialized `to_thread` calls for one ticker;
    the new fan-out senders would have multiplied that by ticker count.
"""

import asyncio
import hashlib
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import (
    TYPE_CHECKING, Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple,
)
from zoneinfo import ZoneInfo

from app.config import settings
from app.database import get_supabase
from app.services import quiet_hours as qh
from app.services.asset_class import detect_asset_class
from app.services.entitlements import (
    covered_whale_follows,
    is_free_tier_whale,
    whale_follow_limit,
)
from app.services.notification_kinds import (
    AUDIENCE_ACTIVE_PORTFOLIO,
    AUDIENCE_EXPLICIT,
    AUDIENCE_WHALE_FOLLOWERS,
    KIND_TICKER_MOVE,
    NotificationKind,
    category_cap,
    get_kind,
    kind_for_preference_key,
    preference_defaults,
)
from app.services.push_service import LEDGER_BODY_LIMIT, PushService, truncate_for_banner

from app.utils.postgrest_paging import PAGE_SIZE, fetch_all_rows
from app.utils.supabase_errors import (
    DEFAULT_ATTEMPTS,
    DEFAULT_BACKOFF_SECONDS,
    is_transient_supabase_error,
    retry_idempotent_sync,
)

if TYPE_CHECKING:
    from app.services.notification_senders.earnings_live_sender import WakeCopy

logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")

TABLE = "notification_events"

# Hard ceiling on how many users one ticker's alert fans out to in a single cycle.
# Each recipient costs a claim INSERT + an APNs POST, and a mega-cap moving on a busy
# day could otherwise stall the sweeper behind thousands of sequential sends. Anything
# skipped is LOGGED, never silently dropped — a truncated fan-out that looked complete
# would read as "push works" while most users got nothing.
MAX_RECIPIENTS_PER_SCOPE = 500
#: Pages of 1,000 an audience selector may walk. 20 pages = 20,000 rows — far above any
#: scope today, and a hard ceiling so a runaway table cannot pin the sender.
MAX_AUDIENCE_SCAN_PAGES = 20

# Upper bound on the daily-count probe. Only the comparison against the cap
# matters, so there is no reason to pull more rows than could change it.
_DAILY_COUNT_PROBE = 50

# How many user ids go into one `.in_(...)` batch. PostgREST puts the filter in the
# URL, so an unbounded IN list eventually 414s.
_BATCH = 200

# Lookback for the per-category count probe. Must span the widest possible gap between
# "now" and some user's local midnight: UTC+14 to UTC-11 is a 25-hour spread, plus a
# DST hour. 48h is comfortably clear and the rows are filtered per user afterwards.
_COUNT_LOOKBACK_HOURS = 48

#: Devices one user's alert goes to, newest registration first. A dead-but-unpruned token
#: (APNs 400) lives forever, and each one is a serial POST inside everyone's fan-out.
MAX_DEVICES_PER_USER = 20

#: Why a claimed row went back to `deferred` when a redeploy cut its flush off
#: (`_return_to_deferred`), written to its `last_error`.
FLUSH_CANCELLED_MID_BATCH = "flush cancelled mid-batch (shutdown) — requeued"
FLUSH_CANCELLED_DURING_CLAIM = "flush cancelled during claim (shutdown) — requeued"
#: A held row's `last_error` when its wake asked again with the user's settings unread, so the
#: look could not be checked against their night (`flush_deferred`).
UNREAD_CLOCK_ASK = "asked again with the user's settings unread"
#: A held row's `last_error` when its wake could not re-read its audience (`flush_deferred`): it
#: goes back to wait BEFORE the user's clock is looked at, so the hand-out judged nothing.
AUDIENCE_UNREAD = "audience re-check unread"
#: The claim RPC raised after it may have committed, so nobody was handed the row (`_claim_due`).
CLAIM_REPLY_LOST = "flush claim reply lost — requeued"
#: How long such a row is left alone: it may be another instance's real hand-out, still being sent.
#: Longer than a full batch takes, well inside the stale cut-off.
CLAIM_REPLY_LOST_WAIT_SECONDS = 600.0
#: A landing's claim may have committed with every reply lost (`claim_send`).
SEND_CLAIM_REPLY_LOST = "send claim reply lost — requeued"
#: The device tokens could not be read, which is not the same as having none.
DEVICES_UNREAD = "device-token read failed"
#: A fan-out cut off between its claim and its send (`_park_cancelled`).
SEND_CANCELLED = "send cancelled (shutdown) — requeued"
#: The `last_error` of a held row whose last hand-out ended with no judgment on the user's own
#: clock: a flush cut off, a look booked on an unread one, or an audience it could not re-read
#: (`_last_hand_out_unjudged`).
_UNJUDGED_NOTES = ("flush cancelled", CLAIM_REPLY_LOST, UNREAD_CLOCK_ASK, AUDIENCE_UNREAD)
#: The dedup-key prefix of `POST /admin/notifications/test`: addressed to the calling admin by
#: hand, so it has no fan-out audience for the quiet-hours wake to re-check.
ADMIN_TEST_KEY_PREFIX = "admintest:"

#: The payload key naming the account a push was SENT to (`push_recipient_tag`). The app opens a
#: tapped push only inside that account (auth.md §7). Before it, a push tapped at the sign-in
#: wall went to whoever the app guessed owned it, and a detach needs a live credential (some
#: session ends send none), so this phone's device row (and its alerts) can stay with that
#: account while the next one signs in. A top-level key like `kind`: an old build ignores it.
RECIPIENT_TAG_KEY = "recipient_tag"
#: Part of the derivation. A build in the field compares against exactly this one, so a new
#: derivation ships under a NEW payload key, never in place.
_RECIPIENT_TAG_DOMAIN = "caydex.push-recipient.v1:"

# Push states (mirrors the CHECK constraint in migration 119).
STATE_PENDING = "pending"
STATE_DEFERRED = "deferred"
STATE_SENT = "sent"
STATE_NO_DEVICE = "no_device"
STATE_DRY_RUN = "dry_run"
STATE_FAILED = "failed"

#: Not a push state: what a requeue answers when its write never landed, so the row still reads
#: `pending` and no claim RPC will pick it up.
STRANDED = "stranded"

# What `notify_users(outcomes=...)` says about each user. `OUTCOME_CLAIMED` = the ledger row is
# in place but APNs took nothing now (parked, no device, dry run, rejected). Suppressions use the
# `Decision.reason` prefix.
OUTCOME_SENT = "sent"
OUTCOME_CLAIMED = "claimed"
OUTCOME_DUPLICATE = "duplicate"
OUTCOME_PREFERENCE_OFF = "preference_off"
OUTCOME_CAP_REACHED = "cap_reached"
OUTCOME_CLAIM_FAILED = "claim_failed"
OUTCOME_ERROR = "error"
#: No `public.users` row: an old guest's portfolio outlives its synthetic id (no FK, migration
#: 108), and the ledger has one. Not a claim failure — no rerun can ever write that row.
OUTCOME_NO_ACCOUNT = "no_account"


def claim_failures(outcomes: Mapping[str, str]) -> int:
    """How many users a fan-out could not write a row for (or failed on before one). They were
    told nothing and hold no dedup key, so a job may run again for them."""
    return sum(1 for o in outcomes.values() if o in (OUTCOME_CLAIM_FAILED, OUTCOME_ERROR))


class PushNotDelivered(RuntimeError):
    """A flushed row nothing reached: the flush hands it back (`_requeue_or_fail`)."""


class WatcherLookupFailed(RuntimeError):
    """`notify_watchers(strict=True)` could not read who watches the ticker, or which of them
    hold a key in `unless_claimed`, or could not claim a row for some of them. Whoever was not
    told holds no row and whoever was holds the key, so the caller can safely try again."""


def trading_date_et() -> str:
    """Today's ET date — the dedup bucket, matching the app's trading-day convention.

    Deliberately NOT the user's timezone. A dedup key answers "is this the same
    market event?", which is a property of the market, not of the reader: two users in
    different timezones watching the same ticker must share one bucket or the alert
    fires twice for the same move.
    """
    return datetime.now(_ET).date().isoformat()


def push_recipient_tag(user_id: str) -> str:
    """The account a push is for, in a form the app recomputes: the first 128 bits, in hex, of
    SHA-256 over `_RECIPIENT_TAG_DOMAIN` + the trimmed, lowercased account id.

    A digest, never the id: the payload passes through Apple and stays in the phone's
    Notification Center. The id is a random UUID, so the tag cannot be walked back to it.
    Unkeyed on purpose: the app derives the same value from the signed-in profile's id
    (`PushRecipientTag.of(accountId:)` in `NotificationModels.swift`), so the check needs no new
    field, no round trip and no migration, and a server secret would leave the app unable to
    name its own account. What it does not hide: whoever already holds an account id can
    compute its tag, and one account's devices all carry the same one.

    ⚠️ Never log it, nor the `data` / APNs payload that carries it: it travels in the payload
    only (`log_redaction` blanks the key in a Sentry frame too).
    """
    normalized = str(user_id).strip().lower()
    return hashlib.sha256((_RECIPIENT_TAG_DOMAIN + normalized).encode("utf-8")).hexdigest()[:32]


def _chunks(items: Sequence[str], size: int = _BATCH) -> Iterable[Sequence[str]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _last_hand_out_unjudged(row: Mapping[str, Any]) -> bool:
    """Did a claimed row's last hand-out end with no judgment on the user's own clock? A flush a
    redeploy cut off judged nothing, and a look asked for with the settings unread could not be
    checked against the user's night, so neither spends a night-hold row's one night hold. Read
    from the note each leaves on the row (`last_error`), the only trace a later hand-out has. A
    hold or a look booked on a good read leaves no note, so after one the row still reads as the
    hand-out before it: its next wake is outside the user's night unless their clock has moved,
    and then a hold is what they want, up to the attempts ceiling (`flush_deferred`)."""
    note = row.get("last_error")
    return isinstance(note, str) and note.startswith(_UNJUDGED_NOTES)


@dataclass
class WakeAudience:
    """What the quiet-hours wake re-check found for a batch of held rows (`_audience_at_wake`),
    keyed by (user_id, dedup_key). A row in none of the three goes on as it was.

    * `lost` → why its reader is no longer its audience: the row ends, never buzzed;
    * `unread` → the read that would prove its audience failed: it waits for the next flush;
    * `reworded` → the body a whale row goes out with instead, its "in your portfolio" claim
      dropped because the ticker it rested on is no longer (provably) in the active portfolio.
    """

    lost: Dict[Tuple[str, str], str] = field(default_factory=dict)
    unread: Set[Tuple[str, str]] = field(default_factory=set)
    reworded: Dict[Tuple[str, str], str] = field(default_factory=dict)


@dataclass
class _Recipient:
    """Everything needed to decide and deliver for one user, fetched in bulk."""

    user_id: str
    preferences: Dict[str, Any] = field(default_factory=dict)
    devices: List[dict] = field(default_factory=list)
    category_sent_today: int = 0
    #: Rows with `read_at IS NULL` at the moment this recipient was resolved.
    unread: int = 0
    #: The number to put in `aps.badge` — i.e. what the icon should read AFTER this
    #: notification lands, INCLUDING it.
    #:
    #: ⚠️ Separate from `unread` because the two delivery paths resolve at different points
    #: in the row's life, and `_deliver` cannot tell them apart:
    #:
    #:   * claim path — `resolve_recipients` runs BEFORE `claim_send` inserts, so the new
    #:     row is not in `unread` yet and the badge is `unread + 1`;
    #:   * flush path — the deferred row was inserted hours ago at defer time, but it is
    #:     NOT in `unread` either: `unread_counts_bulk` counts `push_state = 'sent'` only
    #:     (a `deferred` row was never shown, so it must not badge the icon — see
    #:     `notification_inbox_service._DELIVERED`), and `claim_due_notifications` flips
    #:     it to `pending`, not `sent`, so it is still excluded at flush time. The badge
    #:     is therefore `unread + 1` here too, PLUS the rows already delivered to the same
    #:     user earlier in the same batch, which the up-front count could not see.
    #:
    #: ⚠️ The flush path used to set `badge=unread` on the premise that the deferred row
    #: was "already in `unread`". It never was: a new user's first deferred alert flushed
    #: with `aps.badge: 0`, which iOS treats as CLEAR — banner delivered, icon blank,
    #: Alerts tab showing 1 unread; k rows for one user in one batch all carried the
    #: same stale number. Each caller states its own arithmetic, and `_deliver` only
    #: applies the `unread + 1` default when the caller left this `None`.
    #:
    #: `None` means "claim-path semantics" — `unread + 1` — because that is the overwhelmingly
    #: common construction and the one every direct caller wants. The flush path sets it
    #: explicitly because of the per-batch increment.
    badge: Optional[int] = None
    # False when the bulk read failed for this user, so per-user code can fail OPEN in
    # the same direction the single-user reads always did. Set by `resolve_recipients` (the
    # landing and the admin preview), where `decide` keeps a night-hold kind off ET's clock on
    # it. The flush leaves it True and reads its own failed re-read off the blob, so a row it
    # judges is never parked for itself again.
    preferences_known: bool = True
    # False when the token read failed: `devices` is then empty without meaning "no phone".
    devices_known: bool = True
    # False when the unread read failed: the push goes out with no badge, so the icon keeps its
    # number. Not `badge=None`, which means `unread + 1`.
    unread_known: bool = True


@dataclass(frozen=True)
class Decision:
    """Why a recipient was or wasn't notified. Surfaced by the admin preview endpoint
    and logged, because "the user says they didn't get it" is otherwise unanswerable."""

    user_id: str
    send: bool
    reason: str
    deliver_after: Optional[datetime] = None


class PushDispatchService:
    # One quarter. Was 30 days; a value-investing audience runs on a quarterly
    # cadence (earnings, 13F), so last quarter's alerts stay readable — decided with
    # the tester after the inbox's page 2 was found unreachable (2026-09-20).
    RETENTION_DAYS = 90

    # How many times a deferred row may be handed out by `claim_due_notifications` before
    # the flush stops retrying it. See `_requeue_or_fail`.
    MAX_FLUSH_ATTEMPTS = 3

    # Symbol → "is this a fund?", memoised for the process lifetime (see `_is_etf`).
    # ETF-ness does not change, so there is no TTL; the ceiling is the only bound needed.
    _ETF_CACHE_MAX = 4096

    def __init__(self, push: Optional[PushService] = None):
        self.supabase = get_supabase()
        self._push = push
        self._etf_cache: Dict[str, bool] = {}

    @property
    def push(self) -> PushService:
        # Lazy so constructing this service never builds an APNs client it may not use.
        if self._push is None:
            self._push = PushService()
        return self._push

    # ── who ──────────────────────────────────────────────────────────

    def _read_watchers(self, ticker: str) -> List[str]:
        """User ids with `ticker` on their MASTER watchlist, de-duplicated. RAISES on a failed
        read.

        ⚠️ CANDIDATES, never recipients (owner, 2026-12-03). The master list is the union of
        every portfolio the user has, so alerting it sent a ticker the user had moved to an
        inactive portfolio. It survives as the indexed first step only: a portfolio may hold
        only master-list tickers (`portfolios.py` `set_portfolio_tickers`), so every active
        holder is in here, and `_read_portfolio_holders` narrows it.

        Uses the ticker-leading index added in migration 108; before that this was a
        sequential scan of the whole watchlist table.
        """
        # The WHOLE audience, paged to completion (bounded by `MAX_AUDIENCE_SCAN_PAGES`).
        # The 500 cap used to be applied HERE — before anyone had looked at a preference —
        # so on a scope with 600 watchers the 500 lowest uuids were taken and the rest
        # never alerted on ANY event, even the ones who had the toggle on, while ~2/3 of
        # the 500 were then dropped by their own preference. The cap now lands in
        # `_notify_users_inner`, AFTER the preference filter, with a rotating cut.
        rows = fetch_all_rows(
            lambda: (
                self.supabase.table("watchlist_items")
                .select("user_id")
                .eq("ticker", ticker.upper())
            ),
            # `id`, not `user_id`: OFFSET paging needs a UNIQUE sort key or a row
            # can straddle the page boundary (`test_postgrest_paging_order_key`).
            order_by="id", what=f"watchers of {ticker}",
            max_pages=MAX_AUDIENCE_SCAN_PAGES,
        )
        return list(dict.fromkeys(r["user_id"] for r in rows if r.get("user_id")))

    def _active_holdings(
        self, user_ids: Sequence[str], tickers: Sequence[str], *, what: str = "",
    ) -> Dict[str, List[str]]:
        """User id → which of `tickers` that user's ACTIVE portfolio holds, in `tickers`
        order; only users who hold at least one. RAISES on a failed read — an empty answer
        would read the same as "nobody holds it".

        The audience rule for every `AUDIENCE_ACTIVE_PORTFOLIO` kind (owner, 2026-12-03:
        "they should use the current tickers of the porfolio"). A user with no active
        portfolio holds nothing here, so gets no ticker alert ("No ticker alerts").

        Two indexed reads per chunk of `_BATCH` users, no migration:
          A. `portfolios` (id, user_id, is_active) for the chunk, `is_active` — the partial
             unique index `idx_portfolios_one_active_per_user`;
          B. `portfolio_items` (portfolio_id, ticker) for A's ids and the wanted tickers —
             the UNIQUE (portfolio_id, ticker) index.
        Not one PostgREST join: a join whose filter is not applied answers EVERY user's rows
        (`portfolios.py` had to add a per-page ownership check for exactly that). Here every
        returned row is re-checked in Python instead — active, inside the chunk, a portfolio
        read in A, a wanted ticker — so a filter that did not apply can only NARROW the
        audience, never widen it, which is the bug this replaced.

        No `.limit` and no recipient cap here: the per-scope cap lands after the preference
        filter in `_notify_users_inner`. Each read is retried in place
        (`retry_idempotent_sync`), like `_holders_of`.
        """
        symbols = list(dict.fromkeys(
            str(t).strip().upper() for t in (tickers or []) if t and str(t).strip()
        ))
        users = list(dict.fromkeys(str(u) for u in (user_ids or []) if u))
        if not symbols or not users:
            return {}
        position = {sym: i for i, sym in enumerate(symbols)}
        held: Dict[str, set] = {}
        with_active = 0
        for chunk in _chunks(users):
            wanted_users = list(chunk)
            in_chunk = {u.lower(): u for u in wanted_users}
            portfolio_rows = retry_idempotent_sync(
                lambda wanted_users=wanted_users: fetch_all_rows(
                    lambda: (
                        self.supabase.table("portfolios")
                        .select("id, user_id, is_active")
                        .in_("user_id", wanted_users)
                        .eq("is_active", True)
                    ),
                    order_by="id", what=f"active portfolios of {len(wanted_users)} user(s)",
                    # At most one active portfolio per user (the partial unique index).
                    max_pages=len(wanted_users) // PAGE_SIZE + 2,
                ),
                what=f"active portfolios of {len(wanted_users)} user(s)", logger=logger,
            ) or []
            owner_of: Dict[str, str] = {}
            for r in portfolio_rows:
                pid = r.get("id")
                owner = in_chunk.get(str(r.get("user_id") or "").lower())
                if r.get("is_active") is not True or not pid or owner is None:
                    logger.warning(
                        "push: audience %s dropped a portfolios row the filter should have "
                        "excluded (id=%s user=%s is_active=%r)",
                        what, pid, r.get("user_id"), r.get("is_active"),
                    )
                    continue
                owner_of[str(pid)] = owner
            with_active += len(set(owner_of.values()))
            if not owner_of:
                continue
            pids = list(owner_of)
            for symbol_chunk in _chunks(symbols, 50):
                wanted_symbols = list(symbol_chunk)
                item_rows = retry_idempotent_sync(
                    lambda wanted_symbols=wanted_symbols: fetch_all_rows(
                        lambda: (
                            self.supabase.table("portfolio_items")
                            .select("portfolio_id, ticker")
                            .in_("portfolio_id", pids)
                            .in_("ticker", wanted_symbols)
                        ),
                        order_by="id",
                        what=f"active holdings of {len(pids)} portfolio(s)",
                        # UNIQUE (portfolio_id, ticker) bounds the rows to pids × symbols.
                        max_pages=(len(pids) * len(wanted_symbols)) // PAGE_SIZE + 2,
                    ),
                    what=f"active holdings of {len(pids)} portfolio(s)", logger=logger,
                ) or []
                for r in item_rows:
                    owner = owner_of.get(str(r.get("portfolio_id") or ""))
                    symbol = str(r.get("ticker") or "").strip().upper()
                    if owner is None or symbol not in position:
                        logger.warning(
                            "push: audience %s dropped a portfolio_items row the filter "
                            "should have excluded (portfolio=%s ticker=%r)",
                            what, r.get("portfolio_id"), r.get("ticker"),
                        )
                        continue
                    held.setdefault(owner, set()).add(symbol)
        logger.info(
            "push: audience %s: %d candidate(s) → %d with an active portfolio → %d holder(s)",
            what or f"{len(symbols)} ticker(s)", len(users), with_active, len(held),
        )
        return {
            uid: sorted(syms, key=position.__getitem__) for uid, syms in held.items()
        }

    def _read_portfolio_holders(self, ticker: str) -> List[str]:
        """Users whose ACTIVE portfolio holds `ticker`, in watchlist read order. RAISES on a
        failed read: `portfolio_holders_of` is the form that does not.

        The recipients of every `AUDIENCE_ACTIVE_PORTFOLIO` kind (`notify_watchers`)."""
        symbol = (ticker or "").strip().upper()
        candidates = self._read_watchers(symbol)
        if not candidates:
            return []
        holdings = self._active_holdings(candidates, [symbol], what=f"of {symbol}")
        return [u for u in candidates if u in holdings]

    def portfolio_holders_of(self, ticker: str) -> List[str]:
        """`_read_portfolio_holders`, with a failed read logged and answered as nobody.

        NEVER the master watchlist instead: that is the over-broad audience this replaced
        (owner, 2026-12-03), and a failed narrowing must not quietly send to it."""
        try:
            return self._read_portfolio_holders(ticker)
        except Exception as e:
            logger.error(
                "push: active-portfolio audience read failed for %s (%s: %s) — no alerts "
                "this cycle",
                ticker, type(e).__name__, e, exc_info=True,
            )
            return []

    # `watchers_of()` and `watchers_of_any()` USED TO LIVE HERE AND WERE DELETED
    # (2026-12-03). Both answered from the MASTER watchlist — every portfolio the user has —
    # so an alert reached users for tickers they had moved out of their current portfolio
    # (owner: "i got some alerts from a ticker that's not in my current portfolio. and it's
    # wrong"). Left in place, the next sender would have wired the broad one back in.
    # Ticker audiences go through `_read_portfolio_holders` / `_active_holdings`; whale
    # audiences through `followers_of_whale` alone.

    # `asset_type_of()` USED TO LIVE HERE AND WAS DELETED. It read the modal
    # `watchlist_items.asset_type` for a ticker — selecting on `ticker` ALONE, with no
    # user scope, over an arbitrary 50 rows. That column is written by
    # `POST/PATCH /api/v1/tracking/holdings`, whose `asset_type` is a bare
    # `Optional[str]` with no enum and no validator, on `.guestAllowed` routes that
    # resolve a signed-out caller from the CLIENT-CHOSEN `X-Guest-Id` header. So the
    # value it returned was attacker-writable, and it decided where OTHER users'
    # notifications opened.
    #
    # It survived only because it was nearly unreachable (one `notify_watchers` caller
    # that supplied no `asset_type`). Left in place it would have been wired back into
    # the routing path by the next person who needed an asset type — so it is gone
    # rather than merely unused. `detect_asset_class` (pure) plus `_is_etf`
    # (FMP-sourced, server-written) answer the same question without trusting a client.

    def _holders_of(self, user_ids: Sequence[str], dedup_keys: Sequence[str]) -> set:
        """Which of `user_ids` hold a ledger row under any of `dedup_keys`, whatever its state:
        a row is a user told, or about to be. RAISES on a failed read, because an empty answer
        reads the same as "nobody was told".

        Reads the `(user_id, dedup_key)` unique index. One read per `_BATCH` users stays far
        under PostgREST's 1,000-row clamp while the caller names a few keys. Each batch is a
        read, so a transient edge failure is read again in place (`retry_idempotent_sync`):
        any one of them failing would otherwise cost every watcher of the ticker this try.
        """
        holders: set = set()
        keys = list(dedup_keys)
        for chunk in _chunks(list(user_ids)):
            wanted = list(chunk)
            rows = retry_idempotent_sync(
                lambda wanted=wanted: (
                    self.supabase.table(TABLE)
                    .select("user_id")
                    .in_("user_id", wanted)
                    .in_("dedup_key", keys)
                    .execute()
                    .data
                ),
                what=f"who of {len(wanted)} user(s) holds {keys}",
                logger=logger,
            ) or []
            holders.update(r["user_id"] for r in rows if r.get("user_id"))
        return holders

    def _is_etf(self, ticker: str) -> bool:
        """Does the locally cached company profile say this symbol is a fund?

        The one asset class a SYMBOL cannot reveal. `detect_asset_class` reads "^GSPC"
        as an index and "BTCUSD" as a coin, but nothing about "SPY" says fund — and
        13F and congressional filings are full of them (SPY, QQQ and IWM are among the
        most-held 13F positions), so every one of those alerts opened `TickerDetailView`
        to render equity fundamentals for an ETF.

        `isEtf` / `isFund` on the FMP profile are what `home_dashboard_service` already
        calls "the only reliable bulk source for these". Read from
        `company_profile_cache`, never from FMP: this sits on the notification send path
        and must not add an upstream call per ticker.

        ⚠️ ONLY A DEFINITE ANSWER IS EVER MEMOISED, and "no flags present" is not one.

        Three writers share `company_profile_cache.profile_json` on the same `ticker` key.
        `whale_service` stores the raw FMP profile WHOLE (`upsert(on_conflict="ticker")`;
        it carries `isEtf`/`isFund`). Since 2026-10-09 the other two MERGE into the row
        they read (`company_facts_service.merge_profile_row`): the Overview's
        `stock_overview_service._upsert_company_profile_db` — reached from every
        ticker-detail view, so much the more frequent writer — lays its FORMATTED dict
        (description / ceo / founded / sector / …) over the row, copies the flags only
        when its own profile read returned real bools (`fund_flags`) and otherwise keeps
        the row's; `company_facts_service` adds its blocks the same way. So a detail view no
        longer erases the flags — but a row can still lack them: no row yet, a row written
        before the flags were copied, or one whose every writer's profile read came back
        without them.

        So three outcomes are genuinely different and must not collapse into two:
          * flags present and truthy → True, cacheable;
          * flags present and falsey → False, cacheable;
          * no row, or a row with NEITHER key → UNKNOWN, and NOT cacheable.

        Caching that third case is what would have made this worse than useless: the memo
        has no TTL and the service is a process-lifetime singleton, so ONE lookup before
        the profile landed — or, while the Overview still replaced the row whole, any lookup
        after a detail view had trimmed the flags away — pinned "not a fund" until the next
        deploy. A 13F alert for SPY fired before
        anyone had opened SPY would have routed every later SPY notification to the equity
        screen for the life of that instance.

        Unknown routes exactly as False (no upgrade, the route stays "stock"), which is
        the pre-existing behaviour. It simply is not remembered.
        """
        key = (ticker or "").strip().upper()
        if not key:
            return False
        # Lazily, via `__dict__`, rather than reading an attribute `__init__` set. Tests
        # in this repo routinely build this service with `object.__new__` and assign only
        # `supabase`, so an `__init__`-only attribute is an AttributeError on every one of
        # them — and inside `notify_users`, which promises never to raise, that would be
        # swallowed and read as "delivered 0".
        cache: Dict[str, bool] = self.__dict__.setdefault("_etf_cache", {})
        cached = cache.get(key)
        if cached is not None:
            return cached
        try:
            rows = (
                self.supabase.table("company_profile_cache")
                .select("profile_json")
                .eq("ticker", key)
                .limit(1)
                .execute()
                .data
                or []
            )
        except Exception as e:
            # Best-effort, and deliberately NOT cached: a transient read error must not
            # pin "not an ETF" for the rest of the process's life.
            logger.warning(
                "push: ETF lookup failed for %s (%s: %s) — routing without it",
                key, type(e).__name__, e,
            )
            return False

        profile = (rows[0].get("profile_json") if rows else None) or {}
        if not isinstance(profile, dict) or (
            "isEtf" not in profile and "isFund" not in profile
        ):
            # UNKNOWN: no row yet, or a row whose flags a formatted write dropped.
            # Answer "not a fund" for THIS send and remember nothing.
            return False

        verdict = bool(profile.get("isEtf") or profile.get("isFund"))
        if len(cache) < self._ETF_CACHE_MAX:
            cache[key] = verdict
        return verdict

    def resolve_route_asset_type(
        self, ticker: str, current: Optional[str]
    ) -> Optional[str]:
        """A better `asset_type` than the one the sender supplied, or None.

        ONLY EVER UPGRADES. `"stock"` is the weakest claim a route can make — it is also
        what the iOS router falls back to when the key is missing entirely — so it is the
        only value this will replace. A sender that knows better (price alerts read the
        type off their own row; `ticker_route` classifies the symbol) always wins, and a
        crypto or index route can never be turned back into an equity here.

        Two sources, in order, neither of them an FMP call:
          1. `detect_asset_class` — PURE, symbol-only, no I/O;
          2. the cached company profile's `isEtf` / `isFund`, for the one class a symbol
             cannot reveal.

        ⚠️ `watchlist_items.asset_type` IS DELIBERATELY NOT CONSULTED, even though
        `asset_type_of` reads exactly that and this is where it would naturally go.

        That column is written by `POST/PATCH /api/v1/tracking/holdings`, whose body
        field is a bare `Optional[str]` with no enum and no validator, on routes that
        take `get_watchlist_identity` — i.e. `.guestAllowed`, resolving a signed-out
        caller to a uuid5 of the CLIENT-CHOSEN `X-Guest-Id` header (auth.md §1a). And
        `asset_type_of` selects on `ticker` alone with NO user scope, taking the mode
        over an arbitrary 50 rows. So anyone able to rotate a header can decide where
        EVERY OTHER USER's notifications for that ticker land — a cross-tenant write
        with no account and no rate limit behind it.

        That read used to be nearly dead (it ran only for a `notify_watchers` caller
        that supplied no `asset_type`); routing it through this method would have made
        it run for every ticker notification in the system, which is what turned a
        latent weakness into a live one. `company_profile_cache` is FMP-sourced and
        server-written, so it answers the ETF question without trusting a client.

        Returns None when nothing better is known.
        """
        cur = (current or "").strip().lower()
        if cur and cur != "stock":
            return None
        symbol = (ticker or "").strip().upper()
        if not symbol:
            return None
        detected = detect_asset_class(symbol)
        if detected != "stock":
            return detected
        return "etf" if self._is_etf(symbol) else None

    def _read_whale_followers(self, whale_id: str) -> List[str]:
        """User ids following a whale — the WHOLE audience of its 13F / Congress alerts
        (owner, 2026-12-03: "for Whale, they should do alert or notification for the whale
        they followed only"). Holding a ticker in the filing no longer qualifies anyone,
        and a follower whose plan hides this investor is left out (`_within_plan`).

        RAISES on a failed read (after the in-place retry): the whale phase holds its cursor
        on it so the filing is read again next run (`smart_money_sender._run_whale_phase`),
        and the admin preview answers 503. `followers_of_whale` is the logging form."""
        # Whole audience; the cap lands after the preference filter in `_notify_users_inner`.
        rows = retry_idempotent_sync(
            lambda: fetch_all_rows(
                lambda: (
                    self.supabase.table("whale_follows")
                    .select("user_id")
                    .eq("whale_id", whale_id)
                ),
                order_by="id", what=f"followers of whale {whale_id}",
                max_pages=MAX_AUDIENCE_SCAN_PAGES,
            ),
            what=f"followers of whale {whale_id}", logger=logger,
        ) or []
        users = list(dict.fromkeys(r["user_id"] for r in rows if r.get("user_id")))
        covered = self._within_plan({(u, whale_id) for u in users})
        if len(covered) < len(users):
            logger.info(
                "push: whale %s: %d of %d follower(s) not told — their plan hides this investor",
                whale_id, len(users) - len(covered), len(users),
            )
        return [u for u in users if (u, whale_id) in covered]

    def _within_plan(self, pairs: Set[Tuple[str, str]]) -> Set[Tuple[str, str]]:
        """The (user_id, whale_id) follows among `pairs` that the user's plan covers.

        Owner, 2026-12-19: "Stop those alerts". After a downgrade the extra follows stay in
        `whale_follows` while the activity feed hides them, and the phone must match the feed:
        one rule, `entitlements.covered_whale_follows`. RAISES on a failed read, never guesses:
        "Free" would lose a paying reader's alert and "Max" would send a hidden one."""
        users = sorted({u for u, _ in pairs})
        tiers: Dict[str, Optional[str]] = {}
        for chunk in _chunks(users):
            for r in self._read_all(f"plans of {len(chunk)} user(s)", lambda chunk=chunk: fetch_all_rows(
                lambda: self.supabase.table("users").select("id, tier").in_("id", list(chunk)),
                order_by="id", what="plans of whale followers",
            )):
                tiers[str(r.get("id") or "").lower()] = r.get("tier")
        # No row reads as Free, as it does everywhere else a plan is judged.
        limited = [u for u in users if whale_follow_limit(tiers.get(u.lower())) is not None]
        follows: Dict[str, Set[str]] = {}
        for chunk in _chunks(limited):
            for r in self._read_all(f"follows of {len(chunk)} user(s)", lambda chunk=chunk: fetch_all_rows(
                lambda: (
                    self.supabase.table("whale_follows")
                    .select("user_id, whale_id").in_("user_id", list(chunk))
                ),
                order_by="id", what="every follow of whale followers",
            )):
                if r.get("whale_id"):
                    follows.setdefault(str(r.get("user_id") or "").lower(), set()).add(
                        str(r["whale_id"]).lower())
        over = {u for u in limited
                if len(follows.get(u.lower(), ())) > whale_follow_limit(tiers.get(u.lower()))}
        if not over:
            return set(pairs)
        # By NAME over the investors asked about, not `whale_service.free_tier_whale_id`: that
        # answers None for a failed read and a missing row alike.
        asked = sorted({w for u, w in pairs if u in over})
        free_whale_id = next(
            (str(r["id"]).lower() for chunk in _chunks(asked)
             for r in self._read_all(f"names of {len(chunk)} whale(s)", lambda chunk=chunk: fetch_all_rows(
                 lambda: self.supabase.table("whales").select("id, name").in_("id", list(chunk)),
                 order_by="id", what="whale names",
             ))
             if r.get("id") and is_free_tier_whale(r.get("name"))), None)
        covered = {
            u: set(covered_whale_follows(follows[u.lower()], tiers.get(u.lower()), free_whale_id))
            for u in over
        }
        return {(u, w) for u, w in pairs if u not in over or w.lower() in covered[u]}

    @staticmethod
    def _read_all(what: str, read: Callable[[], List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        """One paged read with the in-place retry. Raises when it still fails."""
        return retry_idempotent_sync(read, what=what, logger=logger) or []

    def followers_of_whale(self, whale_id: str) -> List[str]:
        """`_read_whale_followers`, a failed read logged at ERROR and answered as nobody —
        never anyone else instead. A caller that must not lose the event on a blip (the whale
        phase) uses the raising form."""
        try:
            return self._read_whale_followers(whale_id)
        except Exception as e:
            logger.error(
                "push: whale-follower lookup failed for %s (%s: %s) — no alerts this cycle",
                whale_id, type(e).__name__, e, exc_info=True,
            )
            return []

    def _follows_among(
        self, user_ids: Sequence[str], whale_ids: Sequence[str],
    ) -> set:
        """Which (user_id, whale_id) pairs among these still FOLLOW, on a plan that still
        shows that investor (`_within_plan`). RAISES on a failed read.

        The quiet-hours wake's re-check for `AUDIENCE_WHALE_FOLLOWERS` rows (owner,
        2026-12-03: "Re-check at send (Recommended)"): a user who unfollowed overnight is not
        buzzed about that investor in the morning."""
        users = list(dict.fromkeys(str(u) for u in (user_ids or []) if u))
        whales = list(dict.fromkeys(str(w) for w in (whale_ids or []) if w))
        if not users or not whales:
            return set()
        wanted_whales = {w.lower(): w for w in whales}
        found: set = set()
        for chunk in _chunks(users):
            wanted_users = list(chunk)
            in_chunk = {u.lower(): u for u in wanted_users}
            rows = retry_idempotent_sync(
                lambda wanted_users=wanted_users: fetch_all_rows(
                    lambda: (
                        self.supabase.table("whale_follows")
                        .select("user_id, whale_id")
                        .in_("user_id", wanted_users)
                        .in_("whale_id", whales)
                    ),
                    order_by="id", what=f"follows of {len(wanted_users)} user(s)",
                    max_pages=(len(wanted_users) * len(whales)) // PAGE_SIZE + 2,
                ),
                what=f"follows of {len(wanted_users)} user(s)", logger=logger,
            ) or []
            for r in rows:
                uid = in_chunk.get(str(r.get("user_id") or "").lower())
                wid = wanted_whales.get(str(r.get("whale_id") or "").lower())
                if uid is not None and wid is not None:
                    found.add((uid, wid))
        return self._within_plan(found)

    # ── whether ──────────────────────────────────────────────────────

    # Per-key default for an ABSENT preference, mirroring each toggle's declared iOS
    # default. A blanket `True` was wrong for exactly two keys, and it was latent rather
    # than harmless: the client's `currentBlob()` omits any key the user has never
    # touched, so a user who never opened Notification Settings has NO row entry for
    # these — and both render as OFF in the UI. The instant a dispatcher is wired up,
    # that user is opted INTO something the app shows as off.
    #
    # Derived from the registry rather than hand-written, so a new kind cannot forget
    # to declare its default. `NotificationsSettingsView.swift`'s `preferenceDefaults`
    # is the iOS mirror; `tests/test_notification_kinds.py` pins them together.
    _PREFERENCE_DEFAULTS = {k: v for k, v in preference_defaults().items() if v is False}

    @staticmethod
    def _coerce_toggle(value: Any, default: bool, *, key: str, user_id: str) -> bool:
        """Read a preference value as a bool WITHOUT truthiness-casting it.

        `bool("false")` is True, so a string-typed toggle — from another client, a
        hand-edited row, or a future client bug — would silently RE-ENABLE a
        notification the user turned off. Nothing between here and the DB enforces the
        value's type.
        """
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() not in {"false", "0", "no", "off", ""}
        if isinstance(value, (int, float)):
            return value != 0
        logger.warning(
            "push: preference %s for user=%s has unreadable type %s — "
            "falling back to the declared default (%s)",
            key, user_id, type(value).__name__, default,
        )
        return default

    def preference_enabled(self, user_id: str, key: str) -> bool:
        """Whether `user_id` wants this category (single-user read).

        Kept for the single-recipient path and for callers outside a fan-out. The
        batched path uses `_decide` against a pre-fetched blob instead.

        Absent preference → that key's declared iOS default. A FAILED read returns the
        same default: the alternative is silently withholding notifications a user
        asked for because of a transient DB blip, which is indistinguishable from the
        feature being broken.
        """
        default = self._PREFERENCE_DEFAULTS.get(key, True)
        try:
            rows = (
                self.supabase.table("user_settings")
                .select("preferences")
                .eq("user_id", user_id)
                .limit(1)
                .execute()
                .data
                or []
            )
        except Exception as e:
            logger.warning(
                "push: settings read failed for user=%s key=%s (%s: %s) — "
                "falling back to the declared default (%s)",
                user_id, key, type(e).__name__, e, default,
            )
            return default
        if not rows:
            return default
        return self._coerce_toggle(
            (rows[0].get("preferences") or {}).get(key),
            default, key=key, user_id=user_id,
        )

    # ── batched resolve ──────────────────────────────────────────────

    def _preferences_bulk(self, user_ids: Sequence[str]) -> Dict[str, Optional[dict]]:
        """user_id → preferences blob. `None` means the read FAILED for that batch
        (distinct from `{}`, which means the user genuinely has no saved preferences)."""
        out: Dict[str, Optional[dict]] = {}
        for chunk in _chunks(list(user_ids)):
            try:
                rows = (
                    self.supabase.table("user_settings")
                    .select("user_id, preferences")
                    .in_("user_id", list(chunk))
                    .execute()
                    .data
                    or []
                )
            except Exception as e:
                logger.warning(
                    "push: bulk settings read failed for %d user(s) (%s: %s) — "
                    "falling back to declared defaults",
                    len(chunk), type(e).__name__, e,
                )
                for uid in chunk:
                    out[uid] = None
                continue
            by_id = {}
            for r in rows:
                prefs = r.get("preferences")
                # A hand-edited row can hold a string or a list here. Anything that is
                # not a mapping is unusable as a preference blob; treat it as empty so
                # every key falls back to its declared default rather than raising
                # inside the fan-out.
                by_id[r["user_id"]] = prefs if isinstance(prefs, dict) else {}
            for uid in chunk:
                out[uid] = by_id.get(uid, {})
        return out

    def _devices_bulk(self, user_ids: Sequence[str]) -> Dict[str, Optional[List[dict]]]:
        """user_id → its APNs tokens with their per-token environment, newest
        `MAX_DEVICES_PER_USER`. `None` means the read FAILED for that batch (distinct from `[]`,
        which means the user has no registered device).

        The environment matters: a token minted by a DEBUG build is bound to the APNs
        sandbox host, and routing it to production yields BadDeviceToken.
        """
        out: Dict[str, Optional[List[dict]]] = {uid: [] for uid in user_ids}
        for chunk in _chunks(list(user_ids)):
            wanted = list(chunk)
            try:
                # PAGED: past PostgREST's ~1,000-row clamp one account with many tokens left
                # the others in its chunk looking like they had no phone.
                rows = retry_idempotent_sync(
                    lambda wanted=wanted: fetch_all_rows(
                        lambda: (
                            self.supabase.table("device_tokens")
                            .select("id, user_id, token, environment, updated_at")
                            .in_("user_id", wanted)
                        ),
                        order_by="id", what=f"device tokens of {len(wanted)} user(s)",
                    ),
                    what=f"device tokens of {len(wanted)} user(s)", logger=logger,
                )
            except Exception as e:
                logger.warning(
                    "push: bulk device-token read failed for %d user(s) (%s: %s)",
                    len(chunk), type(e).__name__, e,
                )
                for uid in wanted:
                    out[uid] = None
                continue
            by_user: Dict[str, List[dict]] = {}
            for r in rows:
                if r.get("token"):
                    by_user.setdefault(r["user_id"], []).append(r)
            for uid, mine in by_user.items():
                if len(mine) > MAX_DEVICES_PER_USER:
                    logger.warning(
                        "push: user=%s has %d registered devices — sending to the newest %d",
                        uid, len(mine), MAX_DEVICES_PER_USER,
                    )
                    mine.sort(key=lambda r: str(r.get("updated_at") or ""), reverse=True)
                out[uid] = [
                    {"token": r["token"], "environment": r.get("environment")}
                    for r in mine[:MAX_DEVICES_PER_USER]
                ]
        return out

    def _category_counts_bulk(
        self,
        user_ids: Sequence[str],
        category: str,
        cutoffs: Dict[str, datetime],
    ) -> Dict[str, int]:
        """How many notifications in `category` each user has been SENT since their own
        local midnight.

        One query per batch over a fixed 48-hour window, then bucketed per user against
        their individual cutoff — the cutoffs differ per user (each is their own
        midnight), so a single `gte` cannot express them all.

        Counts only rows with `sent_at IS NOT NULL`: a deferred, capped or dry-run row
        must not consume the budget it was never delivered against.
        """
        counts: Dict[str, int] = {uid: 0 for uid in user_ids}
        window_start = (
            datetime.now(timezone.utc) - timedelta(hours=_COUNT_LOOKBACK_HOURS)
        ).isoformat()
        for chunk in _chunks(list(user_ids)):
            # Bounded, but generously: under-counting would silently OVER-send, which is
            # the direction that costs a user's trust. `_DAILY_COUNT_PROBE` rows per user
            # is far more than any cap.
            limit = len(chunk) * _DAILY_COUNT_PROBE
            try:
                # PAGED. `.limit(10_000)` was clamped to ~1,000 rows by PostgREST, so the
                # `>= limit` probe below could never fire and users whose rows fell past
                # the clamp were counted at 0 — the per-category cap failed open and
                # over-sent, silently.
                rows = fetch_all_rows(
                    lambda: self.supabase.table(TABLE)
                    .select("id, user_id, sent_at")
                    .in_("user_id", list(chunk))
                    .eq("category", category)
                    .not_.is_("sent_at", "null")
                    .gte("sent_at", window_start),
                    order_by="id",
                    what=f"push: {category} daily counts",
                    max_pages=max(1, -(-limit // PAGE_SIZE)),
                )
            except Exception as e:
                # Fail OPEN (0 = "none yet"). A DB blip silencing someone's alerts is a
                # worse, harder-to-diagnose failure than one extra notification, and the
                # dedup claim still prevents actual repeats.
                logger.warning(
                    "push: bulk %s count read failed for %d user(s) (%s: %s) — not capping",
                    category, len(chunk), type(e).__name__, e,
                )
                continue
            if len(rows) >= limit:
                logger.warning(
                    "push: %s count probe hit its %d-row limit — per-user counts may be "
                    "under-reported this cycle (fails open, so at worst a few extra sends)",
                    category, limit,
                )
            for r in rows:
                uid = r.get("user_id")
                cutoff = cutoffs.get(uid)
                raw = r.get("sent_at")
                if not uid or cutoff is None or not raw:
                    continue
                try:
                    stamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                except ValueError:
                    continue
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                if stamp >= cutoff:
                    counts[uid] = counts.get(uid, 0) + 1
        return counts

    def unread_counts_bulk(self, user_ids: Sequence[str]) -> Dict[str, Optional[int]]:
        """user_id → unread DELIVERED inbox count, for the APNs badge. `None` means the read
        FAILED for that batch, and the caller sends no badge.

        Server-computed on purpose. Incrementing client-side drifts the moment a
        notification is delivered and never opened, and the badge is the one piece of
        notification state a user sees without launching the app.

        ⚠️ **`sent` only.** The inbox row is written BEFORE delivery is attempted, so this
        table also holds rows in `deferred` / `no_device` / `dry_run` / `failed` / `pending`
        — notifications the user was never shown. Counting those put a number on the app
        icon for something that does not exist anywhere on the phone, which is exactly the
        "there is no notification but it still shows 1" report. The in-app inbox still LISTS
        every row regardless of state; only the badge is restricted, because a badge is a
        promise that something is there to look at.

        ⚠️ The bound is PER 200-USER CHUNK — `len(chunk) × 50` rows (10 pages) over the whole
        `IN` list — NOT per user; this docstring used to claim a per-user limit the code never
        implemented (F17-10). What changed from the original shape is the ORDER: rows are read
        in uuid (`id`) order, so when a chunk overflows the loss is spread across its users
        and badges read LOW rather than one user consuming the budget and everyone after them
        reading 0 (which APNs treats as "clear the icon"). Overflow is logged below, and the
        inbox re-syncs the badge on next open, so exactness past 10,000 unread rows per chunk
        is not a product requirement. An exact count would be a `GROUP BY user_id` RPC;
        PostgREST aggregates are off on this project.
        """
        counts: Dict[str, Optional[int]] = {uid: 0 for uid in user_ids}
        for chunk in _chunks(list(user_ids)):
            limit = len(chunk) * _DAILY_COUNT_PROBE
            try:
                # PAGED (see `_category_counts_bulk`): the old `.order("user_id").limit(N)`
                # was clamped to ~1,000 rows, and the ordering made it deterministic — the
                # lowest-uuid users consumed the page and everyone after them got badge 0,
                # which APNs treats as "clear the icon badge".
                rows = retry_idempotent_sync(
                    lambda wanted=list(chunk), limit=limit: fetch_all_rows(
                        lambda: self.supabase.table(TABLE)
                        .select("id, user_id")
                        .in_("user_id", wanted)
                        .is_("read_at", "null")
                        .eq("push_state", STATE_SENT),
                        order_by="id",
                        what="push: unread counts",
                        max_pages=max(1, -(-limit // PAGE_SIZE)),
                    ),
                    what="push: unread counts", logger=logger,
                )
                if len(rows) >= limit:
                    logger.warning(
                        "push: unread probe hit its %d-row limit for %d user(s) — some "
                        "badges may read low this cycle",
                        limit, len(chunk),
                    )
            except Exception as e:
                logger.warning(
                    "push: bulk unread count failed for %d user(s) (%s: %s) — badge omitted",
                    len(chunk), type(e).__name__, e,
                )
                for uid in chunk:
                    counts[uid] = None
                continue
            for r in rows:
                uid = r.get("user_id")
                if uid:
                    counts[uid] = (counts.get(uid) or 0) + 1
        return counts

    def _cap_after_preferences(
        self,
        users: List[str],
        kind: NotificationKind,
        dedup_key: "str | Callable[[str], str]",
        now: datetime,
    ) -> List[str]:
        """Filter an over-cap audience on `decide` step 1 (toggle + master), then cap the
        survivors at `MAX_RECIPIENTS_PER_SCOPE` with a ROTATING cut.

        Rotating: sorted by a hash of (user id, event key), so the tail excluded on one
        event is not the same tail on the next — a fixed order starved the same users on
        every alert. Users whose preference read FAILED keep their declared default (the
        same fallback `decide` applies). Logs how many survivors were cut, by name of kind.
        """
        import hashlib

        prefs = self._preferences_bulk(users)
        survivors: List[str] = []
        for uid in users:
            blob = prefs.get(uid) or {}
            keep = True
            for key in (kind.preference_key, kind.master_preference_key):
                if not key:
                    continue
                default = self._PREFERENCE_DEFAULTS.get(key, True)
                if not self._coerce_toggle(blob.get(key), default, key=key, user_id=uid):
                    keep = False
                    break
            if keep:
                survivors.append(uid)
        if len(survivors) <= MAX_RECIPIENTS_PER_SCOPE:
            return survivors
        salt = dedup_key("") if callable(dedup_key) else str(dedup_key)
        salt = salt or now.date().isoformat()
        survivors.sort(key=lambda u: hashlib.sha1(f"{u}:{salt}".encode("utf-8")).hexdigest())
        cut = survivors[MAX_RECIPIENTS_PER_SCOPE:]
        logger.warning(
            "push: kind=%s has %d opted-in recipients — notifying %d this cycle, %d cut by "
            "the per-scope cap (rotating by event key; first cut: %s)",
            kind.key, len(survivors), MAX_RECIPIENTS_PER_SCOPE, len(cut), cut[:3],
        )
        return survivors[:MAX_RECIPIENTS_PER_SCOPE]

    def resolve_recipients(
        self,
        user_ids: Sequence[str],
        kind: NotificationKind,
        now: datetime,
    ) -> Dict[str, _Recipient]:
        """Three bulk queries instead of four per recipient. See the module docstring."""
        ids = list(dict.fromkeys(user_ids))
        prefs = self._preferences_bulk(ids)

        recipients: Dict[str, _Recipient] = {}
        cutoffs: Dict[str, datetime] = {}
        for uid in ids:
            blob = prefs.get(uid)
            known = blob is not None
            blob = blob or {}
            recipients[uid] = _Recipient(
                user_id=uid, preferences=blob, preferences_known=known
            )
            cutoffs[uid] = qh.local_day_start_utc(now, qh.resolve_timezone(blob))

        cap = category_cap(kind.category, settings.PUSH_MAX_ALERTS_PER_USER_PER_DAY)
        if cap is not None:
            for uid, count in self._category_counts_bulk(ids, kind.category, cutoffs).items():
                if uid in recipients:
                    recipients[uid].category_sent_today = count

        for uid, devices in self._devices_bulk(ids).items():
            if uid in recipients:
                recipients[uid].devices = devices or []
                recipients[uid].devices_known = devices is not None
        for uid, unread in self.unread_counts_bulk(ids).items():
            if uid in recipients:
                recipients[uid].unread_known = unread is not None
                unread = unread or 0
                recipients[uid].unread = unread
                # +1 for the row `claim_send` is about to insert — this runs BEFORE it.
                recipients[uid].badge = unread + 1

        return recipients

    # ── the decision ─────────────────────────────────────────────────

    def decide(
        self, recipient: _Recipient, kind: NotificationKind, now: datetime
    ) -> Decision:
        """Pure-ish: preference → cap → quiet hours. No I/O, no claim, no send.

        Exposed separately so the admin preview endpoint can answer "who WOULD get
        this, and why not?" without claiming or sending anything. That is where the
        bugs actually live — the audience selector and the materiality gate, not the
        APNs POST.

        ORDER IS LOAD-BEARING. The cap is evaluated before the claim (which happens in
        the caller) so a suppressed alert does not burn the dedup slot: the user should
        still be able to receive that key's alert tomorrow.

        Two exceptions, both for a night-hold kind (`NotificationKind.night_hold_by_default`):

          * held past the user's midnight, it buzzes on a later day than this one, so this day's
            count says nothing about it: the row is parked whatever that count, and the flush
            applies the cap of the day it wakes on (a row capped there stays in the inbox).
            Judged here, a result landing at 23:30 behind four earlier alerts got no row at all,
            while the same result at 00:30 went out at 07:00 against a fresh budget;
          * with the preference read failed (`_Recipient.preferences_known`), ET's daytime may
            be the user's night, from Berlin to Tokyo. So a row that would go out now is parked
            for the next flush instead (reason `preferences_unread`), which reads the
            settings again and judges it on the user's own clock; a second failed read sends it
            then, a minute late, whatever the hour by then (one parked in the minute before
            22:00 ET can go out just after it). In ET's own night it is still parked to ET's
            07:00, so a second failed read sends it in New York's morning, not its night. Such a
            park holds the report's key on a guess: if the flush finds the kind turned off, the
            row goes on as the kind sharing its key that the user takes, or is deleted
            (`flush_deferred`).
        """
        uid = recipient.user_id
        prefs = recipient.preferences

        # 1. The user's own toggle, then the group master. Either being off suppresses:
        #    turning off "Smart Money" must silence all three of its children even
        #    though each keeps its own key.
        for key in (kind.preference_key, kind.master_preference_key):
            if not key:
                continue
            default = self._PREFERENCE_DEFAULTS.get(key, True)
            if not self._coerce_toggle(prefs.get(key), default, key=key, user_id=uid):
                return Decision(uid, False, f"preference_off:{key}")

        # Quiet hours are read before the cap, because a night-hold kind's wake decides which
        # day's cap it meets; they are applied after it (step 3).
        wake, wakes_another_day = self._quiet_wake(recipient, kind, now)

        # 2. Per-category daily volume, counted in the user's own timezone: today's, unless a
        #    night-hold kind is held past the user's midnight (the flush applies that day's).
        capped = self._cap_reason(recipient, kind)
        if capped and not (kind.night_hold_by_default and wakes_another_day):
            return Decision(uid, False, capped)

        # 3. Quiet hours DEFER; they never drop. The ledger row is still written, so
        #    the in-app inbox shows it immediately — only the buzz waits. A night-hold kind
        #    keeps the default night for a user who never set them; a toggle they did touch
        #    is their answer, off included.
        if wake is not None:
            return Decision(uid, False, "quiet_hours", deliver_after=wake)

        # 4. A night-hold kind whose preference read failed is never sent on ET's word alone. Its
        #    own reason, so the fan-out's log line does not count it as quiet hours at 16:05 ET.
        if kind.night_hold_by_default and not recipient.preferences_known:
            return Decision(uid, False, "preferences_unread", deliver_after=now)

        return Decision(uid, True, "ok")

    @staticmethod
    def _cap_reason(recipient: _Recipient, kind: NotificationKind) -> Optional[str]:
        """`cap_reached:<category>:<n>` when the recipient's day is at the cap, else None."""
        cap = category_cap(kind.category, settings.PUSH_MAX_ALERTS_PER_USER_PER_DAY)
        if cap is not None and recipient.category_sent_today >= cap:
            return f"cap_reached:{kind.category}:{cap}"
        return None

    def _quiet_wake(
        self, recipient: _Recipient, kind: NotificationKind, now: datetime
    ) -> Tuple[Optional[datetime], bool]:
        """When quiet hours let this out, and whether that is on a later day of the user's own
        than `now`: `(None, False)` when nothing holds it now."""
        if not kind.respects_quiet_hours:
            return None, False
        prefs = recipient.preferences
        try:
            tz = qh.resolve_timezone(prefs)
            window = qh.resolve_window(prefs)
            if kind.night_hold_by_default and qh.quiet_hours_never_set(prefs):
                window = qh.NIGHT_HOLD_WINDOW
            if not qh.is_within(window, now.astimezone(tz)):
                return None, False
            wake = qh.next_end_utc(window, now, tz)
            if wake is None:
                return None, False
            # Calendar dates on the user's clock, the day the cap counts (`local_day_start_utc`).
            return wake, wake.astimezone(tz).date() > now.astimezone(tz).date()
        except Exception as e:
            # Fail to NOT QUIET. A bug in the wraparound math must not silently
            # queue every notification forever; the caps still bound the volume.
            logger.warning(
                "push: quiet-hours evaluation failed for user=%s (%s: %s) — "
                "treating as not quiet",
                recipient.user_id, type(e).__name__, e,
            )
            return None, False

    # ── once ─────────────────────────────────────────────────────────

    def claim_send(
        self,
        user_id: str,
        dedup_key: str,
        *,
        kind: Optional[str] = None,
        category: Optional[str] = None,
        title: str = "",
        body: str = "",
        route: Optional[Dict[str, Any]] = None,
        push_state: str = STATE_PENDING,
        deliver_after: Optional[datetime] = None,
        verdict: Optional[Dict[str, str]] = None,
    ) -> bool:
        """Claim the right to send. True = you may send; False = already sent.

        The INSERT is the lock: a unique (user_id, dedup_key) means a concurrent or
        repeat attempt conflicts and returns None, with no coordination between
        instances. Claimed BEFORE the send, deliberately — the failure mode of
        claiming first is a rare missed alert, and of sending first is a duplicate.
        Missing one is forgivable; buzzing twice is not.

        A failed claim round-trip returns False (do NOT send) for the same reason, after a
        transient error is retried. The retry can meet a 23505 raised by this call's own first
        INSERT, whose reply was lost: the row is ours only when it carries the `id` minted here.
        An untouched `pending` row is no proof — another instance mid-send looks the same.

        `verdict`, when given, gets `["outcome"]`: OUTCOME_CLAIMED / OUTCOME_DUPLICATE /
        OUTCOME_CLAIM_FAILED / OUTCOME_NO_ACCOUNT — all but the first are the same False here.
        """
        verdict = {} if verdict is None else verdict
        row_id = str(uuid.uuid4())
        row: Dict[str, Any] = {
            "id": row_id,
            "user_id": user_id,
            "dedup_key": dedup_key,
            "kind": kind or "unknown",
            "category": category or "unknown",
            "title": title,
            # Defensive ceiling only — see LEDGER_BODY_LIMIT. The banner's own, much shorter
            # bound is applied at the APNs boundary, so the row keeps the full text for the
            # detail screen to show.
            "body": truncate_for_banner(body, LEDGER_BODY_LIMIT),
            "route": route or {},
            "push_state": push_state,
        }
        if deliver_after is not None:
            row["deliver_after"] = deliver_after.isoformat()
        maybe_landed = False
        for attempt in range(DEFAULT_ATTEMPTS):
            try:
                self.supabase.table(TABLE).insert(row).execute()
                verdict["outcome"] = OUTCOME_CLAIMED
                return True
            except Exception as e:
                # Prefer the STRUCTURED code: supabase-py raises `APIError` with
                # `.code == "23505"` (unique_violation) — verified empirically against a
                # live composite-PK insert. Matching on the message text alone would be
                # one wording change away from treating every duplicate as an unknown
                # error, which fails safe (no send) but would silently suppress alerts
                # forever with only a warning to show for it. The substring check stays as
                # a fallback for any client that surfaces the error differently.
                msg = str(e).lower()
                if (getattr(e, "code", None) == "23505"
                        or "duplicate key" in msg or "23505" in msg):
                    if attempt == 0:
                        verdict["outcome"] = OUTCOME_DUPLICATE
                        return False   # already sent — the normal, expected path
                    verdict["outcome"] = self._whose_claim(user_id, dedup_key, row_id)
                    if verdict["outcome"] == OUTCOME_CLAIM_FAILED:
                        self._recover_if_landed(row)
                    return verdict["outcome"] == OUTCOME_CLAIMED
                if getattr(e, "code", None) == "23503":
                    logger.info("push: user=%s has no account — key=%s not sent",
                                user_id, dedup_key)
                    verdict["outcome"] = OUTCOME_NO_ACCOUNT
                    return False
                transient = is_transient_supabase_error(e)
                maybe_landed = maybe_landed or transient
                if attempt < DEFAULT_ATTEMPTS - 1 and transient:
                    logger.warning(
                        "push: dedup claim for user=%s key=%s hit a transient error (attempt "
                        "%d/%d, %s: %s) — retrying",
                        user_id, dedup_key, attempt + 1, DEFAULT_ATTEMPTS, type(e).__name__, e,
                    )
                    time.sleep(DEFAULT_BACKOFF_SECONDS * (attempt + 1))
                    continue
                logger.warning(
                    "push: dedup claim failed for user=%s key=%s (%s: %s) — NOT sending",
                    user_id, dedup_key, type(e).__name__, e,
                )
                break
        if maybe_landed:
            self._recover_if_landed(row)
        verdict["outcome"] = OUTCOME_CLAIM_FAILED
        return False

    def _recover_if_landed(self, row: Mapping[str, Any]) -> None:
        """A failed claim whose INSERT may have committed: the caller's next try would meet its own
        row as a duplicate and nothing would send it. The next flush takes it up if it exists; the
        id is this call's own, so the row can be nobody else's."""
        if row.get("push_state") != STATE_PENDING:
            return      # a parked row is already the flush's
        self._remember_unreturned(row, 0, {
            "last_error": SEND_CLAIM_REPLY_LOST, "attempts": 0,
            "deliver_after": datetime.now(timezone.utc).isoformat(),
        })

    def _whose_claim(self, user_id: str, dedup_key: str, row_id: str) -> str:
        """Who holds a key a retried claim found taken: this call (its first INSERT landed and
        only the reply was lost) or someone else. Unreadable → not proven ours, so no send."""
        try:
            rows = retry_idempotent_sync(
                lambda: (
                    self.supabase.table(TABLE)
                    .select("id")
                    .eq("user_id", user_id)
                    .eq("dedup_key", dedup_key)
                    .limit(1)
                    .execute()
                    .data
                ),
                what="who holds a retried claim", logger=logger,
            ) or []
        except Exception as e:
            logger.warning(
                "push: could not read who holds user=%s key=%s after a retried claim (%s: %s) "
                "— NOT sending",
                user_id, dedup_key, type(e).__name__, e,
            )
            return OUTCOME_CLAIM_FAILED
        mine = bool(rows) and str(rows[0].get("id") or "").lower() == row_id
        return OUTCOME_CLAIMED if mine else OUTCOME_DUPLICATE

    def mark_state(
        self,
        user_id: str,
        dedup_key: str,
        state: str,
        *,
        error: Optional[str] = None,
        sent: bool = False,
        only_if_state: Optional[str] = None,
        attempts: Optional[int] = None,
    ) -> bool:
        """Stamp the outcome on a claimed row. Best-effort. False = the write never landed
        (after retries: the patch is fixed, so replaying it converges). True does not say a
        conditional write matched the row.

        `sent_at` is what the per-category cap counts, so it is set ONLY on a real
        delivery — a deferred, dry-run or failed row must not consume the budget.

        `attempts`, when given, is written too: the shutdown requeue gives back the hand-out
        the claim RPC counted (`_return_to_deferred`).

        `only_if_state` makes the write CONDITIONAL (`push_state = only_if_state`). The
        shutdown requeue uses it: a row whose APNs POST was accepted has its `sent` stamp
        written under `asyncio.shield` (see `_deliver` — a queued executor item is NOT
        immune to cancellation, only a started one is), and an unconditional `deferred`
        overwrite from the cancel arm re-delivered it 60 s later on the new process — the
        same "AAPL moved 8%" buzz twice, and a second `sent_at` against the daily cap.

        A failure here is deliberately non-fatal but LOUD: the notification did go out,
        and losing the stamp costs an inbox state and a cap increment, not a duplicate
        (the claim row already exists and blocks a repeat).
        """
        patch: Dict[str, Any] = {"push_state": state}
        if sent:
            patch["sent_at"] = datetime.now(timezone.utc).isoformat()
        if error:
            patch["last_error"] = error[:500]
        if attempts is not None:
            patch["attempts"] = attempts
        def _write() -> None:
            q = (
                self.supabase.table(TABLE)
                .update(patch)
                .eq("user_id", user_id)
                .eq("dedup_key", dedup_key)
            )
            if only_if_state is not None:
                q = q.eq("push_state", only_if_state)
            q.execute()

        try:
            retry_idempotent_sync(_write, what=f"push state {state}", logger=logger)
            return True
        except Exception as e:
            logger.warning(
                "push: could not stamp state=%s for user=%s key=%s (%s: %s) — "
                "the push itself was unaffected",
                state, user_id, dedup_key, type(e).__name__, e,
            )
            return False

    # ── how many already ─────────────────────────────────────────────

    def alerts_sent_today(self, user_id: str, category: Optional[str] = None) -> int:
        """How many alerts this user has already received today, anchored on **ET midnight**.

        ⚠️ DO NOT USE THIS FOR A CAP DECISION. Use `_category_counts_bulk` with cutoffs from
        `quiet_hours.local_day_start_utc`. The per-category daily cap rolls at the USER's
        midnight (`notify_timezone`), not ET — §11.3 of the system design names the three
        clocks and this one is the RETENTION/ops clock, not the cap clock.

        That distinction is not academic: `flush_deferred` called this, and for a user in
        Asia/Tokyo the ET boundary falls at 14:00 local, so alerts they had already been sent
        that morning were counted against the previous day and the cap silently over-delivered.

        Kept as an ops/diagnostic read (and for its fail-open contract, pinned by
        `test_a_failed_count_read_fails_open`). It has NO production caller.

        Counts by `sent_at`, not by parsing the dedup key: the key's shape is the
        caller's business and changes as alert kinds are added, but "when did we buzz
        them" is stable.

        Fails OPEN (returns 0). A DB blip silencing someone's alerts is a worse,
        harder-to-diagnose failure than one extra notification, and the dedup claim
        still prevents actual repeats.
        """
        try:
            start = datetime.now(_ET).replace(
                hour=0, minute=0, second=0, microsecond=0
            ).isoformat()
            query = (
                self.supabase.table(TABLE)
                .select("dedup_key")
                .eq("user_id", user_id)
                .not_.is_("sent_at", "null")
                .gte("sent_at", start)
            )
            if category:
                query = query.eq("category", category)
            return len(query.limit(_DAILY_COUNT_PROBE).execute().data or [])
        except Exception as e:
            logger.warning(
                "push: daily-count read failed for user=%s (%s: %s) — not capping",
                user_id, type(e).__name__, e,
            )
            return 0

    # ── send ─────────────────────────────────────────────────────────

    async def _deliver(
        self,
        recipient: _Recipient,
        kind: NotificationKind,
        *,
        title: str,
        body: str,
        dedup_key: str,
        route: Dict[str, Any],
        collapse_id: Optional[str] = None,
        flushing: bool = False,
    ) -> bool:
        """Send an already-claimed notification and stamp the outcome. Returns
        True only when APNs accepted at least one device.

        `flushing` is the flush's opt-in to another try: a push that provably reached nobody
        for a passing reason raises `PushNotDelivered`, unstamped, and the flush hands the row
        back under its attempts ceiling. The landing has no such ceiling, so it does not."""
        uid = recipient.user_id

        if settings.PUSH_DRY_RUN:
            # The whole pipeline ran; only the APNs POST is replaced. This is what makes
            # every sender verifiable with no Apple configuration and no device — the
            # ledger row is the evidence.
            logger.info(
                "push[DRY RUN] would send kind=%s to user=%s: %r / %r (route=%s)",
                kind.key, uid, title, body, route,
            )
            await asyncio.to_thread(
                self.mark_state, uid, dedup_key, STATE_DRY_RUN, sent=False
            )
            return False

        if not recipient.devices and not recipient.devices_known:
            # The read failed, so `no_device` would be a guess that ends the alert for good.
            if flushing:
                raise PushNotDelivered(DEVICES_UNREAD)
            parked = await asyncio.to_thread(
                self._hold_again, uid, dedup_key, datetime.now(timezone.utc),
                note=DEVICES_UNREAD,
            )
            if parked:
                logger.warning(
                    "push: device tokens of user=%s unread — kind=%s key=%s parked for the "
                    "next flush", uid, kind.key, dedup_key,
                )
            else:
                await asyncio.shield(asyncio.to_thread(
                    self.mark_state, uid, dedup_key, STATE_FAILED,
                    error=DEVICES_UNREAD, sent=False,
                ))
            return False

        if not recipient.devices:
            # Not an error: a signed-in user who denied the iOS permission, or has not
            # opened the app since installing, has no token. The INBOX row is still
            # valid and is the whole point of writing it before delivery.
            await asyncio.to_thread(
                self.mark_state, uid, dedup_key, STATE_NO_DEVICE, sent=False
            )
            return False

        badge: Optional[int] = None
        if recipient.unread_known:
            badge = recipient.badge if recipient.badge is not None else recipient.unread + 1
        outcome = await self.push.send_to_user(
            uid,
            title=title,
            body=body,
            # `dedup_key` is what makes the notification's own "Mark as Read" button
            # work. That action is registered on all six categories, so every push the
            # app sends offers it — and it did nothing, because nothing in the payload
            # identified the row: `route` carries a ticker and a tab, never an id. This
            # is the other half of the `(user_id, dedup_key)` UNIQUE index (migration
            # 119), so marking read by it is an indexed lookup and needs no migration,
            # and it is a flat scalar as `route` values must be (auth.md §3).
            #
            # `RECIPIENT_TAG_KEY` names the account this push is FOR, so the app opens it only
            # inside that account (`push_recipient_tag`). Last, so a route can never carry
            # another account's tag over it. This is the only alert send there is: every kind,
            # landing and flush alike, comes through `_deliver`.
            data={**route, "kind": kind.key, "dedup_key": dedup_key,
                  RECIPIENT_TAG_KEY: push_recipient_tag(uid)},
            devices=recipient.devices,
            interruption_level=kind.interruption_level,
            thread_id=kind.thread_id,
            collapse_id=collapse_id,
            category=kind.thread_id,
            badge=badge,
            # How long APNs may keep retrying if the device is unreachable. `None` for
            # the two kinds the user paid for; a few hours for anything describing a
            # price. See NotificationKind.expiration_hours.
            expiration_hours=kind.expiration_hours,
        )
        # What APNs said about EVERY device, not just whether one worked.
        #
        # `sent` still means "at least one device took it" — that is the right semantics for
        # the inbox and the daily cap, and demanding ALL devices would mark a real delivery
        # failed because of one stale simulator token. What changes is that a PARTIAL
        # delivery is no longer silent: the per-device rejections are written to
        # `last_error` even on the success path, so `push_state='sent' AND last_error IS NOT
        # NULL` is the query that answers "it says sent, why did my phone not buzz?".
        #
        # This existed as a `logger.warning` only, and Railway's buffer is hours deep — by
        # the time a TestFlight report arrives the evidence is gone. `last_error` was NULL on
        # every row in the table.
        detail = outcome.summary()
        if outcome.accepted:
            if detail:
                logger.warning(
                    "push PARTIAL user=%s kind=%s: %d/%d devices accepted — %s",
                    uid, kind.key, outcome.accepted, outcome.attempted, detail,
                )
            # SHIELDED. APNs has ALREADY accepted this push; the only thing left is the
            # stamp that records it. `asyncio.to_thread` is a plain executor future, and a
            # task cancel on a future whose work item the executor has not STARTED yet
            # discards it (`concurrent.futures.Future.cancel()` succeeds on a queued item)
            # — so with the default executor saturated by concurrent `sb_exec` calls at the
            # instant of a redeploy, the `sent` stamp simply never ran. The row still read
            # `pending`, the flush's cancel arm returned it to `deferred`, and the next
            # process re-claimed and re-sent it: the same "AAPL moved 8%" buzz twice, and a
            # second `sent_at` against the daily cap. The shield keeps the stamp queued
            # through the cancel; `asyncio.run`'s `shutdown_default_executor()` then drains
            # it before the process exits (SIGKILL excepted — nothing in-process helps
            # there). The conditional requeue converges on `sent` in either write order.
            await asyncio.shield(asyncio.to_thread(
                self.mark_state, uid, dedup_key, STATE_SENT, sent=True, error=detail
            ))
            return True

        if flushing and outcome.retryable:
            raise PushNotDelivered(detail or "APNs accepted no device")

        # Shielded for the same reason: a dropped `failed` stamp leaves the row `pending`,
        # and a re-delivery attempt on the next process is not what "APNs rejected every
        # device" should turn into.
        await asyncio.shield(asyncio.to_thread(
            self.mark_state, uid, dedup_key, STATE_FAILED,
            error=detail or "APNs accepted no device", sent=False,
        ))
        return False

    async def notify_users(
        self,
        user_ids: Sequence[str],
        *,
        kind: str,
        title: str,
        body: str,
        dedup_key: str | Callable[[str], str],
        route: Optional[Dict[str, Any]] = None,
        collapse_id: Optional[str] = None,
        now: Optional[datetime] = None,
        outcomes: Optional[Dict[str, str]] = None,
    ) -> int:
        """Notify an explicit audience. Returns how many were actually delivered.

        Never raises: a push failure must not break the job that triggered it.

        `outcomes`, when given, is filled user_id → one of the `OUTCOME_*` values, so a caller
        can tell "suppressed" from "could not be claimed" (`claim_failures`). A user cut by the
        per-scope cap has no entry.

        `dedup_key` may be a callable so a per-user key (a price alert's own id) and a
        shared key (one market event) use the same primitive.

        `route` must contain FLAT SCALARS ONLY — the iOS `AnyCodable` decoder handles
        String/Int/Double/Bool and silently yields "" for anything nested, so a nested
        dict arrives as garbage (.claude/rules/auth.md §3).
        """
        try:
            return await self._notify_users_inner(
                user_ids, kind=kind, title=title, body=body,
                dedup_key=dedup_key, route=route, collapse_id=collapse_id, now=now,
                outcomes=outcomes,
            )
        except Exception as e:
            # This method PROMISES never to raise — it is called from inside sender
            # jobs and the sweeper's generation path, where an escape would mark
            # successful work as failed.
            logger.exception(
                "push: notify_users(kind=%s) raised (%s: %s) — no further alerts this call",
                kind, type(e).__name__, e,
            )
            if outcomes is not None:
                for uid in user_ids:
                    if uid:
                        outcomes.setdefault(uid, OUTCOME_ERROR)
            return 0

    async def _notify_users_inner(
        self,
        user_ids: Sequence[str],
        *,
        kind: str,
        title: str,
        body: str,
        dedup_key: str | Callable[[str], str],
        route: Optional[Dict[str, Any]],
        collapse_id: Optional[str],
        now: Optional[datetime],
        outcomes: Optional[Dict[str, str]] = None,
    ) -> int:
        outcomes = {} if outcomes is None else outcomes
        nkind = get_kind(kind)
        now = now or datetime.now(timezone.utc)
        route = dict(route or {})

        # ONE place resolves the asset type, and it is here — the choke point every
        # sender reaches, whether it called `notify_watchers` or came straight to
        # `notify_users`. `notify_watchers` used to hold this logic, which meant
        # `smart_money_sender` (the one that actually routes ETFs) never ran it.
        #
        # Once per EVENT, not per recipient: the answer is a property of the ticker.
        if route.get("ticker"):
            better = await asyncio.to_thread(
                self.resolve_route_asset_type,
                str(route["ticker"]), route.get("asset_type"),
            )
            if better:
                route["asset_type"] = better

        users = list(dict.fromkeys(u for u in user_ids if u))
        if not users:
            return 0
        if len(users) > MAX_RECIPIENTS_PER_SCOPE:
            # Cap the SURVIVORS of the preference filter, not the raw audience. Applied
            # to the raw list, the cap kept the 500 lowest uuids — most of whom then
            # dropped out on their own toggle — and an opted-in follower whose uuid sorted
            # 501st never received any alert on this scope, on every event, forever
            # (`followers_of_whale` used to do exactly that at 600 followers / 40 opted
            # in). Only the preference read runs on the full list (one bulk read per
            # 200 ids); the expensive counts / devices / unread reads stay capped.
            users = await asyncio.to_thread(
                self._cap_after_preferences, users, nkind, dedup_key, now,
            )

        # APNs being unconfigured must NOT delete the inbox.
        #
        # This used to `return 0` right here — before `resolve_recipients` and before any
        # `claim_send` — so a missing APNS_* value produced no `notification_events` row at
        # all. The in-app inbox was empty, the calling job logged a healthy "delivered 0/0",
        # and the only trace was a `logger.debug` that is invisible at the default INFO level.
        # The inbox exists precisely so a notification survives a failed push; returning here
        # threw away the one artifact that was supposed to outlive it.
        #
        # Now it falls through: the row is claimed and written, `_deliver` gets the
        # "APNs is not configured" outcome from `PushService.send_to_user`, and the row lands
        # in `failed` carrying that reason. The user still sees the alert in the app.
        #
        # ERROR, not debug. If push is unconfigured in production that is an emergency, and
        # the cost of the old choice was a month of silence nobody could see.
        if not settings.PUSH_DRY_RUN and not self.push.enabled:
            logger.error(
                "push: APNs is NOT CONFIGURED — %s alerts will be recorded in the inbox but "
                "no device will be notified. Check APNS_KEY_ID / APNS_TEAM_ID / "
                "APNS_AUTH_KEY / APNS_BUNDLE_ID.",
                kind,
            )

        recipients = await asyncio.to_thread(self.resolve_recipients, users, nkind, now)

        sent = 0
        suppressed: Dict[str, int] = {}
        for uid in users:
            recipient = recipients.get(uid) or _Recipient(user_id=uid)
            key = dedup_key(uid) if callable(dedup_key) else dedup_key
            try:
                decision = self.decide(recipient, nkind, now)
                if not decision.send:
                    bucket = decision.reason.split(":", 1)[0]
                    suppressed[bucket] = suppressed.get(bucket, 0) + 1
                    if decision.deliver_after is None:
                        # Preference or cap: no row, no claim. Claiming for someone we
                        # will not message would burn their dedup slot and silently
                        # suppress a LATER alert they did want.
                        outcomes[uid] = bucket
                        continue
                    # Quiet hours, or a night-hold kind with its settings unread: claim and
                    # PARK it. The claim first makes the deferral idempotent — a second
                    # trigger of the same event finds the row already claimed instead of
                    # queueing a duplicate.
                    verdict: Dict[str, str] = {}
                    parked = await asyncio.to_thread(
                        self.claim_send, uid, key,
                        kind=nkind.key, category=nkind.category,
                        title=title, body=body, route={**route, "kind": nkind.key},
                        push_state=STATE_DEFERRED, deliver_after=decision.deliver_after,
                        verdict=verdict,
                    )
                    outcomes[uid] = (OUTCOME_CLAIMED if parked
                                     else verdict.get("outcome", OUTCOME_DUPLICATE))
                    if outcomes[uid] == OUTCOME_CLAIM_FAILED:
                        suppressed[OUTCOME_CLAIM_FAILED] = (
                            suppressed.get(OUTCOME_CLAIM_FAILED, 0) + 1)
                    continue

                verdict = {}
                claim = asyncio.ensure_future(asyncio.to_thread(
                    self.claim_send, uid, key,
                    kind=nkind.key, category=nkind.category,
                    title=title, body=body, route={**route, "kind": nkind.key},
                    push_state=STATE_PENDING, verdict=verdict,
                ))
                try:
                    if not await asyncio.shield(claim):
                        outcomes[uid] = verdict.get("outcome", OUTCOME_DUPLICATE)
                        suppressed[outcomes[uid]] = suppressed.get(outcomes[uid], 0) + 1
                        continue
                    outcomes[uid] = OUTCOME_CLAIMED
                    if await self._deliver(
                        recipient, nkind, title=title, body=body,
                        dedup_key=key, route=route, collapse_id=collapse_id,
                    ):
                        sent += 1
                        outcomes[uid] = OUTCOME_SENT
                except asyncio.CancelledError:
                    await self._park_cancelled(claim, uid, key)
                    raise
            except Exception as e:
                outcomes.setdefault(uid, OUTCOME_ERROR)
                # One bad recipient must not abandon the rest of the fan-out.
                logger.warning(
                    "push: send to user=%s (kind=%s) failed (%s: %s)",
                    uid, kind, type(e).__name__, e,
                )

        if sent or suppressed:
            # Suppression is logged explicitly and by reason — a silent cap reads as
            # "push is broken" when someone asks why they didn't get an alert.
            logger.info(
                "push: kind=%s delivered %d/%d (suppressed: %s)",
                kind, sent, len(users), suppressed or "none",
            )
        return sent

    async def _park_cancelled(self, claim: "asyncio.Future[bool]", user_id: str,
                              dedup_key: str) -> None:
        """A redeploy cut a fan-out off between its claim and its send: hand the row to the
        next flush. Left `pending` nothing would ever send it, and the spent key would tell the
        next run this user was told. Only when the claim was ours, and only while the row still
        reads `pending`: a shielded `sent` stamp wins in either order, as in
        `_return_to_deferred`. A cancel during the POST itself may buzz twice; logged."""
        try:
            claimed = await asyncio.shield(
                asyncio.wait_for(claim, timeout=self._CLAIM_SETTLE_SECONDS)
            )
            if not claimed:
                return
            parked = await asyncio.shield(asyncio.to_thread(
                self._hold_again, user_id, dedup_key, datetime.now(timezone.utc),
                note=SEND_CANCELLED,
            ))
        except (Exception, asyncio.CancelledError) as e:
            parked = False
            logger.error(
                "push: parking the cancelled send to user=%s key=%s was interrupted (%s: %s)",
                user_id, dedup_key, type(e).__name__, e,
            )
        (logger.warning if parked else logger.error)(
            "push: send to user=%s key=%s CANCELLED (shutdown) — %s", user_id, dedup_key,
            "requeued if still pending; a push already in flight may buzz twice" if parked
            else "the row may be STRANDED at pending",
        )

    async def notify_watchers(
        self,
        *,
        ticker: str,
        title: str,
        body: str,
        dedup_key: str,
        preference_key: str = "notify_watchlist_changes",
        data: Optional[Dict[str, Any]] = None,
        kind: Optional[str] = None,
        now: Optional[datetime] = None,
        strict: bool = False,
        unless_claimed: Sequence[str] = (),
        outcomes: Optional[Dict[str, str]] = None,
    ) -> int:
        """Alert everyone whose ACTIVE portfolio holds `ticker`. Returns how many were sent.

        The audience of every `AUDIENCE_ACTIVE_PORTFOLIO` kind (owner, 2026-12-03: "they
        should use the current tickers of the porfolio"): `_read_portfolio_holders`, never
        the master watchlist, and nobody for a user with no active portfolio. The name is
        historical; a kind with any other audience is refused here (logged, 0 sent).

        Signature preserved from before the registry existed so the sweeper and its
        tests did not have to change in the same commit. `preference_key` still selects
        the kind (via the registry's reverse index) for any caller that passes one.

        Never raises: a push failure must not break the sweep that triggered it. `strict`
        is the one exception, and only a caller that can try again asks for it: a failed
        watcher read then raises `WatcherLookupFailed` instead of answering 0, which reads
        the same as a ticker nobody watches. So do the read below and a claim that failed for
        anyone (`claim_failures`), unless the caller passes `outcomes` (`notify_users`) and so
        judges the claims itself. Anything after the claim still comes back as a count.

        `unless_claimed` names other dedup keys for the same event. A watcher already holding
        one was told and is left out, without a row of their own, so the claim below is never
        what stops them. A read that fails sends nothing, for the reason a failed claim does.
        """
        resolved = kind or kind_for_preference_key(preference_key) or KIND_TICKER_MOVE
        audience = get_kind(resolved).audience
        if audience != AUDIENCE_ACTIVE_PORTFOLIO:
            # A whale kind sent here would reach portfolio holders instead of followers —
            # the audience the owner ruled out (2026-12-03). A programming error, not data.
            logger.error(
                "push: notify_watchers refused kind=%s (audience %s, not %s) for %s — "
                "send it through its own audience",
                resolved, audience, AUDIENCE_ACTIVE_PORTFOLIO, ticker,
            )
            return 0
        read = self._read_portfolio_holders if strict else self.portfolio_holders_of
        try:
            users = await asyncio.to_thread(read, ticker)
        except Exception as e:
            if strict:
                raise WatcherLookupFailed(f"{ticker}: {type(e).__name__}: {e}") from e
            # `portfolio_holders_of` handles its own errors today, but this method PROMISES
            # never to raise — and it is called from inside the sweeper's generation
            # path, where an escape would mark a successfully generated card as failed.
            logger.warning(
                "push: watcher lookup raised for %s (%s: %s) — no alerts this cycle",
                ticker, type(e).__name__, e,
            )
            return 0
        if not users:
            return 0
        if unless_claimed:
            try:
                told = await asyncio.to_thread(self._holders_of, users, unless_claimed)
            except Exception as e:
                if strict:
                    raise WatcherLookupFailed(
                        f"{ticker}: who holds {list(unless_claimed)}: {type(e).__name__}: {e}"
                    ) from e
                logger.warning(
                    "push: read of who holds %s failed for %s (%s: %s) — no alerts this cycle",
                    list(unless_claimed), ticker, type(e).__name__, e,
                )
                return 0
            if told:
                logger.info(
                    "push: kind=%s key=%s %s: %d of %d watcher(s) already told under %s",
                    resolved, dedup_key, ticker, len(told), len(users), list(unless_claimed),
                )
                users = [u for u in users if u not in told]
                if not users:
                    return 0

        route = dict(data or {})
        route.setdefault("ticker", ticker.upper())
        # The asset-type backfill that used to live here has MOVED into
        # `_notify_users_inner`. It was dead code in this position: it only ran
        # `if not route.get("asset_type")`, and `ticker_route` has always set that key,
        # so the resolution never once happened for a sender that used the builder. It
        # also missed `smart_money_sender` entirely, which reaches `notify_users`
        # directly and is the sender whose tickers are most often ETFs.
        judge_claims = strict and outcomes is None
        if judge_claims:
            outcomes = {}
        sent = await self.notify_users(
            users, kind=resolved, title=title, body=body,
            dedup_key=dedup_key, route=route,
            # One collapse id per ticker per day: a second alert for the same ticker
            # REPLACES an undelivered first rather than stacking two banners.
            collapse_id=f"{resolved}:{ticker.upper()}:{trading_date_et()}",
            now=now,
            **({} if outcomes is None else {"outcomes": outcomes}),
        )
        unclaimed = claim_failures(outcomes) if judge_claims else 0
        if unclaimed:
            raise WatcherLookupFailed(
                f"{ticker}: {unclaimed} of {len(users)} claim(s) failed for {dedup_key}; "
                f"{sent} sent"
            )
        return sent

    # ── quiet-hours flush ────────────────────────────────────────────

    def _claim_due(self, limit: int) -> List[dict]:
        """Atomically hand this instance a batch of due deferred rows.

        `claim_due_notifications` uses FOR UPDATE SKIP LOCKED (migration 119) so two
        dispatch loops firing in the same second never grab the same row.

        The RPC commits before its reply, so a raise may have flipped rows nobody was told
        about, and it cannot simply be retried (it would claim a second batch). So what is due
        is read first; after a raise those rows wait in memory and the next cycle hands back the
        ones this hand-out took (`_return_unreturned`).
        """
        due: List[dict] = []
        try:
            # Wider than `limit`: rows due at one 07:00 tie, and the RPC may pick any of them.
            due = (
                self.supabase.table(TABLE)
                .select("id, attempts")
                .eq("push_state", STATE_DEFERRED)
                .lte("deliver_after", datetime.now(timezone.utc).isoformat())
                .order("deliver_after")
                .limit(PAGE_SIZE)
                .execute()
                .data
                or []
            )
        except Exception as e:
            logger.warning(
                "push: pre-read of due rows failed (%s: %s) — claiming without it",
                type(e).__name__, e,
            )
        try:
            claimed = (
                self.supabase.rpc(
                    "claim_due_notifications",
                    {
                        "p_now": datetime.now(timezone.utc).isoformat(),
                        "p_limit": limit,
                    },
                ).execute().data
                or []
            )
            # Ours now: an entry left by a failed return carries this very hand-out's `attempts`,
            # so it would take back a row we deliver but cannot stamp, and buzz twice.
            held = self.__dict__.get("_unreturned") or {}
            for r in claimed:
                held.pop(str(r.get("id")), None)
            return claimed
        except Exception as e:
            logger.warning(
                "push: claim_due_notifications failed (%s: %s) — no flush this cycle; %d due "
                "row(s) are checked again next cycle",
                type(e).__name__, e, len(due),
            )
            for r in due:
                prior = r.get("attempts")
                if isinstance(prior, int) and not isinstance(prior, bool):
                    # `attempts == prior + 1` is that RPC's hand-out, or another instance's made
                    # since: waiting out a batch leaves only ours still `pending`. It judged
                    # nothing, so the attempt is given back.
                    self._remember_unreturned(
                        r, prior + 1, {"last_error": CLAIM_REPLY_LOST, "attempts": prior},
                        wait=CLAIM_REPLY_LOST_WAIT_SECONDS)
            return []

    def _remember_unreturned(self, row: Mapping[str, Any], attempts: int,
                             patch: Dict[str, Any], *, wait: float = 0.0) -> None:
        """Keep a row that may be stuck at `pending` for `_return_unreturned`, no sooner than
        `wait` seconds from now. In memory only: a restart forgets it."""
        if row.get("id"):
            # Via `__dict__`, as in `_is_etf`: tests build this service without `__init__`.
            self.__dict__.setdefault("_unreturned", {})[str(row["id"])] = (
                attempts, patch, time.monotonic() + wait)

    def _return_unreturned(self) -> None:
        """Put the rows of `_remember_unreturned` back to `deferred`, each only while it is
        still `pending` on the very hand-out that lost it."""
        held: Dict[str, Tuple[int, Dict[str, Any], float]] = (
            self.__dict__.get("_unreturned") or {})
        # One write per identical fence and patch: a lost claim reply can leave 1,000 rows here.
        groups: Dict[Tuple[Any, ...], List[str]] = {}
        now = time.monotonic()
        # A snapshot: a landing's `claim_send` adds to it from another thread.
        for row_id, (attempts, patch, not_before) in list(held.items()):
            if not_before > now:
                continue
            groups.setdefault((attempts, *sorted(patch.items())), []).append(row_id)
        for (attempts, *fields), row_ids in groups.items():
            patch = {**dict(fields), "push_state": STATE_DEFERRED}
            for chunk in _chunks(row_ids):
                try:
                    back = retry_idempotent_sync(
                        lambda chunk=chunk, attempts=attempts, patch=patch: (
                            self.supabase.table(TABLE)
                            .update(patch)
                            .in_("id", list(chunk))
                            .eq("push_state", STATE_PENDING)
                            .eq("attempts", attempts)
                            .execute()
                            .data
                        ),
                        what="return of unreturned rows", logger=logger,
                    )
                except Exception as e:
                    logger.warning(
                        "push: %d row(s) may still be stranded at pending (%s: %s) — next "
                        "cycle tries again", len(held), type(e).__name__, e,
                    )
                    return
                for row_id in chunk:
                    held.pop(row_id, None)
                if back:
                    logger.warning(
                        "push: %d row(s) were stranded at pending — returned to %s (ids: %s)",
                        len(back), STATE_DEFERRED,
                        ", ".join(str(r.get("id")) for r in back[:20]),
                    )

    async def flush_deferred(self) -> Dict[str, int]:
        """Deliver notifications whose quiet-hours window has ended.

        Runs 24/7, NOT gated on market hours: a European user's 07:00 quiet-end is
        01:00 ET, when the market sweeper is asleep.

        A row deferred longer than `NOTIFICATION_MAX_DEFER_HOURS` is marked `failed`
        and never sent. A 14-hour-late "AAPL moved 8%" is misinformation, not a
        notification — and the INBOX row survives either way, so the information is
        not lost, only the buzz.

        A kind with `night_hold_by_default` asks two more things at its wake, in the loop
        below: is this still the user's night, and what does the report say now. A report that
        has yet to answer waits and is asked again, never past `MAX_FLUSH_ATTEMPTS` hand-outs,
        and never in the user's night: a row held for that night on the last of them comes back
        once more, and goes out then. Such a row the user's settings now turn off goes on as the
        kind sharing its key, when the user takes that one and its sender would start it now
        (`rekinded`), and is otherwise deleted (`released`), so its report's key is free again. A
        row the user opened in the inbox before its wake is ended there, unbuzzed.
        """
        stats = {"claimed": 0, "sent": 0, "stale": 0, "no_device": 0,
                 "failed": 0, "suppressed": 0, "requeued": 0, "released": 0, "rekinded": 0,
                 "stranded": 0}

        def _count_requeue(row: Mapping[str, Any], outcome: str, note: str) -> None:
            if outcome == STRANDED:
                stats["stranded"] += 1
                self._remember_unreturned(row, int(row.get("attempts") or 0),
                                          {"last_error": note[:500]})
            else:
                stats["requeued" if outcome == STATE_DEFERRED else "failed"] += 1

        # Its own await, never inside the claim: a shutdown waits only `_CLAIM_SETTLE_SECONDS` for
        # the claim's thread, and one still busy here would go on to claim a batch nobody holds.
        await asyncio.to_thread(self._return_unreturned)
        rows = await self._claim_due_guarded(settings.NOTIFICATION_DISPATCH_BATCH)
        if not rows:
            return stats
        stats["claimed"] = len(rows)

        # INDEX OF THE ROW BEING PROCESSED. An index, deliberately, NOT a set of rows
        # already handled: several paths below mark a row terminally FAILED and `continue`,
        # and a "not in the handled set" test would re-defer those — resurrecting a row
        # that was correctly given up on. Everything from `cursor` onward is untouched by
        # definition. See the CancelledError arm below.
        #
        # Bound HERE, above the bulk reads, because the arm below reads `rows[cursor:]`
        # and a cancel during those reads must find `cursor == 0` — the whole batch.
        cursor = 0
        delivery_started = False

        # A SHUTDOWN MID-BATCH MUST NOT STRAND THE REST OF IT.
        #
        # `claim_due_notifications` has already flipped every row in `rows` from
        # `deferred` to `pending`. `asyncio.CancelledError` is a BaseException, so the
        # per-row `except Exception` below cannot see it: when the lifespan teardown
        # cancelled this task while row k was awaiting a delivery, the loop simply exited
        # and rows k..N stayed `pending` FOREVER — the claim RPC only ever selects
        # `deferred`, nothing re-reads `pending`, and `mark_state` never ran for them. No
        # push, no terminal state, and an inbox row reading "pending" for its whole 30-day
        # retention. That is the same stranded state the per-row handler exists to prevent,
        # reached by the one path that handler cannot catch.
        #
        # ⚠️ The guarded region starts BEFORE the three bulk reads, not at the loop. The
        # first version of this arm wrapped only the per-row loop, and `_devices_bulk`,
        # `unread_counts_bulk` and `_preferences_bulk` — three more `to_thread` awaits
        # that run AFTER the RPC has committed the `pending` flip — sat outside it. A
        # redeploy landing 50-300 ms after the claim, while `_devices_bulk` was awaiting
        # its thread, left the function with the arm never entered: every claimed row of
        # that cycle (a whole `NOTIFICATION_DISPATCH_BATCH`) stranded at `pending`, which
        # is exactly the state this arm exists to prevent. With `cursor == 0` the arm
        # returns `rows[0:]`, i.e. all of them. The claim await itself has the same shape
        # and is handled in `_claim_due_guarded`.
        try:
            now = datetime.now(timezone.utc)
            cutoff = now - timedelta(hours=settings.NOTIFICATION_MAX_DEFER_HOURS)
            user_ids = list(dict.fromkeys(r["user_id"] for r in rows if r.get("user_id")))
            devices = await asyncio.to_thread(self._devices_bulk, user_ids)
            counted = await asyncio.to_thread(self.unread_counts_bulk, user_ids)
            # A failed read is None: sent with no badge, never as 0 + 1.
            unread = {u: n or 0 for u, n in counted.items()}
            # RE-READ the preferences. The decision that parked these rows was made hours
            # ago, and the two things it depends on can both have moved since:
            #
            #   * the user may have turned the category off during the night, and
            #   * the DAILY CAP was never charged — `sent_at` is stamped only on real
            #     delivery, so five alerts deferred at 22:30 during an after-hours selloff
            #     would ALL fire at 07:00 and blow straight past a 3/day ceiling. That is
            #     the exact "ten notifications in one morning" failure the cap exists to
            #     prevent, arriving through the back door.
            preferences = await asyncio.to_thread(self._preferences_bulk, user_ids)
            # RE-CHECK WHO it is for (owner, 2026-12-03: "Re-check at send (Recommended)"): a
            # ticker the user moved out of their active portfolio overnight, or an investor
            # they unfollowed, is not buzzed at the wake. A row whose read failed goes back to
            # wait, never out unproven; `None` = a bug in the re-check itself, and then every
            # ticker and investor row of the batch waits.
            try:
                audience: Optional[WakeAudience] = await asyncio.to_thread(
                    self._audience_at_wake, rows,
                )
            except Exception as e:
                logger.error(
                    "push: flush audience re-check failed for %d row(s) (%s: %s) — ticker "
                    "and investor rows wait for the next flush",
                    len(rows), type(e).__name__, e, exc_info=True,
                )
                audience = None
            # Each user's OWN midnight, expressed in UTC — the same rule `dispatch` uses at
            # the claim path. §11.3 of the system design names three clocks that must never
            # be interchanged, and the cap day is the one anchored to `notify_timezone`.
            flush_cutoffs: Dict[str, datetime] = {
                uid: qh.local_day_start_utc(
                    now, qh.resolve_timezone(preferences.get(uid) or {})
                )
                for uid in user_ids
            }
            # Counted ONCE up front per (user, CATEGORY) and incremented locally as this
            # batch delivers, so a single flush cannot exceed the ceiling within itself.
            #
            # ⚠️ TWO bugs lived in this counter, and both let a capped user be over-sent.
            #
            # 1. It called `alerts_sent_today`, which anchors on ET midnight — despite the
            #    comment here claiming it used "the user's own day boundary, not ET". For a
            #    user in Asia/Tokyo (UTC+9) the ET boundary lands at 14:00 local, so alerts
            #    sent between their real midnight and 14:00 were counted against the
            #    PREVIOUS day's budget. A quiet-hours flush at 07:00 JST saw a count of 0
            #    for a user who had already been sent their three, and delivered anyway.
            # 2. It was keyed on the USER ALONE while the count it stores is per-CATEGORY.
            #    A user with deferred rows in two categories had the first category's count
            #    reused for the second — so an earnings row could be judged against the
            #    watchlist budget.
            #
            # Keyed on the pair now, and read through the timezone-aware bulk counter.
            charged: Dict[Tuple[str, str], int] = {}
            # Rows DELIVERED to each user so far in THIS batch. `unread` was counted once,
            # up front, over `push_state = 'sent'` rows — so the k-th row flushed to one
            # user in one cycle would otherwise carry the same badge as the first, and
            # the icon would read k-1 too low until the app next refreshed it. Bumped only
            # on an accepted delivery: a `no_device` / `failed` / `suppressed` row was not
            # shown, so it must not inflate the badge of the rows after it.
            delivered_now: Dict[str, int] = {}

            for cursor, row in enumerate(rows):
                uid, key = row.get("user_id"), row.get("dedup_key")
                if not uid or not key:
                    # The claim RPC has already flipped this row to `pending`, and both
                    # halves of its identity are needed to address it again — so it can
                    # neither be re-claimed nor marked. Say so instead of skipping silently;
                    # it means a row was written without a user or a dedup key, which the
                    # claim path cannot produce.
                    stats["failed"] += 1
                    logger.error(
                        "push: deferred row id=%r has no user_id/dedup_key — it is now "
                        "stranded at 'pending' and cannot be addressed; this row was not "
                        "written by claim_send",
                        row.get("id"),
                    )
                    continue

                # ⚠️ THE WHOLE PER-ROW BODY IS GUARDED, not just the delivery.
                #
                # `_category_counts_bulk` and `decide` used to sit OUTSIDE the try, so one
                # raising row did not merely fail itself — it escaped the loop and left every
                # REMAINING row in the batch flipped to `pending` with nothing to put them
                # back. One bad row now costs one row.
                try:
                    # STALENESS IS MEASURED FROM WHEN THE ROW WAS DUE, NOT WHEN IT WAS PARKED.
                    #
                    # ⚠️ This used to read `claimed_at < now - NOTIFICATION_MAX_DEFER_HOURS`,
                    # which silently turned §11.5's "DEFER, never drop" into "drop" for any
                    # quiet window longer than 12 hours. Nothing bounds that window — neither
                    # `resolve_window` (it only rejects start == end), nor `sanitize_preferences`,
                    # nor the iOS pickers — so a perfectly legal 20:00 → 10:00 (14h) meant every
                    # quiet-hours-respecting notification claimed at 20:01 was marked `failed`
                    # at flush. The user set an ordinary preference and silently stopped
                    # receiving alerts.
                    #
                    # `deliver_after` is the instant the row was SUPPOSED to fire — the end of
                    # the user's own window, computed by `quiet_hours.next_end_utc`. Measuring
                    # from there keeps a real staleness bound (a row we failed to flush for 12h
                    # AFTER it came due is genuinely stuck, and a 14-hour-late "AAPL moved 8%"
                    # is misinformation) while making every window the user can set work.
                    #
                    # Falls back to `claimed_at` when `deliver_after` is absent, which is only
                    # possible for a row written before this column was populated.
                    def _ts(value: Any) -> Optional[datetime]:
                        try:
                            raw = str(value or "").replace("Z", "+00:00")
                            if not raw:
                                return None
                            parsed = datetime.fromisoformat(raw)
                            return (
                                parsed.replace(tzinfo=timezone.utc)
                                if parsed.tzinfo is None
                                else parsed
                            )
                        except ValueError:
                            return None

                    due_at = _ts(row.get("deliver_after")) or _ts(row.get("claimed_at")) or now

                    if due_at < cutoff:
                        stats["stale"] += 1
                        await asyncio.to_thread(
                            self.mark_state, uid, key, STATE_FAILED,
                            error="stale: deferred past the max window", sent=False,
                        )
                        continue

                    try:
                        nkind = get_kind(row.get("kind") or "")
                    except KeyError:
                        # A kind removed from the registry while rows were parked. Fail the
                        # row loudly rather than guessing a preference key and buzzing an
                        # opted-out user.
                        stats["failed"] += 1
                        await asyncio.to_thread(
                            self.mark_state, uid, key, STATE_FAILED,
                            error=f"unknown kind {row.get('kind')!r}", sent=False,
                        )
                        continue

                    if row.get("read_at"):
                        # The inbox lists a held row, and stamps it read when the user opens it
                        # (by its id, or the key a push names; a mark-all leaves a held row
                        # alone, `NotificationInboxService.mark_read`), so they have read what the
                        # buzz would tell them. It ends here, before any count, hold or new text,
                        # with no `sent_at` (nothing charged to the cap). Buzzed, it repeated what
                        # they had read, and its `aps.badge` (`unread + 1`) counted a row the inbox
                        # no longer counts: the icon said 1 over an inbox with nothing unread.
                        # Every evening result of a default-settings user east of New York is
                        # held, so this is the common case, not a corner. A figure that moves
                        # after the read is not told, as for a row buzzed at once.
                        stats["suppressed"] += 1
                        await asyncio.to_thread(
                            self.mark_state, uid, key, STATE_FAILED,
                            error="suppressed on flush: read in the app before its wake",
                            sent=False,
                        )
                        continue

                    if (nkind.audience != AUDIENCE_EXPLICIT
                            and not str(key).startswith(ADMIN_TEST_KEY_PREFIX)):
                        if audience is None or (uid, key) in audience.unread:
                            # Back to wait BEFORE the user's clock is looked at: the note starts
                            # with `AUDIENCE_UNREAD`, an unjudged hand-out, so it spends no
                            # night-hold row's one night hold (`_last_hand_out_unjudged`). The
                            # attempts ceiling still bounds it.
                            outcome = await asyncio.to_thread(
                                self._audience_unread_requeue, uid, key,
                                int(row.get("attempts") or 0),
                            )
                            _count_requeue(row, outcome, AUDIENCE_UNREAD)
                            continue
                        why_lost = audience.lost.get((uid, key))
                        if why_lost:
                            # Ended like a read row: the inbox already lists it, and nothing
                            # is charged to the cap.
                            route_now = row.get("route") if isinstance(row.get("route"), dict) else {}
                            logger.info(
                                "push: held %s row user=%s key=%s ticker=%s whale=%s dropped "
                                "at its wake: %s",
                                nkind.key, uid, key, route_now.get("ticker"),
                                route_now.get("whale_id"), why_lost,
                            )
                            stats["suppressed"] += 1
                            await asyncio.to_thread(
                                self.mark_state, uid, key, STATE_FAILED,
                                error=f"suppressed on flush: {why_lost}", sent=False,
                            )
                            continue

                    prefs = preferences.get(uid) or {}
                    budget_key = (uid, nkind.category)
                    if budget_key not in charged:
                        # The user's own day boundary, not ET — the same helper, and the same
                        # cutoffs, the claim path uses.
                        counts = await asyncio.to_thread(
                            self._category_counts_bulk,
                            [uid],
                            nkind.category,
                            {uid: flush_cutoffs.get(uid, now)},
                        )
                        charged[budget_key] = counts.get(uid, 0)
                    recipient = _Recipient(
                        user_id=uid,
                        preferences=prefs,
                        devices=devices.get(uid, []) or [],
                        devices_known=devices.get(uid, []) is not None,
                        unread_known=counted.get(uid, 0) is not None,
                        unread=unread.get(uid, 0),
                        # `unread + 1 + already delivered to this user this batch`.
                        #
                        # ⚠️ This used to be `unread.get(uid, 0)` — "NO +1, the deferred
                        # row is already in `unread`". It is not: `unread_counts_bulk`
                        # counts `push_state = 'sent'` only, and this row is `pending`
                        # (flipped by `claim_due_notifications`) until `_deliver` stamps
                        # it — so the badge EXCLUDED the very notification it announced.
                        # A new user's first deferred alert went out with `aps.badge: 0`,
                        # which iOS treats as CLEAR: banner delivered, icon blank, Alerts
                        # tab showing 1 unread. Three rows → icon 0, inbox 3.
                        # `test_notification_dispatch.py` used to pin `== 2` for a stub
                        # of `{"u1": 2}`, agreeing with the bug.
                        badge=unread.get(uid, 0) + 1 + delivered_now.get(uid, 0),
                        category_sent_today=charged[budget_key],
                    )

                    # Re-run preference + cap, and quiet hours ONLY for a night-hold kind's
                    # first wake. Every other row is NOT held again: it is being flushed
                    # precisely because its window ended, and asking again would re-defer it
                    # forever on a window that spans the flush.
                    #
                    # A night-hold row gets one more hold, because its first wake can be on the
                    # wrong clock: a failed read at the landing parked it on ET, whose 07:00 is
                    # the small hours further west, or parked it for this flush in ET's daytime
                    # (`decide`), or the user has flown since. Only on this flush's own good
                    # read (an empty blob says nothing about where they are), and only on the
                    # row's first hand-out that judged the user's clock: a held row comes back
                    # as a later one and goes out whatever the clock says then. A hand-out that
                    # judged nothing spends no hold (`_last_hand_out_unjudged`): a look asked for
                    # with the settings unread, which could land in the user's night, and a flush
                    # a redeploy cut off. That holds up to the `MAX_FLUSH_ATTEMPTS`-th hand-out,
                    # the last look a row can ask for, so two looks on unread clocks still leave
                    # the third its hold; a row held there comes back once more, and that is
                    # what bounds it: the claim RPC counts `attempts`, and no hand-out past the
                    # ceiling is held, whatever its note says. A hold on a good read leaves the
                    # row's note as it was. If the hold cannot be written the row is delivered,
                    # the cost of the row stuck at `pending` being a lost alert.
                    attempts = int(row.get("attempts") or 0)
                    gate = self.decide(recipient, nkind, now)
                    route = row.get("route") if isinstance(row.get("route"), dict) else {}
                    title, body = row.get("title") or "", row.get("body") or ""
                    plain = audience.reworded.get((uid, key)) if audience is not None else None
                    if plain is not None and plain != body:
                        # A whale alert worded "in your portfolio" at its landing, whose ticker
                        # left the active portfolio overnight (or could not be re-read): the
                        # follower still gets it, without a claim that is no longer true. The
                        # inbox row is reworded too, before the gate below — it lists a row that
                        # is never buzzed as well.
                        logger.info(
                            "push: held %s row user=%s key=%s ticker=%s reworded at its wake: "
                            "%r -> %r", nkind.key, uid, key, route.get("ticker"), body, plain,
                        )
                        body = plain
                        await asyncio.to_thread(self._rewrite_text, uid, key, title, body)
                    if nkind.night_hold_by_default and gate.reason.startswith("preference_off:"):
                        # The two night-hold kinds and the daily pass share ONE key per report
                        # (`earnings_sender.result_dedup_key`), and a row the user's settings turn
                        # off here was claimed on a guess (a failed read at the landing) or before
                        # they changed them. The result kind behind a live row found that key taken
                        # and is done with the report, and the 16:00 ET pass keeps to its own
                        # window, so the row goes on as the kind the user does take when its sender
                        # would start it now (`earnings_live_sender.instead_at_wake`), as a landing
                        # that had read the settings would have sent it. Only on a send or a hold:
                        # a toggle or the cap leaves no row at the landing, and the delete below
                        # leaves none here. Written first, so the inbox, the badge and a later wake
                        # read one kind; a row that cannot be written is deleted as before.
                        instead = self._wake_instead(nkind, route, now)
                        if instead is not None:
                            other, other_copy = instead
                            other_gate = self.decide(recipient, other, now)
                            other_route = {**route, "kind": other.key}
                            if (other_gate.send or other_gate.deliver_after is not None) and (
                                await asyncio.to_thread(
                                    self._rekind, uid, key, other,
                                    other_copy.title, other_copy.body, other_route,
                                )
                            ):
                                stats["rekinded"] += 1
                                logger.info(
                                    "push: held %s row user=%s key=%s is off at its wake (%s) — "
                                    "it goes on as %s, which the user takes: %r",
                                    nkind.key, uid, key, gate.reason, other.key, other_copy.body,
                                )
                                nkind, gate, route = other, other_gate, other_route
                                title, body = other_copy.title, other_copy.body
                    if (
                        gate.deliver_after is not None
                        and nkind.night_hold_by_default
                        and preferences.get(uid) is not None
                        and (attempts <= 1 or (attempts <= self.MAX_FLUSH_ATTEMPTS
                                               and _last_hand_out_unjudged(row)))
                        and await asyncio.to_thread(
                            self._hold_again, uid, key, gate.deliver_after
                        )
                    ):
                        stats["requeued"] += 1
                        continue
                    if gate.deliver_after is not None:
                        # Not held again, so it goes out now and spends today's budget: the cap
                        # `decide` leaves to the wake of a hold past midnight is this flush's.
                        capped = self._cap_reason(recipient, nkind)
                        if capped:
                            gate = Decision(uid, False, capped)

                    if nkind.night_hold_by_default and gate.reason.startswith("preference_off:"):
                        # Off, with nothing it goes on as (above). Ended, it kept the shared key
                        # from the kind the user does want: a live row parked for a user with Live
                        # Results off and Results & Surprises on made the 16:00 ET pass a duplicate,
                        # and the result kind's own round once FMP's EPS stands. Deleted, the key is
                        # free, as a landing that had read the settings would have left it. Nothing
                        # was buzzed, so nothing can be buzzed twice. If it cannot be deleted it is
                        # ended, as it was before.
                        if await asyncio.to_thread(self._release, uid, key):
                            stats["released"] += 1
                            logger.info(
                                "push: held %s row user=%s key=%s is off at its wake (%s) — "
                                "deleted, so the report's key is free for what the user does want",
                                nkind.key, uid, key, gate.reason,
                            )
                            continue

                    # The text was frozen at the landing and a report's figures can move under
                    # it. Read before the gate below, because the inbox shows a row that is
                    # never buzzed too.
                    wake = None
                    if nkind.night_hold_by_default:
                        wake = self._wake_copy(nkind, route, now, (title, body))
                    if wake is not None and (wake.title, wake.body) != (title, body):
                        logger.info(
                            "push: held row user=%s key=%s moved under its text: %r -> %r "
                            "(buzz=%s)", uid, key, body, wake.body, wake.send,
                        )
                        title, body = wake.title, wake.body
                        await asyncio.to_thread(self._rewrite_text, uid, key, title, body)

                    if not gate.send and gate.deliver_after is None:
                        stats["suppressed"] = stats.get("suppressed", 0) + 1
                        await asyncio.to_thread(
                            self.mark_state, uid, key, STATE_FAILED,
                            error=f"suppressed on flush: {gate.reason}", sent=False,
                        )
                        continue
                    if wake is not None and not wake.send:
                        # A figure still being confirmed is no answer, so it does not end the
                        # row the way a figure that moved does: the buzz would be gone for good
                        # with FMP's recovery minutes away. The attempts ceiling is the bound,
                        # and it is the same one a failed try counts against. Checked after the
                        # gate above, which no later look can change.
                        if wake.ask_again_in is not None and attempts < self.MAX_FLUSH_ATTEMPTS:
                            again = now + wake.ask_again_in
                            if preferences.get(uid) is not None:
                                # The look asked for is a later hand-out, after this one judged the
                                # user's clock, so no hold may be left for it
                                # (`_last_hand_out_unjudged`): landing in the user's night it would
                                # buzz there. A row parked on a failed read at 21:30 has its first
                                # hand-out at 21:31 and would ask again at 22:31. It waits for the
                                # night's end instead. On a good read only, like that hold: an
                                # empty blob would put everyone on ET's night, 04:00 in Los Angeles
                                # at ET's 07:00.
                                night_end, _ = self._quiet_wake(recipient, nkind, again)
                                again = night_end or again
                                held = await asyncio.to_thread(self._hold_again, uid, key, again)
                            else:
                                # With the settings unread the look keeps its hour, so it can
                                # land in the user's night: the row says so, and that look's own
                                # read may hold it for the night's end then (`decide`'s hold
                                # above), as this hand-out judged nothing.
                                held = await asyncio.to_thread(
                                    self._hold_again, uid, key, again, note=UNREAD_CLOCK_ASK)
                            if held:
                                logger.info(
                                    "push: held row user=%s key=%s has no answer yet, asking "
                                    "again at %s (hand-out %d of %d)", uid, key,
                                    again.isoformat(), attempts, self.MAX_FLUSH_ATTEMPTS,
                                )
                                stats["requeued"] += 1
                                continue
                        why = ("a figure is still being confirmed" if wake.ask_again_in is not None
                               else "the report no longer says this")
                        stats["suppressed"] = stats.get("suppressed", 0) + 1
                        await asyncio.to_thread(
                            self.mark_state, uid, key, STATE_FAILED,
                            error=f"suppressed on flush: {why}", sent=False,
                        )
                        continue

                    delivery_started = True
                    delivered = await self._deliver(
                        recipient, nkind,
                        title=title,
                        body=body,
                        dedup_key=key,
                        route=route,
                        flushing=True,
                    )
                    delivery_started = False
                    if delivered:
                        stats["sent"] += 1
                        # Charge it locally so the rest of THIS batch sees the new total.
                        # Re-reading per row would be N queries and would still race the
                        # `mark_state` write that stamps `sent_at`.
                        charged[budget_key] = charged.get(budget_key, 0) + 1
                        delivered_now[uid] = delivered_now.get(uid, 0) + 1
                    elif not recipient.devices:
                        stats["no_device"] += 1
                    else:
                        stats["failed"] += 1
                except Exception as e:
                    delivery_started = False
                    logger.warning(
                        "push: deferred delivery to user=%s key=%s failed (%s: %s)",
                        uid, key, type(e).__name__, e,
                    )
                    # PUT THE ROW BACK. `claim_due_notifications` moved it `deferred` →
                    # `pending`, so an exception here used to leave it at `pending` forever:
                    # the claim RPC only ever selects `deferred`, nothing re-reads `pending`,
                    # and `mark_state` was never called. No push, no terminal state, and an
                    # inbox row reading "pending" for the rest of its retention window.
                    why = f"{type(e).__name__}: {e}"
                    outcome = await asyncio.to_thread(
                        self._requeue_or_fail, uid, key, int(row.get("attempts") or 0), why,
                    )
                    # Counted as ONE thing, not two. `failed` and `requeued` in the same dict
                    # must not both describe the same row, or `failed: 5, requeued: 5` reads
                    # at 2am as ten problems instead of five rows that will be retried in
                    # sixty seconds. A row is `requeued` until the attempt ceiling turns it
                    # into a real, terminal `failed`, and `stranded` when the write that puts
                    # it back never landed.
                    _count_requeue(row, outcome, why)
        except asyncio.CancelledError:
            # `cursor` INCLUSIVE: the row in flight when the cancel landed has an
            # indeterminate state. Its requeue is CONDITIONAL on the row still reading
            # `pending` (`only_if_state` inside `_return_to_deferred`): if the cancel
            # landed AFTER APNs accepted the push, `_deliver`'s `sent` stamp is queued
            # under `asyncio.shield` (a queued executor item is NOT immune to a task
            # cancel — only a started one is — which is why it is shielded there), and
            # whichever write lands last must leave the row `sent` — an unconditional
            # `deferred` here re-delivered it on the next process. The dedup claim only
            # blocks a NEW claim; a `deferred` row with `deliver_after` in the past is
            # re-claimed by `claim_due_notifications`. If the cancel landed DURING the
            # APNs POST there is no stamp to protect and the requeue may duplicate; that
            # case is logged by name.
            unsettled = [
                r for r in rows[cursor:]
                if r.get("user_id") and r.get("dedup_key")
            ]
            if delivery_started and cursor < len(rows):
                logger.warning(
                    "push: flush cancelled while user=%s key=%s was mid-delivery — "
                    "requeued only if its state is still pending",
                    rows[cursor].get("user_id"), rows[cursor].get("dedup_key"),
                )
            if unsettled:
                # SHIELDED, for the same reason `claimed_job`'s release is: this runs
                # DURING a cancellation, so an unshielded await would be cancelled too and
                # the rows would stay stranded anyway.
                returned = await asyncio.shield(asyncio.to_thread(
                    self._return_to_deferred, unsettled,
                    reason=FLUSH_CANCELLED_MID_BATCH,
                ))
                stats["requeued"] += returned
                logger.warning(
                    "push: quiet-hours flush CANCELLED mid-batch — returned %d/%d "
                    "unfinished row(s) to %s so the next cycle retries them",
                    returned, len(unsettled), STATE_DEFERRED,
                )
            raise

        logger.info("push: quiet-hours flush %s", stats)
        return stats

    def _wake_copy(
        self, kind: NotificationKind, route: Dict[str, Any], now: datetime, text: Tuple[str, str]
    ) -> "Optional[WakeCopy]":
        """The sender's text for a held row at its wake, or None to keep the row's own.

        Imported here because the sender imports this module. A failure keeps the row's own
        text, as a record that is gone does: a bug in the re-read must not cost the buzz, and
        retrying it every minute would only repeat the bug. Only a bug reaches the except (the
        re-read does no I/O), and its line is all it leaves, so the line carries the stack: a
        WARNING still, so a bug that meets every held row of a ticker is not one Sentry event
        per row. `text` is the row's own title and body: only they tell a row an earlier wake
        left waiting from one in its landing's words.
        """
        try:
            from app.services.notification_senders.earnings_live_sender import copy_at_wake

            return copy_at_wake(kind.key, route, now, text=text)
        except Exception as e:
            logger.warning(
                "push: could not re-read the report behind a held %s for %s %s (%s: %s) — "
                "sending the row's own text",
                kind.key, route.get("ticker"), route.get("report_date"), type(e).__name__, e,
                exc_info=True,
            )
            return None

    def _wake_instead(
        self, kind: NotificationKind, route: Dict[str, Any], now: datetime
    ) -> "Optional[Tuple[NotificationKind, WakeCopy]]":
        """The kind a held row the user's settings turn off at its wake goes out as instead, with
        its text, or None to delete the row (`earnings_live_sender.instead_at_wake`, which owns the
        switch and the record). A failure is None too, so the row is deleted as it was before: like
        `_wake_copy`, only a bug reaches the except, so its line carries the stack."""
        try:
            from app.services.notification_senders.earnings_live_sender import instead_at_wake

            found = instead_at_wake(kind.key, route, now)
            if found is None:
                return None
            other, other_copy = found
            return get_kind(other), other_copy
        except Exception as e:
            logger.warning(
                "push: could not read what a held %s for %s %s goes out as instead (%s: %s) — "
                "deleting it, as with nothing to go out as",
                kind.key, route.get("ticker"), route.get("report_date"), type(e).__name__, e,
                exc_info=True,
            )
            return None

    def _rekind(
        self,
        user_id: str,
        dedup_key: str,
        kind: NotificationKind,
        title: str,
        body: str,
        route: Dict[str, Any],
    ) -> bool:
        """Make a claimed row a row of `kind`, with that kind's text and route, so the inbox, the
        badge and a later wake all read the kind the phone is told. True = written; False = it was
        not, and the caller deletes the row as it would with nothing to go out as.

        Matches the row only while it is still `pending`, as `_release` does."""
        try:
            written = (
                self.supabase.table(TABLE)
                .update({
                    "kind": kind.key,
                    "category": kind.category,
                    "title": title,
                    "body": truncate_for_banner(body, LEDGER_BODY_LIMIT),
                    "route": route,
                })
                .eq("user_id", user_id)
                .eq("dedup_key", dedup_key)
                .eq("push_state", STATE_PENDING)
                .execute()
                .data
                or []
            )
        except Exception as e:
            logger.warning(
                "push: could not make the held row of user=%s key=%s a %s row (%s: %s) — "
                "deleting it instead",
                user_id, dedup_key, kind.key, type(e).__name__, e,
            )
            return False
        if not written:
            logger.warning(
                "push: making the held row of user=%s key=%s a %s row changed nothing (no pending "
                "row matched) — deleting it instead",
                user_id, dedup_key, kind.key,
            )
            return False
        return True

    def revise_sent_text(self, dedup_key: str, kind: str, title: str, body: str,
                         from_bodies: Sequence[str]) -> int:
        """New text on the rows of `kind` under `dedup_key` past their buzz (sent, failed, no
        device) that still hold one of `from_bodies`: the inbox draws the ledger row, and the
        phone keeps what it showed. No push, no claim, no state change (`earnings_live_sender`, A
        RESULT FMP CHANGES). `from_bodies` are texts the caller knows those rows to have held, so
        a row holding anything else (words the caller never saw) is left as it is, and so is a
        held one (deferred, or mid-delivery): its wake reads the record again. Returns the rows
        changed. A failed write RAISES, for the caller to log and try again."""
        text = truncate_for_banner(body, LEDGER_BODY_LIMIT)
        changed = 0
        for was in dict.fromkeys(truncate_for_banner(b, LEDGER_BODY_LIMIT) for b in from_bodies):
            if was == text:
                continue
            res = (
                self.supabase.table(TABLE)
                .update({"title": title, "body": text})
                .eq("dedup_key", dedup_key)
                .eq("kind", kind)
                .in_("push_state", [STATE_SENT, STATE_FAILED, STATE_NO_DEVICE])
                .eq("body", was)
                .execute()
            )
            changed += len(res.data or [])
        return changed

    def holds_rows(self, dedup_key: str, kind: str) -> bool:
        """Is any row of `kind` under `dedup_key` still held (deferred, or mid-delivery)? A
        correction is owed again once its wake has ended it (`earnings_live_sender`)."""
        res = (
            self.supabase.table(TABLE)
            .select("id")
            .eq("dedup_key", dedup_key)
            .eq("kind", kind)
            .in_("push_state", [STATE_DEFERRED, STATE_PENDING])
            .limit(1)
            .execute()
        )
        return bool(res.data)

    def _rewrite_text(self, user_id: str, dedup_key: str, title: str, body: str) -> None:
        """Put a held row's new text on its ledger row, which is what the inbox draws. Best-effort
        like `mark_state`, and the phone gets the new text either way."""
        try:
            (
                self.supabase.table(TABLE)
                .update({"title": title, "body": truncate_for_banner(body, LEDGER_BODY_LIMIT)})
                .eq("user_id", user_id)
                .eq("dedup_key", dedup_key)
                .execute()
            )
        except Exception as e:
            logger.warning(
                "push: could not rewrite the held row for user=%s key=%s (%s: %s) — the inbox "
                "keeps its old text",
                user_id, dedup_key, type(e).__name__, e,
            )

    def _release(self, user_id: str, dedup_key: str) -> bool:
        """Delete a claimed row, so its dedup key can be claimed again. True = deleted; False =
        nothing was, and the caller ends the row as it did before.

        The DELETE matches a row only while it is still `pending`, the state the claim RPC gave
        the row this flush is handling, so it can never remove one that has gone out."""
        try:
            deleted = (
                self.supabase.table(TABLE)
                .delete()
                .eq("user_id", user_id)
                .eq("dedup_key", dedup_key)
                .eq("push_state", STATE_PENDING)
                .execute()
                .data
                or []
            )
        except Exception as e:
            logger.warning(
                "push: could not delete the held row of user=%s key=%s (%s: %s) — ending it "
                "instead, which keeps its key",
                user_id, dedup_key, type(e).__name__, e,
            )
            return False
        if not deleted:
            logger.warning(
                "push: deleting the held row of user=%s key=%s removed nothing (no pending row "
                "matched) — ending it instead",
                user_id, dedup_key,
            )
            return False
        return True

    def _hold_again(self, user_id: str, dedup_key: str, deliver_after: datetime, *,
                    note: Optional[str] = None) -> bool:
        """Put a claimed row back to wake at `deliver_after`. False = it is still `pending`, and
        the caller must finish it now: nothing else would ever pick it up. `note` becomes the
        row's `last_error`, what its next hand-out reads of this one (`_last_hand_out_unjudged`)."""
        patch: Dict[str, Any] = {"push_state": STATE_DEFERRED,
                                 "deliver_after": deliver_after.isoformat()}
        if note is not None:
            patch["last_error"] = note
        try:
            retry_idempotent_sync(
                lambda: (
                    self.supabase.table(TABLE)
                    .update(patch)
                    .eq("user_id", user_id)
                    .eq("dedup_key", dedup_key)
                    .eq("push_state", STATE_PENDING)
                    .execute()
                ),
                what="hold of a claimed row", logger=logger,
            )
            return True
        except Exception as e:
            logger.warning(
                "push: could not hold user=%s key=%s until %s (%s: %s) — finishing it now",
                user_id, dedup_key, deliver_after.isoformat(), type(e).__name__, e,
            )
            return False

    # How long a cancelled flush waits for an in-flight `claim_due_notifications` RPC
    # to hand back what it claimed, so the rows can be returned before the process
    # exits. The RPC is one indexed UPDATE and returns in well under a second; the bound
    # only exists so a wedged connection cannot hold the lifespan teardown open.
    _CLAIM_SETTLE_SECONDS = 10.0

    async def _claim_due_guarded(self, limit: int) -> List[dict]:
        """`_claim_due` on a worker thread, with the cancel window closed.

        `claim_due_notifications` COMMITS the `deferred → pending` flip inside the
        thread, and a plain `await asyncio.to_thread(...)` cancelled while that thread
        is in flight raises before `rows` is ever bound — the RPC finishes, the result is
        discarded, and the batch it claimed is stranded at `pending` with no holder,
        outside the reach of `flush_deferred`'s cancel arm (which needs `rows`).

        `asyncio.shield` alone does not close this: it keeps the thread's future alive
        but the outer await still raises without the rows. So the future is kept, and
        on a cancel the arm waits (bounded) for it to settle, returns whatever it claimed
        to `deferred`, then re-raises. SIGKILL after the commit is not covered — nothing
        in-process can be — and is the reason to keep a DB-side reaper on the list.
        """
        claim = asyncio.ensure_future(asyncio.to_thread(self._claim_due, limit))
        try:
            return await asyncio.shield(claim)
        except asyncio.CancelledError:
            rows: List[dict] = []
            try:
                rows = await asyncio.shield(
                    asyncio.wait_for(claim, timeout=self._CLAIM_SETTLE_SECONDS)
                )
            except asyncio.TimeoutError:
                logger.error(
                    "push: flush cancelled during claim_due_notifications and the RPC "
                    "did not settle within %.0fs — up to %d row(s) may be STRANDED at "
                    "pending",
                    self._CLAIM_SETTLE_SECONDS, limit,
                )
            except asyncio.CancelledError:
                # A second cancel while waiting for the first to settle. Best effort is
                # over; say what may be stranded and let the shutdown proceed.
                logger.error(
                    "push: flush cancelled twice during claim_due_notifications — up to "
                    "%d row(s) may be STRANDED at pending",
                    limit,
                )
            except Exception as e:                      # pragma: no cover - _claim_due catches
                logger.error(
                    "push: interrupted claim_due_notifications raised (%s: %s)",
                    type(e).__name__, e,
                )
            if rows:
                returned = await asyncio.shield(asyncio.to_thread(
                    self._return_to_deferred, rows,
                    reason=FLUSH_CANCELLED_DURING_CLAIM,
                ))
                logger.warning(
                    "push: quiet-hours flush CANCELLED during claim — returned %d/%d "
                    "just-claimed row(s) to %s so the next cycle retries them",
                    returned, len(rows), STATE_DEFERRED,
                )
            raise

    def _return_to_deferred(self, rows: Sequence[dict], *, reason: str) -> int:
        """Put claimed-but-unprocessed rows back for the next cycle. Returns how many.

        `mark_state` directly, NOT `_requeue_or_fail`: a redeploy is not the row's
        fault, and spending one of `MAX_FLUSH_ATTEMPTS` on it would let a few unlucky
        restarts fail a notification terminally. So the hand-out the claim RPC counted is
        given back with the same write, and a night-hold row keeps its one night hold for a
        hand-out that judges the user's clock (`flush_deferred`); `reason` says on the row that
        this one did not (`_last_hand_out_unjudged`). The stale cutoff still bounds a row that
        keeps being cut off: the claim never moves `deliver_after`. `deliver_after` is already
        in the past, so writing `deferred` back is enough for the next cycle to re-claim it.

        CONDITIONAL on the row still reading `pending`: a row whose APNs POST was
        accepted has a shielded `sent` stamp in flight, and that must win in either
        write order (see `mark_state`). Rows missing either half of their identity are
        skipped — they cannot be addressed and are logged by `flush_deferred`.
        """
        returned = 0
        for r in rows:
            uid, key = r.get("user_id"), r.get("dedup_key")
            if not uid or not key:
                continue
            counted = r.get("attempts")
            given_back = (max(0, counted - 1)
                          if isinstance(counted, int) and not isinstance(counted, bool) else None)
            try:
                if self.mark_state(
                    uid, key, STATE_DEFERRED,
                    error=reason, sent=False, only_if_state=STATE_PENDING,
                    attempts=given_back,
                ) is not False:
                    returned += 1
            except Exception as exc:            # pragma: no cover - best effort
                logger.error(
                    "push: could not return row user=%s key=%s to deferred during "
                    "shutdown (%s: %s) — it is STRANDED at pending",
                    uid, key, type(exc).__name__, exc,
                )
        return returned

    def _audience_at_wake(self, rows: Sequence[Mapping[str, Any]]) -> WakeAudience:
        """Re-check who each held row is for, at its wake (owner, 2026-12-03: "Re-check at send
        (Recommended)"). Keyed off each row kind's `audience`, never a hand-written list:
          * `AUDIENCE_ACTIVE_PORTFOLIO` — the route's ticker must still be in the user's
            ACTIVE portfolio (`_active_holdings`); no active portfolio → lost;
          * `AUDIENCE_WHALE_FOLLOWERS` — the user must still follow the route's `whale_id`
            on a plan that shows that investor (`_follows_among`); a body that says "in your portfolio" keeps saying it only
            while the route's ticker is still held, else it is reworded (`reworded`) —
            the follower still gets the alert, never a claim that is no longer true;
          * `AUDIENCE_EXPLICIT`, unknown kinds and an admin's own test (`ADMIN_TEST_KEY_PREFIX`)
            — not judged here (the flush's own unknown-kind branch ends the second).
        A row whose route lacks the ticker / whale id cannot be proven and is lost.

        The two reads fail APART: a failed holdings read leaves the ticker rows `unread` (they
        wait) and rewords every "in your portfolio" whale body (the claim cannot be proven); a
        failed follows read leaves the whale rows `unread`. Each failure is logged at ERROR with
        its stack. Only a bug raises, and the flush then treats the whole batch as unread."""
        from app.services.notification_senders.smart_money_sender import (
            whale_body_without_portfolio,
        )

        out = WakeAudience()
        by_ticker: List[Tuple[str, str, str]] = []
        by_whale: List[Tuple[str, str, str]] = []
        whale_wording: List[Tuple[str, str, str, str]] = []  # uid, key, ticker, reworded body
        for row in rows:
            uid, key = row.get("user_id"), row.get("dedup_key")
            if not uid or not key or str(key).startswith(ADMIN_TEST_KEY_PREFIX):
                continue
            kind_key = str(row.get("kind") or "")
            try:
                audience = get_kind(kind_key).audience
            except KeyError:
                continue
            route = row.get("route") if isinstance(row.get("route"), dict) else {}
            ticker = str(route.get("ticker") or "").strip().upper()
            if audience == AUDIENCE_ACTIVE_PORTFOLIO:
                if not ticker:
                    out.lost[(uid, key)] = "no ticker on its route to re-check"
                else:
                    by_ticker.append((uid, key, ticker))
            elif audience == AUDIENCE_WHALE_FOLLOWERS:
                whale = str(route.get("whale_id") or "").strip()
                if not whale:
                    out.lost[(uid, key)] = "no investor on its route to re-check"
                    continue
                by_whale.append((uid, key, whale))
                plain = whale_body_without_portfolio(row.get("body"))
                if plain is not None:
                    if ticker:
                        whale_wording.append((uid, key, ticker, plain))
                    else:
                        out.reworded[(uid, key)] = plain

        if by_ticker or whale_wording:
            try:
                holdings = self._active_holdings(
                    [u for u, _, _ in by_ticker] + [u for u, _, _, _ in whale_wording],
                    [t for _, _, t in by_ticker] + [t for _, _, t, _ in whale_wording],
                    what="at the quiet-hours wake",
                )
            except Exception as e:
                logger.error(
                    "push: wake re-check of active portfolios failed for %d ticker row(s) and "
                    "%d whale wording(s) (%s: %s) — ticker rows wait, whale rows drop \"in your "
                    "portfolio\"",
                    len(by_ticker), len(whale_wording), type(e).__name__, e, exc_info=True,
                )
                out.unread.update((u, k) for u, k, _ in by_ticker)
                for u, k, _, plain in whale_wording:
                    out.reworded[(u, k)] = plain
            else:
                for uid, key, ticker in by_ticker:
                    if ticker not in holdings.get(uid, []):
                        out.lost[(uid, key)] = "ticker no longer in the active portfolio"
                for uid, key, ticker, plain in whale_wording:
                    if ticker not in holdings.get(uid, []):
                        out.reworded[(uid, key)] = plain

        if by_whale:
            try:
                follows = self._follows_among(
                    [u for u, _, _ in by_whale], [w for _, _, w in by_whale],
                )
            except Exception as e:
                logger.error(
                    "push: wake re-check of whale follows failed for %d row(s) (%s: %s) — "
                    "they wait for the next flush",
                    len(by_whale), type(e).__name__, e, exc_info=True,
                )
                out.unread.update((u, k) for u, k, _ in by_whale)
            else:
                follows_lower = {(str(u).lower(), str(w).lower()) for u, w in follows}
                for uid, key, whale in by_whale:
                    if (str(uid).lower(), whale.lower()) not in follows_lower:
                        out.lost[(uid, key)] = "no longer follows this investor, or the plan hides them"
        return out

    def _audience_unread_requeue(self, user_id: str, dedup_key: str, attempts: int) -> str:
        """`_requeue_or_fail` for a held row whose audience could not be re-read at its wake,
        with a note that starts with `AUDIENCE_UNREAD`: the row went back before the user's
        clock was looked at, so its next hand-out may still hold it through their night
        (`_last_hand_out_unjudged`). The attempts ceiling bounds it exactly as it bounds any
        other requeue."""
        if attempts < self.MAX_FLUSH_ATTEMPTS:
            landed = self.mark_state(
                user_id, dedup_key, STATE_DEFERRED,
                error=f"{AUDIENCE_UNREAD} at flush attempt {attempts} — requeued", sent=False,
                only_if_state=STATE_PENDING,
            )
            return STRANDED if landed is False else STATE_DEFERRED
        self.mark_state(
            user_id, dedup_key, STATE_FAILED,
            error=f"gave up after {attempts} flush attempts: {AUDIENCE_UNREAD}", sent=False,
        )
        return STATE_FAILED

    def _requeue_or_fail(
        self, user_id: str, dedup_key: str, attempts: int, error: str
    ) -> str:
        """Hand a failed flush row back for another try, or fail it terminally.

        `deliver_after` is untouched by `claim_due_notifications` and is already in the
        past, so writing `deferred` back is enough to make the next cycle re-claim it —
        no new column, no migration.

        TERMINATION IS GUARANTEED TWICE OVER, which matters because the alternative to a
        bounded retry is an infinite one:
          * `attempts` is incremented by the claim RPC on every hand-out, so this
            ceiling is counted across cycles and across instances, not per call; and
          * `flush_deferred`'s own `claimed_at < cutoff` check fails anything older than
            `NOTIFICATION_MAX_DEFER_HOURS` regardless of how many attempts are left.

        Retrying at all is the right bias here: the overwhelmingly likely cause is a
        transient APNs or Supabase blip, and one more cycle costs 60 seconds. The dedup
        claim already exists, so a retry can never become a second buzz.
        """
        if attempts < self.MAX_FLUSH_ATTEMPTS:
            landed = self.mark_state(
                user_id, dedup_key, STATE_DEFERRED,
                error=f"flush attempt {attempts} failed, requeued: {error}", sent=False,
                only_if_state=STATE_PENDING,
            )
            return STRANDED if landed is False else STATE_DEFERRED
        self.mark_state(
            user_id, dedup_key, STATE_FAILED,
            error=f"gave up after {attempts} flush attempts: {error}", sent=False,
        )
        return STATE_FAILED

    # ── housekeeping ─────────────────────────────────────────────────

    def sweep_expired(self) -> int:
        """Drop ledger rows older than the retention window. Best-effort.

        The window has to outlive BOTH the dedup horizon (one trading day today) and
        what a user reasonably expects the in-app inbox to remember. 90 days — one
        quarter — serves both; without a sweep this table grows one row per
        notification forever.
        """
        cutoff = (datetime.now(timezone.utc) - timedelta(days=self.RETENTION_DAYS)).isoformat()
        deleted = 0
        for table, column in ((TABLE, "claimed_at"), ("push_send_log", "sent_at")):
            try:
                result = (
                    self.supabase.table(table).delete().lt(column, cutoff).execute()
                )
                n = len(result.data or [])
                deleted += n
                if n:
                    logger.info("%s sweep: deleted %d row(s) older than %s", table, n, cutoff)
            except Exception as e:
                # `push_send_log` is dropped in a later migration; a missing table here
                # is expected after that and must not abort the sweep of the live one.
                logger.warning(
                    "%s sweep failed (cutoff=%s): %s: %s",
                    table, cutoff, type(e).__name__, e,
                )
        return deleted


_service: Optional[PushDispatchService] = None


def get_push_dispatch_service() -> PushDispatchService:
    global _service
    if _service is None:
        _service = PushDispatchService()
    return _service
