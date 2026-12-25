"""
Caydex API — FastAPI Backend
"""

from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
# Registered on the STARLETTE base class, not fastapi.HTTPException: fastapi's subclasses it,
# so this one handler covers both, including the 404/405 Starlette itself raises for an
# unmatched route.
from starlette.exceptions import HTTPException as StarletteHTTPException
import logging
import os
import re
import time
import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Mapping, Optional

from app.config import settings
from app.core.app_version_gate import AppVersionGateMiddleware, log_gate_at_startup
from app.database import check_supabase_health, close_health_client, get_supabase
from app.api.v1.api import api_router
from app.integrations.coingecko import close_coingecko_client
from app.integrations.finra_short_interest import close_finra_client
from app.integrations.fmp import close_fmp_client
from app.integrations.openai_compat import close_openai_compat_client
from app.integrations.anthropic_client import close_claude_client
from app.integrations.apple_id import close_apple_id_client
from app.integrations.openfda import close_openfda_client
from app.integrations.sec_edgar import close_sec_edgar_client
from app.integrations.telegram import close_telegram_client
from app.integrations.x_api import close_x_client
from app.integrations.bluesky import close_bluesky_client
from app.integrations.brave_search import close_brave_search_client
from app.integrations.upload_post import close_upload_post_client
from app.integrations.uspto import close_uspto_client
from app.log_redaction import (
    SecretRedactingFilter,
    install_uvicorn_log_redaction,
    scrub_sentry_event,
    scrub_sentry_transaction,
    sentry_pii_denylist,
)
from app.utils.supabase_async import sb_exec
from app.services.marketing import review_service, smart_link
from starlette.responses import Response as PlainResponse

logging.basicConfig(
    level=settings.LOG_LEVEL,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

# Redact API keys / tokens from EVERY log line before it reaches stdout (Railway
# logs) — e.g. FMP per-symbol warnings echo the request URL with apikey=. The Sentry
# side is scrubbed separately in _sentry_before_send below.
for _handler in logging.getLogger().handlers:
    _handler.addFilter(SecretRedactingFilter())
# ...and uvicorn's OWN loggers, which never reach those root handlers (`propagate: False`). The
# access log writes every request's full path WITH its query string — the Confirm-signup email's
# `GET /auth/confirm?token_hash=<hex>` included, a live single-use credential (BE-AUTH-01). The
# uvicorn CLI (Dockerfile CMD and Procfile alike) configures its logging BEFORE it imports this
# module, so the handlers exist here; the lifespan repeats the call for a server configured later.
install_uvicorn_log_redaction()

# ── Sentry flood cap ───────────────────────────────────────────────────────
# One upstream incident must not spend the month's error quota.
#
# On 2026-09-04 a single day of FMP 402s filed ~5,500 events (`quote` 2,292,
# `batch-quote` 1,016, `historical-chart/5min` 473, …) and the project has accepted
# NOTHING since — so the tracebacks prod emitted every hour for the next week were
# invisible, and the outage that silenced the alarm was the same one the alarm existed
# to report. A per-GROUP hourly ceiling keeps the first N of every distinct failure
# (which is all triage ever reads) and drops the repeats.
#
# Grouped on the coarse shape Sentry itself groups on — the exception type plus the
# logger and a digits-stripped message head — NOT on the full message, so a
# per-symbol storm ("… failed for AAPL", "… failed for MSFT") collapses into one
# bucket instead of minting 500 of them. The drop is announced ONCE per bucket per
# window in the Railway log, so suppression is never silent.
_SENTRY_GROUP_CAP = 20            # events per group per window
_SENTRY_CAP_WINDOW_SECONDS = 3600
_sentry_group_counts: dict = {}
_sentry_window_started: float = 0.0


#: Ticker-shaped tokens: a bare 1-6 letter symbol, optionally `^`-prefixed (indices) or
#: USD/USDT-suffixed (pairs). `\b` means SNAKE_CASE error codes are untouched (the `_` is a
#: word character, so `AUTH_REQUIRED` never matches), which is what keeps distinct failures
#: in distinct buckets while `… failed for AAPL` / `… for ^GSPC` / `… for SOLUSD` collapse
#: into the ONE failure they are.
_SENTRY_SYMBOLISH = re.compile(r"\^?\b[A-Z]{1,6}(?:USDT?)?\b")


def _sentry_crash_site(exc_value: dict) -> str:
    """`module:function` of the frame that raised — what Sentry itself groups on."""
    frames = ((exc_value.get("stacktrace") or {}).get("frames") or [])
    if not frames:
        return ""
    last = frames[-1] if isinstance(frames[-1], dict) else {}
    where = last.get("module") or last.get("filename") or ""
    return f"{where}:{last.get('function') or ''}"


def _sentry_group_key(event: dict) -> str:
    exc_values = ((event.get("exception") or {}).get("values") or [])
    last_exc = exc_values[-1] if exc_values and isinstance(exc_values[-1], dict) else {}
    exc_type = last_exc.get("type") or ""
    logger_name = event.get("logger") or ""
    # `(… or {})`, not `.get("logentry", {})`: an explicit `"logentry": None` would make
    # the chained `.get` raise INSIDE before_send.
    message = (event.get("logentry") or {}).get("message") or event.get("message") or ""
    if not isinstance(message, str):
        message = str(message)
    if not logger_name and not message:
        # THE UNHANDLED-EXCEPTION SHAPE. An event from `event_from_exception` — i.e. every
        # crash `FastApiIntegration` captures at the ASGI layer — carries only
        # `['exception', 'level']`: no logger, no logentry, no message. So the key
        # collapsed to "<ExcType>||" for ALL of them, and once one endpoint filed 20
        # ValueError 500s in an hour, the next previously-unseen ValueError anywhere in the
        # process was dropped unseen — with the "announced once per bucket" warning already
        # spent on the unrelated storm. That is the same invisible-traceback failure the cap
        # was written to prevent. The exception's own value plus the crashing frame (and the
        # route, as a last resort) are what discriminate here — and they are read ONLY in
        # this branch, so the logger path's bucketing is untouched.
        message = str(last_exc.get("value") or "")
        logger_name = _sentry_crash_site(last_exc) or (event.get("transaction") or "")
    head = _SENTRY_SYMBOLISH.sub("<SYM>", re.sub(r"[0-9]+", "#", message))[:80]
    return f"{exc_type}|{logger_name}|{head}"


def _sentry_group_is_flooding(event: dict) -> bool:
    """True when this group has already filed `_SENTRY_GROUP_CAP` events this window."""
    global _sentry_window_started
    now = time.monotonic()
    if now - _sentry_window_started >= _SENTRY_CAP_WINDOW_SECONDS:
        _sentry_window_started = now
        _sentry_group_counts.clear()
    key = _sentry_group_key(event)
    seen = _sentry_group_counts.get(key, 0) + 1
    _sentry_group_counts[key] = seen
    if seen <= _SENTRY_GROUP_CAP:
        return False
    if seen == _SENTRY_GROUP_CAP + 1:
        # Plain print-free, logger-based, and deliberately NOT logger.error: an error
        # here would itself become an event and re-enter this function.
        logging.getLogger(__name__).warning(
            "Sentry flood cap: group %r hit %d events this hour — further copies are "
            "dropped until the window rolls (the events are still in the Railway log)",
            key, _SENTRY_GROUP_CAP,
        )
    return True


# ── Error monitoring (Sentry) ──────────────────────────────────────────────
# Init ONLY when a DSN is present AND we're running in production. The DSN belongs
# in the Railway (prod) env, but the local backend/.env also carries it so the
# on-demand triage digest (scripts/error_digest.py) can authenticate. WITHOUT the
# ENVIRONMENT gate, the local dev server (env=development) — and pytest — would
# both ship their logger.error(...) to the PROD project, which is the source of the
# server=Hai-World / FMP-400 / permission-denied noise polluting the digest. Tests
# are ALSO covered by conftest.py forcing an empty DSN; this gate additionally
# silences the local dev server (ENVIRONMENT defaults to "development" in config.py;
# Railway sets it to "production"). When enabled: captures unhandled exceptions AND
# logger.error/exception (via LoggingIntegration) with full stacks; INFO logs become
# breadcrumbs. before_send tags the exception type / error_code so Sentry groups our
# known failure modes cleanly. Never ships user PII (send_default_pii=False) — this
# is a fintech backend.
if settings.SENTRY_DSN and settings.ENVIRONMENT == "production":
    import sentry_sdk
    from sentry_sdk.integrations.anthropic import AnthropicIntegration
    from sentry_sdk.integrations.fastapi import FastApiIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration
    from sentry_sdk.scrubber import EventScrubber

    def _sentry_before_send(event: dict, hint: dict) -> dict:
        exc_info = (hint or {}).get("exc_info")
        if exc_info and exc_info[1] is not None:
            exc = exc_info[1]
            tags = event.setdefault("tags", {})
            tags["exception_type"] = type(exc).__name__
            code = getattr(exc, "error_code", None) or getattr(exc, "code", None)
            if code:
                tags["error_code"] = str(code)
        if _sentry_group_is_flooding(event):
            return None
        # Scrub any API key / token that leaked into the message or exception value
        # (e.g. FMP's apikey= in a request URL) so it is NEVER stored in Sentry.
        return scrub_sentry_event(event)

    sentry_sdk.init(
        dsn=settings.SENTRY_DSN,
        environment=settings.ENVIRONMENT,
        release=settings.APP_VERSION,
        traces_sample_rate=settings.SENTRY_TRACES_SAMPLE_RATE,
        integrations=[
            FastApiIntegration(),
            LoggingIntegration(level=logging.INFO, event_level=logging.ERROR),
        ],
        before_send=_sentry_before_send,
        # Transactions skip before_send: their httpx spans carry full URLs (the Telegram bot
        # token is in the PATH) and `http.query` (FMP's apikey). Off while tracing is 0.
        before_send_transaction=scrub_sentry_transaction,
        send_default_pii=False,
        # Client-side belt under `scrub_sentry_event`: the SDK's own scrubber walks frame
        # locals, breadcrumb data and `extra` and blanks every denylisted KEY (`apikey`,
        # `token`, `password`, …) — `recursive=True` so a nested `params={'apikey': K}` in a
        # frame's vars is caught even if the value-based regex walk ever regresses.
        # `pii_denylist` adds the end user's address under OUR names (`client_ip`, GoTrue's
        # `Sb-Forwarded-For` header copied into the SDK's `_request` frame — TOKSEC-2). The
        # argument REPLACES the SDK's default PII list, so `sentry_pii_denylist()` starts from it.
        event_scrubber=EventScrubber(recursive=True, pii_denylist=sentry_pii_denylist()),
        # `send_default_pii=False` does NOT cover request bodies — it gates only cookies.
        # `StarletteRequestExtractor.extract_request_info` attaches the parsed JSON body to
        # every event unconditionally (integrations/starlette.py: `request_info["data"] =
        # json`), and the only thing that suppresses it is this option. Without it, a failed
        # sign-up — `auth.py` logs `logger.error(..., exc_info=True)`, which
        # LoggingIntegration turns into an event — shipped
        # `{"email": ..., "password": "<plaintext>"}` to Sentry. Same for the emailed
        # password-reset code. These events are logger-driven and the stack is what
        # diagnoses them, so the body was never adding diagnostic value.
        max_request_body_size="never",
        # The Anthropic SDK (the Claude second provider, 2026-10-30) is auto-instrumented once it
        # is importable: every Claude error the router HANDLES by falling back to Gemini became an
        # UNHANDLED Sentry event carrying the prompt in frame vars, and reached the triage digest
        # as a crash. The router's own CLAUDE_FALLBACK WARNING / CLAUDE_BREAKER ERROR lines are the
        # signal. Only this one integration — `auto_enabling_integrations=False` would also drop
        # the httpx/starlette ones in use.
        disabled_integrations=[AnthropicIntegration()],
    )
    logger.info("Sentry error monitoring enabled (environment=%s)", settings.ENVIRONMENT)


#: Background tasks that are SUPPOSED to finish. Everything else `_spawn` starts is a
#: `while True` loop whose normal return is a bug worth a WARNING; these run once by
#: design, and flagging them every boot is how a REAL loop death gets lost in the noise.
_ONE_SHOT_TASKS = frozenset({
    "run_whale_profile_pre_warmer", "marketing_telegram_webhook", "run_home_boot_warm",
})


#: The variables uvicorn takes its worker count from when its command has no `--workers`, in its own
#: order: its click CLI reads UVICORN_WORKERS (`auto_envvar_prefix="UVICORN"`; an empty value is
#: ignored) and passes it as an explicit count, which wins; `Config` reads WEB_CONCURRENCY only when no
#: count was given.
_WORKER_COUNT_VARIABLES = ("UVICORN_WORKERS", "WEB_CONCURRENCY")


def _web_concurrency_problem(environ: Mapping[str, str]) -> Optional[str]:
    """Why UVICORN_WORKERS and WEB_CONCURRENCY must stay unset (or 1) on the web service, or None when
    they do.

    uvicorn starts that many worker processes when its command has no `--workers`
    (tests/test_deploy_command_parity.py forbids the flag, not the variables): UVICORN_WORKERS when it
    is set and not blank, else WEB_CONCURRENCY (`_WORKER_COUNT_VARIABLES`) — the line names the one
    that decided. Every lifespan loop here runs UNCLAIMED in each worker, and the in-process state the
    marketing /go counter keeps — its per-address limiter, its per-campaign ceilings, its pending
    counts and the publisher's early-window clock — would split across them. Non-fatal (the boot goes
    on), like the universe file check: the ERROR line is what makes it visible."""
    name = next((n for n in _WORKER_COUNT_VARIABLES if (environ.get(n) or "").strip()), None)
    if name is None:
        return None
    raw = environ[name]
    try:
        workers = int(raw.strip())
    except ValueError:
        return (f"{name}={raw[:12]!r} is not a number — unset it on the Railway web service "
                f"(this app must run ONE uvicorn worker)")
    if workers <= 1:
        return None
    shown = str(workers)
    shown = shown if len(shown) <= 12 else shown[:12] + "…"   # a 400-digit typo stays one short line
    return (f"{name}={shown} asks uvicorn for more than one worker — every lifespan loop runs "
            f"unclaimed in each, and the /go counters, ceilings and publish clock split across them; "
            f"unset it on the Railway web service (this app must run ONE uvicorn worker)")


@dataclass
class _WarmGate:
    """The Home first-paint warm's hold on Railway's deploy gate (`/health/pdf`).

    `ready` is set once the boot warm finished, failed or ran out of time — ALWAYS, by
    `_run_home_boot_warm`. `deadline` (`time.monotonic()`) is checked by the route itself,
    so a warm task that dies or hangs still cannot hold a deploy past it.
    """

    ready: asyncio.Event
    deadline: float


#: Set by the lifespan (Railway only, and only when `HOME_BOOT_WARM_MAX_WAIT_SECONDS` > 0),
#: reset at teardown. None = no gate: `/health/pdf` answers as it always did (tests, local
#: dev, a disabled gate).
_HOME_WARM_GATE: Optional[_WarmGate] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _HOME_WARM_GATE
    # Again here (idempotent): a server that configured uvicorn's logging AFTER importing this
    # module (`uvicorn.run(app_object)`) replaced the handlers the import-time call filtered.
    install_uvicorn_log_redaction()
    logger.info(f"Starting {settings.APP_NAME} v{settings.APP_VERSION}")
    logger.info(f"Environment: {settings.ENVIRONMENT}")
    problem = _web_concurrency_problem(os.environ)
    if problem:
        logger.error("STARTUP: %s", problem)
    log_gate_at_startup()

    # The two FMP-derived universe files. They are read by four services plus three
    # scheduled jobs, and every one of those degrades to `[]` on a miss — so an absent file
    # renders as "no data for this industry" rather than as a failure. Checked once here so
    # a broken deploy says so in one obvious line at boot, instead of being discovered as an
    # empty Industry Benchmark card weeks later. Deliberately NOT fatal: most of the app
    # does not need them, and killing the container would turn a degraded feature into a
    # total outage.
    try:
        from app.services.universe_data import verify_universe_files_present

        await asyncio.to_thread(verify_universe_files_present)
    except Exception as exc:
        logger.error(
            "STARTUP: universe file check itself failed (%s: %s)", type(exc).__name__, exc,
        )

    healthy = await check_supabase_health()
    if healthy:
        logger.info("Supabase connection OK")
        # NOTE: this used to DELETE every `whale_profile_cache` row on startup, so that
        # a code change to the assembled profile shape took effect without a manual
        # force_refresh per whale. That goal is right; the blunt instrument was not — it
        # also fired on an OOM, a health-check flap or an instance rotation, leaving all
        # 56 whales Tier-2 cold for reasons unrelated to any deploy, and the first
        # visitor to each then paid a full rebuild.
        #
        # Invalidation now runs through `WHALE_PROFILE_SHAPE` in whale_service:
        # a cached row older than the floor is treated as a miss. Bump the floor when
        # the profile shape changes; every other restart keeps the cache warm.
    else:
        logger.warning("Supabase connection FAILED — check configuration")

    # Skip heavy background tasks in local dev — Railway handles them.
    # Local server is a lightweight dev mirror that reads from the same
    # Supabase caches that Railway populates.
    is_local_dev = settings.ENVIRONMENT == "development"
    # Declared before the branch so the shutdown block below can reference them
    # even when background tasks were skipped (local dev).
    insight_sweeper_task: Optional[asyncio.Task] = None
    # EVERY background task's handle lands here.
    #
    # Two reasons, both of which bit us. (1) `asyncio.create_task` keeps only a WEAK
    # reference, so a fire-and-forget task can be garbage-collected mid-execution — the
    # documented CPython caveat. (2) More importantly, the teardown below closes the shared
    # httpx clients (`close_fmp_client` / `close_coingecko_client`); nine of these loops used
    # to still be running at that point, so every Railway redeploy tore their HTTP client out
    # from under them mid-request. The research reconciliation job is the one that hurts —
    # it is the refund safety net for charged-but-undelivered reports.
    background_tasks: list[asyncio.Task] = []

    def _on_background_task_done(task: asyncio.Task) -> None:
        """Make a background loop's death LOUD.

        Every loop below is `while True` with an internal try/except, so the only way one
        exits is a raise OUTSIDE that guard — exactly the failure that killed price alerts:
        `run_price_alert_loop` read an undeclared setting before its `while True`, so it
        died with AttributeError ~30s after every boot. Nothing logged, nothing retried,
        and the feature was simply absent in production while the app kept serving.

        Without a done-callback the exception is retrieved by nobody and asyncio's
        "Task exception was never retrieved" warning only fires at GC, if at all.
        """
        if task.cancelled():  # shutdown path — expected, already logged below
            return
        exc = task.exception()
        if exc is not None:
            logger.error(
                "Background task %r DIED and will not restart (%s: %s)",
                task.get_name(), type(exc).__name__, exc, exc_info=exc,
            )
        elif task.get_name() in _ONE_SHOT_TASKS:
            # A deliberate one-shot. Announcing its normal return as a dead loop trained
            # everyone to ignore this WARNING — which is the one line that matters when a
            # real loop dies.
            logger.info("Background task %r completed (one-shot)", task.get_name())
        else:
            # A `while True` loop returning normally is also a bug, just a quiet one.
            logger.warning("Background task %r exited without an error", task.get_name())

    def _spawn(coro, name: str) -> asyncio.Task:
        task = asyncio.create_task(coro, name=name)
        task.add_done_callback(_on_background_task_done)
        background_tasks.append(task)
        return task

    # The notification loops are the one family that CAN be opted back in locally.
    # Everything else here is FMP/Gemini-heavy and belongs to Railway, but with the
    # blanket skip there was no way to exercise a notification sender on a laptop at
    # all — which made "does this notification actually fire?" unanswerable before
    # deploying it. Dry-run is forced below, but dry-run is NOT what makes this safe —
    # see `NOTIFICATION_JOBS_LOCALLY_DB_IS_NOT_PROD` in config.py: the pipeline runs three
    # CLAIMS against the Supabase in backend/.env before the APNs POST it replaces.
    run_notification_jobs = (not is_local_dev) or settings.RUN_NOTIFICATION_JOBS_LOCALLY

    if is_local_dev:
        logger.info("Local dev mode — skipping background tasks (Railway handles them)")
        if run_notification_jobs and not settings.NOTIFICATION_JOBS_LOCALLY_DB_IS_NOT_PROD:
            # REFUSED. `backend/.env` points at PRODUCTION, and `PUSH_DRY_RUN` only
            # replaces the APNs POST: `flush_deferred` still claims real users' due
            # quiet-hours rows and stamps them `dry_run` (terminal — Railway never
            # re-claims them, so those users never get the buzz); the senders take the
            # once-per-ET-day `claimed_job` and mark it done, so Railway's sender is
            # refused for that day; the price-alert loop deactivates every fired one-shot
            # rule before its dry-run push. A laptop started at 16:05 ET consumed the
            # day's earnings notifications for every production user, with nothing in
            # Railway's logs. The flag is an assertion about SUPABASE_URL, not a switch.
            logger.error(
                "RUN_NOTIFICATION_JOBS_LOCALLY is set but "
                "NOTIFICATION_JOBS_LOCALLY_DB_IS_NOT_PROD is not — REFUSING to start the "
                "notification loops: PUSH_DRY_RUN replaces only the APNs POST, and the "
                "loops would still claim production's deferred rows, daily sender jobs "
                "and one-shot price alerts. Point SUPABASE_URL at a non-production "
                "project and set NOTIFICATION_JOBS_LOCALLY_DB_IS_NOT_PROD=true."
            )
            run_notification_jobs = False
        if run_notification_jobs:
            # ⚠️ FORCE DRY RUN ON A LAPTOP unless it was deliberately turned off.
            #
            # The senders read PRODUCTION Supabase (that is what `backend/.env` points at),
            # so with `APNS_*` present in a local env this flag alone was enough to buzz
            # real users' phones from a developer machine. The docstring above said "pair
            # with PUSH_DRY_RUN=true" — advisory, and nothing enforced it. Opting back IN
            # now takes an explicit `PUSH_DRY_RUN=false`, which is a thing you can only do
            # on purpose.
            # `PUSH_DRY_RUN` is a bool whose DEFAULT is False, so `is not False` could
            # not tell "unset" from "explicitly false" — with the variable simply absent
            # (the normal laptop state) dry-run was NOT forced, contrary to the comment.
            # `model_fields_set` names the fields a source (env / .env) actually
            # provided; only an explicit `PUSH_DRY_RUN=false` opts back in.
            explicitly_off = (
                "PUSH_DRY_RUN" in settings.model_fields_set and settings.PUSH_DRY_RUN is False
            )
            if not explicitly_off:
                settings.PUSH_DRY_RUN = True
            logger.info(
                "RUN_NOTIFICATION_JOBS_LOCALLY is set — starting the notification "
                "loops locally (PUSH_DRY_RUN=%s)", settings.PUSH_DRY_RUN,
            )
    else:
        # A refused Claude key or used-up credits reaches the owner by Telegram, once per ET day
        # (llm_provider._alert_owner_once). Web process on Railway only: a script, a preview or
        # a laptop run that opens the breaker sends nothing.
        from app.services import llm_provider as _llm_provider

        _llm_provider.enable_account_alerts(True)

        # Home first-paint warm, FIRST so it starts at t=0: the movers close map plus every
        # shared Home section, built before the first user asks. While it runs (at most
        # HOME_BOOT_WARM_MAX_WAIT_SECONDS) `/health/pdf` answers 503 "warming", so Railway
        # keeps routing to the old deployment instead of handing the first Home request an
        # 8 s cold build. The warm runs even with the gate off (0); it only stops gating.
        boot_warm_max_wait = settings.HOME_BOOT_WARM_MAX_WAIT_SECONDS
        _HOME_WARM_GATE = (
            _WarmGate(ready=asyncio.Event(), deadline=time.monotonic() + boot_warm_max_wait)
            if boot_warm_max_wait > 0 else None
        )
        _spawn(_run_home_boot_warm(), "run_home_boot_warm")

        # Keep the previous-close table current. This is the denominator for every batch
        # day-change % in the app now that FMP's `quote` / `batch-quote` are unlicensed —
        # without it, prices render but every change % is blank.
        _spawn(_run_close_snapshot_loop(), "run_close_snapshot_loop")

        # Pre-warm the ApeWisdom social mentions cache at startup, then write the daily
        # `social_mentions_history` snapshot the 7-day counts are read from.
        _spawn(_run_social_snapshot_loop(), "run_social_snapshot_loop")

        # Start background news pre-warmer for popular watchlist tickers
        _spawn(_run_news_pre_warmer(), "run_news_pre_warmer")

        # Start background report pre-warmer: warms the persona-neutral
        # ticker_data_cache for top tickers so the first report after each close
        # (and any same-session burst) skips re-collecting it. Runs the full
        # persona-neutral collection (the FMP fan-out; no Gemini call since
        # Google Search grounding was retired, 2026-10-02).
        _spawn(_run_report_pre_warmer(), "run_report_pre_warmer")

        # Home dashboard warmer: every shared Home section (pulse, the screener universe,
        # scanners, themes, signals, Trillion) rebuilt AHEAD of its TTL, around the clock,
        # so no Home request — not even a lone open after hours — pays a cold build. Starts
        # once the boot warm above has opened the deploy gate. SCANNER_PREWARM_ENABLED.
        _spawn(_run_home_dashboard_warmer(), "run_home_dashboard_warmer")

        # Start background index pre-warmer: three symbols, keeping the index detail
        # screens off the cold path after a redeploy. See the docstring for the numbers.
        _spawn(_run_index_pre_warmer(), "run_index_pre_warmer")

        # NOTE: the old weekly sector-only benchmark job was RETIRED here.
        # Sector + industry medians are now computed together by the
        # industry-benchmark recompute chained into the quarterly batch
        # (`_run_industry_dossier_job`, base+90 min). Running both would let
        # two writers race on the industry='' sector-aggregate rows. Manual
        # refresh remains available via POST /api/v1/admin/refresh-industry-benchmarks.

        # Start background industry dossier recompute (weekly).
        # Replaces live FRED+Census calls per ticker report with a
        # pre-computed Supabase cache keyed on industry.
        _spawn(_run_industry_dossier_job(), "run_industry_dossier_job")

        # Start background TTM benchmark refresh (weekly). TTM is a CURRENT
        # snapshot (price ÷ trailing-12mo earnings → drifts daily for every
        # company), so it must refresh far more often than the quarterly fiscal
        # recompute. Upserts the period_type='ttm' rows in place (~3.5 min).
        _spawn(_run_ttm_benchmark_job(), "run_ttm_benchmark_job")

        # Daily σ (daily-return volatility) precompute. Feeds the Updates insight
        # gate's volatility-relative move trigger: the 5-min sweeper reads each
        # ticker's σ from ticker_volatility_cache instead of fetching 180 daily
        # closes per ticker per sweep. ~201 light FMP calls/day (~08:00 UTC).
        _spawn(_run_volatility_precompute_job(), "run_volatility_precompute_job")

        # Start background whale hydration jobs
        _spawn(_run_whale_hydration_job(), "run_whale_hydration_job")

        # Warm whale_profile_cache after boot. The startup wipe is gone (invalidation
        # now runs through WHALE_PROFILE_SHAPE), but a restart still empties the
        # in-process Tier-1 cache, and a schema-floor bump legitimately invalidates
        # Tier-2 for everyone at once. This makes either case invisible to users.
        _spawn(_run_whale_profile_pre_warmer(), "run_whale_profile_pre_warmer")

        # Refund safety net: reconcile research reports stranded in
        # pending/processing (killed worker) so charged-but-undelivered
        # reports get their credits back.
        _spawn(_run_research_reconciliation_job(), "run_research_reconciliation_job")

        # Entitlement safety net: expire subscriptions whose paid period ended so a
        # cancelled subscriber stops drawing the paid monthly credit allocation. Without
        # it, ONE lost EXPIRED/REFUND notification entitles an account forever, because
        # nothing else ever re-evaluates `users.tier`.
        _spawn(_run_subscription_expiry_sweep(), "run_subscription_expiry_sweep")

        # Updates-screen AI Insights sweeper. Re-evaluates every watchlisted
        # scope (plus the general market feed) on a 5-min price / 15-min news
        # cadence during market hours and regenerates a card only when a
        # materiality predicate trips. This is what keeps the read path free of
        # any Gemini call — see services/updates_insight_sweeper.py.
        #
        # Cancelled FIRST below, ahead of the others: it holds a cross-process claim row
        # per scope, and a clean cancel lets the current sweep unwind instead of leaving
        # claims to time out.
        from app.services.updates_insight_sweeper import run_insight_sweeper_loop
        insight_sweeper_task = _spawn(run_insight_sweeper_loop(), "insight_sweeper")

        # Pre-computes the day's Ask Cay AI suggestion-chip answers, so tapping a chip
        # replays a stored answer instead of paying a Gemini turn (migration 162).
        #
        # Its own loop rather than a step in the 2-hourly maintenance pass: the chip set is
        # rebuilt every 15 minutes and its hot-ticker slots follow the tape, so a two-hour
        # cadence would leave a freshly promoted chip cold for most of its life.
        _spawn(_run_starter_warm_loop(), "starter_warm")

        # News-tone chart: the 90-day sentiment backfill per watched ticker + its nightly
        # top-up (migration 181). Idles, logging once, until SENTIMENT_BACKFILL_ENABLED is
        # set — which waits on migration 181 and the calibration check (OWNER_TASKS §2).
        from app.services.news_sentiment_backfill_service import run_sentiment_backfill_loop
        _spawn(run_sentiment_backfill_loop(), "sentiment_backfill")

        # Emerging Frontiers: the monthly theme-stock rotation (first US trading day, 18:30 ET)
        # and the daily theme insights (18:15 ET). Both idle until THEME_ROTATION_ENABLED /
        # THEME_INSIGHTS_ENABLED are set, which waits on migration 174 — see
        # services/theme_rotation/scheduler.py for the claims that make each run exactly-once.
        from app.services.theme_rotation.scheduler import (
            run_theme_insights_loop,
            run_theme_rotation_loop,
        )
        _spawn(run_theme_rotation_loop(), "theme_rotation")
        _spawn(run_theme_insights_loop(), "theme_insights")

        # Trillion-Dollar Club Bets: daily membership + 13F builds (07:00 ET), the weekly
        # re-hash / new-filer probe / discovery (Monday 08:00 ET) and the stake finder's SEC
        # run (18:30 ET daily, migration 205). All idle until TRILLION_CLUB_JOBS_ENABLED is
        # set, which waits on migration 175 + its seed; the stake finder also needs
        # TRILLION_CLUB_STAKE_FINDER_ENABLED (and 205) — see services/trillion_club/scheduler.py
        # for the claims and the per-day attempt caps.
        from app.services.trillion_club.scheduler import (
            run_trillion_club_daily_loop,
            run_trillion_club_stake_finder_loop,
            run_trillion_club_weekly_loop,
        )
        _spawn(run_trillion_club_daily_loop(), "trillion_club_daily")
        _spawn(run_trillion_club_weekly_loop(), "trillion_club_weekly")
        _spawn(run_trillion_club_stake_finder_loop(), "trillion_club_stake_finder")

        # Wiser weekly engine: the Friday Feature Deep Dive — Thursday topic card, Friday
        # build + narration + owner review in Telegram, 23:00 ET publish (migration 204).
        # Idles, logging once, until LEARN_WEEKLY_ENABLED is set; every piece is dry-run
        # until LEARN_WEEKLY_DRY_RUN is turned off. See services/learn_weekly/scheduler.py.
        from app.services.learn_weekly.scheduler import run_learn_weekly_loop
        _spawn(run_learn_weekly_loop(), "learn_weekly")

        # Weekly portfolio summary, written every Saturday at 07:00 ET (retried 09:00 / 11:00)
        # for the accounts whose app reported Portfolio Insights on with the Cay AI permission
        # (migration 220). Idles, logging once, until PORTFOLIO_DIGEST_ENABLED and
        # PORTFOLIO_DIGEST_SCHEDULE_ENABLED are both on. See services/portfolio_digest_schedule.py.
        from app.services.portfolio_digest_schedule import run_portfolio_digest_schedule_loop
        _spawn(run_portfolio_digest_schedule_loop(), "portfolio_digest_schedule")

        # Marketing-engine publisher (design doc §12). The web process is the ONLY holder of
        # the social-posting secrets; the media worker is a separate cron service that never
        # gets them. Interval loop, gated per cycle on MARKETING_ENABLED (default False), so
        # it costs one sleeping task until the engine is deliberately switched on.
        from app.services.marketing.publisher_service import run_marketing_publisher_loop
        _spawn(run_marketing_publisher_loop(), "marketing_publisher")
        # `/go/{campaign}` counts in memory (no I/O on the request path); this flushes the
        # counts to `increment_marketing_link_hits` (migration 173) every minute and once more,
        # bounded, on shutdown.
        _spawn(smart_link.run_link_hit_flush_loop(), "marketing_link_hits_flush")
        # The Telegram review bot's webhook (design doc §12.9): a best-effort one-shot
        # `setWebhook` — idempotent, bounded, never blocks or fails the boot (a failure logs
        # WARNING and taps wait for the next restart). Only when all three MARKETING_TELEGRAM_*
        # settings are set; its sweep runs inside the publisher loop above.
        if review_service.is_configured():
            _spawn(review_service.register_webhook(), "marketing_telegram_webhook")

    # Outside the else: this family is opt-in-able locally (see `run_notification_jobs`).
    if run_notification_jobs:
        # Quiet-hours flush. Runs 24/7 — NOT gated on market hours, because a quiet
        # window ends on the USER's clock, not the market's.
        _spawn(_run_notification_dispatch_loop(), "notification_dispatch")
        # Daily senders (earnings after the close, smart money in the evening). Wakes
        # hourly; the once-per-ET-day schedule is enforced by the cross-instance claim.
        _spawn(_run_scheduled_notification_senders(), "notification_senders")
        # User-set price alerts. 60s cadence across the extended session (04:00-20:00 ET)
        # — a threshold crossed in pre-market is exactly what someone sets an alert for.
        # Separate from the Updates sweeper on purpose: that loop's universe is capped at
        # the top-200 watchlisted tickers, and an alerted ticker is frequently outside it.
        from app.services.price_alert_service import run_price_alert_loop
        _spawn(run_price_alert_loop(), "price_alerts")
        # Live earnings results (owner request 2026-10-29): every 60 s, the previous trading
        # day and today for everyone's watched tickers — FMP every 3 min in a release window
        # and every 15 min outside, the company's own 8-K on SEC in the release windows —
        # feeding the Tracking LIVE card and the live `earnings_live` / `earnings_result`
        # pushes. In this family because it CLAIMS `notification_events` rows, exactly like
        # the senders above.
        from app.services.earnings_live_service import run_earnings_live_loop
        _spawn(run_earnings_live_loop(), "earnings_live")

    yield

    # Drain the credit settlements first. uvicorn cancels in-flight requests at the
    # `--timeout-graceful-shutdown` deadline (30 s, Dockerfile CMD) and starts this block
    # WITHOUT waiting for them to unwind; their `finally`s then hand the refunds they owe to
    # detached worker-thread tasks (`credit_service.settle_detached` — a cancelled frame
    # cannot await) a few loop iterations later. The drain therefore keeps re-scanning until
    # nothing has run for a quiet window (it does not stop at an empty first look). Without
    # this wait the process exits with the refunds queued and they are lost. Bounded so a
    # hung Supabase cannot hold the shutdown past Railway's stop grace; anything still
    # running is logged by its ref for manual correction.
    try:
        from app.services.credit_service import drain_detached_settlements

        await drain_detached_settlements(timeout=10.0)
    except Exception as e:  # best effort: an undrained settlement is logged by ref
        logger.warning(
            "credit settlement drain failed at shutdown: %s: %s", type(e).__name__, e,
            exc_info=True,
        )

    # Stop the insight sweeper first — it releases claim rows on the way out.
    if insight_sweeper_task is not None:
        insight_sweeper_task.cancel()
        try:
            await insight_sweeper_task
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.warning(
                "Insight sweeper shutdown raised: %s: %s", type(e).__name__, e
            )

    # Then stop EVERY remaining background loop BEFORE closing the HTTP clients they use.
    # Skipping this is not cosmetic: `close_fmp_client()` below would otherwise pull the
    # shared httpx client out from under nine still-running loops on every redeploy.
    pending = [t for t in background_tasks if not t.done()]
    for task in pending:
        task.cancel()
    if pending:
        # `return_exceptions=True` so one loop that raises on cancel cannot prevent the
        # rest from being awaited — a hung shutdown is how Railway ends up SIGKILLing us
        # mid-write instead of letting the sweeps unwind.
        results = await asyncio.gather(*pending, return_exceptions=True)
        for task, result in zip(pending, results):
            if isinstance(result, Exception) and not isinstance(
                result, asyncio.CancelledError
            ):
                logger.warning(
                    "Background task %s raised on shutdown: %s: %s",
                    task.get_name(), type(result).__name__, result,
                )
        logger.info("Stopped %d background tasks", len(pending))

    # The Home warmer's builds are loose tasks (`refresh_due_sections` kicks them; they are
    # not in `background_tasks`), so they are cancelled here — after the warmer loop above
    # stopped kicking new ones and BEFORE `close_fmp_client()` below, which would otherwise
    # fail every request joined to one of them with closed-client errors. Bounded.
    try:
        from app.services.home_dashboard_service import HomeDashboardService

        await HomeDashboardService.shutdown_warm_tasks(timeout=2.0)
    except Exception as e:  # best effort: a stray build dies with the process anyway
        logger.warning(
            "Home warm shutdown failed: %s: %s", type(e).__name__, e, exc_info=True,
        )
    _HOME_WARM_GATE = None

    # Stale-while-revalidate rebuilds (`services/_stale_while_revalidate.py`) are loose tasks
    # held in that module's registry, not in `background_tasks`: cancel them here, BEFORE
    # `close_fmp_client()` below, or a rebuild still running fails its joiners with
    # closed-client errors (and could re-open the FMP client). Bounded.
    try:
        from app.services._stale_while_revalidate import shutdown_revalidations

        await shutdown_revalidations(timeout=2.0)
    except Exception as e:  # best effort: a stray rebuild dies with the process anyway
        logger.warning(
            "SWR rebuild shutdown failed: %s: %s", type(e).__name__, e, exc_info=True,
        )

    # Portfolio Insights look-through reads (`portfolio_lookthrough`) and the ETF
    # `fundamentals` builds they share with the ETF screen (`etf_service`) are loose tasks,
    # not in `background_tasks`: cancel them here, BEFORE `close_fmp_client()` below, or one
    # still running fails its joiners with closed-client errors. Reads first (they wait on
    # the builds). Bounded.
    try:
        from app.services.etf_service import shutdown_fundamentals_builds
        from app.services.portfolio_lookthrough import shutdown_fund_reads

        await shutdown_fund_reads(timeout=2.0)
        await shutdown_fundamentals_builds(timeout=2.0)
    except Exception as e:  # best effort: a stray read dies with the process anyway
        logger.warning(
            "Look-through / ETF fundamentals shutdown failed: %s: %s",
            type(e).__name__, e, exc_info=True,
        )

    # The Assets feed's reads left running at its time budget (`_shared_reads`: sparkline,
    # extended-hours, insider and whale-row reads, and alert sections detached at the
    # deadline) are loose tasks too: cancel them BEFORE `close_fmp_client()` below. Bounded.
    try:
        from app.services._shared_reads import shutdown_shared_reads

        await shutdown_shared_reads(timeout=2.0)
    except Exception as e:  # best effort: a stray read dies with the process anyway
        logger.warning(
            "Tracking feed shared-read shutdown failed: %s: %s",
            type(e).__name__, e, exc_info=True,
        )

    # Weekly AI portfolio digest generations (`portfolio_digest_service`) run as one loose
    # Task per (user, portfolio, week, holdings hash), not in `background_tasks`: cancel them
    # here, before the FMP and Gemini clients close below. Bounded.
    try:
        from app.services.portfolio_digest_service import shutdown_digest_generations

        await shutdown_digest_generations(5.0)
    except Exception as e:  # best effort: an unfinished digest is never cached or counted
        logger.warning(
            "Portfolio digest shutdown failed: %s: %s", type(e).__name__, e, exc_info=True,
        )

    # Marketing script generations are spawned per request (kick-and-poll), not by `_spawn`,
    # so they are not in `background_tasks`. Cancel them here: each hands its run back
    # (`status=selected`) so the next container takes it at once instead of waiting out the
    # lease. Bounded — a hung write must not hold up the rest of the shutdown.
    try:
        from app.services.marketing.script_service import get_marketing_script_service

        await get_marketing_script_service().shutdown(timeout=5.0)
    except Exception as e:  # best effort: the lease expiry is the backstop
        logger.warning("marketing script shutdown failed: %s: %s", type(e).__name__, e)

    # A SECOND credit drain, last before the clients close (review F1, 2026-10-12): the steps
    # above cancelled the background loops, the Home warm builds and the marketing generations,
    # and any of them — or a request frame still unwinding uvicorn's cancel — may have handed
    # a refund to a detached task after the first drain returned. Nothing else would wait for
    # it before `asyncio.run` cancels it. Shorter bound: the first drain took the long wait.
    try:
        from app.services.credit_service import drain_detached_settlements

        await drain_detached_settlements(timeout=5.0)
    except Exception as e:  # best effort: an undrained settlement is logged by ref
        logger.warning(
            "second credit settlement drain failed at shutdown: %s: %s",
            type(e).__name__, e, exc_info=True,
        )

    # Close persistent HTTP clients.
    #
    # Every integration holding a module-level `httpx.AsyncClient` must appear here. openfda
    # and uspto shipped finished, docstring'd `close_*_client()` hooks that were never imported
    # by anything — the tear-down existed and simply was not wired — and FINRA's two clients
    # had no hook at all. `tests/test_integration_client_teardown.py` fails the build if a new
    # integration adds a persistent client without joining this list.
    await close_fmp_client()
    await close_coingecko_client()
    await close_openfda_client()
    await close_uspto_client()
    await close_sec_edgar_client()
    await close_finra_client()
    await close_openai_compat_client()
    await close_claude_client()
    await close_telegram_client()
    await close_x_client()
    await close_bluesky_client()
    await close_brave_search_client()
    await close_upload_post_client()
    await close_apple_id_client()
    await close_health_client()
    logger.info("Shutting down")


_SOCIAL_SNAPSHOT_INTERVAL_SECONDS = 3600


async def _social_snapshot_once(last_done):
    """Write today's `social_mentions_history` snapshot unless this process already did.

    Returns the date now recorded as done — unchanged when the day is NOT complete, so the
    next hourly tick retries. The upsert is idempotent on (ticker, snapshot_date, source),
    so a duplicate run is harmless, and the rows that did land are kept either way.

    Three things leave the day open, each of which used to mark it done:
      * nothing stored (ApeWisdom cache still cold, every upsert failed);
      * a PARTIAL write — `snapshot_all` reports `(stored, expected)` because a chunk lost
        to a Supabase 520 ("500/974") silently cost 474 tickers that day's row for a week
        of 7-day sums;
      * a PARTIAL CACHE — `is_cache_populated()` is False when a filter has never landed
        (boot at 23:50 UTC, all-stocks page 1 answers 429, all-crypto lands): the boot
        snapshot wrote ~100 crypto rows, returned > 0, and every stock lost the day. The
        rows are still written (a permanently dead filter must not starve the table), only
        the "done" stamp is withheld. Read BEFORE the write so a refresh landing mid-write
        can only make us retry, never skip.
    """
    from datetime import date as _date

    today = _date.today()
    if last_done == today:
        return last_done
    from app.integrations.apewisdom import is_cache_populated
    from app.services.social_mentions_service import get_social_mentions_service

    complete_cache = is_cache_populated()
    stored, expected = await get_social_mentions_service().snapshot_all()
    if stored <= 0:
        logger.warning(
            "Social mentions snapshot for %s stored 0 tickers — retrying next tick", today
        )
        return last_done
    if stored < expected:
        logger.warning(
            "Social mentions snapshot for %s stored %d/%d tickers — PARTIAL, retrying "
            "next tick", today, stored, expected,
        )
        return last_done
    if not complete_cache:
        logger.warning(
            "Social mentions snapshot for %s stored %d tickers from a PARTIAL ApeWisdom "
            "cache (a filter has not landed yet) — day left open, retrying next tick",
            today, stored,
        )
        return last_done
    logger.info("Social mentions snapshot for %s stored %d tickers", today, stored)
    return today


async def _run_social_snapshot_loop():
    """Pre-warm the ApeWisdom cache at startup, then snapshot it to Supabase once a day.

    `SocialMentionsService.snapshot_all` — the ONLY writer of `social_mentions_history`,
    whose docstring said "called by scheduled task" — had no caller at all until
    2026-09-11: the table stayed empty, `get_mentions_7d` answered (0, 0) for every
    ticker, and the 7-day social counts on the Analysis tab were fabricated zeros (on top
    of the missing service_role grant migration 169 fixes). This loop is that scheduled
    task: hourly tick, one snapshot per UTC day, retried within the day on failure.
    """
    await asyncio.sleep(5)  # let app start
    try:
        from app.integrations.apewisdom import refresh_cache
        cache = await refresh_cache()
        logger.info(f"ApeWisdom cache pre-warmed: {len(cache)} tickers")
    except Exception as e:
        logger.warning(f"ApeWisdom pre-warm failed: {e}")

    last_done = None
    while True:
        try:
            # A half-landed cache (one filter 429'd) is retried HERE, not left to request
            # traffic: readers only kick a background refresh, and the partial stamp is
            # fresh for `_PARTIAL_RETRY_SECONDS`, so with no traffic the failed filter
            # would otherwise wait for the next hourly tick to even start — and that tick
            # would snapshot the stale cache first. This task has no `wait_for` around it,
            # so awaiting the full fetch (≥30 s) is fine.
            from app.integrations.apewisdom import is_cache_populated, refresh_cache
            if not is_cache_populated():
                try:
                    await refresh_cache()
                except Exception as e:
                    logger.warning(
                        "ApeWisdom refresh before snapshot failed: %s: %s",
                        type(e).__name__, e,
                    )
            last_done = await _social_snapshot_once(last_done)
        except Exception as e:
            logger.error(
                "Social mentions snapshot failed: %s: %s", type(e).__name__, e, exc_info=True
            )
        await asyncio.sleep(_SOCIAL_SNAPSHOT_INTERVAL_SECONDS)


async def _run_news_pre_warmer():
    """Background task: pre-warm news cache, then run the retention sweeps.

    ⚠️ EVERY STEP GETS ITS OWN `try`, and that is the whole point of the shape.
    All five retention sweeps used to sit inside ONE try, AFTER two FMP-backed calls.
    So an FMP outage — the single most likely failure in this loop — aborted the cycle
    before any DELETE ran, and the only evidence was a log line reading "News pre-warmer
    failed". `notification_events`, `analytics_events`, `chat_usage_budget`,
    `guest_report_budget` and `push_send_log` then grow unbounded with no
    retention-shaped symptom anywhere. A cache pre-warm and a retention DELETE have
    nothing to do with each other and must not share a failure.
    """
    # Delay initial run to let the app fully start
    await asyncio.sleep(30)

    async def _step(label: str, run) -> None:
        try:
            await run()
        except Exception as e:
            logger.error("%s failed: %s", label, e, exc_info=True)

    while True:
        async def _news():
            from app.services.news_cache_service import get_news_cache_service

            service = get_news_cache_service()
            await service.pre_warm_popular_tickers(top_n=20)
            await service.cleanup_expired_cache()

        await _step("News pre-warmer", _news)

        # Retention sweep for chat_usage_budget. Migration 096 documented this
        # sweep and indexed for it, but it was never implemented, so the table
        # accumulated one row per user per active day indefinitely. Piggy-backed
        # on this 2-hourly loop rather than adding another task: it is a cheap
        # single DELETE and does not need its own cadence.
        async def _chat_budget():
            from app.services.chat_budget_service import get_chat_budget_service

            await asyncio.to_thread(get_chat_budget_service().cleanup_old_budget_rows)

        await _step("chat_usage_budget sweep", _chat_budget)

        # Retention sweep for chat_starter_answers (migration 162). ONE ET day: a
        # pre-computed answer to "Why is X down 22% today?" is not merely stale the next
        # morning, it is wrong. Piggy-backed here for the same reason as the sweep above —
        # a cheap single DELETE that needs no cadence of its own.
        async def _starter_answers():
            from app.services.chat_starter_warm_service import sweep_expired

            await asyncio.to_thread(sweep_expired)

        await _step("chat_starter_answers sweep", _starter_answers)

        # Same for guest_report_budget (migration 106) — one row per INSTALL per
        # month, and installs are never cleaned up otherwise, so without this the
        # table grows without bound as installs churn.
        async def _guest_budget():
            from app.services.guest_report_budget_service import (
                get_guest_report_budget_service,
            )

            await asyncio.to_thread(get_guest_report_budget_service().sweep_expired)

        await _step("guest_report_budget sweep", _guest_budget)

        # And analytics_events (migration 107) — the highest-volume of the three.
        # These are aggregate inputs, not a system of record, so they age out.
        async def _analytics():
            from app.services.analytics_service import get_analytics_service

            await asyncio.to_thread(get_analytics_service().sweep_expired)

        await _step("analytics_events sweep", _analytics)

        # And search_pick_daily (migration 179) — the anonymous counters behind the
        # "Trending searches" chips. Only the last 7 days are ever read; 14 are kept so a
        # late reader or an investigation still has the window. One DELETE, no cadence of
        # its own.
        async def _search_picks():
            from app.services.search_trending_service import get_search_trending_service

            await asyncio.to_thread(get_search_trending_service().sweep_expired)

        await _step("search_pick_daily sweep", _search_picks)

        # And news_sentiment_log (migration 180) — the label history behind the Updates
        # news-sentiment timeline. The longest window read is 90 days; 120 are kept. One
        # DELETE, no cadence of its own.
        async def _sentiment_log():
            from app.services.news_sentiment_trend_service import (
                get_news_sentiment_trend_service,
            )

            await asyncio.to_thread(get_news_sentiment_trend_service().sweep_expired)

        await _step("news_sentiment_log sweep", _sentiment_log)

        # And notification_events + push_send_log (migrations 119 / 109) — the inbox,
        # dedup ledger and cap ledger. This is the one whose growth is invisible until
        # the inbox query slows down.
        async def _push():
            from app.services.push_dispatch_service import get_push_dispatch_service

            await asyncio.to_thread(get_push_dispatch_service().sweep_expired)

        await _step("notification retention sweep", _push)

        # Re-run every 2 hours
        await asyncio.sleep(7200)


async def _run_close_snapshot_loop():
    """Background task: keep `market_close_snapshot` current.

    This is the denominator for every BATCH day-change % in the app. FMP's package
    enforcement (2026-09-03) took away `quote` / `batch-quote`, and the entitled
    `company-screener` that replaced them for breadth carries a live price but NO change
    field — so without this table, Home tiles, the watchlist, Updates pills and the widget
    can show a price but not a day move.

    Fed by `/stable/batch-eod`, which returns the whole market's official close for one
    session in a single call: 65,690 rows / 11.7 MB / ~10 s, measured. Far too heavy for a
    request path, and it only changes once per session — hence a daily job.

    Runs hourly rather than once a day on purpose. A single fixed daily tick is one
    Railway redeploy away from being missed entirely, and the symptom would be silent:
    prices keep rendering and only the change % goes blank. `refresh_close_snapshot` is
    an idempotent upsert keyed on symbol, so re-running it inside the same session simply
    rewrites identical rows.
    """
    from app.services.price_service import price_source

    # Stagger past the startup burst — this is the heaviest single upstream call in the
    # app and must not compete with the pre-warmers for the first seconds of a deploy.
    await asyncio.sleep(90)

    while True:
        try:
            written = await price_source().refresh_close_snapshot()

            # Rebuild the movers close map straight after the ingest and swap it in. It is
            # a ~74-page Supabase sweep (PostgREST caps a response at 1,000 rows however
            # wide a `range` you ask for) behind Home's Top Movers, Heavy Traffic and every
            # sector strip. The ingest no longer drops the live map, so readers keep the
            # old one until this build replaces it; `after_write` makes sure the map comes
            # from a build that started AFTER the rows above were written.
            try:
                from app.services.market_movers_service import get_market_movers_service

                await get_market_movers_service().refresh_closes(after_write=True)
            except Exception as e:
                # Best-effort: the previous map stays in service (readers treat a row
                # from too old a session as "change unknown", never a wrong number).
                # Logged rather than swallowed so a persistent failure is visible.
                logger.warning(
                    "Movers close-map refresh failed (%s: %s) — the previous map stays "
                    "in service", type(e).__name__, e,
                )

            # Held symbols FMP stopped pricing (a move, delisting or rename): read-only,
            # once per new session, an ERROR for the owner. Best-effort like the rebuild.
            try:
                from app.services.unpriced_holdings_service import report_unpriced_holdings

                await report_unpriced_holdings()
            except Exception as e:
                logger.warning(
                    "Unpriced-holdings report failed (%s: %s)", type(e).__name__, e,
                    exc_info=True,
                )

            if written == 0:
                # Expected on a market holiday (batch-eod has no rows for a non-session
                # date) — the previous snapshot stays valid, because the last real close
                # IS still the previous session's. Logged at warning so a persistent zero,
                # which would mean stale change %, is visible rather than silent.
                logger.warning("Close snapshot cycle wrote 0 rows")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(
                "Close snapshot cycle failed (%s: %s)",
                type(e).__name__, e, exc_info=True,
            )
        await asyncio.sleep(3600)


#: The pause before the next flush when the last one claimed a full batch and settled rows:
#: more are due now, so it is a yield, not the interval (`_run_notification_dispatch_loop`).
_FLUSH_DRAIN_PAUSE_SECONDS = 1.0


def _flush_left_rows_due(stats: Any) -> bool:
    """Did a flush claim a full batch and settle at least one row of it? Then more rows are due
    now. A batch put back whole (every row held again, or retried after an error) settled
    nothing: taken again at once, an error that keeps failing would spend its tries in
    seconds, so it waits the interval as before."""
    if not isinstance(stats, Mapping):
        return False
    claimed, requeued = stats.get("claimed"), stats.get("requeued") or 0
    if not isinstance(claimed, int) or not isinstance(requeued, int):
        return False
    return claimed >= settings.NOTIFICATION_DISPATCH_BATCH and claimed > requeued


async def _run_notification_dispatch_loop():
    """Background task: deliver notifications parked by quiet hours.

    Quiet hours DEFER a notification rather than dropping it — the ledger row is
    written immediately (so the in-app inbox has it) and only the buzz waits. Something
    has to wake those rows up, and it cannot be the Updates insight sweeper: that loop
    is gated on `is_market_active()`, and a European user's 07:00 quiet-end is 01:00 ET,
    when the sweeper is asleep. A user in Asia would never receive a deferred alert at
    all. So this runs 24/7, deliberately, and is the only loop here that does.

    Cheap when idle: one RPC per cycle that returns zero rows on the overwhelming
    majority of ticks. Cross-instance safe — `claim_due_notifications` (migration 119)
    uses FOR UPDATE SKIP LOCKED, so two instances never hand out the same row.

    A flush that claimed a full batch and settled rows is followed at once
    (`_flush_left_rows_due`). The night hold of `earnings_result` / `earnings_live` wakes
    every default-settings user of a time zone at its 07:00, all due at once, and one
    batch of `NOTIFICATION_DISPATCH_BATCH` a minute (about 75 rows a minute with the work
    each takes) turned 07:00 into 08:00 for the last of a few thousand rows.
    """
    from app.services.push_dispatch_service import get_push_dispatch_service

    # Stagger past the startup burst so this is not competing with the pre-warmers for
    # the event loop on the first seconds of a deploy.
    await asyncio.sleep(45)

    interval = max(settings.NOTIFICATION_DISPATCH_INTERVAL_SECONDS, 10)
    while True:
        stats: Any = None
        try:
            stats = await get_push_dispatch_service().flush_deferred()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # Never let one bad cycle kill the loop — a dead dispatcher means every
            # deferred notification silently expires unsent, which looks exactly like
            # "push is broken" and has no other symptom.
            logger.error(
                "Notification dispatch cycle failed (%s: %s)",
                type(e).__name__, e, exc_info=True,
            )
        if _flush_left_rows_due(stats):
            await asyncio.sleep(_FLUSH_DRAIN_PAUSE_SECONDS)
            continue
        await asyncio.sleep(interval)


async def _run_scheduled_notification_senders():
    """Background task: the daily notification senders (earnings, smart money).

    ONE loop for both, waking hourly. The hourly cadence is not the schedule — the
    schedule is enforced by `claim_notification_job`, which grants a job at most once per
    ET trading day. Waking often just means a job that was missed (deploy, crash, an
    instance rotating out) is picked up within the hour instead of being lost until
    tomorrow, and a claim that is refused costs one cheap RPC.

    Each sender is invoked past its own ET hour: earnings after the close (16:00), smart
    money in the evening (18:00) once Form 4s have landed. Guarding on the hour here as
    well as in the claim keeps a restart at 06:00 from spending 200 FMP calls on a day's
    Form 4s that do not exist yet.
    """
    from app.services.notification_senders.earnings_sender import (
        run_earnings_notifications,
    )
    from app.services.notification_senders.smart_money_sender import (
        run_smart_money_notifications,
    )
    from app.services.notification_senders.profile_match_sender import (
        run_profile_match_notifications,
    )
    # `datetime` is not a module-level import in this file (every other loop imports it
    # locally), so it must be imported here or the first wake raises NameError — an
    # error a plain `from app.main import app` import check would never surface.
    from datetime import datetime as _dt

    from app.utils.market_hours import ET as _ET

    # Stagger past both the startup burst and the dispatch loop.
    await asyncio.sleep(90)

    senders = (
        ("earnings", settings.EARNINGS_NOTIFY_HOUR_ET, run_earnings_notifications),
        ("smart_money", settings.SMART_MONEY_NOTIFY_HOUR_ET, run_smart_money_notifications),
        # LAST, and deliberately an hour later: it reads the same signals the smart-money
        # pass does, and a reader who follows a ticker AND its topic should get the
        # specific alert first — the per-category caps then keep the derived one from
        # piling on top.
        ("profile_match", settings.PROFILE_MATCH_NOTIFY_HOUR_ET, run_profile_match_notifications),
    )

    while True:
        hour_et = _dt.now(_ET).hour
        for name, after_hour, run_sender in senders:
            if hour_et < after_hour:
                continue
            try:
                await run_sender()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # The claim is released by `claimed_job`'s shielded finally with
                # success=False, so the day is RETRIED on the next wake rather than
                # silently skipped. Log loudly: a sender that quietly stops is
                # indistinguishable from "nothing happened today".
                logger.error(
                    "Notification sender %s failed (%s: %s) — will retry next hour",
                    name, type(e).__name__, e, exc_info=True,
                )
        await asyncio.sleep(3600)


def _without_confirmed_delistings(tickers: List[str], what: str) -> List[str]:
    """`tickers` minus every CONFIRMED delisting `listing_status_service.peek_delisted` holds
    (sync, in memory: no FMP call to decide; a delisting nothing has confirmed yet is warmed,
    exactly as before). Order kept. Logs the skipped symbols at INFO."""
    from app.services.listing_status_service import peek_delisted

    kept: List[str] = []
    skipped: List[str] = []
    for t in tickers:
        (skipped if peek_delisted(t) is not None else kept).append(t)
    if skipped:
        logger.info(
            "%s: skipping %d confirmed delisting(s) %s — no new report can be generated for them",
            what, len(skipped), ", ".join(skipped[:10]),
        )
    return kept


async def _without_delistings(tickers: List[str], what: str) -> List[str]:
    """`tickers` minus every CONFIRMED delisting, decided the way the on-view pre-warm decides
    (`stocks._warm_unless_delisted`), so a delisted top-watchlist ticker nothing on screen
    confirmed in the last 6 h is not sent to a ~20-call warm.

    Two passes, cheapest first: `_without_confirmed_delistings` (memory, no I/O), then ONE
    bounded `get_delisted_for_symbols` call for the rest — free for every ticker that traded
    in the latest session, one memoised quote read for a ticker that did not. Anything it
    cannot decide within `PAID_DOOR_WAIT` (a cold registry right after boot included) is
    warmed, exactly as before (fail open). Order kept. Never raises."""
    from app.services.listing_status_service import PAID_DOOR_WAIT, get_delisted_for_symbols

    kept = _without_confirmed_delistings(tickers, what)
    if not kept:
        return kept
    try:
        found = await get_delisted_for_symbols(
            kept, wait=PAID_DOOR_WAIT, purpose=f"the {what}", unknown_level=logging.DEBUG,
        )
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 — get_delisted_for_symbols never raises; belt
        logger.warning("%s: delisted check failed (%s: %s) — warming all %d ticker(s)",
                       what, type(e).__name__, e, len(kept))
        return kept
    if not found:
        return kept

    def _is_found(t: Any) -> bool:
        return isinstance(t, str) and t.strip().upper() in found

    skipped = [t for t in kept if _is_found(t)]
    logger.info(
        "%s: skipping %d delisting(s) confirmed by this pass %s — no new report can be "
        "generated for them", what, len(skipped), ", ".join(skipped[:10]),
    )
    return [t for t in kept if not _is_found(t)]


async def _run_report_pre_warmer():
    """Background task: pre-warm the persona-NEUTRAL ticker_data_cache for the
    most popular watchlist tickers.

    After each market close the close-aligned collection cache goes stale;
    warming the top tickers here means the first report request (and any
    same-session multi-user burst on a trending name) hits a warm collection
    and skips re-collecting it. This runs the full persona-NEUTRAL collection —
    the ~20-call FMP fan-out (its Gemini-grounded precompute was retired with Google
    Search grounding, 2026-10-02) — but skips the per-persona Stage-A/Stage-B work,
    credits, and research_reports rows.

    Idempotent: `collect()` checks freshness first, so a still-fresh ticker is a
    one-DB-read no-op — real FMP work only happens right after a new close.
    Batched small so the pre-warm itself never becomes an FMP thundering herd.
    """
    if not settings.REPORT_PREWARM_ENABLED:
        return

    await asyncio.sleep(45)  # after the news pre-warmer has kicked off

    while True:
        try:
            from app.services.ticker_data_cache import warm_ticker_collection

            top_n = settings.REPORT_PREWARM_TOP_N
            sb = get_supabase()
            rows = (await sb_exec(sb.rpc("get_top_watchlist_tickers", {"n": top_n})))
            tickers = [r["ticker"] for r in (rows.data or []) if r.get("ticker")]

            # A confirmed delisting is never warmed (Phase 2, owner 2026-11-13): no new report
            # can be generated for it. Memory first, then one bounded check for the rest (free
            # for every ticker that traded in the latest session); an undecided one is warmed.
            tickers = await _without_delistings(tickers, "Report pre-warm")
            if not tickers:
                logger.info("Report pre-warm: no watchlist tickers to warm")
            else:
                # warm_ticker_collection bounds DISTINCT-ticker concurrency via
                # _WARM_SEMAPHORE, collapses same-ticker via _INFLIGHT, and is a
                # cheap no-op for already-fresh tickers — so fire them all and
                # let the helper self-throttle.
                await asyncio.gather(
                    *(warm_ticker_collection(t) for t in tickers),
                    return_exceptions=True,
                )
                logger.info(
                    "Report pre-warm: pass complete for %d tickers", len(tickers)
                )
        except Exception as e:
            logger.error(f"Report pre-warmer failed: {e}", exc_info=True)

        await asyncio.sleep(settings.REPORT_PREWARM_INTERVAL_SECONDS)


def _home_warm_gate_remaining(gate: Optional[_WarmGate]) -> Optional[float]:
    """Seconds left before ``gate``'s deadline (never negative), or None with no gate."""
    if gate is None:
        return None
    return max(0.0, gate.deadline - time.monotonic())


def _format_warm_summary(summary: Any) -> str:
    """`{piece: ok}` as one greppable line: ``close_map=ok, pulse=ok, scanners=NOT warm``."""
    if not isinstance(summary, dict) or not summary:
        return repr(summary)
    return ", ".join(f"{name}={'ok' if ok else 'NOT warm'}" for name, ok in summary.items())


async def _home_boot_warm_work() -> dict:
    """The Home first-paint warm: the movers close map and every shared Home section.

    Both run in parallel. `refresh_closes()` leads the close-map build, and the scanners
    section inside `warm_all()` joins it through `_inflight["movers:closes"]`, so the
    ~74-page sweep runs once. Returns ``{piece: ok}`` (``close_map`` plus `warm_all`'s
    sections). A failed piece logs a WARNING and reads False; it never raises an
    `Exception` past the imports. Cancellation propagates to both builds.

    First, the stored share-class verdicts (one bounded read that never raises): every section
    shows market caps, and a list only corrects them from memory.
    """
    from app.services.company_shares_service import get_company_shares_service
    from app.services.home_dashboard_service import get_home_dashboard_service
    from app.services.market_movers_service import CloseMapRefused, get_market_movers_service

    await get_company_shares_service().load()
    closes, sections = await asyncio.gather(
        get_market_movers_service().refresh_closes(),
        get_home_dashboard_service().warm_all(),
        return_exceptions=True,
    )
    summary: dict = {}
    if isinstance(closes, BaseException):
        # CloseMapRefused is expected on an empty table and already logged at ERROR by the
        # check that refused it; anything else is unexpected, so it carries its stack.
        logger.warning(
            "Home boot warm: close map not rebuilt (%s: %s) — the scanners build it on demand",
            type(closes).__name__, closes,
            exc_info=None if isinstance(closes, CloseMapRefused) else closes,
        )
        summary["close_map"] = False
    else:
        summary["close_map"] = True
    if isinstance(sections, BaseException):
        # `warm_all` promises never to raise an Exception; a raise here is a defect.
        logger.warning(
            "Home boot warm: warm_all raised (%s: %s)",
            type(sections).__name__, sections, exc_info=sections,
        )
        summary["sections"] = False
    elif isinstance(sections, dict):
        summary.update({str(name): bool(ok) for name, ok in sections.items()})
    else:
        logger.warning(
            "Home boot warm: warm_all returned %s, not a {section: ok} dict",
            type(sections).__name__,
        )
        summary["sections"] = False
    return summary


async def _run_home_boot_warm() -> None:
    """One-shot at boot: warm Home, then open the deploy gate (`_HOME_WARM_GATE`).

    Why: every Railway deploy empties the in-process caches, and the first Home request
    after one waited 8.1-8.5 s (17 of 17 in production) — the scanners' close-map sweep
    outlived their 8 s guard. Warming before Railway promotes the deployment moves that
    wait off every user.

    The gate opens — `ready` is set — ALWAYS: when the warm finishes, fails, or runs past
    the gate's deadline. In that last case the warm keeps going under `shield`: a
    timeout must not cancel shared builds that requests may already have joined (a
    CancelledError would poison every joiner). The remainder is still awaited HERE, so
    this task owns it: when the lifespan cancels this task at shutdown, the warm is
    cancelled with it rather than outliving the teardown that closes the HTTP clients.
    """
    gate = _HOME_WARM_GATE
    started = time.monotonic()
    work = asyncio.ensure_future(_home_boot_warm_work())
    try:
        try:
            summary = await asyncio.wait_for(
                asyncio.shield(work), timeout=_home_warm_gate_remaining(gate)
            )
        except asyncio.TimeoutError:
            if not work.done():
                logger.warning(
                    "Home boot warm: not finished after %.1fs — opening the deploy gate; "
                    "the warm continues", time.monotonic() - started,
                )
            elif work.cancelled():
                logger.warning(
                    "Home boot warm: cancelled after %.1fs — opening the deploy gate",
                    time.monotonic() - started,
                )
            else:
                # The warm itself raised a TimeoutError — a failure, not the deadline.
                logger.warning(
                    "Home boot warm failed after %.1fs (%r) — opening the deploy gate",
                    time.monotonic() - started, work.exception(),
                )
        except Exception as e:
            logger.exception(
                "Home boot warm failed after %.1fs (%s: %s) — opening the deploy gate",
                time.monotonic() - started, type(e).__name__, e,
            )
        else:
            log = logger.info if summary and all(summary.values()) else logger.warning
            log(
                "Home boot warm: ready in %.1fs: %s",
                time.monotonic() - started, _format_warm_summary(summary),
            )
        finally:
            if gate is not None:
                gate.ready.set()

        if not work.done():
            try:
                summary = await work
            except Exception as e:
                logger.warning(
                    "Home boot warm: failed after the deploy gate opened (%s: %s)",
                    type(e).__name__, e, exc_info=True,
                )
            else:
                logger.info(
                    "Home boot warm: finished %.1fs after boot, after the deploy gate "
                    "opened: %s", time.monotonic() - started, _format_warm_summary(summary),
                )
    except asyncio.CancelledError:
        # Shutdown (a redeploy can land inside the warm window). `work` runs under
        # `shield` above, so cancelling THIS task does not reach it by itself.
        work.cancel()
        raise


async def _wait_for_home_warm_gate() -> None:
    """Return once the boot warm opened the deploy gate, or the gate's deadline passed."""
    gate = _HOME_WARM_GATE
    remaining = _home_warm_gate_remaining(gate)
    if gate is None or gate.ready.is_set() or not remaining:
        return
    try:
        await asyncio.wait_for(gate.ready.wait(), timeout=remaining)
    except asyncio.TimeoutError:
        logger.info("Home warmer: boot warm still running at its deadline — starting anyway")


async def _run_home_dashboard_warmer():
    """Background task: keep every shared Home section warm, around the clock.

    Replaces the old scanner pre-warmer, which read THROUGH the cache (a no-op while the
    entry was younger than its TTL, so the first request after each expiry still paid the
    cold build) and ran only during the regular session — Market Pulse was never warmed,
    themes went cold for a third of every warm interval, and a lone open after hours paid
    1.4-2.7 s (up to the 8 s guard).

    Every `HOME_WARM_TICK_SECONDS` it calls `refresh_due_sections()`, which is SYNC: it
    only checks ages and starts one forced background build per section that is due
    (pulse, the screener universe, scanners, themes, signals, Trillion — each at its own
    refresh-ahead age, below its TTL), deduped through the section's `_inflight`. A slow
    scanner sweep therefore never delays the pulse, and the tick never waits on a build.
    No market-hours gate on purpose: the cost is about 7-8 FMP calls a minute (see
    `SCANNER_PREWARM_ENABLED` in config.py).

    Starts once the boot warm has opened the deploy gate, so the two never race for the
    same cold builds. With `SCANNER_PREWARM_ENABLED` off it idles instead of returning —
    a `_spawn`ed loop that returns is reported as a dead loop.
    """
    if not settings.SCANNER_PREWARM_ENABLED:
        logger.info(
            "Home warmer: SCANNER_PREWARM_ENABLED is off — idling; shared Home sections "
            "are built on demand only"
        )
        while True:
            await asyncio.sleep(3600)

    from app.services.home_dashboard_service import get_home_dashboard_service

    await _wait_for_home_warm_gate()

    tick = max(1.0, float(settings.HOME_WARM_TICK_SECONDS))
    try:
        violations = get_home_dashboard_service().warm_ordering_violations(tick)
        if violations:
            logger.warning(
                "Home warmer: these sections can expire before their rebuild lands — "
                "check HOME_WARM_TICK_SECONDS / SCANNER_PREWARM_INTERVAL_SECONDS: %s",
                "; ".join(violations),
            )
    except Exception as e:
        logger.warning(
            "Home warmer: could not check the warm ordering (%s: %s)",
            type(e).__name__, e, exc_info=True,
        )
    logger.info("Home warmer: started (tick %.0fs, around the clock)", tick)

    while True:
        try:
            get_home_dashboard_service().refresh_due_sections()
        except Exception as e:
            logger.error(
                "Home warmer tick failed (%s: %s)", type(e).__name__, e, exc_info=True,
            )
        await asyncio.sleep(tick)


async def _run_index_pre_warmer():
    """Background task: keep the three index detail screens hot.

    `_INDEX_PROFILES` holds exactly three symbols (^GSPC / ^IXIC / ^DJI) and they are the
    ones Home Market Pulse links to, so this is a ~3-call pass, not a fan-out.

    It exists because a cold index build measured **5.63s (^GSPC) and 11.42s (^DJI)**
    against production while the same build with its caches warm is 0.36s — and a Railway
    redeploy empties the in-process tier every time. The AI stories now persist to
    `index_cache` and no longer block the response, so this is the last piece: it means no
    real user is the one who pays for the first build after a deploy.

    `get_index_detail` serves its own cache first and dedups in flight, so this is a no-op
    when a user already warmed it. Deliberately NOT gated on market hours: the expensive
    sections here are the daily history, the constituent count and the AI stories, none of
    which care whether the session is open, and the screen is reachable at any hour.
    """
    if not settings.INDEX_PREWARM_ENABLED:
        return

    # Stagger past the news (30s), report (45s) and scanner (120s) pre-warmers so the
    # startup bursts don't pile onto the shared 20-connection FMP pool at once.
    await asyncio.sleep(150)

    from app.services.index_service import _INDEX_PROFILES, get_index_service

    while True:
        try:
            service = get_index_service()
            # The DEFAULT open: iOS opens these screens on 3M/daily. Warming a range the
            # client never requests would warm a cache key nobody reads.
            results = await asyncio.gather(
                *(
                    service.get_index_detail(sym, chart_range="3M", interval="daily")
                    for sym in _INDEX_PROFILES
                ),
                return_exceptions=True,
            )
            failed = [
                (sym, r) for sym, r in zip(_INDEX_PROFILES, results)
                if isinstance(r, BaseException)
            ]
            if failed:
                # Best-effort work, but never silent: a pre-warm that has been failing
                # since boot is invisible except here, and the symptom users report is
                # only ever "the screen is slow".
                for sym, exc in failed:
                    logger.warning(
                        "Index pre-warm failed for %s: %s: %s",
                        sym, type(exc).__name__, exc,
                    )
            logger.info(
                "Index pre-warm: pass complete (%d/%d warm)",
                len(_INDEX_PROFILES) - len(failed), len(_INDEX_PROFILES),
            )
        except Exception as e:
            logger.error(f"Index pre-warmer failed: {e}", exc_info=True)

        await asyncio.sleep(settings.INDEX_PREWARM_INTERVAL_SECONDS)


async def _run_subscription_expiry_sweep():
    """Background task: expire lapsed subscriptions so entitlement self-corrects.

    `reconcile_user_tier` is the only writer of `users.tier` and it runs ONLY on a client
    verify or an App Store Server Notification. A single lost EXPIRED/REFUND notification
    therefore left a cancelled subscriber on their paid tier permanently — and because
    `ensure_credit_period` reads `users.tier` at every monthly boundary, they kept drawing
    the paid allocation (up to 4000 credits/month) forever, at real Gemini + FMP cost. The
    client only ever reports purchases, so nothing else could notice.

    Hourly is ample: the shortest grace window is 24h, so this is about eventual correctness,
    not latency. Idempotent — an already-expired row is not selected.
    """
    from app.services.iap_service import get_iap_service

    await asyncio.sleep(150)  # let app fully start, and stagger off the other sweeps

    while True:
        try:
            # Sync Supabase SDK — must not block the event loop.
            await asyncio.to_thread(get_iap_service().sweep_expired_subscriptions)
        except Exception as e:
            logger.error(f"Subscription expiry sweep failed: {e}", exc_info=True)

        await asyncio.sleep(3600)


async def _run_research_reconciliation_job():
    """Background task: refund research reports orphaned charged-but-undelivered.

    Generate Analysis charges credits upfront then runs in a fire-and-forget
    task. If the worker is killed mid-run (deploy / OOM / crash) the row is
    stranded in pending/processing and never refunded. This sweep reconciles
    such rows on a fixed interval. Idempotent (claim-then-refund on
    `is_refunded`), so it's safe even if multiple workers run it.

    Each tick then retries, ONCE and only on the unique per-report charge ref, a claimed
    refund that did not provably land (`refund_outcome` = rpc_failed, or a claim whose stamp
    never landed) — `retry_unconfirmed_refunds_once`. Needs migration 195; until then it is
    a latched no-op. A separate try: a failing retry must never cost the sweep its tick.
    """
    from app.services.research_reconciliation_service import (
        retry_unconfirmed_refunds_once,
        sweep_once,
        RECON_SWEEP_INTERVAL_SECONDS,
    )

    await asyncio.sleep(90)  # let app fully start

    while True:
        try:
            await sweep_once()
        except Exception as e:
            logger.error(f"Research reconciliation sweep failed: {e}", exc_info=True)

        try:
            await retry_unconfirmed_refunds_once()
        except Exception as e:
            logger.error(
                "Research refund retry failed: %s: %s", type(e).__name__, e, exc_info=True,
            )

        await asyncio.sleep(RECON_SWEEP_INTERVAL_SECONDS)


# NOTE: `_run_sector_benchmark_job` (weekly Sunday 1 AM, sector-only over the
# S&P 500) was RETIRED in the industry-benchmark migration. Sector + industry
# medians are now produced in one pass by the industry-benchmark recompute
# chained into `_run_industry_dossier_job` (base+90 min). The old
# `sector_benchmark_service.compute_all_benchmarks` is now called by NOTHING:
# `POST /admin/refresh-sector-benchmarks` was re-pointed at
# `industry_benchmark_service.recompute_all` (2026-09), because the old path
# reads the BLOCKED `sp500-constituent`, falls back to 55 hardcoded tickers and
# upserts 5-company medians over the ~5,700-company rows — a data-corruption
# button. It must stay unscheduled; see `admin.py`'s docstring.


# TTM weekly refresh fires at 06:00 UTC Sunday — deliberately AFTER the quarterly
# fiscal recompute window so the two FMP-heavy jobs never overlap. The dossier chain
# runs the fiscal recompute at base 02:00 + 90 min = 03:30 UTC (first Sunday of
# Jan/Apr/Jul/Oct; ~30 min on 2026-10-04) and the moat job after it at base+120, running
# up to ~05:00-05:30. 06:00 clears both, so on those 4 quarter-start Sundays the jobs do
# not race on FMP rate budget (a medians retry can push the moat later — then they share it).
_TTM_WEEKLY_HOUR_UTC = 6


def _next_weekly_ttm_run(now: "datetime") -> "datetime":
    """Next Sunday at _TTM_WEEKLY_HOUR_UTC:00 UTC strictly after `now`.

    Module-level + pure so the schedule (and its non-overlap with
    `_next_quarterly_dossier_run` + 120 min) is unit-testable independently of the
    long-running loop. `now` must be a timezone-aware UTC datetime.
    """
    from datetime import timedelta

    days_until_sunday = (6 - now.weekday()) % 7  # 6 = Sunday
    candidate = now.replace(
        hour=_TTM_WEEKLY_HOUR_UTC, minute=0, second=0, microsecond=0
    ) + timedelta(days=days_until_sunday)
    if candidate <= now:
        candidate += timedelta(days=7)
    return candidate


def _last_weekly_ttm_run(now: "datetime") -> "datetime":
    """The most recent Sunday _TTM_WEEKLY_HOUR_UTC:00 UTC at or before `now` — the anchor a
    restart inside the run's day must catch up to. Mirror of `_next_weekly_ttm_run`."""
    from datetime import timedelta

    return _next_weekly_ttm_run(now) - timedelta(days=7)


# A restart inside a scheduled run's day re-enters that run instead of sleeping to the
# NEXT anchor (a quarter / a week away). The window is the length of the day the chain
# owns: the quarterly chain starts 02:00 UTC and its last phase can run past 05:00.
_SCHEDULED_CATCHUP_WINDOW_HOURS = 20
# Per-phase claim stale window: longer than any phase (the moat: 14.5 min on 2026-10-29), because
# Railway overlaps the old and new instance on a deploy and a 15-minute window (the
# notification default) would let the new one steal a phase the old one is mid-way through.
_CHAIN_PHASE_STALE_SECONDS = 3 * 3600

JOB_TTM_BENCHMARK_WEEKLY = "ttm_benchmark_weekly"
JOB_INDUSTRY_DOSSIER_QUARTERLY = "industry_dossier_quarterly"
JOB_IP_INTEL_QUARTERLY = "ip_intel_quarterly"
JOB_INDUSTRY_MOAT_QUARTERLY = "industry_moat_benchmark_quarterly"
JOB_INDUSTRY_BENCHMARK_QUARTERLY = "industry_benchmark_quarterly"


def _catchup_anchor(now: "datetime", last_run, window_hours: int = _SCHEDULED_CATCHUP_WINDOW_HOURS):
    """The anchor a freshly (re)started loop should ENTER NOW, or None to sleep to the next.

    `last_run(now)` is the most recent scheduled anchor at or before `now`. Inside
    `window_hours` of it the loop re-enters that run — every phase then decides for
    itself, through its durable day-keyed claim, whether it already ran today. Without
    this a redeploy at 03:00 on a quarter-start Sunday slept straight to the NEXT
    quarter, skipping the remaining phases for three months (F24-6).
    """
    from datetime import timedelta

    anchor = last_run(now)
    if anchor <= now < anchor + timedelta(hours=window_hours):
        return anchor
    return None


# How often a phase whose claim is HELD by another instance re-asks for it.
_CLAIM_RETRY_SECONDS = 120

# A phase that did NOT complete (it raised, the ledger was unreadable, or another holder
# kept the claim past its stale window) is retried inside the SAME run's catch-up window.
# `_run_claimed_phase` used to return and the loop then slept to the NEXT anchor, so one
# FRED/FMP blip at 02:00 on a quarter-start Sunday left that phase's data a quarter stale
# (the TTM job: a week). Bounded per anchor so a hard outage cannot loop all day.
_PHASE_RETRY_SECONDS = 30 * 60
_MAX_PHASE_RETRIES_PER_ANCHOR = 3


class _AnchorRetries:
    """Retry budget for one scheduled anchor. Re-entering the SAME anchor keeps the count
    (a retry must not reset its own budget); a new anchor starts fresh."""

    def __init__(self) -> None:
        self.anchor = None
        self.used = 0

    def entered(self, anchor) -> None:
        if anchor != self.anchor:
            self.anchor, self.used = anchor, 0


async def _retry_unsettled_run(label: str, settled: bool, retries: _AnchorRetries) -> bool:
    """After a scheduled run: True when the loop should RE-ENTER the same anchor (the
    retry delay has already been slept). Phases that completed are skipped on re-entry by
    their own day-keyed claims, so only the unsettled ones run again."""
    if settled:
        return False
    if retries.used >= _MAX_PHASE_RETRIES_PER_ANCHOR:
        logger.error(
            "%s: a phase is still unsettled after %d retries — giving up until the next "
            "scheduled run (%s)", label, _MAX_PHASE_RETRIES_PER_ANCHOR, retries.anchor,
        )
        return False
    retries.used += 1
    logger.warning(
        "%s: a phase did not complete — retry %d/%d in %d min, inside this run's catch-up "
        "window", label, retries.used, _MAX_PHASE_RETRIES_PER_ANCHOR, _PHASE_RETRY_SECONDS // 60,
    )
    await asyncio.sleep(_PHASE_RETRY_SECONDS)
    return True


async def _run_claimed_phase(job: str, label: str, body) -> bool:
    """Run one scheduled phase under its durable claim (migration 147).

    Returns True when the phase is SETTLED — it ran, it already ran today, or the operator
    disabled it — and False when it should be retried: it raised, the ledger was
    unreadable, or the claim stayed held past its stale window. The caller retries False
    via `_retry_unsettled_run` inside the same catch-up window.

    `body` is an async callable returning a summary. The claim is day-keyed and shared
    across instances, so a phase that already completed today (before a restart, or on
    the other instance of a deploy overlap) is skipped rather than re-run — the fiscal
    dossier recompute and the IP-intel `refresh_top_tickers` batch have no freshness
    gate of their own, so the claim is what makes a catch-up pass idempotent.
    A phase that raises releases the claim with success=False; one cancelled by a
    redeploy does the same, in the manager's `finally`.

    A REFUSED claim is not "done". It is one of three things, told apart by reading the
    ledger row: the phase already ran today (skip); the claim is HELD — the old instance
    of a deploy overlap is still running it, or a SIGKILL left `claim_at` set (WAIT and
    re-ask every `_CLAIM_RETRY_SECONDS`, bounded by the stale window, so when the holder
    finishes we skip, and when it died mid-phase we take over once its claim expires);
    or the RPC failed (fail closed, skip — never duplicate). Treating every refusal as
    "done" lost the in-flight phase for the whole quarter on a deploy overlap (W2 B-1).
    """
    from datetime import datetime, timezone

    from app.services.notification_jobs import claimed_scheduled_job, scheduled_job_state

    deadline = time.monotonic() + _CHAIN_PHASE_STALE_SECONDS + 10 * 60
    while True:
        try:
            async with claimed_scheduled_job(job, stale_seconds=_CHAIN_PHASE_STALE_SECONDS) as run:
                if run is not None:
                    summary = await body()
                    run.success = True
                    logger.info(f"{label} completed: {summary}")
                    return True
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"{label} failed: {type(e).__name__}: {e}", exc_info=True)
            return False

        state = await asyncio.to_thread(scheduled_job_state, job)
        if state is None:
            logger.warning("%s: claim refused and the job ledger is unreadable — skipping (fail closed)", label)
            return False
        if not state.get("enabled", True):
            logger.info("%s: disabled by the operator kill switch — skipping", label)
            return True
        today = datetime.now(timezone.utc).date().isoformat()
        if str(state.get("run_day") or "")[:10] == today:
            logger.info("%s: already ran today (durable claim) — skipping", label)
            return True
        if time.monotonic() >= deadline:
            logger.warning(
                "%s: claim still held after the %ds stale window — skipping this pass "
                "(the holder never released it; retried inside this run's window)",
                label, _CHAIN_PHASE_STALE_SECONDS,
            )
            return False
        logger.info(
            "%s: claim held by another instance (claim_at=%s) — re-asking in %ds",
            label, state.get("claim_at"), _CLAIM_RETRY_SECONDS,
        )
        await asyncio.sleep(_CLAIM_RETRY_SECONDS)


async def _run_ttm_benchmark_job():
    """Weekly TTM (trailing-twelve-month) benchmark refresh — Sunday 06:00 UTC.

    TTM is a CURRENT snapshot (price ÷ TTM earnings drifts daily for EVERY
    company, so the industry/sector median goes stale as a whole), which is why
    it refreshes weekly rather than with the quarterly fiscal recompute.
    `recompute_all_ttm` UPSERTS the period_type='ttm' rows in place — additive,
    the fiscal annual/quarterly rows are untouched. ~3.5 min / ~11k light FMP
    calls. `skip_if_fresh_hours=24` makes a re-trigger RESUME (skip sectors done
    in the last day) rather than redo everything after a dyno restart.

    Fires at 06:00 UTC (not 04:00) to avoid colliding with the quarterly fiscal
    recompute (from 03:30 UTC) and the moat job after it (from 04:00 UTC) on
    quarter-start Sundays — see `_next_weekly_ttm_run`.
    """
    from datetime import datetime, timezone

    await asyncio.sleep(180)  # let app fully start

    entered = None  # the anchor this process last entered — a catch-up runs once per anchor
    retries = _AnchorRetries()
    while True:
        now = datetime.now(timezone.utc)
        catchup = _catchup_anchor(now, _last_weekly_ttm_run)
        if catchup is not None and catchup != entered:
            # A restart inside the run's day: re-enter it now; the durable claim below
            # decides whether it already ran (F24-6).
            next_run = catchup
            logger.info(f"TTM benchmark job: re-entering this week's run ({next_run.isoformat()})")
        else:
            next_run = _next_weekly_ttm_run(now)
            sleep_seconds = (next_run - now).total_seconds()
            logger.info(
                f"TTM benchmark job: next run at {next_run.isoformat()} "
                f"(sleeping {sleep_seconds / 3600:.1f}h)"
            )
            await asyncio.sleep(sleep_seconds)
        entered = next_run
        retries.entered(next_run)

        async def _ttm():
            from app.services.industry_benchmark_service import (
                get_industry_benchmark_service,
            )
            return await get_industry_benchmark_service().recompute_all_ttm(
                skip_if_fresh_hours=24,
            )
        settled = await _run_claimed_phase(JOB_TTM_BENCHMARK_WEEKLY, "TTM benchmark weekly job", _ttm)
        if await _retry_unsettled_run("TTM benchmark weekly job", settled, retries):
            entered = None  # re-enter this week's anchor while its catch-up window is open


def _next_daily_run(now: "datetime", hour_utc: int = 8) -> "datetime":
    """Next occurrence of ``hour_utc``:00 UTC strictly after ``now``.
    Module-level so it can be unit-tested independently of the loop.
    """
    from datetime import timedelta

    candidate = now.replace(hour=hour_utc, minute=0, second=0, microsecond=0)
    if candidate <= now:
        candidate = candidate + timedelta(days=1)
    return candidate


async def _run_starter_warm_loop():
    """Pre-compute the day's Ask Cay AI suggestion-chip answers (migration 162).

    The chips are the questions people are most likely to tap and the only ones known before
    they are asked, so answering them ahead of time turns the slowest, most expensive turns
    in the product into instant ones.

    COMPUTE FIRST, THEN SLEEP. `_run_volatility_precompute_job` above slept first and was
    therefore inert for up to ~24h after every deploy — a shipped feature dark for a day with
    nothing in the logs to say so. Cheap to run at the head of every iteration because the
    pass is self-limiting: a chip already warmed today makes no Gemini call at all.

    GATED ON MARKET HOURS, like the insight sweeper. The hot-ticker and hot-sector chips are
    derived from the live tape; overnight the set is stable and re-checking it would only
    burn a Supabase read every 15 minutes for a day's worth of nothing.
    """
    from app.services.chat_starter_warm_service import warm_todays_starters
    from app.utils.market_hours import is_market_active

    # Behind the sweeper's own 150s stagger AND the volatility job's 200s, so a cold boot
    # does not have three jobs contending for the same universe cache at once.
    await asyncio.sleep(240)

    while True:
        try:
            if is_market_active():
                await warm_todays_starters()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # Never fatal: a failed pass just means the chips answer live, which is what the
            # app did before this existed.
            logger.warning(
                "Starter warm pass failed (%s: %s)", type(e).__name__, e, exc_info=True
            )
        await asyncio.sleep(max(60, settings.CHAT_STARTER_WARM_INTERVAL_SECONDS))


def _fmp_history_servable(symbols) -> list:
    """Drop the watchlist rows FMP's `historical-price-eod` cannot serve.

    `get_top_watchlist_tickers` now carries ^GSPC and BTCUSD/ETHUSD/…; each cost the σ
    precompute one refused call and one WARNING per day for a permanent condition. The
    manifest's symbol rule is the exact predicate (indices, FX/crypto pairs); a coin's σ
    would need a CoinGecko series, which is a feature, not a fix.
    """
    from app.integrations.fmp_entitlements import is_blocked_symbol

    return [s for s in dict.fromkeys(symbols) if s and not is_blocked_symbol(s)]


async def _run_volatility_precompute_job():
    """Daily σ precompute for the Updates volatility-relative move trigger.

    Populates ``ticker_volatility_cache`` once a day (~08:00 UTC, pre-open) for the
    swept universe (top-200 watchlist + SPY) so the 5-min sweeper can read σ
    cheaply. ~201 light FMP historical calls; ``skip_if_fresh_hours`` makes a dyno
    restart RESUME rather than refetch. A ticker with no σ (new/low history) simply
    falls back to the fixed price band in the gate — never loses a signal.
    """
    from datetime import datetime, timezone

    from app.database import get_supabase
    from app.services.updates_insight_sweeper import MARKET_INDEX_SYMBOL
    from app.services.volatility_cache_service import get_volatility_cache_service

    def _universe() -> list:
        try:
            res = get_supabase().rpc(
                "get_top_watchlist_tickers", {"n": 200}
            ).execute()
            return _fmp_history_servable(
                str(r["ticker"]).upper()
                for r in (res.data or []) if r.get("ticker")
            )
        except Exception as e:
            logger.warning(
                "Volatility precompute: watchlist read failed: %s: %s",
                type(e).__name__, e,
            )
            return []

    await asyncio.sleep(200)  # after the sweeper's 150s startup stagger

    while True:
        # Compute FIRST, then sleep to the next 08:00 UTC. On a cold start (empty
        # or >36h-stale ticker_volatility_cache) the volatility trigger would
        # otherwise sit on the fixed-band fallback for the whole universe until the
        # next 08:00 — the just-shipped feature dark for up to ~24h. skip_if_fresh_
        # hours=20 makes this loop-head run a cheap no-op when rows are already
        # fresh (a steady-state redeploy skips everything), so it is safe to run
        # every iteration and it is what actually makes the "resume" path reachable.
        try:
            tickers = await asyncio.to_thread(_universe)
            symbols = list(dict.fromkeys(tickers + [MARKET_INDEX_SYMBOL]))
            written = await get_volatility_cache_service().recompute_universe(
                symbols, skip_if_fresh_hours=20,
            )
            logger.info("Volatility precompute job completed: %d rows", written)
        except Exception as e:
            logger.error(
                "Volatility precompute job failed: %s", e, exc_info=True,
            )

        now = datetime.now(timezone.utc)
        next_run = _next_daily_run(now, hour_utc=8)
        sleep_seconds = (next_run - now).total_seconds()
        logger.info(
            "Volatility precompute job: next run at %s (sleeping %.1fh)",
            next_run.isoformat(), sleep_seconds / 3600,
        )
        await asyncio.sleep(sleep_seconds)


def _next_quarterly_dossier_run(now: "datetime") -> "datetime":
    """First Sunday of January / April / July / October at 02:00 UTC.

    Picks the next such datetime strictly after `now`. Module-level so
    it can be unit-tested independently of the long-running job loop.
    `now` must be a timezone-aware UTC datetime.
    """
    from datetime import datetime, timedelta, timezone

    candidates = []
    for year_offset in (0, 1):
        for month in (1, 4, 7, 10):
            anchor = datetime(now.year + year_offset, month, 1, 2, 0, 0,
                              tzinfo=timezone.utc)
            days_to_sunday = (6 - anchor.weekday()) % 7
            first_sunday = anchor + timedelta(days=days_to_sunday)
            if first_sunday > now:
                candidates.append(first_sunday)
    return min(candidates)


def _last_quarterly_dossier_run(now: "datetime") -> "datetime":
    """The most recent quarterly anchor at or before `now` — mirror of
    `_next_quarterly_dossier_run`, for the catch-up decision after a restart."""
    from datetime import datetime, timedelta, timezone

    candidates = []
    for year_offset in (-1, 0):
        for month in (1, 4, 7, 10):
            anchor = datetime(now.year + year_offset, month, 1, 2, 0, 0,
                              tzinfo=timezone.utc)
            days_to_sunday = (6 - anchor.weekday()) % 7
            first_sunday = anchor + timedelta(days=days_to_sunday)
            if first_sunday <= now:
                candidates.append(first_sunday)
    return max(candidates)


async def _run_industry_dossier_job():
    """Background task: recompute the industry_dossier table quarterly
    on the first Sunday of January / April / July / October at 02:00 UTC.

    The recompute is the Census/FRED tier chain (industry_dossier_service). Its
    former Phase B — Gemini grounded-research TAM overrides for curated global
    industries — and the competitor-intel phase below were retired 2026-10-02 with
    Google Search grounding (its terms forbid caching grounded output and serving
    it to every user). Pure asyncio.sleep loop with per-iteration try/except so a
    single failed quarter doesn't break the loop.
    """
    from datetime import datetime, timezone

    await asyncio.sleep(120)  # let app fully start

    # Each sub-job is anchored to a wall-clock offset from the quarterly
    # base run time (02:00 UTC). Spacing the starts by 30 min means even
    # if one job's burst tail is still draining FMP quota, the next job
    # waits until it's clear before hitting FMP again — never overlapping
    # in the rate-limit window.
    #
    #   base + 0   min → industry_dossier
    #   base + 60  min → ip_intel.refresh_top_tickers
    #   base + 90  min → industry_benchmark.recompute_all (sector + industry medians)
    #   base + 120 min → industry_moat_benchmark.recompute_all  (longest; reads the medians)
    #
    # Medians BEFORE moat (2026-10-21): the moat scorer reads the stored ANNUAL sector
    # medians, so in the old order (moat +90, medians +120) every quarter's peer averages
    # were scored against the previous quarter's medians — on 2027-01-03 the pre-US-only,
    # zero-margin rows of 2026-10-04. The moat phase runs only after the medians phase
    # settled on this pass; otherwise it waits for the same-day retry.
    #
    # If a sub-job overruns its 30-min window, the next one starts as
    # soon as the previous awaits return — _wait_until clamps to "at
    # least the target time, never earlier".
    async def _wait_until(target: datetime) -> None:
        delta = (target - datetime.now(timezone.utc)).total_seconds()
        if delta > 0:
            await asyncio.sleep(delta)

    # Every phase runs under a durable, day-keyed claim (`_run_claimed_phase`), and a
    # restart inside the chain's day re-enters it (`_catchup_anchor`) instead of sleeping
    # to the next quarter. Before this the chain lived only in this coroutine's stack: a
    # redeploy at 03:00 on the first Sunday lost every phase after the one in flight for
    # three months, with nothing logged but the new boot's "next run in 2183.0h" (F24-6).
    entered = None
    retries = _AnchorRetries()
    while True:
        now = datetime.now(timezone.utc)
        catchup = _catchup_anchor(now, _last_quarterly_dossier_run)
        if catchup is not None and catchup != entered:
            next_run = catchup
            logger.info(
                f"Industry dossier job (quarterly): re-entering this quarter's chain "
                f"({next_run.isoformat()}) — each phase's claim decides whether it already ran"
            )
        else:
            next_run = _next_quarterly_dossier_run(now)
            sleep_seconds = (next_run - now).total_seconds()
            logger.info(
                f"Industry dossier job (quarterly): next run at {next_run.isoformat()} "
                f"(sleeping {sleep_seconds / 3600:.1f}h)"
            )
            await asyncio.sleep(sleep_seconds)
        entered = next_run
        retries.entered(next_run)
        settled = True  # AND of every phase below; one unsettled phase re-enters the chain

        # A run that cannot start (empty universe, no FRED/Census key) RAISES
        # `IndustryDossierRecomputeSkipped`: a RETURNED skip summary would settle the claim
        # and lose the quarter while the read path's in-memory self-heal hid it.
        async def _dossier():
            from app.services.industry_dossier_service import get_industry_dossier_service
            return await get_industry_dossier_service().recompute_all()
        settled &= await _run_claimed_phase(JOB_INDUSTRY_DOSSIER_QUARTERLY, "Industry dossier job", _dossier)

        # (The competitor-intel phase that ran at base + 30 min was retired with
        # Google Search grounding, 2026-10-02.)
        from datetime import timedelta as _td

        # ── Phase 3C chained: ip_intel (USPTO + FDA) @ base + 60 min ──
        # USPTO patents and FDA approvals change very slowly. Run an
        # hour after base so the FMP rate-limit window has fully reset.
        await _wait_until(next_run + _td(minutes=60))

        async def _ip():
            from app.services.ip_intel_service import get_ip_intel_service
            return await get_ip_intel_service().refresh_top_tickers()
        settled &= await _run_claimed_phase(JOB_IP_INTEL_QUARTERLY, "IP intel quarterly batch", _ip)

        # ── Sector + industry benchmarks (vs-industry overlay) @ base + 90 min ──
        # Replaces the retired weekly sector-only job: ONE pass computes every
        # industry median AND the industry='' sector aggregate over the broad
        # ~$500M-floor universe (`benchmark_universe.json`). Runs BEFORE the moat
        # phase, which reads its annual sector medians. `skip_if_fresh_hours=24` keeps
        # the quarterly run from redoing rows an operator already triggered manually
        # within the last day. The universe file is regenerated out-of-band (manual
        # `python -m scripts.build_benchmark_universe`) — industries shift slowly, so
        # the committed universe is stable between quarterly recomputes.
        await _wait_until(next_run + _td(minutes=90))

        async def _benchmarks():
            from app.services.industry_benchmark_service import (
                get_industry_benchmark_service,
            )
            return await get_industry_benchmark_service().recompute_all(
                skip_if_fresh_hours=24,
            )
        medians_settled = await _run_claimed_phase(
            JOB_INDUSTRY_BENCHMARK_QUARTERLY, "Industry benchmark quarterly batch", _benchmarks,
        )
        settled &= medians_settled

        # ── Industry moat benchmarks (Peer Avg overlay) @ base + 120 min ──
        # Heaviest job in the chain (~29k FMP calls on the 2026-10-08 universe, 14.5 min
        # on 2026-10-29). Started last, after the medians it scores peers against. It is skipped
        # while the medians phase is unsettled on this pass (left unsettled itself, so
        # the same-day retry runs it once the medians land): scoring against a half-
        # rewritten table, and then being skipped by its own claim on the retry, would
        # pin a quarter of peer averages to it. `recompute_all` clears the lookup's
        # in-memory cache first. `skip_if_fresh_hours=24` prevents the quarterly run
        # from redoing rows the operator already triggered manually within the last day.
        await _wait_until(next_run + _td(minutes=120))

        async def _moat():
            from app.services.industry_moat_benchmark_service import (
                get_industry_moat_benchmark_service,
            )
            return await get_industry_moat_benchmark_service().recompute_all(
                skip_if_fresh_hours=24,
            )
        if medians_settled:
            settled &= await _run_claimed_phase(
                JOB_INDUSTRY_MOAT_QUARTERLY, "Industry moat benchmark quarterly batch", _moat,
            )
        else:
            logger.warning(
                "Industry moat benchmark quarterly batch: deferred — the medians phase is "
                "unsettled on this pass, so the moat waits for the same-day retry (it scores "
                "peers against those medians)"
            )
        if await _retry_unsettled_run("Industry dossier job (quarterly)", settled, retries):
            entered = None  # re-enter this quarter's chain while its catch-up window is open


# Set once the hydration job's first politician sweep completes. The pre-warmer waits on
# it so the two lifespan tasks are ordered explicitly rather than by hopeful sleeps.
_politician_sweep_done = asyncio.Event()


async def _run_whale_profile_pre_warmer():
    """Rebuild `whale_profile_cache` for every whale, once, shortly after boot.

    Why this exists: `whale_profile_cache` is written in exactly ONE place — the request
    path — so after a restart the first visitor to each whale pays a full rebuild.
    Measured cost of warming the whole roster: 55 whales served from a stored
    `whale_filing_snapshots` row with ZERO FMP calls, and one whale (no snapshot at all)
    that reaches FMP. Bounded by `WHALE_PREWARM_CONCURRENCY`.

    One-shot, not a loop: `whale_profile_cache` has a 24h TTL and a 13F snapshot changes
    QUARTERLY, so there is nothing to re-warm on an interval. The hydration job already
    owns refreshing the underlying data.
    """
    from app.config import settings

    if not getattr(settings, "WHALE_PREWARM_ENABLED", True):
        logger.info("Whale profile pre-warm disabled by config")
        return

    # Wait for the hydration job's first politician sweep to FINISH, so a whale being
    # rewritten underneath us is warmed from its NEW snapshot rather than immediately
    # invalidated (the sweep deletes each whale's whale_profile_cache row as it goes).
    #
    # ⚠️ An event, not a magic sleep. The previous `sleep(180)` claimed that guarantee and
    # did not provide it: the sweep STARTS at t=120s and has no bounded duration, so the
    # pre-warmer woke 60s INTO it and any whale swept after t=180 had its just-written
    # warm thrown away.
    #
    # The timeout is load-bearing: a hung or failed sweep must never disable warming for
    # the process lifetime, so we fall through and warm anyway.
    try:
        await asyncio.wait_for(_politician_sweep_done.wait(), timeout=600)
        logger.info("Whale profile pre-warm: politician sweep finished, warming now")
    except asyncio.TimeoutError:
        logger.warning(
            "Whale profile pre-warm: politician sweep did not finish within 600s — "
            "warming anyway; whales it rewrites afterwards will simply be rebuilt on view"
        )

    try:
        from app.database import get_supabase
        from app.services.whale_service import warm_whale_profile

        sb = get_supabase()
        rows = (
            (await sb_exec(sb.table("whales").select("id,name").limit(500)))
        ).data or []
        if not rows:
            logger.warning("Whale profile pre-warm: no whales to warm")
            return

        started = time.monotonic()
        # ⚠️ SEQUENTIAL, with a real yield between whales. NOT asyncio.gather.
        #
        # The snapshot-served build path contains no genuine suspension point: its only
        # `await` is on a coroutine that never yields, and every Supabase call underneath
        # is SYNCHRONOUS. So a semaphore around it is inert — it is acquired and released
        # inside one task step and never awaits. Measured with a heartbeat task, a
        # gather over 56 whales produced an 18.2s CONTIGUOUS event-loop stall, and the
        # figure was byte-for-byte identical at concurrency 1, 3 and 56.
        #
        # An 18s stall 180 seconds after every deploy is worse than the cold builds this
        # pre-warm exists to remove. Running them one at a time with an explicit
        # `sleep(0)` between bounds the stall to a SINGLE build (~0.3s) and lets any
        # queued user request through in between. Total wall time is longer; nobody is
        # waiting on it.
        warmed = 0
        for r in rows:
            await warm_whale_profile(str(r["id"]))
            warmed += 1
            # A real yield: hands control back so pending I/O is polled between builds.
            await asyncio.sleep(0)
        logger.info(
            "Whale profile pre-warm complete: %d/%d whale(s) in %.1fs",
            warmed, len(rows), time.monotonic() - started,
        )
    except Exception as e:
        logger.error(
            "Whale profile pre-warm failed: %s: %s",
            type(e).__name__, e, exc_info=True,
        )


async def _run_whale_hydration_job():
    """Background task: hydrate whale profiles.

    - Full hydration daily at 02:00 **UTC**.
    - Politician-only hydration every 6 hours.

    Four scheduling defects this shape had to fix:

    1. ``datetime.now()`` is LOCAL. The docstring, the design doc and the ops runbook
       all say 02:00 UTC, but on any container whose TZ was not UTC the job ran at a
       different wall-clock hour than everything else was reasoned about.
    2. The clock was read ONCE at the top of the loop, before the politician sweep.
       That sweep hits FMP + Gemini for 8 filers and can run for many minutes, so a
       cycle that woke at 01:5x was still holding ``hour == 1`` when it reached the
       daily check — and the full hydration was skipped for that whole day.
    3. ``await asyncio.sleep(3600)`` ran AFTER the work, so every cycle was
       3600s + runtime. The wake-up hour drifted forward and could step straight over
       hour 02 (…01:58 → 03:04), silently skipping the daily run for days at a time.
       Sleeping to the next wall-clock boundary keeps the schedule anchored.
    4. ``await fmp.close()`` sat on the happy path only, so any exception before it
       leaked an ``FMPClient`` — and a fresh one was constructed every hour.
    """
    from datetime import datetime, timedelta, timezone

    from app.services.notification_jobs import (
        JOB_WHALE_HYDRATION_FULL,
        claimed_scheduled_job,
    )

    await asyncio.sleep(120)  # let app fully start

    politician_interval = 6 * 3600  # 6 hours
    # `None`, not 0.0: `time.monotonic()` is time since BOOT on Linux, so a 0.0 seed
    # made the first sweep wait until monotonic passed 21600 — up to 6 hours after a
    # deploy on a freshly booted host. `None` means "never run", so it runs immediately.
    last_politician_run: Optional[float] = None
    # "Has today's full sweep already run?" is answered by a DURABLE marker
    # (`notification_job_state.whale_hydration_full`, migration 147), not by the boot
    # clock. The old seed INFERRED it from the clock — `_boot.date() if _boot.hour >= 2`
    # — and was wrong in exactly the case that hurts: a redeploy or OOM at 02:07, mid-run,
    # booted a process that skipped the rest of the day, leaving the un-swept whales on
    # yesterday's data with nothing downstream able to compensate
    # (`_get_or_process_latest` prefers the stored snapshot whenever `last_hydrated_at`
    # is set and never rebuilds on age).
    #
    # The claim RPC enforces at-most-one-successful-run-per-UTC-day atomically and across
    # instances, so no local date is tracked here at all. A crashed run leaves `claim_at`
    # set and is retried once the stale window (`_CHAIN_PHASE_STALE_SECONDS`) expires;
    # a graceful shutdown records failure immediately via the shielded release.
    #
    # ⚠️ `max(whales.last_hydrated_at)` is NOT usable as this marker: the 6-hourly
    #    politician branch below re-stamps it, which would read as "already ran today"
    #    every day and suppress the full sweep forever.
    #
    # Bounded per PROCESS, not per day: a persistently failing upstream would otherwise
    # be retried on every hourly wake, and each attempt costs a full FMP sweep. Resetting
    # on restart is deliberate — a restart is exactly when a retry SHOULD be allowed.
    _MAX_FULL_ATTEMPTS_PER_DAY = 3
    full_attempts: dict = {}

    async def _with_hydrator(run):
        """Build the clients, hand them to `run`, and ALWAYS close the FMP client."""
        from scripts.hydrate_whales import WhaleHydrator
        from app.integrations.fmp import FMPClient
        from app.integrations.gemini import GeminiClient

        fmp = FMPClient()
        try:
            hydrator = WhaleHydrator(fmp, GeminiClient())
            await run(hydrator)
        finally:
            try:
                await fmp.close()
            except Exception as close_err:      # never mask the original failure
                logger.warning(
                    "FMP client close failed after whale hydration: %s: %s",
                    type(close_err).__name__, close_err,
                )

    while True:
        current_time = time.monotonic()

        # ── Politicians: every 6 hours ──────────────────────────────────
        if (
            last_politician_run is None
            or current_time - last_politician_run >= politician_interval
        ):
            try:
                async def _politicians(hydrator):
                    from app.database import get_supabase
                    sb = get_supabase()
                    politicians = (
                        (await sb_exec(
                            sb.table("whales")
                            .select("*")
                            .in_(
                            "data_source",
                            ["congressional_house", "congressional_senate"],
                            )
                            .limit(500)
                        ))
                    )
                    for whale in (politicians.data or []):
                        try:
                            await hydrator._hydrate_one(whale)
                        except Exception as e:
                            logger.error(
                                "Politician hydration failed for %s: %s: %s",
                                whale.get("name"), type(e).__name__, e,
                                exc_info=True,
                            )

                await _with_hydrator(_politicians)
                last_politician_run = current_time
                logger.info("Politician whale hydration completed")
            except Exception as e:
                logger.error(
                    "Politician whale hydration job failed: %s: %s",
                    type(e).__name__, e, exc_info=True,
                )
                # Still stamp it: a hard failure must not turn into a retry every
                # hour against an upstream that is already unhappy.
                last_politician_run = current_time
            finally:
                # Release the pre-warmer whether the sweep succeeded or not — it is an
                # ORDERING signal, not a success signal. Gating it on success would let
                # one bad sweep suppress warming for the whole process lifetime.
                _politician_sweep_done.set()

        # ── Full hydration: daily at 02:00 UTC ──────────────────────────
        # Clock re-read HERE, after the politician sweep above, which can run for many
        # minutes — a cycle that woke at 01:5x would otherwise still be holding hour==1
        # when it reached this check and would skip the whole day.
        # "Already ran today" comes from the durable claim (migration 147), not from an
        # hour equality and not from any in-process date, so a mid-run restart resumes
        # instead of silently skipping the rest of the day.
        now = datetime.now(timezone.utc)
        attempts = full_attempts.get(now.date(), 0)
        if now.hour >= 2 and attempts < _MAX_FULL_ATTEMPTS_PER_DAY:
            try:
                # The chain's 3 h stale window, not the 15-minute notification default: a
                # full sweep of every whale (FMP + Gemini) can outlast 15 min, and on a
                # deploy overlap the other instance would steal the claim and run a second
                # concurrent sweep over the same rows. A parked claim (SIGKILL) only DELAYS
                # the run — attempts are counted only when the claim is granted.
                async with claimed_scheduled_job(
                    JOB_WHALE_HYDRATION_FULL, stale_seconds=_CHAIN_PHASE_STALE_SECONDS,
                ) as run:
                    if run is not None:
                        full_attempts[now.date()] = attempts + 1
                        # Prune by age, not by one specific key: popping only
                        # `today - 2` leaks an entry for every day the sweep is skipped
                        # in a long-lived process.
                        for _d in [d for d in full_attempts
                                   if d < now.date() - timedelta(days=1)]:
                            full_attempts.pop(_d, None)
                        stats: dict = {}

                        async def _full(h):
                            nonlocal stats
                            stats = await h.run() or {}

                        await _with_hydrator(_full)
                        # `processed` is the count that actually took the WRITE path.
                        # Recorded so a consumer can tell "ran, wrote nothing because
                        # every payload was hash-stable" from "never ran" — they are
                        # indistinguishable from latency or from last_hydrated_at alone.
                        run.items = int(stats.get("processed", 0) or 0)
                        from scripts.hydrate_whales import sweep_outage
                        outage = sweep_outage(stats)
                        run.success = outage is None
                        if outage:
                            # The claim is released as a failure, so a later wake today
                            # tries again (up to the cap) instead of waiting a whole day.
                            run.error = outage
                            logger.error(
                                "Full whale hydration hit an outage (UTC %s, attempt %d of "
                                "%d) — will retry: %s",
                                now.date(), full_attempts[now.date()],
                                _MAX_FULL_ATTEMPTS_PER_DAY, outage,
                            )
                        logger.info(
                            "Full whale hydration completed (UTC %s) — "
                            "processed=%d skipped=%d no_data=%d errors=%d "
                            "upstream_failed=%d",
                            now.date(),
                            stats.get("processed", 0), stats.get("skipped", 0),
                            stats.get("no_data", 0), stats.get("errors", 0),
                            stats.get("upstream_failed", 0),
                        )
            except Exception as e:
                # The claim was already released as a FAILURE by the context manager, so
                # `run_day` did not advance and the next wake retries (up to the cap).
                logger.error(
                    "Full whale hydration job failed: %s: %s",
                    type(e).__name__, e, exc_info=True,
                )

        # Sleep to the top of the next hour rather than a flat 3600s, so the wake-up
        # time cannot drift forward past the 02:00 window.
        now = datetime.now(timezone.utc)
        seconds_past_hour = now.minute * 60 + now.second
        await asyncio.sleep(max(60, 3600 - seconds_past_hour))


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="Caydex — AI Value Investing Education Platform",
    docs_url="/docs" if settings.DEBUG else None,
    redoc_url="/redoc" if settings.DEBUG else None,
    openapi_url="/openapi.json" if settings.DEBUG else None,
    lifespan=lifespan,
)

# CORS
#
# ⚠️ `allow_origins=["*"]` and `allow_credentials=True` are mutually exclusive in the CORS
# spec, and Starlette resolves the contradiction by ECHOING the caller's Origin back with
# `access-control-allow-credentials: true` — verified live against production on
# 2026-09-12: an `Origin: https://evil.example` preflight to /api/v1/billing/plans came
# back with `access-control-allow-origin: https://evil.example` and credentials allowed.
# `ALLOWED_ORIGINS` defaults to `["*"]` in config.py and nothing forces a real list in
# production. The blast radius is small TODAY because this API authenticates with a bearer
# header and sets no cookies, so a browser has no ambient credential to ride — but that is
# a property of the auth design, not of this configuration, and the day anything
# cookie-shaped ships it becomes a cross-origin read of every signed-in user's data.
#
# The wildcard is kept for local tooling; what is dropped is the credentials promise that
# cannot be honoured with it. An explicit origin list still gets credentials.
_cors_wildcard = "*" in settings.ALLOWED_ORIGINS
if _cors_wildcard and settings.ENVIRONMENT == "production":
    # INFO, not WARNING, and it no longer tells anyone to change anything.
    #
    # Two things were wrong with the old WARNING. First, it described a defect that does
    # not exist here: audited 2026-09-12, NOTHING calls this API cross-origin from a
    # browser. There is no web front end in the repo, the only HTML this host serves
    # (/privacy, /terms, /support) is static prose with zero `<script>`, the iOS app has no
    # WKWebView and native URLSession sends no `Origin` at all, and there is not one
    # `set_cookie` in the backend — so `allow_credentials` is a promise with no consumer
    # and `*` with credentials OFF grants a browser nothing it could not already fetch.
    #
    # Second, and worse: following it caused an OUTAGE. `ALLOWED_ORIGINS` is a `list[str]`
    # on a pydantic-settings model, so the environment value is parsed as JSON — and
    # `Settings()` is constructed at IMPORT. Measured: both
    # `ALLOWED_ORIGINS=https://caydexinvest.com` and a comma-separated pair raise
    # `SettingsError` before the app object exists, i.e. Railway boot-loops. The obvious
    # way to obey the old sentence was the way to take production down, so the message now
    # states the only form that parses.
    logger.info(
        "CORS: ALLOWED_ORIGINS is ['*'] — serving credentials=False, which is correct "
        "while nothing calls this API cross-origin from a browser. If that ever changes, "
        'the value MUST be a JSON array (ALLOWED_ORIGINS=["https://example.com"]); a bare '
        "or comma-separated string raises SettingsError at import and the app will not boot."
    )
# Innermost (registered first), so a refusal still gets the security headers and a request-log line.
app.add_middleware(AppVersionGateMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=not _cors_wildcard,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    """Baseline headers for the browser-reachable surface.

    `/privacy`, `/terms`, `/support` and the AASA file are served as real pages from this
    same host (verified: `GET /privacy` → 200 text/html), and carried no
    `Strict-Transport-Security`, `X-Content-Type-Options` or `X-Frame-Options` at all.
    Cheap, and applied to every response so a future HTML route cannot forget it.
    HSTS is only meaningful over TLS, so it is sent only when the (proxy-aware) scheme is
    https — Railway terminates TLS and forwards `X-Forwarded-Proto`, which uvicorn's
    `--proxy-headers` turns into `request.url.scheme`.
    """
    response = await call_next(request)
    _apply_security_headers(response, https=request.url.scheme == "https", path=request.url.path)
    return response


def _apply_security_headers(response, *, https: bool, path: str = "") -> None:
    """The baseline headers, in ONE place so every writer shares them.

    `path` is the request path. An `/api/` response gets `Cache-Control: no-store` unless the
    route set its own: security audit IOS-SEC-1 (2026-12-21) found the app's URL cache had
    written sign-in passwords (the stored request), refresh and access tokens, chat transcripts
    and holdings into the phone's Cache.db, because no API response said not to keep it. The
    app no longer caches API calls at all; this is the server half, for installed builds and
    any cache in between.

    ⚠️ Two response paths never reach the middleware and therefore have to call this
    directly (found 2026-09-12, after the middleware shipped):
      * `cap_json_body` returns its 413 WITHOUT calling `call_next`, so nothing downstream
        of it runs;
      * Starlette hoists `@app.exception_handler(Exception)` into `ServerErrorMiddleware`,
        which sits OUTSIDE every user middleware — so an unhandled 500 had no security
        headers, no CORS header and no `X-Request-ID`, and produced no request-log line at
        all. That is precisely where a future HTML error page would live, which is the case
        the middleware's own docstring says it exists to cover.
    """
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    if https:
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )


# GZip
app.add_middleware(GZipMiddleware, minimum_size=1000)


# Largest JSON body any non-upload route legitimately sends. The settings blob is
# capped at 16 KiB by `MAX_PREFERENCES_BYTES`, but that check runs AFTER FastAPI has
# materialised the body, json.loads has built the object graph, and sanitize has built
# a second dict — so a 50 MB blob costs ~150 MB of RSS per in-flight request before
# anything rejects it. This rejects on Content-Length, before the body is read.
_MAX_JSON_BODY_BYTES = 1 * 1024 * 1024

# Applied to EVERY write (POST / PUT / PATCH / DELETE, `_BODY_CAPPED_METHODS` below). This used to be scoped to four `/users/me*`
# suffixes on the premise that "chat streams SSE and the report path proxies a PDF" — but
# those are RESPONSE streams; a cap on the request Content-Length never touches them. The
# scoping left every UNAUTHENTICATED JSON route open: `POST /auth/login` took a 300 MB
# password, buffered it, `json.loads`'d it on the single worker's loop, and forwarded it
# to GoTrue synchronously before the per-IP limiter ever ran; `POST /events` took a 40 MB
# batch of 200k events and validated every one before the 50-cap sliced it. No legitimate
# JSON write in the app approaches 1 MiB — the avatar (base64 JPEG in JSON, the largest)
# is bounded at 384 KiB by `AVATAR_MAX_BYTES`, and there are no multipart uploads.
#
# Kept as documentation of the routes whose Pydantic bound alone was NOT enough (the body
# is materialised and parsed before any per-field `max_length` fires); the middleware no
# longer consults it.
_BODY_CAPPED_PATH_SUFFIXES = (
    "/me/settings",
    "/users/me",
    "/me/investor-profile",
    "/me/avatar",
    "/auth/login",
    "/auth/register",
    "/events",
)

# Every method a route of this app reads a request body on. DELETE was missing until
# 2026-12-21 (Books deep check): five DELETE routes take a JSON body (`/learn/bookmarks`,
# `/learn/progress/{content_type}`, `/learn/money-move-bookmark`, `/watchlist`,
# `/users/me/devices`), and FastAPI reads and `json.loads`es a route's body BEFORE it solves
# the route's dependencies, auth included, so an unauthenticated caller could make the single
# worker buffer and parse a multi-megabyte DELETE body. tests/test_body_cap_is_global.py walks
# every route that declares a body and fails when its method is missing here.
_BODY_CAPPED_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _write_body_verdict(headers) -> tuple:
    """(declared_length, reject_reason) for a write's request headers.

    A Content-Length check alone is bypassed by `Transfer-Encoding: chunked` — the cap
    read a missing header as 0 and let a chunked 40 MB body through on every route. A
    BaseHTTPMiddleware cannot wrap the downstream `receive`, so chunked WRITES are refused
    outright (411): every client this API has sets `httpBody` as `Data` / `json=` and
    therefore always sends a Content-Length; a streaming client is not expected.
    """
    te = (headers.get("transfer-encoding") or "").lower()
    if "chunked" in te:
        return 0, "chunked"
    raw_length = headers.get("content-length")
    try:
        declared = int(raw_length) if raw_length is not None else 0
    except ValueError:
        declared = 0
    if declared > _MAX_JSON_BODY_BYTES:
        return declared, "oversized"
    return declared, None


@app.middleware("http")
async def cap_json_body(request: Request, call_next):
    if request.method in _BODY_CAPPED_METHODS:
        declared, reason = _write_body_verdict(request.headers)
        if reason is not None:
            # Local import, matching the other handlers in this file (app.api.error_response
            # imports from app.*, so a module-level import here would be circular).
            from app.api.error_response import ErrorCode, make_error_body

            logger.warning(
                "rejected %s body on %s: %s bytes (cap %s)",
                reason, request.url.path, declared, _MAX_JSON_BODY_BYTES,
            )
            capped = JSONResponse(
                status_code=411 if reason == "chunked" else 413,
                content=make_error_body(
                    ErrorCode.INVALID_INPUT,
                    message=(
                        "chunked request bodies are not accepted; send Content-Length"
                        if reason == "chunked"
                        else f"request body exceeds {_MAX_JSON_BODY_BYTES} bytes"
                    ),
                    # Route-NEUTRAL. This cap now guards four routes, and the old copy
                    # ("Your settings couldn't be saved") told a user who had just picked a
                    # profile picture that their settings had failed — naming a screen they
                    # were not on.
                    user_message="That was too large to send. Please try again.",
                ),
            )
            # This middleware sits ABOVE `_security_headers` and returns without calling
            # `call_next`, so nothing downstream ever sees this response.
            _apply_security_headers(
                capped, https=request.url.scheme == "https", path=request.url.path
            )
            return capped
    return await call_next(request)


# Request timing
@app.middleware("http")
async def add_process_time(request: Request, call_next):
    start = time.time()
    request_id = f"{int(start * 1000)}"
    request.state.request_id = request_id

    response = await call_next(request)

    elapsed = time.time() - start
    response.headers["X-Process-Time"] = str(elapsed)
    response.headers["X-Request-ID"] = request_id

    logger.info(
        f"{request.method} {request.url.path} | {response.status_code} | {elapsed:.3f}s"
    )
    return response


# Exception handlers
@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    """422s carry the FIRST validator message, on the error contract iOS decodes.

    This used to replace every body with `{"detail": "Invalid request data"}`, which iOS
    cannot decode as `APIErrorResponse` — so it surfaced the generic "Validation failed".
    The visible cost was the password rules in `schemas/auth.py`: register with a trailing
    space and the real reason ("Password can't start or end with a space") was discarded,
    the sign-in screen showed "Sign in failed. Please try again.", and `canSubmit` only
    checks length so the form re-enabled and the user could retry the same input forever
    with no way to learn what was wrong.

    Only the message is surfaced, never the raw pydantic error list: `exc.errors()` carries
    the input value, which on these routes is a password. DEBUG keeps the full list.
    """
    first = (exc.errors() or [{}])[0]
    raw = str(first.get("msg") or "").strip()
    # Pydantic prefixes custom ValueErrors with "Value error, " — noise to a user.
    message = raw.removeprefix("Value error, ") or "Invalid request data"
    from app.api.error_response import ErrorCode, make_error_body

    body = make_error_body(
        ErrorCode.INVALID_INPUT,
        message=f"request validation failed: {message}",
        user_message=message,
    )
    if settings.DEBUG:
        # REDACT `input` before echoing the error list. `exc.errors()` embeds the offending
        # value, and on `/auth/login`, `/auth/register` and `/auth/change-password` that value
        # IS the password — so a validation failure would put a plaintext credential in the
        # response body, the terminal, and any proxy log in between. `loc` and `msg` are what
        # make the error diagnosable; the value never was.
        safe = [
            {k: v for k, v in err.items() if k not in ("input", "ctx")}
            for err in exc.errors()
        ]
        body["details"] = {"errors": str(safe)}
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content=body,
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """Let an `HTTPException` carry the structured error body directly.

    FastAPI's built-in handler always renders `{"detail": <whatever>}`. That is fine for the
    ~100 raise sites in this codebase that pass a plain string, and wrong for auth rejections,
    which happen inside a DEPENDENCY — there is no handler yet to `return
    make_error_response(...)`, so raising was the only option and the contract body had nowhere
    to go (CLAUDE.md invariant #3).

    The rule here is deliberately narrow:
      * `detail` is a dict  → it IS the body, emitted verbatim (see `auth_error`).
      * `detail` is anything else → `{"detail": ...}`, byte-for-byte what FastAPI already did.

    Narrow on purpose. A blanket "reshape every 401/403 into the contract" would have changed
    the body of every existing raise, and `APIClient.validateResponse` already has per-status
    behaviour keyed off those shapes — 404 and 422 in particular try the structured decode and
    fall back to a typed error. Opting in per raise site keeps this change additive.

    `headers` is forwarded so `WWW-Authenticate` and `Retry-After` survive.
    """
    if isinstance(exc.detail, dict):
        return JSONResponse(
            status_code=exc.status_code,
            content=exc.detail,
            headers=getattr(exc, "headers", None),
        )
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(Exception)
async def general_handler(request: Request, exc: Exception):
    """Last resort. Starlette hoists this into `ServerErrorMiddleware`, OUTSIDE every
    user middleware — so this response gets neither the security headers nor the request
    log unless this function supplies them itself.

    The log line carries the method, path and request id because this is the one place a
    500 is recorded at all: `add_process_time`'s `logger.info` never runs for it, so
    without these fields an unhandled crash left no way to tell WHICH request died
    (CLAUDE.md: errors carry context + identifiers).
    """
    logger.error(
        "Unhandled exception on %s %s (request_id=%s): %s: %s",
        request.method,
        request.url.path,
        getattr(request.state, "request_id", "-"),
        type(exc).__name__,
        exc,
        exc_info=True,
    )
    response = JSONResponse(
        status_code=500,
        content={"detail": "An internal server error occurred"},
    )
    _apply_security_headers(response, https=request.url.scheme == "https", path=request.url.path)
    return response


# Routes
app.include_router(api_router, prefix="/api/v1")


# ── Public landing page + smart link (SYSTEM_DESIGN_GUIDELINES §12.6) ──────────
#
# `/` used to answer `{"message", "version", "status"}` JSON. Nothing consumed it (the deploy
# gate is `/health/pdf`, liveness is `/health/live`), and it is what a person reaches from a
# public post's link or a shared caydexinvest.com URL — so it is now a static, code-authored
# landing page. Same file discipline as the legal pages: it lives under `backend/` because the
# Docker build context is `backend/`.
_SITE_DIR = Path(__file__).resolve().parents[0] / "templates" / "site"

# Strict: the page has no script, no external resource and no form; its fonts are our own files
# (`public_site.SITE_FONTS`). Set on this response only
# — the JSON API and the legal pages are unaffected.
_LANDING_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; font-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def _render_landing() -> HTMLResponse:
    """Read the landing template per request (mirrors `_render_legal`) and fill its two
    App Store slots via `smart_link.render_landing`, which escapes every dynamic value."""
    path = _SITE_DIR / "index.html"
    try:
        template = path.read_text(encoding="utf-8")
    except OSError as e:
        logger.error(
            "Landing page could not be read from %s: %s: %s", path, type(e).__name__, e,
        )
        raise StarletteHTTPException(status_code=404, detail="page is unavailable") from e
    return HTMLResponse(
        content=smart_link.render_landing(template),
        headers={
            "Content-Security-Policy": _LANDING_CSP,
            "Cache-Control": "public, max-age=300",
        },
    )


@app.api_route("/", methods=["GET", "HEAD"], tags=["Root"], include_in_schema=False)
async def landing_page():
    """Public landing page. No valid MARKETING_APP_STORE_URL: a "Caydex for iPhone" label with no
    link (no availability claim); a valid one: an App Store button plus the Smart App Banner tag."""
    return _render_landing()


def _smart_link_redirect(request: Request, raw_campaign: str) -> PlainResponse:
    """Explicit 302 (not RedirectResponse's 307), no body, no cookies, never cached.
    The campaign is normalised to a constant before anything else sees it."""
    campaign = smart_link.normalize_campaign(raw_campaign)
    smart_link.record_hit(request, campaign)
    return PlainResponse(
        status_code=302,
        headers={"Location": smart_link.destination(campaign), "Cache-Control": "no-store"},
    )


@app.api_route("/go/{campaign}", methods=["GET", "HEAD"], include_in_schema=False)
async def smart_link_campaign(request: Request, campaign: str):
    """The link every public post carries (`caydexinvest.com/go/<platform>`)."""
    return _smart_link_redirect(request, campaign)


@app.api_route("/go", methods=["GET", "HEAD"], include_in_schema=False)
async def smart_link_bare(request: Request):
    """Bare `/go` counts as campaign "other". A separate handler, so no query parameter can
    ever stand in for the path segment."""
    return _smart_link_redirect(request, "")


# ── Search basics: robots.txt, sitemap.xml, the icon and the page images ───────
from app.api.public_site import router as public_site_router  # noqa: E402

app.include_router(public_site_router)


# ── Email confirmation page (the Confirm-signup email's link) ──────────────────
#
# `GET /auth/confirm` draws a static "Confirm my email" button (no upstream call, so a mail
# scanner's prefetch spends nothing); `POST /auth/confirm` redeems the token server-side and
# discards the Supabase session. A ROOT route on caydexinvest.com, outside /api/v1: it serves
# no data. Everything about it lives in `app/api/email_confirm_page.py`.
from app.api.email_confirm_page import router as email_confirm_router  # noqa: E402

app.include_router(email_confirm_router)


# ── Telegram review-bot webhook (SYSTEM_DESIGN_GUIDELINES §12.9) ───────────────
#
# The owner's ✅ / ❌ taps on the day's marketing posts arrive here from Telegram. A ROOT route
# (outside /api/v1 and its licence gate) because it serves no data: it answers `{"ok": true}` and
# nothing else — never model text (rules/marketing.md §8: this host is the passkey domain).
#
# Gate: Telegram's `X-Telegram-Bot-Api-Secret-Token` header, compared in constant time as BYTES
# against MARKETING_TELEGRAM_WEBHOOK_SECRET. Codes per auth.md §2/§3: no header → 401
# AUTH_REQUIRED; a wrong header, or a server with the secret unset (fail-CLOSED, ERROR logged
# once) → 403 AUTH_FORBIDDEN. Behind the gate, `review_service.handle_update` allow-lists the
# owner's user AND chat id.
#
# After the gate the answer is ALWAYS 200: Telegram "will repeat the request" on any non-2xx
# (Bot API, setWebhook), so an error here would replay a poison update until Telegram gives up.
# A body over 64 KiB is refused with 413 — a real callback update is a few KB. (Chunked bodies
# never get this far: `cap_json_body` answers 411; Telegram sends a Content-Length.)
_telegram_secret_unset_logged = False
_TELEGRAM_HANDLER_TIMEOUT_SECONDS = 45.0


def _verify_telegram_webhook_secret(header: Optional[str]) -> None:
    global _telegram_secret_unset_logged
    import secrets

    from app.api.error_response import ErrorCode, auth_error

    expected = settings.MARKETING_TELEGRAM_WEBHOOK_SECRET
    if not header:
        raise auth_error(
            ErrorCode.AUTH_REQUIRED,
            message=f"telegram webhook reached without {review_service.SECRET_HEADER}",
        )
    if not expected:
        if not _telegram_secret_unset_logged:
            _telegram_secret_unset_logged = True
            logger.error(
                "MARKETING_TELEGRAM_WEBHOOK_SECRET is not set: every Telegram webhook call answers "
                "403 (fail-closed) and no review tap is applied. Set all three MARKETING_TELEGRAM_* "
                "variables on the web service."
            )
        raise auth_error(
            ErrorCode.AUTH_FORBIDDEN,
            message="telegram webhook secret is not configured on this server",
        )
    # Bytes, not str: `compare_digest` raises TypeError on non-ASCII str, and Starlette decodes
    # header values as latin-1 (same reasoning as `require_marketing_worker`).
    if not secrets.compare_digest(
        header.encode("utf-8", "ignore"), expected.encode("utf-8", "ignore"),
    ):
        logger.warning(
            "telegram webhook auth failed: header_len=%d server_len=%d", len(header), len(expected),
        )
        raise auth_error(
            ErrorCode.AUTH_FORBIDDEN, message="telegram webhook secret does not match",
        )


def _telegram_body_too_large(size: int) -> JSONResponse:
    from app.api.error_response import ErrorCode, make_error_response

    logger.warning(
        "telegram webhook: body of %d bytes refused (cap %d)", size, review_service.MAX_WEBHOOK_BODY_BYTES,
    )
    return make_error_response(
        ErrorCode.INVALID_INPUT,
        message=f"request body exceeds {review_service.MAX_WEBHOOK_BODY_BYTES} bytes",
        status_code=413,
        user_message="That was too large to send.",
    )


@app.post(review_service.WEBHOOK_PATH, include_in_schema=False)
async def marketing_telegram_webhook(request: Request):
    """Telegram → the review bot. JSON in, `{"ok": true}` out; see the block comment above."""
    import json

    _verify_telegram_webhook_secret(request.headers.get(review_service.SECRET_HEADER))
    cap = review_service.MAX_WEBHOOK_BODY_BYTES
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > cap:
        return _telegram_body_too_large(declared)
    body = bytearray()
    async for part in request.stream():
        body.extend(part)
        if len(body) > cap:
            return _telegram_body_too_large(len(body))
    try:
        update = json.loads(bytes(body))
    except (ValueError, RecursionError) as e:  # UnicodeDecodeError is a ValueError
        logger.warning(
            "telegram webhook: unreadable body (%d bytes, %s) — acknowledged and dropped",
            len(body), type(e).__name__,
        )
        return JSONResponse({"ok": True})
    try:
        await asyncio.wait_for(
            review_service.handle_update(update), timeout=_TELEGRAM_HANDLER_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        logger.error(
            "telegram webhook: update handling exceeded %.0f s — acknowledged; the owner can tap again",
            _TELEGRAM_HANDLER_TIMEOUT_SECONDS,
        )
    except Exception as e:
        logger.error(
            "telegram webhook: update handling raised (%s: %s) — acknowledged so Telegram does not "
            "replay it", type(e).__name__, e, exc_info=True,
        )
    return JSONResponse({"ok": True})


@app.get("/health", tags=["Root"])
async def health():
    """READINESS: is the app able to serve, dependencies included?

    Round-trips Supabase, so it costs 300-500ms. Not used by Railway's deploy gate
    (the web service's Healthcheck Path is `/health/pdf`) — keep it that way, because a Supabase blip
    would otherwise make the platform kill a perfectly healthy container.
    """
    db_ok = await check_supabase_health()
    body = {
        "status": "healthy" if db_ok else "degraded",
    }
    # PUSH_DRY_RUN is documented as the global notification kill switch. Its only other
    # signal is a log line inside the local-dev branch, which never fires in production —
    # so an operator flipping it during an incident and forgetting leaves every push
    # silently undelivered, with `notification_events.push_state='dry_run'` as the sole
    # evidence and nobody looking. Report it where a human already looks.
    if settings.PUSH_DRY_RUN:
        body["push_dry_run"] = True
    return body


@app.get("/health/live", tags=["Root"])
async def health_live():
    """LIVENESS: is a server listening on this port? Instant, zero dependencies.

    Exists because the iOS `ServerEnvironmentManager` probes localhost on every launch and
    foreground with a sub-second timeout to decide between the local backend and Railway, and
    it was probing `/health` — which waits on Supabase. Measured at 0.34-0.52s against a 0.5s
    timeout, so the probe was a coin flip, and losing it silently routed a DEVELOPMENT build
    at PRODUCTION. That is the worst possible failure mode: you believe you are testing your
    local changes and you are exercising the live service. It cost a mis-verification during
    the session that added this.

    Deliberately returns before touching anything — no DB, no cache, no settings read.
    """
    return {"status": "alive"}


@app.get("/.well-known/apple-app-site-association", include_in_schema=False)
async def apple_app_site_association():
    """Apple's associated-domains manifest. Required for passkeys AND Password AutoFill.

    `webcredentials` is what binds saved passwords and passkeys to this app: without it, an
    `ASAuthorizationPlatformPublicKeyCredentialProvider` request returns an error outright, and
    the `.textContentType(.username)` field in SignInView has no domain to offer credentials
    for. The entitlement alone is not enough — Apple fetches THIS file and checks that the app
    it names matches the one asking.

    Four things Apple is strict about, all of which have to hold in production:

      1. Served over HTTPS from the exact RP ID host, with **no redirects**. An HTTP→HTTPS or
         apex→www redirect fails the check silently. This is why the domain is pointed straight
         at the backend rather than left on a parking page.
      2. `Content-Type: application/json`. FastAPI's JSONResponse sets it; do not "helpfully"
         serve this as a static text file.
      3. No `.json` extension on the path.
      4. It must NOT be behind auth. This route is intentionally public — it contains no
         secrets, only a Team ID and bundle id, both of which ship inside the app anyway.

    ⚠️ The RP ID is effectively permanent: changing it invalidates every passkey already
    enrolled. `caydexinvest.com` is the committed choice — see APPLE_APP_SITE_ASSOCIATION_*
    settings in config.py.
    """
    return JSONResponse(
        content={
            "webcredentials": {
                "apps": [f"{settings.APPLE_TEAM_ID}.{settings.APPLE_BUNDLE_ID}"]
            }
        },
        media_type="application/json",
    )


# The first SUCCESSFUL `/health/pdf` render, memoised for the life of the process. Never a
# failure: a 503 keeps re-rendering so the deploy gate can flip to healthy once the image is
# right. See `health_pdf`.
_PDF_HEALTH_OK: Optional[dict] = None


@app.get("/health/pdf", tags=["Root"])
async def health_pdf():
    """Verify the PDF stack end-to-end. Returns 503 when it can't render, so a
    misconfigured image fails the Railway deploy gate instead of the first user PDF.

    Importing weasyprint already probes the native libs (cairo/pango load at import
    time), but that alone can NOT catch a weasyprint/pydyf version mismatch — that
    fails inside `write_pdf`, e.g. the pre-0.11 `transform()` API break the pin in
    requirements.txt guards against. So this actually renders a one-line document,
    exercising the exact call path the report PDF uses.

    ONCE per process. The render is a CPU-bound native call on the single worker's event
    loop, on an unauthenticated, unlimited route — the "a few ms" premise was the
    amplifier: `while :; do curl /health/pdf & done` from one host held the loop for a
    render per request, and every signed-in user's dashboard, chat stream and report poll
    queued behind it with no 429 ever returned. Railway needs exactly one real render per
    deploy (the web service's Healthcheck Path) and pinned versions cannot change in-process,
    so the first success is the answer for the rest of the process's life. A failure is
    never memoised. Moving the render to a thread would not close it — WeasyPrint is
    mostly pure Python and holds the GIL.

    ALSO the Home first-paint gate. While the boot warm (`_run_home_boot_warm`) has not
    finished and its deadline (`HOME_BOOT_WARM_MAX_WAIT_SECONDS`, 45 s) has not passed, this
    answers 503 {"status": "warming"} — no data, no render, checked FIRST — so Railway keeps
    serving the old deployment instead of promoting one whose first Home request would wait
    on an 8 s cold build. The deadline is enforced HERE, not by the warm task, so a warm
    that dies or hangs can hold a deploy for 45 s at most; the web service's
    Healthcheck Timeout (300) is far above that. No gate (tests, local dev, max wait 0)
    answers exactly as before.
    """
    gate = _HOME_WARM_GATE
    if gate is not None and not gate.ready.is_set() and time.monotonic() < gate.deadline:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "warming"},
        )
    global _PDF_HEALTH_OK
    if _PDF_HEALTH_OK is not None:
        return _PDF_HEALTH_OK
    try:
        import io

        from app.utils.weasyprint_loader import load_weasyprint

        # Through the loader: a bare import here (every deploy's healthcheck) left Pillow
        # accepting truncated images for the life of the web process (2026-12-22).
        weasyprint = load_weasyprint()

        buf = io.BytesIO()
        weasyprint.HTML(string="<p>ok</p>").write_pdf(buf)
        data = buf.getvalue()
        if not data.startswith(b"%PDF-"):
            raise RuntimeError(f"renderer produced {len(data)} bytes, not a PDF")

        import pydyf

        _PDF_HEALTH_OK = {
            "status": "healthy",
            "weasyprint": weasyprint.__version__,
            "pydyf": getattr(pydyf, "__version__", "unknown"),
            "rendered_bytes": len(data),
        }
        return _PDF_HEALTH_OK
    except Exception as e:
        logger.error("PDF healthcheck FAILED: %s: %s", type(e).__name__, e, exc_info=True)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "degraded", "error": f"{type(e).__name__}: {e}"},
        )


# `GET /disclaimer` was removed 2026-08-07. It served `settings.LEGAL_DISCLAIMER` and was
# confirmed dead: repo-wide, the path string occurred exactly once — its own definition. No
# iOS call site (`APIEndpoint`/`APIClient` never referenced it), no test, no doc. Every
# disclaimer the app shows is bundled client-side, so wiring it would have duplicated copy
# that already ships, and a route nobody calls is a route nobody keeps accurate.
# `settings.LEGAL_DISCLAIMER` itself stays — `chat_security.py` uses it to append the
# disclaimer to AI replies.


# ── Public legal pages ─────────────────────────────────────────────────────────
#
# App Store Connect requires a **Privacy Policy URL** and a **Support URL**, both of which
# must resolve to real pages a reviewer can open. They are served from here rather than from
# a separate static host so that the one custom domain (`caydexinvest.com`, already pointed at
# this service for the Apple associated-domains manifest) covers every URL Apple needs. No
# second host, no second certificate, nothing else to keep alive.
#
# ⚠️ The files live at `backend/app/templates/legal/`, NOT at the repo-root `documents/legal/`.
# `backend/Dockerfile` builds with the `backend/` directory as its context (`COPY . .`), so
# anything outside `backend/` simply does not exist in the deployed container — the route would
# 404 in production while working perfectly on a laptop. `tests/test_legal_pages.py` asserts the
# served copies still match the authored originals, so the duplication cannot drift silently.
_LEGAL_DIR = Path(__file__).resolve().parents[0] / "templates" / "legal"

_LEGAL_PAGES = {
    "privacy": "privacy.html",
    "terms": "terms.html",
    "support": "support.html",
}


def _render_legal(name: str) -> HTMLResponse:
    """Read and return a legal page, or a 404 that says which file is missing.

    Read per request rather than cached at import: these are ~10 KB, served a handful of times
    a day (App Review, and the occasional user), and a stale cache after a content edit is a
    worse failure than the read. If that ever changes, cache it — but not before.
    """
    path = _LEGAL_DIR / _LEGAL_PAGES[name]
    try:
        html = path.read_text(encoding="utf-8")
    except OSError as e:
        # Loud, because a missing legal page is an App Review rejection, and the most likely
        # cause is a deploy that did not include the file.
        logger.error(
            "Legal page %r could not be read from %s: %s: %s",
            name, path, type(e).__name__, e,
        )
        raise StarletteHTTPException(
            status_code=404, detail=f"{name} page is unavailable"
        ) from e
    return HTMLResponse(content=html)


@app.get("/privacy", tags=["Root"], include_in_schema=False)
async def privacy_policy():
    """Privacy Policy. Set as the App Store Connect Privacy Policy URL."""
    return _render_legal("privacy")


@app.get("/terms", tags=["Root"], include_in_schema=False)
async def terms_of_use():
    """Terms of Use, referenced from the in-app Legal screen."""
    return _render_legal("terms")


@app.get("/support", tags=["Root"], include_in_schema=False)
async def support_page():
    """Support page. Set as the App Store Connect Support URL.

    ASC will not accept a bare `mailto:` there, and a reviewer does open it — it is also where
    account deletion is documented, which Apple requires to be discoverable.
    """
    return _render_legal("support")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
        log_level=settings.LOG_LEVEL.lower(),
    )
