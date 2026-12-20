"""Background loops for the Emerging Frontiers jobs (spawned from `main.lifespan`, Railway only).

* MONTHLY rotation — the first US trading day of each month at 18:30 ET (after the close,
  clear of the quarterly/weekly benchmark jobs that run on Sunday mornings UTC). A restart,
  a deploy or a failure inside the next 7 days catches up hourly. `run_month` is derived in
  ET from the anchor, never from `now()` in UTC (at 20:00 ET on the 31st it is already the
  1st in UTC).
* DAILY insights — every US trading day at 18:15 ET (performance vs the benchmark ETF and
  the "why it's moving" summary; `theme_insights_service`).

Exactly-once, three layers deep:
  1. the day-keyed, cross-instance `notification_job_state` claim (migration 147), in the ET
     day — no two replicas run the same job at once, and a success ends the day;
  2. for the rotation, the MONTH-level record in `theme_rotation_runs` (migration 174) — a
     day-keyed claim alone would run the rotation again on day 2 of the catch-up window;
  3. `enabled` on the ledger row is the no-deploy kill switch; `THEME_*_ENABLED` settings
     (default False until migration 174 is applied) gate the loops entirely.

A window that closes without a published rotation logs `theme rotation MISSED` at ERROR —
the lists stay as they were, and the app still says "Reviewed monthly", so it must be loud.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from app.config import settings
from app.utils.market_hours import ET, is_trading_day, last_completed_close

logger = logging.getLogger(__name__)

JOB_THEME_ROTATION_MONTHLY = "theme_rotation_monthly"
JOB_THEME_INSIGHTS_DAILY = "theme_insights_daily"

ROTATION_TIME_ET = dtime(18, 30)
INSIGHTS_TIME_ET = dtime(18, 15)
CATCHUP = timedelta(days=7)
RETRY_SECONDS = 3600
INSIGHTS_RETRY_SECONDS = 1800
MAX_IDLE_SLEEP_SECONDS = 6 * 3600        # re-read the enable flags at least this often
_ROTATION_STALE_SECONDS = 3 * 3600
_INSIGHTS_STALE_SECONDS = 3600
INSIGHTS_SAME_DAY_RETRIES = 2    # re-runs of failed or incomplete themes


# ── Schedule math (pure; tested) ──────────────────────────────────────────────────────

def first_trading_day(year: int, month: int) -> date:
    d = date(year, month, 1)
    for _ in range(15):
        if is_trading_day(d):
            return d
        d += timedelta(days=1)
    raise RuntimeError(f"no trading day in the first 15 days of {year}-{month:02d}")


def rotation_anchor(year: int, month: int) -> datetime:
    d = first_trading_day(year, month)
    return datetime.combine(d, ROTATION_TIME_ET, tzinfo=ET).astimezone(timezone.utc)


def rotation_window(now: datetime) -> Optional[Tuple[date, datetime]]:
    """(run_month, anchor) while `now` is inside this month's [anchor, anchor + 7 days)."""
    local = now.astimezone(ET)
    anchor = rotation_anchor(local.year, local.month)
    if anchor <= now < anchor + CATCHUP:
        return date(local.year, local.month, 1), anchor
    return None


def next_rotation_anchor(now: datetime) -> datetime:
    local = now.astimezone(ET)
    anchor = rotation_anchor(local.year, local.month)
    if anchor > now:
        return anchor
    year, month = (local.year + 1, 1) if local.month == 12 else (local.year, local.month + 1)
    return rotation_anchor(year, month)


def insights_due(now: datetime) -> bool:
    local = now.astimezone(ET)
    return is_trading_day(local.date()) and local.time() >= INSIGHTS_TIME_ET


def next_insights_run(now: datetime) -> datetime:
    """The next trading-day 18:15 ET strictly after `now`."""
    local = now.astimezone(ET)
    d = local.date()
    for _ in range(15):
        candidate = datetime.combine(d, INSIGHTS_TIME_ET, tzinfo=ET).astimezone(timezone.utc)
        if is_trading_day(d) and candidate > now:
            return candidate
        d += timedelta(days=1)
    raise RuntimeError(f"no trading day within 15 days of {local.date()}")


def _sleep_until(target: datetime, now: datetime) -> float:
    return max(60.0, min(MAX_IDLE_SLEEP_SECONDS, (target - now).total_seconds()))


# ── Monthly rotation ──────────────────────────────────────────────────────────────────

async def run_theme_rotation_loop() -> None:
    await asyncio.sleep(180)  # let the app finish booting
    missed_logged: Set[date] = set()
    while True:
        wait: Optional[float] = None
        try:
            wait = await _rotation_tick(datetime.now(timezone.utc), missed_logged)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("theme rotation loop: tick failed (%s: %s)", type(e).__name__, e,
                         exc_info=True)
            wait = RETRY_SECONDS
        now = datetime.now(timezone.utc)
        await asyncio.sleep(wait if wait is not None else _sleep_until(next_rotation_anchor(now), now))


async def _rotation_tick(now: datetime, missed_logged: Set[date]) -> Optional[float]:
    """One wake. Returns seconds to sleep, or None to sleep until the next anchor."""
    if not settings.THEME_ROTATION_ENABLED:
        return None
    from app.services.theme_rotation.service import get_theme_rotation_service

    service = get_theme_rotation_service()
    mode = "dry_run" if settings.THEME_ROTATION_DRY_RUN else "live"
    local = now.astimezone(ET)
    anchor = rotation_anchor(local.year, local.month)
    run_month = date(local.year, local.month, 1)

    if now >= anchor + CATCHUP:
        if run_month not in missed_logged and await service.month_done(run_month, mode) is False:
            missed_logged.add(run_month)
            # MISSED only when a run was actually ATTEMPTED and never completed. A month
            # with no run row at all means the job was switched on after this month's
            # window closed (a first deploy mid-month) — not a failure, so no ERROR.
            if await service.month_attempted(run_month, mode):
                logger.error("theme rotation MISSED %s (%s): the 7-day window closed without "
                             "a completed run — every theme keeps last month's list. See "
                             "theme_rotation_runs (status, error) for why.",
                             run_month.isoformat(), mode)
            else:
                logger.info("theme rotation: no %s run for %s (enabled after its window "
                            "closed); the next runs at %s", mode, run_month.isoformat(),
                            next_rotation_anchor(now).isoformat())
        return None
    if now < anchor:
        return None

    done = await service.month_done(run_month, mode)
    if done is None:
        logger.warning("theme rotation: run state unreadable — skipping this wake (fail closed)")
        return RETRY_SECONDS
    if done or await service.attempts_exhausted(run_month, mode):
        return None

    from app.services.notification_jobs import claimed_scheduled_job, scheduled_job_state

    state = await asyncio.to_thread(scheduled_job_state, JOB_THEME_ROTATION_MONTHLY)
    if state is not None and not state.get("enabled", True):
        logger.info("theme rotation: disabled by the operator kill switch — skipping")
        return None
    async with claimed_scheduled_job(JOB_THEME_ROTATION_MONTHLY, timezone_name="America/New_York",
                                     stale_seconds=_ROTATION_STALE_SECONDS) as run:
        if run is None:
            return RETRY_SECONDS      # another instance holds it, or it already ran today
        result = await service.run(run_month, mode)
        run.items = sum(len(p.after) for p in result.plans.values())
        run.success = result.status in ("published", "computed", "skipped")
    return RETRY_SECONDS


# ── Daily insights ────────────────────────────────────────────────────────────────────

async def run_theme_insights_loop() -> None:
    await asyncio.sleep(240)
    while True:
        wait: Optional[float] = None
        try:
            wait = await _insights_tick(datetime.now(timezone.utc))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("theme insights loop: tick failed (%s: %s)", type(e).__name__, e,
                         exc_info=True)
            wait = INSIGHTS_RETRY_SECONDS
        now = datetime.now(timezone.utc)
        if wait is None:
            wait = _sleep_until(next_insights_run(now), now)
            if insights_due(now):
                # The rotation publishes on these evenings and may leave a retry here.
                wait = min(wait, INSIGHTS_RETRY_SECONDS)
        await asyncio.sleep(wait)


# {session date: (retries used, slugs still to run again)} — this process's same-evening retry
# of themes a run left failed or incomplete (no benchmark close, an unconfirmed move). The day
# claim closes on a partial success (a whole re-run every 30 min would multiply the job's cost
# when a theme fails for good), so just those themes run again, a bounded number of times. Keyed
# by the session and not the ET day: a rotation that published at 23:50, or on a Saturday, can
# still have its refresh retried — until the next close makes it pointless.
_insights_retry: Dict[date, Tuple[int, List[str]]] = {}
# The last session this process ran itself, or looked up after a restart.
_insights_known: Set[date] = set()


def _session(now: datetime) -> date:
    return last_completed_close(now).astimezone(ET).date()


def _retryable(summary: object) -> List[str]:
    """Failed themes whose reason can clear the same evening. A theme with no stocks
    fails every day — retrying it only spends calls."""
    failed = (summary or {}).get("themes_failed") if isinstance(summary, dict) else None
    out: List[str] = []
    for f in failed or []:
        if isinstance(f, dict) and isinstance(f.get("slug"), str) \
                and "no_constituents" not in str(f.get("error") or ""):
            out.append(f["slug"])
    return out


def _retry_scope(summary: object) -> List[str]:
    """What to run again after a run: the failed themes that can recover, and the stored ones
    it reports incomplete."""
    incomplete = summary.get("themes_incomplete") if isinstance(summary, dict) else None
    return sorted({*_retryable(summary), *(s for s in incomplete or [] if isinstance(s, str))})


def _remember_retry(session: date, used: int, slugs: Iterable[str]) -> None:
    """Merge into whatever is already waiting; the count never goes back."""
    had_used, waiting = _insights_retry.get(session, (0, []))
    used, merged = max(used, had_used), sorted({*waiting, *slugs})
    if merged and used < INSIGHTS_SAME_DAY_RETRIES:
        _insights_retry[session] = (used, merged)


def queue_insights_retry(summary: object, ran: Sequence[str],
                         now: Optional[datetime] = None) -> None:
    """Give a run made OUTSIDE the loop (the refresh after a rotation) the same bounded retry.
    ``summary`` is None when that run raised: everything it ``ran`` is tried again."""
    slugs = list(ran) if summary is None else _retry_scope(summary)
    if slugs:
        logger.warning("theme insights: %s left to retry after the rotation", slugs)
        _remember_retry(_session(now or datetime.now(timezone.utc)), 0, slugs)


async def _restore_retry(session: date) -> None:
    """Once per process and session: the retry a restart lost, read back from the rows."""
    from app.services.notification_jobs import scheduled_job_state
    from app.services.theme_insights_service import get_theme_insights_service

    state = await asyncio.to_thread(scheduled_job_state, JOB_THEME_INSIGHTS_DAILY)
    if not state or not state.get("enabled", True) \
            or str(state.get("run_day") or "")[:10] != session.isoformat():
        return                    # unreadable, switched off, or another instance is still at it
    try:
        slugs = await get_theme_insights_service().incomplete_themes(session)
    except Exception as e:
        logger.warning("theme insights: could not check the stored rows of %s for a lost retry "
                       "(%s: %s) — asking again next wake", session, type(e).__name__, e)
        return
    _insights_known.add(session)
    if slugs:
        logger.warning("theme insights: %s incomplete for %s after a restart — retrying",
                       slugs, session)
        _remember_retry(session, 0, slugs)


async def _insights_tick(now: datetime) -> Optional[float]:
    if not settings.THEME_INSIGHTS_ENABLED:
        return None
    session = _session(now)
    for stale in [d for d in _insights_retry if d != session]:
        _insights_retry.pop(stale, None)
    _insights_known.intersection_update({session})
    if session in _insights_retry:
        return await _run_retry(now, session)
    if not insights_due(now):
        return None
    from app.services.notification_jobs import claimed_scheduled_job
    from app.services.theme_insights_service import get_theme_insights_service

    async with claimed_scheduled_job(JOB_THEME_INSIGHTS_DAILY, timezone_name="America/New_York",
                                     stale_seconds=_INSIGHTS_STALE_SECONDS) as run:
        if run is None:
            # Done for this ET day, held by another instance (which may still fail), or
            # disabled — ask again later; the claim answers cheaply until midnight ET.
            if session not in _insights_known:
                await _restore_retry(session)
            return INSIGHTS_RETRY_SECONDS
        summary = await get_theme_insights_service().run_daily(now)
        run.items = int((summary or {}).get("themes_ok", 0) or 0)
        run.success = True
    _insights_known.add(session)
    _remember_retry(session, 0, _retry_scope(summary))
    return INSIGHTS_RETRY_SECONDS if session in _insights_retry else None


async def _run_retry(now: datetime, session: date) -> Optional[float]:
    from app.services.theme_insights_service import get_theme_insights_service

    # Taken out first: a rotation may queue its own themes while this run is going.
    used, slugs = _insights_retry.pop(session)
    used += 1
    try:
        still = _retry_scope(await get_theme_insights_service().run_daily(now, slugs=slugs))
    except Exception as e:
        logger.warning("theme insights: retry of %s failed (%s: %s)", slugs, type(e).__name__, e)
        still = slugs
    _remember_retry(session, used, still)
    if session in _insights_retry:
        return INSIGHTS_RETRY_SECONDS
    if still:
        logger.warning("theme insights: %s still failing or incomplete after %d retries — they "
                       "keep the row they have", still, used)
    return None
