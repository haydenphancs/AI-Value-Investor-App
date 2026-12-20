"""The weekly portfolio summary, written every Saturday morning (migration 220).

Owner 2026-12-13: "Saturday morning, no button (Recommended)" — the server writes every summary on
Saturday at 07:00 ET, after Friday's closing prices and the week's news are in, and tries again
later that morning for what failed; for "the users who turn on the portfolio insights"; "Every
portfolio with 2+ holdings"; "Yes, keep it on the server" (the record below); "New wording, ask
once more (Recommended)" (the Cay AI permission v5 says the summary is written each Saturday).

Two parts:

* THE RECORD (`portfolio_digest_schedule`, one row per account). The Portfolio Insights switch and
  the Cay AI permission live on the phone, and a job that runs with nobody tapping has no request
  to read them from, so the app reports them through PUT /portfolios/digest/schedule: ON upserts
  the row with the accepted permission version (the route refuses one below
  `portfolio_digest_min_consent_version()`), OFF deletes it. No row = no Saturday summary.

* THE JOB (`run_portfolio_digest_schedule_loop`, spawned from `main.lifespan`). Saturday 07:00 ET,
  retried at the FIXED slots 09:00 and 11:00 ET (`run_slots`: `RUN_TIME_ET` + k × `RETRY_SECONDS`,
  k < `MAX_ATTEMPTS_PER_DAY`, each built as an ET wall time, then converted), and only inside the
  window 07:00-12:00 ET (`RUN_WINDOW_END_ET`): a restart or a deploy late on a failed Saturday
  adds no attempt from noon, and a retry lands on its slot, not 2 h after the previous run
  ended. Layers, as in `trillion_club/scheduler.py`:
    1. `PORTFOLIO_DIGEST_ENABLED` and `PORTFOLIO_DIGEST_SCHEDULE_ENABLED` (both default False) are
       read FIRST on every wake: off → no I/O at all; they are re-checked before each build;
    2. the `notification_job_state` row `portfolio_digest_weekly` (seeded by 220): its `enabled`
       is the no-deploy kill switch, and its ET-day claim means one instance runs and a success
       ends the day. The kill switch is read when a wake starts AND re-read during a run, at most
       every `KILL_SWITCH_RECHECK_SECONDS` (one memoised read every build shares, off the event
       loop): once it reads off, the builds not yet started end `switched_off`; a failed re-read
       keeps the last known value (logged);
    3. a per-ET-day attempt counter in this module, an extra bound beside the window (the ledger
       cannot count failures).
  A run: every record whose permission version is at least TODAY's minimum → the accounts whose
  plan (`users.tier`) unlocks the digest → each of their portfolios →
  `PortfolioDigestService.build_scheduled`, `PORTFOLIO_DIGEST_SCHEDULE_CONCURRENCY` at a time.
  `build_scheduled` is the tap's own path (fewer than two holdings → nothing; this week's summary
  for these holdings already saved → free; the weekly caps of 3 per portfolio and 10 per account
  still claim each write), awaited to its end. Just before each build the account's own record and
  plan are read AGAIN (`_still_eligible`): an account that turned Insights off, withdrew the
  permission or lost the plan since the run started ends `opted_out`, unwritten and not retried;
  a failed re-read builds nothing and is a retry. A build whose model call has already started is
  not recalled. `build_scheduled` makes two checks before any claim: a cache it cannot
  read is a retry (never a blind claim), and a portfolio the attempts ledger shows TRIED since
  07:00 ET that day (a non-void attempt: ready, degraded or still pending) is `already_tried` —
  nothing claimed, nothing written; an unreadable ledger is a retry. At most
  `PORTFOLIO_DIGEST_SCHEDULE_MAX_BUILDS` portfolios per run — a spend ceiling; anything past it is
  logged, never silently dropped, and the account order is reshuffled each Saturday so the cut
  never falls on the same accounts every week.
  A run succeeds only when no portfolio failed for an INFRASTRUCTURE reason (a failed read, a
  write still going at the wait limit, an exception); the next slot then claims again only where
  no attempt counted that morning — the rest are free cache hits or `already_tried`. A
  "degraded" write — the checks refused it, OR the model call itself failed (an AI outage, a
  quota refusal, the deadline: the service records that attempt as degraded too) — a partial
  summary whose hour-long cache row has expired, or a used-up cap is a content outcome: it is not
  retried, so the job pays for at most one attempt per portfolio per Saturday morning, and an AI
  outage at 07:00 ET means no Saturday summary that week for the portfolios it hit. Any attempt
  since 07:00 ET counts, the app's own POST too: a portfolio whose card was opened (and failed)
  that morning is `already_tried`. A Saturday missed entirely is not caught up: the app writes
  a portfolio's first summary of the week when it is opened (the POST route), within the same
  caps.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from app.config import settings
from app.core.ai_consent import portfolio_digest_min_consent_version
from app.services.entitlements import portfolio_digest_unlocked
from app.utils.market_hours import ET
from app.utils.supabase_async import sb_exec

logger = logging.getLogger(__name__)

TABLE = "portfolio_digest_schedule"
JOB_PORTFOLIO_DIGEST_WEEKLY = "portfolio_digest_weekly"   # the row migration 220 seeds
TIMEZONE_NAME = "America/New_York"
RUN_WEEKDAY = 5                         # Saturday
RUN_TIME_ET = dtime(7, 0)               # 05:00 in Denver; Friday's close and news are in
RUN_WINDOW_END_ET = dtime(12, 0)        # no attempt starts at or after noon ET ("Saturday morning")
RETRY_SECONDS = 7200                    # slot spacing: 07:00 → 09:00 → 11:00 ET
MAX_ATTEMPTS_PER_DAY = 3
MAX_IDLE_SLEEP_SECONDS = 6 * 3600       # re-read the switches at least this often
BOOT_DELAY_SECONDS = 540                # after the stake finder's 480 s; no other loop wakes at 540 s
KILL_SWITCH_RECHECK_SECONDS = 60.0      # a running pass re-reads `enabled` at most this often
# A run of `PORTFOLIO_DIGEST_SCHEDULE_MAX_BUILDS` portfolios at the default concurrency takes about
# an hour and a half. The backstop ends a run that is still going (the summaries it started keep
# going and fill the cache; the next wake finds them free), and the stale window outlasts the
# backstop, so a deploy overlap can never take over a run still in progress: backstop < stale.
# And stale < the slot spacing, so a claim taken AT a slot that a dead process never released
# (killed mid-run, or its finish write failed) is stale by the next slot: backstop < stale <
# RETRY_SECONDS. A claim taken off-slot (a boot or restart wake, e.g. 07:07) can still hold the
# 09:00 slot; the 11:00 one then recovers it.
RUN_BACKSTOP_SECONDS = 6600
STALE_SECONDS = 7000

READ_PAGE = 1000                        # PostgREST's default max rows per read
IN_CHUNK = 200                          # ids per `in_` filter (URL length)

#: A portfolio the attempts ledger shows tried since the run's start (`build_scheduled` answers a
#: `ScheduledSkipResponse`, whose `job_outcome` is this; `portfolio_digest_service` mirrors it).
ALREADY_TRIED = "already_tried"
SWITCHED_OFF = "switched_off"
OPTED_OUT = "opted_out"     # off, withdrawn or no longer on the plan when its turn came
# How one portfolio's write ended (`PortfolioDigestResponse.status`, `already_tried`, plus "error"
# for a raise).
CONTENT_OUTCOMES = frozenset({"ready", "not_enough_data", "capped", "degraded", ALREADY_TRIED,
                              OPTED_OUT})
#: Ended for an infrastructure reason: the run is not a success and the next slot retries.
RETRY_OUTCOMES = frozenset({"unavailable", "generating", "error"})

_attempts: Dict[date, int] = {}
_logged_once: Set[str] = set()


class PortfolioDigestScheduleError(Exception):
    """The schedule record could not be read or written (the table, the network, Supabase)."""


# ── The record ────────────────────────────────────────────────────────────────────────────


def _sb() -> Any:
    from app.database import get_supabase

    return get_supabase()


async def record_on(user_id: str, consent_version: int) -> None:
    """Portfolio Insights is on and the permission `consent_version` was given: upsert the row.
    `enabled_at` keeps its first value (only the columns sent are updated on a conflict)."""
    now = datetime.now(timezone.utc).isoformat()
    try:
        await sb_exec(_sb().table(TABLE).upsert(
            {"user_id": user_id, "consent_version": int(consent_version), "updated_at": now},
            on_conflict="user_id",
        ))
    except Exception as e:  # noqa: BLE001 — typed for the route
        logger.error("[portfolio_digest_schedule] ON write failed user=%s version=%s: %s: %s",
                     user_id, consent_version, type(e).__name__, e)
        raise PortfolioDigestScheduleError(f"ON write failed: {type(e).__name__}: {e}") from e
    logger.info("[portfolio_digest_schedule] ON user=%s version=%s", user_id, consent_version)


async def record_off(user_id: str) -> None:
    """Portfolio Insights is off, or the permission was withdrawn: delete the row (no row = no
    Saturday summary). Deleting a row that is not there is not an error."""
    try:
        await sb_exec(_sb().table(TABLE).delete().eq("user_id", user_id))
    except Exception as e:  # noqa: BLE001 — typed for the route
        logger.error("[portfolio_digest_schedule] OFF write failed user=%s: %s: %s",
                     user_id, type(e).__name__, e)
        raise PortfolioDigestScheduleError(f"OFF write failed: {type(e).__name__}: {e}") from e
    logger.info("[portfolio_digest_schedule] OFF user=%s", user_id)


# ── Schedule math (pure; tested) ──────────────────────────────────────────────────────────


def _require_aware(now: datetime, what: str) -> None:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError(f"{what}: now must be timezone-aware, got {now!r}")


def is_due(now: datetime) -> bool:
    """Saturday, from 07:00 up to (not including) 12:00 ET — the Privacy Policy says "every
    Saturday morning" (`tests/test_legal_pages.py` pins the window end to noon)."""
    local = now.astimezone(ET)
    return (local.weekday() == RUN_WEEKDAY
            and RUN_TIME_ET <= local.time() < RUN_WINDOW_END_ET)


def _slot(day: date, offset_seconds: int) -> Optional[datetime]:
    """`RUN_TIME_ET` + `offset_seconds` on `day`, built as an ET WALL time and then converted to
    UTC (DST-safe); None when that wall time leaves the day or the window."""
    wall = datetime.combine(day, RUN_TIME_ET) + timedelta(seconds=offset_seconds)
    if wall.date() != day or not RUN_TIME_ET <= wall.time() < RUN_WINDOW_END_ET:
        return None
    return wall.replace(tzinfo=ET).astimezone(timezone.utc)


def run_slots(day: date) -> List[datetime]:
    """`day`'s attempt slots in UTC: `RUN_TIME_ET` + k × `RETRY_SECONDS`, k < `MAX_ATTEMPTS_PER_DAY`,
    inside the window (07:00, 09:00, 11:00 ET)."""
    out: List[datetime] = []
    for k in range(MAX_ATTEMPTS_PER_DAY):
        slot = _slot(day, k * RETRY_SECONDS)
        if slot is None:
            break
        out.append(slot)
    return out


def run_start(now: datetime) -> datetime:
    """07:00 ET on `now`'s ET day, in UTC: every build's `tried_since` (an attempt claimed since
    then counts as this morning's)."""
    _require_aware(now, "run_start")
    start = _slot(now.astimezone(ET).date(), 0)
    if start is None:   # unreachable: 07:00 is always inside its own window
        raise RuntimeError(f"no {RUN_TIME_ET} ET slot on {now.isoformat()}")
    return start


def retry_wait(now: datetime) -> Optional[float]:
    """Seconds from `now` to the next slot of `now`'s Saturday still ahead (strictly), or None —
    no slot left (or not a Saturday): sleep until next Saturday's run."""
    _require_aware(now, "retry_wait")
    local = now.astimezone(ET)
    if local.weekday() != RUN_WEEKDAY:
        return None
    for slot in run_slots(local.date()):
        if slot > now:
            return (slot - now).total_seconds()
    return None


def next_run(now: datetime) -> datetime:
    """The next Saturday 07:00 ET strictly after `now` (UTC). 07:00 lies outside the DST gap and
    fold, so every Saturday has exactly one."""
    _require_aware(now, "next_run")
    d = now.astimezone(ET).date()
    for _ in range(9):
        if d.weekday() == RUN_WEEKDAY:
            candidate = datetime.combine(d, RUN_TIME_ET, tzinfo=ET).astimezone(timezone.utc)
            if candidate > now:
                return candidate
        d += timedelta(days=1)
    raise RuntimeError(f"no Saturday 07:00 ET after {now.isoformat()}")  # unreachable


def _sleep_until(target: datetime, now: datetime) -> float:
    return max(60.0, min(MAX_IDLE_SLEEP_SECONDS, (target - now).total_seconds()))


def switches_on() -> bool:
    """Both switches, exactly True (a patched truthy value is not "on")."""
    return (settings.PORTFOLIO_DIGEST_ENABLED is True
            and settings.PORTFOLIO_DIGEST_SCHEDULE_ENABLED is True)


def _attempts_left(counter: Dict[date, int], today: date) -> int:
    for stale in [d for d in counter if d != today]:
        counter.pop(stale, None)
    return MAX_ATTEMPTS_PER_DAY - counter.get(today, 0)


def _log_once(key: str, level: int, msg: str, *args: Any) -> None:
    if key in _logged_once:
        return
    _logged_once.add(key)
    logger.log(level, msg, *args)


# ── Who gets a summary (pure; tested) ─────────────────────────────────────────────────────


def _as_version(raw: Any) -> Optional[int]:
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw


def eligible_users(records: Sequence[Mapping[str, Any]], tiers: Mapping[str, Any],
                   minimum: int) -> Tuple[List[str], Dict[str, int]]:
    """The accounts the run writes for, in a stable order, and how many records were left out
    and why: `permission_old` (a version below today's minimum, or unreadable),
    `plan` (not Pro/Max, or no users row), `malformed` (no user id)."""
    skipped = {"permission_old": 0, "plan": 0, "malformed": 0}
    out: List[str] = []
    seen: Set[str] = set()
    for row in records:
        user_id = row.get("user_id") if isinstance(row, Mapping) else None
        if not isinstance(user_id, str) or not user_id or user_id in seen:
            skipped["malformed"] += 1
            continue
        seen.add(user_id)
        version = _as_version(row.get("consent_version"))
        if version is None or version < minimum:
            skipped["permission_old"] += 1
            continue
        if not portfolio_digest_unlocked(tiers.get(user_id)):
            skipped["plan"] += 1
            continue
        out.append(user_id)
    out.sort()
    return out, skipped


def plan_builds(users: Sequence[str], portfolios: Sequence[Mapping[str, Any]],
                ceiling: int, *, shuffle: Optional[str] = None
                ) -> Tuple[List[Tuple[str, str]], List[Tuple[str, str]]]:
    """(user_id, portfolio_id) pairs for the eligible users — ordered by account, then the
    account's own portfolio order (`sort_order`, then id) — cut at `ceiling`. Returns
    (planned, dropped).

    The account order is by id. When the ceiling CUTS and a `shuffle` is given (the run passes
    its Saturday's date), it is by sha256(shuffle | id) instead: the same order for every attempt
    of one Saturday, a different one each week — so it is never the same accounts that miss out
    every week (2026-12-14 check). With nothing cut the order changes nothing. An account's own
    portfolios stay together and in its own order."""
    allowed = set(users)
    rows: List[Tuple[str, int, str]] = []
    seen: Set[str] = set()
    for row in portfolios:
        if not isinstance(row, Mapping):
            continue
        user_id, pid = row.get("user_id"), row.get("id")
        if user_id not in allowed or not isinstance(pid, str) or not pid or pid in seen:
            continue
        seen.add(pid)
        order = row.get("sort_order")
        order = order if isinstance(order, int) and not isinstance(order, bool) else 0
        rows.append((user_id, order, pid))

    limit = max(0, int(ceiling))
    shuffled = shuffle is not None and len(rows) > limit

    def account_key(user_id: str) -> str:
        if not shuffled:
            return user_id
        return hashlib.sha256(f"{shuffle}|{user_id}".encode("utf-8")).hexdigest() + user_id

    rows.sort(key=lambda r: (account_key(r[0]), r[0], r[1], r[2]))
    pairs = [(u, p) for u, _, p in rows]
    return pairs[:limit], pairs[limit:]


# ── Reads ─────────────────────────────────────────────────────────────────────────────────


async def _read_records() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    start = 0
    while True:
        res = await sb_exec(_sb().table(TABLE).select("user_id,consent_version")
                            .order("user_id").range(start, start + READ_PAGE - 1))
        page = list(res.data or [])
        out.extend(page)
        if len(page) < READ_PAGE:
            return out
        start += READ_PAGE


async def _read_one_record(user_id: str) -> List[Dict[str, Any]]:
    res = await sb_exec(_sb().table(TABLE).select("user_id,consent_version")
                        .eq("user_id", user_id).limit(1))
    return list(res.data or [])


async def _read_tiers(user_ids: Sequence[str]) -> Dict[str, Any]:
    tiers: Dict[str, Any] = {}
    for i in range(0, len(user_ids), IN_CHUNK):
        chunk = list(user_ids[i:i + IN_CHUNK])
        res = await sb_exec(_sb().table("users").select("id,tier").in_("id", chunk))
        for row in res.data or []:
            if isinstance(row, Mapping) and isinstance(row.get("id"), str):
                tiers[row["id"]] = row.get("tier")
    return tiers


async def _read_portfolios(user_ids: Sequence[str]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for i in range(0, len(user_ids), IN_CHUNK):
        chunk = list(user_ids[i:i + IN_CHUNK])
        start = 0
        while True:
            res = await sb_exec(_sb().table("portfolios").select("id,user_id,sort_order")
                                .in_("user_id", chunk).order("id")
                                .range(start, start + READ_PAGE - 1))
            page = list(res.data or [])
            out.extend(page)
            if len(page) < READ_PAGE:
                break
            start += READ_PAGE
    return out


# ── One run ───────────────────────────────────────────────────────────────────────────────


class _KillSwitch:
    """The operator's no-deploy kill switch (`notification_job_state.enabled`) during a run: ONE
    memoised read shared by every build, re-read at most every `KILL_SWITCH_RECHECK_SECONDS`
    through the reader `tick` uses (off the event loop). Starts ON (the wake just read it on).
    Once it reads off it stays off for the run; a failed re-read keeps the last known value."""

    def __init__(self) -> None:
        self.enabled = True
        self.reads = 0
        self._read_at = time.monotonic()
        self._lock = asyncio.Lock()

    def _fresh(self) -> bool:
        return time.monotonic() - self._read_at < KILL_SWITCH_RECHECK_SECONDS

    async def allows(self) -> bool:
        if not self.enabled:
            return False
        if self._fresh():
            return True
        async with self._lock:
            if self.enabled and not self._fresh():   # another build may have just re-read it
                await self._reread()
        return self.enabled

    async def _reread(self) -> None:
        from app.services.notification_jobs import scheduled_job_state

        self.reads += 1
        try:
            state = await asyncio.to_thread(scheduled_job_state, JOB_PORTFOLIO_DIGEST_WEEKLY)
            problem = None if isinstance(state, Mapping) else "unreadable (no row answer)"
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — the run goes on with the last known value
            state, problem = None, f"{type(e).__name__}: {e}"
        self._read_at = time.monotonic()
        if problem is not None:
            logger.warning("[portfolio_digest_schedule] kill switch re-read failed mid-run (%s) — "
                           "keeping the last known value (%s); builds continue",
                           problem, "on" if self.enabled else "off")
            return
        if not state.get("enabled", True):
            self.enabled = False
            logger.warning("[portfolio_digest_schedule] disabled by the operator kill switch "
                           "(notification_job_state.enabled) mid-run — the builds not yet "
                           "started end switched_off")


@dataclass
class _RunContext:
    """What every build of one run shares: the concurrency gate, the kill switch and the run's
    start (`tried_since`: an attempt claimed since then counts as this morning's)."""

    gate: asyncio.Semaphore
    kill: _KillSwitch
    tried_since: datetime


async def _still_eligible(user_id: str) -> bool:
    """`eligible_users` again for ONE account, on fresh reads: a run takes up to an hour and a
    half, and a withdrawal during it must hold. Raises when a read fails."""
    records = await _read_one_record(user_id)
    if not records:
        return False
    tiers = await _read_tiers([user_id])
    users, _ = eligible_users(records, tiers, portfolio_digest_min_consent_version())
    return user_id in users


async def _build_one(service: Any, user_id: str, portfolio_id: str, run: _RunContext) -> str:
    async with run.gate:
        if not switches_on() or not await run.kill.allows():
            return SWITCHED_OFF
        try:
            eligible = await _still_eligible(user_id)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — fail closed: no build without a current opt-in
            logger.warning("[portfolio_digest_schedule] opt-in re-read failed user=%s "
                           "portfolio=%s — not written, retried at the next slot: %s: %s",
                           user_id, portfolio_id, type(e).__name__, e)
            return "unavailable"
        if not eligible:
            logger.info("[portfolio_digest_schedule] user=%s portfolio=%s opted out (or lost the "
                        "plan) during the run — not written", user_id, portfolio_id)
            return OPTED_OUT
        try:
            answer = await service.build_scheduled(user_id, portfolio_id,
                                                   tried_since=run.tried_since)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — one portfolio never ends the run
            logger.error("[portfolio_digest_schedule] build raised user=%s portfolio=%s: %s: %s",
                         user_id, portfolio_id, type(e).__name__, e, exc_info=True)
            return "error"
        if getattr(answer, "job_outcome", None) == ALREADY_TRIED:
            return ALREADY_TRIED
        status = getattr(answer, "status", None)
        return status if isinstance(status, str) else "error"


async def run_scheduled_digests(now: datetime, *, service: Any = None) -> Dict[str, Any]:
    """One Saturday run. Returns the summary the tick records: `ok`, `items` (summaries ready),
    `failures` (text), and the counts. Never raises for one portfolio; a failed READ of the
    records, plans or portfolios fails the run (it is retried) — nothing is written from a
    partial list of who opted in."""
    if not switches_on():
        return {"ok": True, "items": 0, "failures": [], "switched_off": True}
    tried_since = run_start(now)
    minimum = portfolio_digest_min_consent_version()
    try:
        records = await _read_records()
        candidates = sorted({r.get("user_id") for r in records
                             if isinstance(r, Mapping) and isinstance(r.get("user_id"), str)})
        tiers = await _read_tiers(candidates) if candidates else {}
        users, skipped = eligible_users(records, tiers, minimum)
        portfolios = await _read_portfolios(users) if users else []
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        logger.error("[portfolio_digest_schedule] could not read who gets a summary — no summary "
                     "written this attempt: %s: %s", type(e).__name__, e, exc_info=True)
        return {"ok": False, "items": 0,
                "failures": [f"reads: {type(e).__name__}: {e}"[:300]]}

    ceiling = int(settings.PORTFOLIO_DIGEST_SCHEDULE_MAX_BUILDS)
    planned, dropped = plan_builds(users, portfolios, ceiling,
                                   shuffle=tried_since.astimezone(ET).date().isoformat())
    if dropped:
        logger.warning(
            "[portfolio_digest_schedule] %d portfolio(s) past the per-run ceiling "
            "PORTFOLIO_DIGEST_SCHEDULE_MAX_BUILDS=%d are NOT written this run (first: %s) — their "
            "apps write them when opened; raise the ceiling if this is expected",
            len(dropped), ceiling, ", ".join(p for _, p in dropped[:10]),
        )
    if service is None:
        from app.services.portfolio_digest_service import get_portfolio_digest_service

        service = get_portfolio_digest_service()
    run = _RunContext(gate=asyncio.Semaphore(int(settings.PORTFOLIO_DIGEST_SCHEDULE_CONCURRENCY)),
                      kill=_KillSwitch(), tried_since=tried_since)
    outcomes = await asyncio.gather(
        *(_build_one(service, u, p, run) for u, p in planned), return_exceptions=True,
    )
    counts: Dict[str, int] = {}
    failures: List[str] = []
    for (user_id, pid), outcome in zip(planned, outcomes):
        if isinstance(outcome, BaseException):
            if isinstance(outcome, asyncio.CancelledError):
                raise outcome
            logger.error("[portfolio_digest_schedule] portfolio=%s user=%s: %s: %s", pid, user_id,
                         type(outcome).__name__, outcome)
            outcome = "error"
        counts[outcome] = counts.get(outcome, 0) + 1
        if outcome in RETRY_OUTCOMES:
            failures.append(f"{pid}: {outcome}")
        elif outcome not in CONTENT_OUTCOMES and outcome != SWITCHED_OFF:
            # A status the job never expects here (locked, consent_required, disabled, none):
            # logged loudly, not retried — retrying cannot change it.
            logger.error("[portfolio_digest_schedule] unexpected outcome %s portfolio=%s user=%s",
                         outcome, pid, user_id)
    ok = not failures
    logger.info(
        "[portfolio_digest_schedule] run %s: records=%d eligible_accounts=%d skipped=%s "
        "portfolios=%d planned=%d past_ceiling=%d already_tried=%d switched_off=%d opted_out=%d "
        "kill_switch_rereads=%d tried_since=%s outcomes=%s",
        "ok" if ok else "with failures", len(records), len(users), skipped, len(portfolios),
        len(planned), len(dropped), counts.get(ALREADY_TRIED, 0), counts.get(SWITCHED_OFF, 0),
        counts.get(OPTED_OUT, 0), run.kill.reads, tried_since.isoformat(), counts,
    )
    return {"ok": ok, "items": counts.get("ready", 0), "failures": failures[:20],
            "counts": counts, "skipped": skipped, "past_ceiling": len(dropped),
            "already_tried": counts.get(ALREADY_TRIED, 0)}


async def _bounded_run(run: Callable[[datetime], Awaitable[Dict[str, Any]]],
                       now: datetime) -> Dict[str, Any]:
    deadline = asyncio.timeout(RUN_BACKSTOP_SECONDS)
    try:
        async with deadline:
            return await run(now)
    except TimeoutError:
        if not deadline.expired():
            raise
        logger.error("[portfolio_digest_schedule] run still going after %d s — ended by the "
                     "backstop (summaries already started keep going and are saved; the next "
                     "wake retries the rest)", RUN_BACKSTOP_SECONDS, exc_info=True)
        return {"ok": False, "items": 0,
                "failures": [f"cancelled by the backstop after {RUN_BACKSTOP_SECONDS} s"]}


# ── One wake ──────────────────────────────────────────────────────────────────────────────


async def tick(now: datetime, *,
               run: Optional[Callable[[datetime], Awaitable[Dict[str, Any]]]] = None,
               counter: Optional[Dict[date, int]] = None) -> Optional[float]:
    """One wake. Returns seconds to sleep (to the next fixed slot), or None = until the next
    Saturday slot. `run` and `counter` stand in for the real ones in tests."""
    started = time.monotonic()
    if not switches_on():
        _log_once("off", logging.INFO,
                  "[portfolio_digest_schedule] PORTFOLIO_DIGEST_ENABLED / "
                  "PORTFOLIO_DIGEST_SCHEDULE_ENABLED off — the Saturday summary job idles "
                  "(apply migration 220 before switching it on)")
        return None
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError(f"portfolio digest schedule tick: now must be timezone-aware, got {now!r}")
    if not is_due(now):
        return None
    counter = _attempts if counter is None else counter
    today = now.astimezone(ET).date()
    if _attempts_left(counter, today) <= 0:
        return None

    from app.services.notification_jobs import claimed_scheduled_job, scheduled_job_state

    state = await asyncio.to_thread(scheduled_job_state, JOB_PORTFOLIO_DIGEST_WEEKLY)
    if state is None:
        logger.warning("[portfolio_digest_schedule] job state unreadable (is migration 220 "
                       "applied?) — skipping this wake (fail closed) until the next slot")
        return retry_wait(now)
    if not state.get("enabled", True):
        logger.info("[portfolio_digest_schedule] disabled by the operator kill switch "
                    "(notification_job_state.enabled) — skipping")
        return None
    if str(state.get("run_day") or "")[:10] == today.isoformat():
        return None

    run = run_scheduled_digests if run is None else run
    attempt = 0
    async with claimed_scheduled_job(JOB_PORTFOLIO_DIGEST_WEEKLY, timezone_name=TIMEZONE_NAME,
                                     stale_seconds=STALE_SECONDS) as claimed:
        if claimed is None:
            return retry_wait(now)        # another instance holds it (or it just finished)
        counter[today] = counter.get(today, 0) + 1
        attempt = counter[today]
        logger.info("[portfolio_digest_schedule] attempt %d/%d for %s", attempt,
                    MAX_ATTEMPTS_PER_DAY, today.isoformat())
        summary = await _bounded_run(run, now)
        ok = isinstance(summary, dict) and summary.get("ok") is True
        items = summary.get("items") if isinstance(summary, dict) else 0
        claimed.items = items if isinstance(items, int) and not isinstance(items, bool) and items >= 0 else 0
        claimed.success = ok
        if not ok:
            failures = summary.get("failures") if isinstance(summary, dict) else None
            claimed.error = ("; ".join(str(f) for f in failures)[:500]
                             if isinstance(failures, list) and failures else "no summary")
    if claimed.success:
        return None
    # The next fixed slot after the run ENDED (the wake's clock + the time it took).
    ended = now + timedelta(seconds=max(0.0, time.monotonic() - started))
    wait = None if attempt >= MAX_ATTEMPTS_PER_DAY else retry_wait(ended)
    if wait is None:
        logger.error("[portfolio_digest_schedule] attempt %d/%d for %s ended with failures and no "
                     "retry is left (the attempt cap, or no slot before %s ET) — the apps write "
                     "the missing summaries when opened. Last: %s", attempt, MAX_ATTEMPTS_PER_DAY,
                     today.isoformat(), RUN_WINDOW_END_ET.strftime("%H:%M"), claimed.error)
    return wait


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


async def run_portfolio_digest_schedule_loop() -> None:
    """Spawned from `main.lifespan`; cancelled at shutdown."""
    await asyncio.sleep(BOOT_DELAY_SECONDS)
    while True:
        wait: Optional[float] = None
        try:
            wait = await tick(_utc_now())
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — the loop must outlive one bad wake
            logger.error("[portfolio_digest_schedule] tick failed (%s: %s) — next try at the next "
                         "slot", type(e).__name__, e, exc_info=True)
            wait = retry_wait(_utc_now())
        now = _utc_now()
        await asyncio.sleep(wait if wait is not None else _sleep_until(next_run(now), now))


__all__ = [
    "TABLE", "JOB_PORTFOLIO_DIGEST_WEEKLY", "RUN_WEEKDAY", "RUN_TIME_ET", "RUN_WINDOW_END_ET",
    "RETRY_SECONDS", "MAX_ATTEMPTS_PER_DAY", "KILL_SWITCH_RECHECK_SECONDS", "ALREADY_TRIED",
    "CONTENT_OUTCOMES", "RETRY_OUTCOMES", "PortfolioDigestScheduleError", "record_on",
    "record_off", "is_due", "run_slots", "run_start", "retry_wait", "next_run", "switches_on",
    "eligible_users", "plan_builds", "run_scheduled_digests", "tick",
    "run_portfolio_digest_schedule_loop",
]
