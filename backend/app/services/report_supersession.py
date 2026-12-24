"""
Stored report data that a NEWER reported quarter has superseded — the PAID report paths' check.

Why (2026-12-24): every report cache layer and the persona-neutral collection
(`ticker_data_cache`) go stale by the clock alone, at the next weekday 18:00 ET close. On a
release day a buyer paid 20 credits for a report built from data collected before the release,
while the app's own Financials tab showed the new quarter within minutes, and a deep-door "Run
Again" could hand back the same pre-release copy. The paid paths now treat stored data as
superseded when, and only when, there is POSITIVE evidence: the earnings service (the source the
collection froze its `earnings` from) now reports a quarter at least `MIN_NEWER_QUARTER_DAYS`
past the newest one the stored data holds.

Never because a date passed: FMP fills a release's actuals minutes to hours late (one of four
took over 2 h 20 min in the 2026-11-12 dry run), so "the earnings date is behind us" would
re-collect on every paid run until the feed caught up, and charge the same stale data each time.
Never from the statements either: they lag the announcement by days or weeks (they come from the
10-Q), and comparing them with the feed would supersede every collection of that window again and
again.

Who calls it (and who must not):
  * `ticker_data_cache.get_or_collect(..., paid=True)`, reached only through
    `TickerReportDataCollector.collect()`, i.e. the two report doors' paid runs;
  * `research_service._lookup_shared_cache`, the deep door's cross-user reuse (that buyer pays 20
    credits on a reuse too, so a miss costs them the same and gives them the new quarter).
The FREE paths keep their copy to the close, the rule already set for a DCF model bump (a miss
there charges the next opener 20 credits): `_free_report`, `get_cached_report`, the legacy report
cache, chat, the PDF and the pre-warmer never call this module
(tests/test_report_earnings_supersession.py pins that).

Everything here is fail-open and never raises: when the feed cannot be read in time, the build is
partial, or either side has no reported quarter, the stored data is used exactly as before.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from datetime import date, datetime, timezone
from typing import Any, Dict, Optional, Set, Tuple

logger = logging.getLogger(__name__)

# The internal report key holding the fiscal period end ("yyyy-MM-dd") of the newest quarter whose
# result the report's collection held, set by `assemble_report`. Internal like `_collected_at`:
# the response schema ignores it and chat drops every leading-underscore key. Absent on a report
# stored before 2026-12-24, and absent when the collection held no reported quarter; both mean
# "no check" (the report is reused as before).
NEWEST_REPORTED_KEY = "_newest_reported_quarter"

# How much newer the feed's newest reported quarter must be. Quarters are ~91 days apart, while the
# same quarter's period end moves a few days between sources (an estimate row vs an income row,
# 52/53-week calendars), so 45 days separates "a new quarter" from "the same quarter, re-dated".
MIN_NEWER_QUARTER_DAYS = 45

# The longest a paid run waits for the feed. On a release day the earnings service's Supabase row is
# stale by design, so this read may run its ~4-call FMP rebuild; past this bound the stored data is used
# and the rebuild finishes in the background (shielded, see `current_reported_quarter`).
PROBE_TIMEOUT_SECONDS = 5.0

# After a superseding re-collect of a ticker, the next one waits this long. A failed or partial one
# (an FMP outage on a release day) would otherwise re-run the ~20-call collection for every paid
# request. Per process, like every cooldown here.
REFRESH_COOLDOWN_SECONDS = 1800

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")

# Ticker -> (monotonic time, refreshed) of its last superseding re-collect. `refreshed` is True
# only when that attempt produced a complete collection AND its cache row was written.
_REFRESH_ATTEMPTS: Dict[str, Tuple[float, bool]] = {}

# The cooldown's clock: a module binding, so a test can move it without patching
# `time.monotonic`, which is also the event loop's clock.
_clock = time.monotonic

# `degraded` reasons that leave an earnings build's quarters as they are: a failed price leg only
# empties the price lookup (earnings_service), and the collector freezes such a build as complete
# (`ticker_report_data_collector._FROZEN_FINANCIALS_IGNORABLE["earnings"]`; the tests pin the two
# equal). Any other reason, or a list that cannot be read, is a partial build: no evidence.
_QUARTERS_INTACT_DESPITE = frozenset({"prices"})

# Strong references to the feed reads a timed-out probe left running (the event loop holds tasks
# weakly). Each removes itself when it finishes.
_PROBE_TASKS: Set["asyncio.Task"] = set()


def _field(obj: Any, name: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _finite(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def period_end(value: Any) -> Optional[date]:
    """A "yyyy-MM-dd" period end (anything after the tenth character ignored), else None."""
    if not isinstance(value, str) or not _DAY_RE.match(value):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def newest_reported_quarter(earnings: Any, *, today: Optional[date] = None) -> Optional[str]:
    """The fiscal period end ("yyyy-MM-dd") of the newest quarter `earnings` reports a result for.

    `earnings` is an `EarningsResponse` or its dumped dict. Reads `eps_quarters` and
    `revenue_quarters` alike: the newest `fiscal_date` among the rows whose `actual_value` is a
    finite number (a future quarter carries None). A period end after `today` (UTC) is a feed
    glitch and is skipped: no company reports before its quarter ends. None when nothing qualifies
    or the input is unreadable. Never raises.
    """
    try:
        limit = today or datetime.now(timezone.utc).date()
        best: Optional[date] = None
        for attr in ("eps_quarters", "revenue_quarters"):
            rows = _field(earnings, attr)
            if not isinstance(rows, (list, tuple)):
                continue
            for row in rows:
                if not _finite(_field(row, "actual_value")):
                    continue
                day = period_end(_field(row, "fiscal_date"))
                if day is None or day > limit:
                    continue
                if best is None or day > best:
                    best = day
        return best.isoformat() if best is not None else None
    except Exception as e:  # never let the check take a paid run down
        logger.warning(
            "[report-supersession-unknown] reading the reported quarters failed (%s: %s) — "
            "treated as none", type(e).__name__, e,
        )
        return None


def superseded_by(frozen: Any, current: Any) -> bool:
    """True when `current` is a quarter at least MIN_NEWER_QUARTER_DAYS after `frozen`.

    Both are "yyyy-MM-dd" strings. Anything unreadable on either side, an equal quarter, or a
    `current` OLDER than `frozen` (a row the feed dropped) is False: only positive evidence of a
    newer quarter supersedes."""
    old, new = period_end(frozen), period_end(current)
    return old is not None and new is not None and (new - old).days >= MIN_NEWER_QUARTER_DAYS


def _probe_done(task: "asyncio.Task") -> None:
    _PROBE_TASKS.discard(task)
    # A read the probe stopped waiting for may still fail later; read its error so asyncio does
    # not report it as never retrieved. The probe already logged the timeout, and the earnings
    # service logs its own failed legs.
    if not task.cancelled():
        task.exception()


async def current_reported_quarter(ticker: str, *, step: str) -> Optional[str]:
    """The newest reported quarter the earnings service shows for `ticker` NOW, or None when it
    cannot tell: the read failed, did not answer within PROBE_TIMEOUT_SECONDS, came back partial
    (`degraded` naming more than a failed price leg), or reports nothing. `step` names the caller
    in the logs.

    The ONE place the paid checks read the feed, so tests stub this function. The read is the
    same strict call the collection makes (`get_earnings_service().get_earnings(ticker)`), and it
    is SHIELDED: on a release day it may lead the earnings service's shared build, and a timeout
    here must never cancel that build, which would fail the Financials tab and chat waiting on it.
    Never raises."""
    try:
        # Function-local, from the SOURCE module: tests that stub the earnings service at
        # `app.services.earnings_service.get_earnings_service` stub this read too.
        from app.services.earnings_service import get_earnings_service

        task = asyncio.ensure_future(get_earnings_service().get_earnings(ticker))
        _PROBE_TASKS.add(task)
        task.add_done_callback(_probe_done)
        resp = await asyncio.wait_for(asyncio.shield(task), timeout=PROBE_TIMEOUT_SECONDS)
    except asyncio.CancelledError:
        # Re-raised when THIS run is being cancelled. A cancel of the read alone (nothing here
        # cancels it, but a shutdown can reach it first) says nothing about the feed.
        me = asyncio.current_task()
        if me is not None and me.cancelling():
            raise
        logger.warning(
            "[report-supersession-unknown] ticker=%s step=%s: the earnings read was cancelled "
            "— using the stored data", ticker, step,
        )
        return None
    except asyncio.TimeoutError:
        logger.warning(
            "[report-supersession-unknown] ticker=%s step=%s: the earnings feed did not answer "
            "within %.0f s — using the stored data", ticker, step, PROBE_TIMEOUT_SECONDS,
        )
        return None
    except Exception as e:
        logger.warning(
            "[report-supersession-unknown] ticker=%s step=%s: reading the earnings feed failed "
            "(%s: %s) — using the stored data", ticker, step, type(e).__name__, e,
        )
        return None
    degraded = _field(resp, "degraded")
    if degraded:
        reasons = [str(r) for r in degraded] if isinstance(degraded, (list, tuple)) else None
        if reasons is None or any(r not in _QUARTERS_INTACT_DESPITE for r in reasons):
            logger.warning(
                "[report-supersession-unknown] ticker=%s step=%s: the earnings build is partial "
                "(%s) — using the stored data", ticker, step,
                ", ".join(reasons) if reasons is not None else "?",
            )
            return None
    return newest_reported_quarter(resp)


# ── Superseding re-collects: the per-ticker cooldown ─────────────────


def _drop_expired(now: float) -> None:
    for key in [k for k, (at, _) in _REFRESH_ATTEMPTS.items()
                if now - at >= REFRESH_COOLDOWN_SECONDS]:
        del _REFRESH_ATTEMPTS[key]


def note_refresh_attempt(ticker: str, *, refreshed: bool) -> None:
    """Record a finished superseding re-collect of `ticker` (starts its cooldown)."""
    now = _clock()
    _drop_expired(now)
    _REFRESH_ATTEMPTS[ticker] = (now, refreshed is True)


def refresh_in_cooldown(ticker: str) -> bool:
    """A superseding re-collect of `ticker` finished less than REFRESH_COOLDOWN_SECONDS ago."""
    got = _REFRESH_ATTEMPTS.get(ticker)
    return got is not None and _clock() - got[0] < REFRESH_COOLDOWN_SECONDS


def refresh_failed_recently(ticker: str) -> bool:
    """`refresh_in_cooldown`, for an attempt that did NOT replace the stored collection (it
    failed, came back partial, or its row was not written): a fresh paid run would be built from
    the same stored collection, so the deep door reuses instead."""
    got = _REFRESH_ATTEMPTS.get(ticker)
    return (got is not None and got[1] is False
            and _clock() - got[0] < REFRESH_COOLDOWN_SECONDS)
