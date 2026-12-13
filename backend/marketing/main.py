#!/usr/bin/env python3
"""
marketing/main.py — the MEDIA WORKER entrypoint of the marketing engine (design doc §12).
Run as `python -m marketing.main` from `backend/` (the Dockerfile's WORKDIR).

Runs as its own Railway cron service (`marketing/railway.toml`, image `marketing/Dockerfile`)
on an HOURLY schedule, and exits within seconds on every tick that has nothing to do. The
hourly cadence is the catch-up mechanism: Railway skips a cron tick whose predecessor is
still running and does no compute-first, so a killed or skipped slot would otherwise lose
the day. Each tick asks the backend to claim an ET date in a LANE (migration 210): the
UNIQUE `(run_date, lane)` row is the claim, and the row's `stage` checkpoint is where a
resumed run continues from. Two lanes (`LANES`): `main`, the day's post, claimed through
`POST /runs/claim` from MARKETING_RUN_HOUR_ET with exactly the body it always had; and
`spotlight`, the second post on the web's spotlight days, claimed through its own literal
route `POST /lanes/spotlight/claim` from MARKETING_SPOTLIGHT_HOUR_ET (never a body field: an
older web ignores unknown fields and would claim the MAIN run). The web decides whether the
spotlight lane runs on a date (`not_scheduled` otherwise); the worker only asks.

ONE PIPELINE PER TICK (`tick_plan`): the candidates are tried in order — yesterday's resumes
first (a lane's, only before that lane's hour today: they expire then), then today's main,
then today's spotlight — each with a FRESH claim nonce, and the first one claimed is run;
the rest wait for the next tick. That keeps one tick inside WORKER_DEADLINE_SECONDS, below
the backend's stale window.

⚠️ STANDALONE BY DESIGN. Nothing under `backend/marketing/` imports `app.*`:
  * `app.config.Settings` requires SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY, and this
    container deliberately has neither — the worker holds NO Supabase key. It reaches the
    database only through the token-gated internal API and uploads media through signed
    URLs the API mints per object (least privilege: a compromised ML dependency here cannot
    read a user row or post to a brand account).
  * Importing `app.main` would start every lifespan loop a second time.
Keep it that way: stdlib + httpx only at module import; the media stages (Phases 3-4) load
their heavy imports lazily inside their stage functions.

Environment (all MARKETING_* so they never collide with the web service's variables):
  MARKETING_API_BASE_URL     https://caydexinvest.com — the web service's PUBLIC URL. (Railway private
                             networking is NOT a drop-in: the web binds IPv4 0.0.0.0, and older
                             private networks are IPv6-only.)
  MARKETING_WORKER_TOKEN     shared secret, same value as the web service's setting
  MARKETING_RUN_HOUR_ET      first hour (ET, 0-23) a tick may start today's MAIN run; default 16. The
                             web service keeps a mirror of the same name for its run-health timing:
                             change both together.
  MARKETING_SPOTLIGHT_HOUR_ET  first hour (ET) a tick may start today's SPOTLIGHT run; default 10.
                             MIRRORED on the web service under the same name (its claim gate's hour
                             rule, spotlight hour + MARKETING_MAX_RUN_ATTEMPTS <= run hour): change
                             both together. Not a whole hour 0-23, or not before
                             MARKETING_RUN_HOUR_ET → ERROR, and the spotlight lane is skipped that
                             tick (the main lane is unaffected).
  MARKETING_RUN_LANE         worker only, optional: "" (default) = both lanes; "main" or "spotlight"
                             restricts every tick of this process to that lane (manual runs, with
                             MARKETING_FORCE). Anything else → ERROR, exit 1, nothing claimed.
  MARKETING_WORKER_VERSION   free-form tag recorded on the run row; default "phase4"
  MARKETING_RENDER_THREADS   optional x264 thread count (default: the cgroup CPU quota, max 4)
  MARKETING_DRY_RUN          "true" (default) — recorded on the run; the publisher honours it
  MARKETING_FORCE            "1" bypasses the hour gate of every lane (manual runs, local testing)
  MARKETING_RUN_DATE         YYYY-MM-DD override of the ET date to claim
  SUPABASE_PUBLISHABLE_KEY   optional; sent as `apikey` on the signed-upload PUT if set. It is
                             the one Supabase value this container may hold: Supabase designs
                             the publishable key to be client-exposed (the app itself ships
                             none — it has no Supabase client). NEVER the service-role key.

Exit codes: 0 = done / nothing to do / not claimed; 1 = a stage failed (recorded on the run
as status=failed with last_error, so the first tick after MARKETING_RUN_STALE_SECONDS
re-claims and resumes, up to MARKETING_MAX_RUN_ATTEMPTS), a claim call failed (the other
candidates are still tried), or the configuration leaves nothing to claim.

A tick BEFORE a lane's window does one cheap thing for that lane: it asks the API to resume
YESTERDAY's run of that lane if — and only if — one exists and was left failed or abandoned
(a container killed after the last in-window tick). It never creates a run outside the window.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import httpx

ET = ZoneInfo("America/New_York")

logging.basicConfig(
    level=(os.environ.get("MARKETING_LOG_LEVEL") or "INFO").strip().upper(),
    format="%(asctime)s %(levelname)s marketing_worker %(message)s",
)
# httpx logs every request line at INFO — including the signed-upload URL WITH its ?token=.
# That token is a live 2-hour upload credential; it must not land in Railway logs.
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)
logger = logging.getLogger("marketing_worker")

# Mirrors RUN_STAGES in app/schemas/marketing.py. Duplicated on purpose (see the standalone
# note above); tests/test_marketing_worker.py asserts the two stay equal.
RUN_STAGES = ("planned", "selected", "scripted", "voiced", "rendered", "assets_ready")

#: The run lanes (migration 210). Mirrors RUN_LANES in app/schemas/marketing.py (standalone, like
#: RUN_STAGES); tests/test_marketing_worker.py asserts the two stay equal. The order is the tick's
#: order among candidates of one kind: main before spotlight.
LANES = ("main", "spotlight")
LANE_MAIN, LANE_SPOTLIGHT = LANES
#: Where each lane claims, under /api/v1/internal/marketing. The main lane keeps the route and the body
#: it always had (byte for byte); the spotlight lane has its OWN LITERAL route — never a `lane` body
#: field: the claim schema ignores unknown fields, so an older web would drop it and claim the MAIN run.
#: An older web answers the spotlight route 404, and the tick skips the lane (`main`).
CLAIM_PATHS: Dict[str, str] = {LANE_MAIN: "/runs/claim", LANE_SPOTLIGHT: "/lanes/spotlight/claim"}
#: A whole ET hour, as an environment string: one or two ASCII digits (no sign, no decimal point).
_HOUR_TEXT = re.compile(r"[0-9]{1,2}")

_RETRYABLE_STATUS = {502, 503, 504}
_HTTP_ATTEMPTS = 3
#: BackendClient's per-request timeout.
BACKEND_TIMEOUT_SECONDS = 30.0
#: The longest ONE backend call can take: every attempt times out, plus the 2/4/6 s back-offs.
BACKEND_CALL_WORST_SECONDS = _HTTP_ATTEMPTS * BACKEND_TIMEOUT_SECONDS + sum(2 * a for a in range(1, _HTTP_ATTEMPTS + 1))

#: Poll cadence and budget for the day's script. One generation is a draft plus at most one
#: repair, and one `generate_json` call can take ~572 s in the worst case (the web side's
#: `script_service.LEASE_SECONDS` is sized from it), so a slow generation can outlast this
#: budget: the tick then ends `failed` and the next hourly tick simply resumes polling (the web
#: side kept working meanwhile).
SCRIPT_POLL_SECONDS = 15
SCRIPT_POLL_BUDGET_SECONDS = 15 * 60
#: Hard ceiling on one tick, kept BELOW the backend's MARKETING_RUN_STALE_SECONDS (2700) so a
#: live tick can never be mistaken for an abandoned one and re-claimed underneath itself.
WORKER_DEADLINE_SECONDS = 30 * 60
#: A stage may START only with its margin of the tick left (STAGE_START_MARGINS). The media stages
#: get the largest: their worst case — voice: its shared synthesis budget + encode + probe +
#: upload (`voice.worst_case_seconds`); render: its ffmpeg timeout + download + probes + upload,
#: plus the post image's render and upload, plus the logo downloads of a template day
#: (`render.worst_case_seconds`) — plus their backend
#: calls (BACKEND_CALL_WORST_SECONDS each,
#: retries included) ends well inside MARKETING_RUN_STALE_SECONDS even when it starts at the
#: latest moment allowed, and the stage heartbeats every minute meanwhile, so its claim never looks
#: abandoned. (It can end past WORKER_DEADLINE_SECONDS on a slow backend; the stale window is the
#: bound that matters.) A stage that cannot start in time is deferred to the next tick.
#: tests/test_marketing_worker.py pins the relation for every stage. 13 min since drop 2a: the
#: render's worst case grew by a template day's logo downloads (render.worst_case_seconds: 771.25 s).
#: 14 min since 2026-11-16 (workstream C, decision 11): the post image's share doubled for the per-post art's
#: draw-then-fallback (render.IMAGE_RENDER_SECONDS 20 → 40: 791.25 s), and the art download joins it. The stale
#: window still holds: the latest render start (1800 − 840 = 960 s) + its work and calls ends well under 2700 s. The
#: web side sizes the template day against it: build + art + kicks + the voice stage ≤ 1800 − this
#: (script_service.TEMPLATE_DAY_BUDGET_SECONDS, pinned by tests/test_marketing_template_flow.py).
STAGE_START_MARGIN_SECONDS = 14 * 60
#: A quick stage (one or two backend calls) needs only a small margin: gating it on the media
#: stages' 12 minutes closed a finished day `failed` and spent an attempt for a one-second stage
#: (review 2026-09-29). `voiced`/`rendered` use the small margin on a day with nothing to make
#: (`stage_start_margin`: no video for `voiced`; no video and no post image for `rendered`).
QUICK_STAGE_MARGIN_SECONDS = 2 * 60
STAGE_START_MARGINS: Dict[str, int] = {
    "selected": QUICK_STAGE_MARGIN_SECONDS,
    "scripted": QUICK_STAGE_MARGIN_SECONDS,   # the poll is bounded by its own budget
    "voiced": STAGE_START_MARGIN_SECONDS,
    "rendered": STAGE_START_MARGIN_SECONDS,
    "assets_ready": 4 * 60,                    # read-back + create_posts, retries included
}
#: The signed-upload PUT's timeout (part of every media stage's worst case).
UPLOAD_TIMEOUT_SECONDS = 120.0


# ── pure helpers (unit-tested) ────────────────────────────────────────────────


def should_run_now(now_et: datetime, run_hour_et: int, *, force: bool = False) -> bool:
    """Gate a tick on the ET wall clock. True from `run_hour_et:00` ET until midnight ET.

    The cron schedule is UTC and does not follow DST (Railway: "schedules are based on
    UTC"), so the ET decision is made HERE, on every hourly tick, and a tick before the
    window simply exits. `force` is for manual runs.
    """
    if force:
        return True
    if not 0 <= run_hour_et <= 23:
        raise ValueError(f"run_hour_et must be 0-23, got {run_hour_et}")
    return now_et.hour >= run_hour_et


def parse_run_lane(raw: Optional[str]) -> Optional[str]:
    """MARKETING_RUN_LANE (worker only): "" — unset or blank — means every lane; "main" or "spotlight"
    (any case, padded) means that lane only. Anything else is None, which `main` refuses before any claim
    (ERROR, exit 1): a typo must never widen a manual run to both lanes."""
    if raw is None:
        return ""
    value = raw.strip().lower()
    if not value:
        return ""
    return value if value in LANES else None


def spotlight_hour_et(raw: Any, *, run_hour: int) -> Optional[int]:
    """The spotlight lane's hour from its environment string (MARKETING_SPOTLIGHT_HOUR_ET), or None —
    the lane is skipped this tick, logged at ERROR, and the main lane is unaffected (fail closed).

    Usable only as a whole hour 0-23 (one or two digits, surrounding blanks allowed) that comes BEFORE the
    main run hour: the web's claim gate opens the lane only when spotlight hour + MARKETING_MAX_RUN_ATTEMPTS
    <= MARKETING_RUN_HOUR_ET, so an hour at or after the main one could never be claimed — and it would put
    the spotlight's resume of yesterday ahead of today's main run in the tick's order."""
    text = raw.strip() if isinstance(raw, str) else ""
    if not _HOUR_TEXT.fullmatch(text) or not 0 <= int(text) <= 23:
        logger.error("MARKETING_SPOTLIGHT_HOUR_ET=%r is not a whole ET hour 0-23 — the spotlight lane is "
                     "skipped this tick (the main lane is unaffected)", str(raw)[:40])
        return None
    hour = int(text)
    if hour >= run_hour:
        logger.error("MARKETING_SPOTLIGHT_HOUR_ET=%d is not before MARKETING_RUN_HOUR_ET=%d — the spotlight "
                     "lane is skipped this tick (the web closes it too; set both services' spotlight hour "
                     "earlier)", hour, run_hour)
        return None
    return hour


def tick_plan(now_et: datetime, *, day: date, run_hour: int, spotlight_hour: Optional[int],
              force: bool = False, only_lane: str = "") -> List[Tuple[str, date, bool]]:
    """The claims one tick tries, in order, as (lane, run_date, resume_only). Pure.

    A lane whose hour has come (`should_run_now`, so `force` makes every lane's come) is a candidate for
    `day`; a lane whose hour has not come yet is a RESUME-ONLY candidate for the day before — the server
    then resumes yesterday's run of that lane if one was left failed or abandoned, and never creates one.
    The resumes come FIRST (each expires at its lane's hour today), then today's lanes; within each kind
    main before spotlight (`LANES`). `spotlight_hour` None (unusable, `spotlight_hour_et`) leaves the
    spotlight lane out; `only_lane` ("" = every lane) keeps one lane. `main` runs the first candidate the
    server hands over and tries no other: one pipeline per tick."""
    if only_lane and only_lane not in LANES:
        raise ValueError(f"unknown lane {only_lane!r}")
    hours: Dict[str, Optional[int]] = {LANE_MAIN: run_hour, LANE_SPOTLIGHT: spotlight_hour}
    lanes = [lane for lane in LANES if hours[lane] is not None and only_lane in ("", lane)]
    due = {lane: should_run_now(now_et, int(hours[lane]), force=force) for lane in lanes}  # type: ignore[arg-type]
    yesterday = day - timedelta(days=1)
    return ([(lane, yesterday, True) for lane in lanes if not due[lane]]
            + [(lane, day, False) for lane in lanes if due[lane]])


def run_lane(run: Dict[str, Any]) -> Any:
    """The lane of a run row the server handed over: its `lane`, or "main" when it carries none (a web older
    than migration 210 has only the main lane and echoes no lane). Any other value is returned as is, for the
    caller to refuse."""
    lane = run.get("lane")
    return LANE_MAIN if lane is None else lane


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def next_stage(stage: str) -> Optional[str]:
    if stage not in RUN_STAGES:
        raise ValueError(f"unknown stage {stage!r}")
    i = RUN_STAGES.index(stage)
    return RUN_STAGES[i + 1] if i + 1 < len(RUN_STAGES) else None


def env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def ffmpeg_version() -> Optional[str]:
    """First line of `ffmpeg -version`, or None when ffmpeg is not on PATH."""
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "-version"], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    first = (out.stdout or out.stderr or "").splitlines()
    return first[0].strip() if first else None


def build_manifest(
    *,
    worker_version: str,
    run_date: date,
    dry_run: bool,
    ffmpeg: Optional[str],
    fonts_dir: str,
    lane: str = LANE_MAIN,
) -> Dict[str, Any]:
    """What this image can do. Uploaded as the run's `manifest` asset so the first real
    cron tick proves the whole claim → register → signed PUT → complete path end to end,
    and so the Railway environment is inspectable from the database.

    A spotlight run's manifest also names its `lane` (the server keeps it under
    `<run_date>/spotlight/`, so the public object says which run it belongs to); a MAIN run's
    carries no lane key — its bytes, and so its content-addressed path, are what they always were.

    ⚠️ DETERMINISTIC: the bytes are hashed into the object's content-addressed path, so this
    must depend only on the image and the run — never a clock, PID, hostname or counter. A
    timestamp in here minted a NEW public object and asset row on every re-claimed attempt
    (up to MARKETING_MAX_RUN_ATTEMPTS a day) and made the "already ready" branch of
    `stage_preflight` dead code. The generation time travels in the asset row's `metadata`,
    which is not hashed."""
    if lane not in LANES:
        raise ValueError(f"unknown lane {lane!r}")
    fonts: List[str] = []
    fonts_error: Optional[str] = None
    try:
        fonts = sorted(f for f in os.listdir(fonts_dir) if f.lower().endswith((".ttf", ".otf")))
    except OSError as e:
        # Loud, not silent: a missing/unreadable fonts dir means libass will fall back to
        # DejaVu in a published clip. The manifest carries the reason.
        fonts_error = f"{type(e).__name__}: {e}"
        logger.warning("fonts dir %s unreadable: %s", fonts_dir, fonts_error)
    # The manifest lands in a PUBLIC bucket, so it carries only what the pipeline needs to
    # know about itself (interpreter + ffmpeg versions, fonts) — no kernel/glibc fingerprint.
    manifest: Dict[str, Any] = {
        "worker_version": worker_version,
        "run_date": run_date.isoformat(),
        "dry_run": dry_run,
        "python": platform.python_version(),
        "ffmpeg": ffmpeg,
        "fonts_dir": fonts_dir,
        "fonts": fonts,
        "fonts_error": fonts_error,
        "stages_implemented": [name for name, _fn in MEDIA_STAGES],
    }
    if lane != LANE_MAIN:
        manifest["lane"] = lane
    return manifest


# ── the API client ────────────────────────────────────────────────────────────


class WorkerAPIError(RuntimeError):
    """A backend call failed. `status` / `error_code` are set when the backend answered with
    the structured error contract, so callers can branch on the code instead of the text."""

    def __init__(self, message: str, *, status: Optional[int] = None,
                 error_code: Optional[str] = None) -> None:
        super().__init__(message)
        self.status = status
        self.error_code = error_code


#: 409 from the backend: this tick no longer holds the run (it was closed, re-claimed after
#: going stale, or its date left the today/yesterday ET window). Nothing is ours to record:
#: every write after the claim carries `X-Marketing-Claim` and the server fences it on that
#: claim (attempts + nonce), so a failure PATCH would be refused with the same 409.
RUN_NOT_HELD = "MARKETING_RUN_NOT_HELD"


class SkipRun(Exception):
    """A stage decided the day has nothing to publish (a rest day, or a `rejected` script —
    see REJECTION_SKIP_REASONS). The run is closed `skipped` — terminal — with `reason` in
    `metadata.skip_reason`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class WorkerDeferred(RuntimeError):
    """The backend asked us to come back later (the writer failed transiently, or the poll
    budget ran out). The run ends `failed`; the next hourly tick re-claims and resumes."""


class BackendClient:
    """Thin client for `/api/v1/internal/marketing/*`. Every call is idempotent by contract,
    so transient 5xx / connection errors are retried a few times with a short backoff."""

    def __init__(self, base_url: str, token: str, *, timeout: float = BACKEND_TIMEOUT_SECONDS) -> None:
        self._client = httpx.Client(
            base_url=base_url.rstrip("/") + "/api/v1/internal/marketing",
            headers={"X-Marketing-Worker-Token": token, "User-Agent": "caydex-marketing-worker"},
            timeout=timeout,
        )

    def hold(self, run: Dict[str, Any], claim_nonce: str) -> None:
        """Present THIS claim on every later call (`X-Marketing-Claim: <attempts>.<nonce>`).
        The server fences each write on it, so a tick whose run was re-claimed meanwhile gets
        409 MARKETING_RUN_NOT_HELD instead of writing over the new holder."""
        self._client.headers["X-Marketing-Claim"] = f"{int(run.get('attempts') or 0)}.{claim_nonce}"

    def close(self) -> None:
        self._client.close()

    def _call(self, method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
        last: Optional[BaseException] = None
        for attempt in range(1, _HTTP_ATTEMPTS + 1):
            try:
                resp = self._client.request(method, path, **kwargs)
            except httpx.TransportError as e:
                last = e
                logger.warning("backend %s %s transport error (attempt %d): %s", method, path, attempt, e)
                time.sleep(2 * attempt)
                continue
            if resp.status_code in _RETRYABLE_STATUS:
                last = WorkerAPIError(f"{method} {path} -> {resp.status_code}")
                logger.warning("backend %s %s -> %s (attempt %d)", method, path, resp.status_code, attempt)
                time.sleep(2 * attempt)
                continue
            if resp.status_code >= 400:
                # Structured error contract: surface error_code + message, never a bare status.
                try:
                    body = resp.json()
                except ValueError:
                    body = {"message": resp.text[:500]}
                code = body.get("error_code") if isinstance(body, dict) else None
                message = body.get("message", "") if isinstance(body, dict) else ""
                raise WorkerAPIError(
                    f"{method} {path} -> {resp.status_code} {code or '?'}: {message}",
                    status=resp.status_code, error_code=code if isinstance(code, str) else None,
                )
            return resp.json()
        raise WorkerAPIError(f"{method} {path} failed after {_HTTP_ATTEMPTS} attempts: {last}")

    #: What THIS worker image can render, declared on every claim (drop 1). The server records it on
    #: the run it hands over and freezes `image` post formats only for a run whose holder declared
    #: "post_image" (`render.py` renders the 4:5 post image) — an older image, which declares nothing,
    #: keeps getting text posts. "news_templates" (drop 2a): this image draws a TEMPLATE script (the
    #: per-line video with its opening card, the `image_spec` post image, the logos) — the server
    #: starts a company-news day only for a run whose holder declared it; an older image gets the
    #: lesson. "layouts_2b" (drop 2b): this image also draws the `pair` and `grid` template images
    #: (cards.SHIPPED_LAYOUTS lists them) — without it the server drops company_stakes and
    #: theme_explainer from the day's chain (a drop-2a image would refuse their image and fail the day).
    #: "video_v2" (Batch 2, 2026-10-19): this image draws the VIDEO FEATURES the server freezes into
    #: the run (`video_features` in the script read-back: a lesson's hook card, a template's data card,
    #: the push-in on card 0) and the end card the read-back names (`end_card_cta`) — the server
    #: freezes features only for a run whose holder declared it; an older image keeps today's video.
    #: "layout_feature" (2026-11-15, the spotlight series): this image draws the `feature` template image
    #: (cards.SHIPPED_LAYOUTS lists it: the art band with the kicker and the logo plate, the figure, its
    #: label, the headline and the fact rows) — without it the server drops the series whose picture is a
    #: feature layout from the day's chain, freezes such a picture's posts as text, and refuses a feature
    #: picture registered by this run's holder.
    #: "post_art" (2026-11-16, workstream C — per-post art, owner decisions 2026-11-15): this image downloads,
    #: verifies and draws the read-back's `art` (`art.resolve_art`) on the `feature` picture's band and on a template
    #: video's opening card, burning `cards.ART_LABEL` and declaring what it drew (`metadata.art_sha256` /
    #: `metadata.opening_art_sha256`) — the server makes art only for a holder that declared it, so an older image
    #: never costs a picture nobody draws. Appended LAST, and never required anywhere: art is optional, and a worker
    #: that cannot draw it draws today's media.
    #: "look_v23" (2026-11-19, the restyle news-v23): this image draws a `rows` row's ticker chip and the Money Map
    #: plate's ticker chip (the server strips both from a holder that does not declare it), and draws the look's own
    #: strings only for a read-back carrying `cards.LOOK` (`cards.new_look`). Appended LAST.
    #: "theme_angles" (2026-11-20, news-v23 phase 3 — the weekly theme post): this image draws the `ranked` picture
    #: (angle 2, a theme's members by market value), the theme grid's ticker chips, decoration and sub-line break, and
    #: the theme's list cover (the server sends none of them to a holder that does not declare it). Appended LAST.
    #: "video_v3" (news-v26, 2026-11-28 — owner decisions on Alphabet's 13F spotlight video): this image draws the 13F
    #: BUILD-UP (`build_up`: the cover's list revealed one row per narration line, `cards.cards_for_script(build_up=)`,
    #: `video.build_up_timeline`) and the SHORT END CARD (`short_end`: the store CTA beside a drawn download icon, the
    #: one disclaimer sentence and the date, `cards.end_card`), narrates the frozen store line LAST over it
    #: (`voice.synthesize_with_store_line`), fences its narration against the read-back (`render.plan_video`) and
    #: DECLARES its timeline on the video (`metadata.build_up` / `build_up_fallback` / `end_line`). The NINTH: only a
    #: web whose claim takes 16 (live since news-v23 phase 3) accepts nine — an older web drops it with a WARNING and
    #: freezes neither feature (today's video). Appended LAST, never required. It also draws "Download Caydex on the
    #: App Store" (`cards.DOWNLOAD_CTA`, owner 2026-12-03), which a news-v26 web names in `end_card_cta` on a live day
    #: only to a holder declaring this capability.
    #: "build_up_bars" (news-v27, 2026-12-04 — owner: "how a company make money video … step by step, top down"; loss
    #: years too): this image draws the MONEY MAP build-up (`build_up` for a `money_map` script: the picture's own
    #: `image_spec` laid out once on the video frame — `news_layouts.bars_cover_image` — frame k its header and panels
    #: 1..k, one per narration line). The TENTH, inside the claim's 16 bound; an older web drops it with a WARNING, and
    #: a web freezes a Money Map build-up only for a holder that declares it beside video_v3. Appended LAST, never
    #: required: without it a Money Map video is today's.
    #: "video_v4" (2026-12-05 — owner: "do first 2 second fix", "sound effects yes"): this image draws the frozen
    #: video features `entrance` (card 0's body slides in over its first half second, the narration's leading silence
    #: cut — motion.py, render.write_entrance, voice.shape_narration) and `sfx` (code-generated unpitched sound
    #: effects mixed under the narration, the narration raised to a fixed peak — sfx.py). The ELEVENTH, inside the
    #: claim's 16 bound; an older web drops it with a WARNING and freezes neither. Appended LAST, never required:
    #: without it a video is today's (cards.video_features reads an unknown feature as NONE, so the web must never
    #: name either to a holder that does not declare it).
    #: Mirrors app.schemas.marketing.WORKER_CAPABILITIES (standalone: no `app.*` import);
    #: tests/test_marketing_worker.py pins the two equal.
    #: "video_v5" (2026-12-05, owner: "series names and badges: yes"): this worker draws the SERIES BADGE
    #: (cards.series_badge / _with_series_badge, look.draw_series_badge). The TWELFTH, appended LAST, never required.
    #: "video_v6" (2026-12-06, owner: "Yes, as recommended"): this worker reads the ANIMATED Money Map's feature
    #: (`mm_animated`, the read-back's `mm_anim` block) — any animation it cannot draw falls back to today's build-up
    #: video with a declared reason. The THIRTEENTH, appended LAST, ALWAYS declared (a fixed constant, never varied
    #: per host), never required.
    #: "build_up_lists" (2026-12-08, news-v29 — owner: "it should show each card step by step"): this worker draws the
    #: ROSTER build-up (Congress Count and the Form 4 lists: the cover's rows revealed one per narration line —
    #: news_layouts.list_build_up_cover). The FOURTEENTH, appended LAST, never required.
    #: "lesson_v2" (2026-12-12 — owner: "Two-lane animated", "Split MYTH vs FACT panel"): the Myth vs Fact lesson's split
    #: picture and two-lane animation (marketing/anim_lesson.py). The 16th and last slot the claim takes.
    #: "safe_zone_v1" (2026-12-10, news-v30 — owner: "we should avoid these area"): every 9:16 card clear of the
    #: platforms' top icons and button rail, and the news-v30 covers' rows (theme 6, 13F 5, every stake, Congress 5).
    WORKER_CAPABILITIES = ("post_image", "news_templates", "layouts_2b", "video_v2", "layout_feature", "post_art",
                           "look_v23", "theme_angles", "video_v3", "build_up_bars", "video_v4", "video_v5",
                           "video_v6", "build_up_lists", "safe_zone_v1", "lesson_v2")

    def claim_run(
        self, run_date: date, worker_version: str, dry_run: bool, *,
        claim_nonce: Optional[str] = None, resume_only: bool = False, lane: str = LANE_MAIN,
    ) -> Dict[str, Any]:
        """Claim `run_date` in `lane`. The body is the same for both lanes (and, for the main lane, the
        body it always was); only the route names the lane (CLAIM_PATHS)."""
        path = CLAIM_PATHS.get(lane)
        if path is None:
            raise ValueError(f"unknown lane {lane!r}")
        body: Dict[str, Any] = {
            "run_date": run_date.isoformat(), "worker_version": worker_version,
            "dry_run": dry_run, "resume_only": resume_only,
            "capabilities": list(self.WORKER_CAPABILITIES),
        }
        if claim_nonce:
            body["claim_nonce"] = claim_nonce
        return self._call("POST", path, json=body)

    def list_assets(self, run_id: str) -> Dict[str, Any]:
        """`{voice_asset_id, assets}`: the run's READY assets, as the server verified them."""
        return self._call("GET", f"/runs/{run_id}/assets")

    def update_run(self, run_id: str, **fields: Any) -> Dict[str, Any]:
        return self._call("PATCH", f"/runs/{run_id}", json=fields)

    def register_asset(self, run_id: str, **fields: Any) -> Dict[str, Any]:
        return self._call("POST", f"/runs/{run_id}/assets", json=fields)

    def complete_asset(self, asset_id: str) -> Dict[str, Any]:
        return self._call("POST", f"/assets/{asset_id}/complete")

    def create_posts(self, run_id: str, posts: List[Dict[str, Any]]) -> Dict[str, Any]:
        return self._call("POST", f"/runs/{run_id}/posts", json={"posts": posts})

    def kick_script(self, run_id: str) -> Dict[str, Any]:
        """Idempotent kick-and-poll: always 200 with a `status` body (see the backend's
        ScriptKickResponse). Content outcomes are never HTTP errors."""
        return self._call("POST", f"/runs/{run_id}/script")


def upload_signed(upload: Dict[str, Any], data: bytes, *, apikey: Optional[str] = None) -> None:
    """PUT the bytes to the Storage signed-upload URL the API minted.

    Wire shape = supabase-py's `upload_to_signed_url`: multipart field `file` carrying
    (filename, bytes, content-type), `x-upsert: false` (paths are immutable — a second PUT to
    an existing key must fail, not overwrite). The `?token=` in the URL is the authorisation;
    the publishable `apikey` is added only if provided.
    """
    headers = {"x-upsert": "false"}
    if apikey:
        headers["apikey"] = apikey
    filename = upload["path"].rsplit("/", 1)[-1]
    with httpx.Client(timeout=UPLOAD_TIMEOUT_SECONDS) as c:
        resp = c.put(
            upload["url"],
            files={"file": (filename, data, upload["content_type"])},
            headers=headers,
        )
    if resp.status_code == 409:
        # The key is immutable and the object is already there — a previous tick's PUT landed
        # but its `complete` never ran. Not an error: `complete_asset` verifies its size and
        # content type next.
        logger.info("signed upload PUT %s -> 409 (already exists); continuing to complete", upload["path"])
        return
    if resp.status_code >= 400:
        raise WorkerAPIError(
            f"signed upload PUT {upload['path']} -> {resp.status_code}: {resp.text[:300]}"
        )


# ── stages ────────────────────────────────────────────────────────────────────


def stage_preflight(api: BackendClient, run: Dict[str, Any], ctx: Dict[str, Any]) -> None:
    """Phase 1: prove the plumbing. Builds the image manifest, registers it as an asset,
    PUTs it through the signed URL, and asks the API to verify + mark it ready."""
    manifest = build_manifest(
        worker_version=ctx["worker_version"],
        run_date=date.fromisoformat(run["run_date"]),
        dry_run=ctx["dry_run"],
        ffmpeg=ffmpeg_version(),
        fonts_dir=ctx["fonts_dir"],
        lane=run_lane(run),
    )
    payload = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
    reg = api.register_asset(
        run["id"],
        kind="manifest", ext="json", sha256=sha256_hex(payload), bytes=len(payload),
        # NOT in the hashed payload (see build_manifest): the server keeps the first
        # registration's metadata, so this records when these bytes were first produced.
        metadata={"stage": "preflight", "generated_at": datetime.now(ET).isoformat()},
    )
    asset = reg["asset"]
    if reg.get("upload"):
        upload_signed(reg["upload"], payload, apikey=ctx.get("apikey"))
        api.complete_asset(asset["id"])
        logger.info("preflight manifest uploaded path=%s bytes=%d", asset["storage_path"], len(payload))
    else:
        logger.info("preflight manifest already ready path=%s", asset["storage_path"])
    voice_env = voice_readiness(ctx["fonts_dir"])
    if not voice_env["ready"]:
        # Loud before the day is spent: the voice stage would fail on exactly this later.
        logger.error("preflight: the voice stage cannot run in this image: %s", voice_env["problems"])
    render_env = render_readiness(ctx["fonts_dir"])
    if not render_env["ready"]:
        logger.error("preflight: the render stage cannot run in this image: %s", render_env["problems"])
    if render_env.get("anim_problems"):
        # never a gate: an animation this image cannot render falls back to today's build-up video (render_failed)
        logger.warning("preflight: the animated Money Map cannot render in this image (today's build-up video will "
                       "be rendered instead): %s", render_env["anim_problems"])
    api.update_run(
        run["id"],
        # Run metadata (service-role only), NOT the public manifest: the memory limit and model
        # revisions describe this container, and the manifest must stay deterministic.
        metadata={"preflight": {"ffmpeg": manifest["ffmpeg"], "fonts": manifest["fonts"],
                                "python": manifest["python"], "voice": voice_env,
                                "render": render_env}},
        timings={"preflight_s": round(time.monotonic() - ctx["t0"], 3)},
    )


def voice_readiness(fonts_dir: str) -> Dict[str, Any]:
    """What the `voiced` stage needs, checked WITHOUT importing torch: the Kokoro package and
    spaCy model are installed, the baked weights are in HF_HOME, the caption face is present;
    plus the container's memory limit (cgroup v2) and the baked model revisions."""
    import importlib.util

    problems: List[str] = []
    for mod in ("kokoro", "misaki", "en_core_web_sm"):
        if importlib.util.find_spec(mod) is None:
            problems.append(f"python package {mod} missing")
    hf_home = os.environ.get("HF_HOME") or os.path.expanduser("~/.cache/huggingface")
    weights = os.path.join(hf_home, "hub", "models--hexgrad--Kokoro-82M")
    voice_name = (os.environ.get("MARKETING_TTS_VOICE") or "af_heart").strip() or "af_heart"
    if not os.path.isdir(weights):
        problems.append(f"Kokoro weights not baked under {hf_home}")
    else:
        # The image bakes ONE voice (the Dockerfile's warm-up); with HF_HUB_OFFLINE any other
        # MARKETING_TTS_VOICE fails every tick with a misleading "check your connection".
        snapshots = os.path.join(weights, "snapshots")
        try:
            baked = any(os.path.isfile(os.path.join(snapshots, rev, "voices", f"{voice_name}.pt"))
                        for rev in os.listdir(snapshots))
        except OSError:
            baked = False
        if not baked:
            problems.append(f"voice {voice_name!r} is not baked into the image (voices/{voice_name}.pt)")
    if not os.path.isfile(os.path.join(fonts_dir, "Inter-Bold.ttf")):
        problems.append("Inter-Bold.ttf missing from the fonts dir")
    memory = None
    try:
        with open("/sys/fs/cgroup/memory.max", encoding="utf-8") as f:
            raw = f.read().strip()
        memory = raw if raw == "max" else f"{int(raw) // (1024 * 1024)} MiB"
    except (OSError, ValueError):
        pass
    revisions = None
    try:
        with open(os.path.join(hf_home, "revisions.json"), encoding="utf-8") as f:
            revisions = json.load(f)
    except (OSError, ValueError):
        pass
    return {"ready": not problems, "problems": problems, "memory_limit": memory,
            "hf_offline": os.environ.get("HF_HUB_OFFLINE") == "1", "revisions": revisions}


#: The ffmpeg filters the render needs (Debian bookworm's 5.1 build has them all): EVERY filter name
#: `video.build_argv` can emit — the card chains, the crossfades, the captions, the padded audio and (Batch 2)
#: the push-in's upscale → zoompan → tpad. tests/test_marketing_worker.py parses the filtergraph of a push-in
#: render and fails on a name missing here (VR-1: a slimmed ffmpeg without zoompan passed this preflight).
#: 2026-12-05: `amix` mixes the SFX bed under the narration (`sfx`; bookworm's 5.1.9 has its `normalize` option).
RENDER_FILTERS = ("setsar", "scale", "format", "loop", "setpts", "fps", "xfade", "ass", "apad", "zoompan", "tpad",
                  "amix")
#: 2026-12-06 (the ANIMATED Money Map, `video_v6`): the filters ONLY the animation's ffmpeg runs add (the two-pass
#: loudness, the true-peak measure, a quieter remux) — mirror of video.ANIM_FILTERS, pinned equal, and derived by the
#: VR-1-style test that parses the real anim filtergraphs (tests/test_marketing_anim_video.py). The preflight reports a
#: missing one in `anim_problems` (a WARNING) — never in `problems`: a static render does not need them, and at render
#: time the missing filter fails the animation (`render_failed`) and today's build-up video is rendered instead.
ANIM_FILTERS = ("aresample", "loudnorm", "ebur128", "volume")


def render_readiness(fonts_dir: str) -> Dict[str, Any]:
    """What the `rendered` stage needs, checked cheaply: ffmpeg/ffprobe with the filters it uses,
    Pillow with raqm (the layout engine text is measured with on Linux — a BASIC-layout image
    would wrap differently from every preview), the caption face and the brand logo. 2026-12-06: `anim_problems` —
    what the ANIMATED Money Map alone needs (ANIM_FILTERS), reported apart: never part of `ready`."""
    problems: List[str] = []
    anim_problems: List[str] = []
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        problems.append("ffmpeg/ffprobe missing")
    else:
        try:
            out = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True, text=True,
                                 timeout=15, check=False).stdout
            names = {line.split()[1] for line in out.splitlines() if len(line.split()) > 2}
            missing = [f for f in RENDER_FILTERS if f not in names]
            if missing:
                problems.append(f"ffmpeg lacks filter(s) {missing}")
            anim_missing = [f for f in ANIM_FILTERS if f not in names]
            if anim_missing:
                anim_problems.append(f"ffmpeg lacks the animated Money Map's filter(s) {anim_missing}")
        except (OSError, subprocess.SubprocessError) as e:
            problems.append(f"ffmpeg -filters failed: {type(e).__name__}")
    raqm = False
    try:
        from PIL import features

        raqm = bool(features.check("raqm"))
    except Exception as e:  # noqa: BLE001 — reported below, never raised from a preflight
        problems.append(f"Pillow unavailable: {type(e).__name__}")
    if not raqm:
        problems.append("Pillow has no raqm layout engine")
    if not os.path.isfile(os.path.join(fonts_dir, "Inter-Bold.ttf")):
        problems.append("Inter-Bold.ttf missing from the fonts dir")
    if not os.path.isfile(os.path.join(os.path.dirname(fonts_dir.rstrip("/")), "brand", "caydex-logo.png")):
        problems.append("brand logo missing (assets/brand/caydex-logo.png)")
    return {"ready": not problems, "problems": problems, "raqm": raqm, "anim_problems": anim_problems}


#: `rejected` kick body `reason` → the run's `metadata.skip_reason`. A `rejected` day is not
#: always a compliance verdict: a writer outage exhausts the generation cap too, and labelling
#: that `content_rejected` pointed an operator at the prompts instead of the key or the model.
#: Values are mapped to FIXED strings here — a server string never reaches the ledger verbatim.
REJECTION_SKIP_REASONS: Dict[str, str] = {
    "content": "content_rejected",
    "writer_unavailable": "writer_unavailable",
    "empty_pool": "empty_pool",
    "source_ineligible": "source_ineligible",
    # A spotlight day whose series chain found no record (migration 210, 2026-11-15): the day skips — never
    # the lesson. Not an operator problem (no key, model or corpus to fix).
    "nothing_qualified": "nothing_qualified",
}
#: What a `rejected` body with no (or an unrecognised) `reason` is recorded as — the only
#: meaning an older web service could have had.
DEFAULT_REJECTION_SKIP_REASON = "content_rejected"
#: Reasons an operator must act on (a key, a model, the corpus) — logged at ERROR.
_OPERATOR_REJECTIONS = {"writer_unavailable", "empty_pool"}
#: Reasons that are an ordinary outcome of the calendar, not a problem — logged at INFO (a spotlight day
#: whose chain found no record; the weekly digest reports it). Every other rejection is a WARNING.
_ROUTINE_REJECTIONS = {"nothing_qualified"}


def rejection_skip_reason(run_id: str, state: Dict[str, Any]) -> str:
    """Map a `rejected` kick body to the run's skip_reason (contract: the kick's `reason`)."""
    reason = state.get("reason")
    skip = REJECTION_SKIP_REASONS.get(reason) if isinstance(reason, str) else None
    if skip is None:
        # Backward compatible, but never silent: an unknown value means the two halves of the
        # contract drifted, and the day is being labelled with a guess.
        logger.warning(
            "script REJECTED run_id=%s with %s rejection reason %s — recording skip_reason=%s",
            run_id, "no" if reason is None else "an unknown", repr(reason)[:120],
            DEFAULT_REJECTION_SKIP_REASON,
        )
        skip = DEFAULT_REJECTION_SKIP_REASON
    level = (logging.ERROR if skip in _OPERATOR_REJECTIONS
             else logging.INFO if skip in _ROUTINE_REJECTIONS else logging.WARNING)
    logger.log(level, "script REJECTED run_id=%s skip_reason=%s source=%s violations=%s",
               run_id, skip, state.get("source_ref"), state.get("violations"))
    return skip


def _script_state(api: BackendClient, run: Dict[str, Any]) -> Dict[str, Any]:
    state = api.kick_script(run["id"])
    status = state.get("status")
    if status == "rest_day":
        raise SkipRun("rest_day")
    if status == "rejected":
        raise SkipRun(rejection_skip_reason(run["id"], state))
    return state


def accepted_script(api: BackendClient, run: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """The day's ACCEPTED script, for any stage after the `scripted` checkpoint.

    `ctx` is per-process, and a resumed run SKIPS the stage that filled it — so a stage that
    read `ctx["script"]` directly would KeyError on every re-claim after the checkpoint until
    the attempts ran out, with an accepted script sitting on the server. This re-derives it
    from the idempotent kick (an ACCEPTED row is immutable, so the kick returns the same
    script) and caches it in `ctx`. `run_pipeline` calls it before the first stage after
    `scripted`, so such a stage may rely on `ctx["script"]`.

    Past the checkpoint anything but `accepted` + a script is an inconsistency, and fails
    loudly: never re-enter the poll loop, never treat `generating` as "wait".

    Phase 3+ outputs (an audio asset read by render) follow the same rule: re-derive them from
    the server's `ready` asset rows, never from `ctx`.
    """
    cached = ctx.get("script")
    if isinstance(cached, dict) and cached:
        return cached
    state = api.kick_script(run["id"])
    status = state.get("status")
    script = state.get("script")
    if status != "accepted" or not isinstance(script, dict) or not script:
        raise WorkerAPIError(
            f"run {run['id']} is past the `scripted` checkpoint but the script kick answered "
            f"status={status!r} with{'' if script else 'out'} a script"
        )
    ctx["script"] = script
    _remember_selection(ctx, state)
    logger.info("script re-derived for resumed run_id=%s outlets=%s", run["id"], script.get("outlets"))
    return script


def _remember_selection(ctx: Dict[str, Any], state: Dict[str, Any]) -> None:
    """The kick carries the day's `template_id` / `source_ref` at its top level, beside the script
    (the run row's mirror of them is best-effort). The render records the template; keep both
    from the SAME accepted answer the script came from."""
    for key in ("template_id", "source_ref"):
        if isinstance(state.get(key), str):
            ctx[key] = state[key]


def stage_select(api: BackendClient, run: Dict[str, Any], ctx: Dict[str, Any]) -> None:
    """Phase 2: ask the backend to pick today's Learn item (the first kick selects and starts
    the writer). The worker never chooses content — it cannot read the corpus, and must not."""
    state = _script_state(api, run)
    ctx["script_state"] = state
    logger.info("selected run_id=%s source=%s template=%s status=%s", run["id"],
                state.get("source_ref"), state.get("template_id"), state.get("status"))


def stage_script(api: BackendClient, run: Dict[str, Any], ctx: Dict[str, Any]) -> None:
    """Phase 2: poll until the day's script is accepted (or rejected — skip the day)."""
    budget_end = min(
        time.monotonic() + SCRIPT_POLL_BUDGET_SECONDS,
        ctx["t0"] + WORKER_DEADLINE_SECONDS - 60,
    )
    polls = 0
    while True:
        state = _script_state(api, run)
        polls += 1
        status = state.get("status")
        if status == "accepted" and state.get("script"):
            ctx["script"] = state["script"]
            _remember_selection(ctx, state)
            logger.info("script ACCEPTED run_id=%s outlets=%s after %d poll(s)", run["id"],
                        state["script"].get("outlets"), polls)
            return
        if status == "deferred":
            raise WorkerDeferred(
                f"writer deferred for {state.get('retry_after_seconds')}s — the next tick resumes"
            )
        if status != "generating":
            raise WorkerAPIError(f"unexpected script status {status!r}")
        if time.monotonic() + SCRIPT_POLL_SECONDS > budget_end:
            raise WorkerDeferred(f"script still generating after {polls} polls — the next tick resumes")
        time.sleep(SCRIPT_POLL_SECONDS)


# Ordered (completed-stage-name, fn). A stage runs when the run's checkpoint is BEFORE its
# name: selection and the script (Phase 2), the voice (Phase 3), the render and the posts (Phase 4).
# A stage never trusts `ctx` for what an EARLIER stage produced — a resumed run skipped that
# stage. `run_pipeline` re-derives the script (`accepted_script`) before any stage after
# `scripted`; media a later stage needs comes from the server's `ready` asset rows.
def stage_voice(api: BackendClient, run: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Phase 3: Kokoro narration + word timings (marketing/voice.py). Imported here, lazily,
    so a tick that never reaches this stage never imports even the light half of it."""
    from marketing import voice

    return voice.stage_voice(api, run, ctx, skip=SkipRun, uploader=upload_signed, hasher=sha256_hex)


def stage_render(api: BackendClient, run: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Phase 4: the day's video, and (drop 1) its 4:5 post image (marketing/render.py), lazily
    imported like the voice stage."""
    from marketing import render

    return render.stage_render(api, run, ctx, skip=SkipRun, uploader=upload_signed, hasher=sha256_hex)


def stage_posts(api: BackendClient, run: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Phase 4: record the day's posts; the server writes their captions and holds them for review."""
    from marketing import render

    return render.stage_posts(api, run, ctx, skip=SkipRun)


MEDIA_STAGES: List[Tuple[str, Callable[[BackendClient, Dict[str, Any], Dict[str, Any]], Optional[Dict[str, Any]]]]] = [
    ("selected", stage_select),
    ("scripted", stage_script),
    ("voiced", stage_voice),
    ("rendered", stage_render),
    ("assets_ready", stage_posts),
]


def _close_skipped(api: BackendClient, run: Dict[str, Any], reason: str) -> str:
    api.update_run(run["id"], status="skipped", finished=True, metadata={"skip_reason": reason})
    logger.info("run_id=%s closed SKIPPED reason=%s", run["id"], reason)
    return "skipped"


def stage_start_margin(name: str, ctx: Dict[str, Any]) -> int:
    """How much of the tick a stage needs left to START (STAGE_START_MARGINS). A media stage with
    nothing to make takes the quick margin: `voiced` on a day no outlet gets the video, `rendered`
    on a day no outlet gets the video or the post image (drop 1; an image-only day keeps the full
    margin — its render and upload are not a one-second stage)."""
    margin = STAGE_START_MARGINS.get(name, STAGE_START_MARGIN_SECONDS)
    if name in ("voiced", "rendered"):
        from marketing import render

        script = ctx.get("script") if isinstance(ctx.get("script"), dict) else {}
        try:
            used = set(render.outlet_formats(script).values())
        except render.RenderInputError as e:
            # The stage itself fails loudly on it; never start it short of time meanwhile.
            logger.warning("stage %s: the script's formats do not read (%s) — keeping the full margin", name, e)
            return margin
        needs = {"video"} if name == "voiced" else {"video", "image"}
        if not used & needs:
            return QUICK_STAGE_MARGIN_SECONDS
    return margin


def memory_timings(stage: str) -> Dict[str, float]:
    """Peak memory so far, in MiB, for the stage's checkpoint `timings` (the voice child and the
    ffmpeg child are separate processes, so RUSAGE_CHILDREN is where the media stages show up;
    cgroup v2 `memory.peak` is the whole container's peak where the kernel has it). The 4 GB
    sizing is checked against these numbers, not against the configured limit."""
    out: Dict[str, float] = {}
    try:
        import resource

        scale = 1.0 / (1024 * 1024) if sys.platform == "darwin" else 1.0 / 1024   # bytes vs KiB
        out[f"{stage}_children_maxrss_mb"] = round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * scale, 1)
        out[f"{stage}_self_maxrss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale, 1)
    except (ImportError, OSError, ValueError):
        pass
    try:
        with open("/sys/fs/cgroup/memory.peak", encoding="utf-8") as f:
            out[f"{stage}_cgroup_peak_mb"] = round(int(f.read().strip()) / (1024 * 1024), 1)
    except (OSError, ValueError):
        pass
    return out


def run_pipeline(api: BackendClient, run: Dict[str, Any], ctx: Dict[str, Any]) -> str:
    """Execute the stages the run has not completed yet. Returns the final run status."""
    stage_preflight(api, run, ctx)

    completed = run.get("stage") or "planned"
    for name, fn in MEDIA_STAGES:
        if RUN_STAGES.index(name) <= RUN_STAGES.index(completed):
            logger.info("stage %s already complete — resuming past it", name)
            continue
        if RUN_STAGES.index(name) > RUN_STAGES.index("scripted"):
            # A resume skipped `stage_script`, which is what filled ctx["script"] — re-derive it
            # (a no-op on a fresh run). Outside the SkipRun catch on purpose: past the checkpoint
            # the script is accepted and immutable, so anything else is a failure, not a verdict.
            accepted_script(api, run, ctx)
        elapsed = time.monotonic() - ctx["t0"]
        margin = stage_start_margin(name, ctx)
        if elapsed > WORKER_DEADLINE_SECONDS - margin:
            # Every stage starts inside the tick's budget, so no stage can run past
            # MARKETING_RUN_STALE_SECONDS and meet a re-claimer mid-write (the claim fence
            # would refuse its writes anyway — this keeps it from spending the work).
            raise WorkerDeferred(f"{elapsed:.0f}s into the tick, too late to start stage {name} "
                                 f"(it needs {margin}s)")
        t = time.monotonic()
        logger.info("stage %s: start", name)
        try:
            produced = fn(api, run, ctx)
        except SkipRun as skip:
            # Caught BEFORE the checkpoint: a skip is a verdict on the day, not a finished stage.
            return _close_skipped(api, run, skip.reason)
        checkpoint: Dict[str, Any] = {"stage": name, "timings": {f"{name}_s": round(time.monotonic() - t, 3),
                                                                 **memory_timings(name)}}
        if produced:
            # What the stage produced rides in the SAME PATCH as its checkpoint (e.g. the voiced
            # stage's voice_asset_id): a resume can never see the stage without its output.
            checkpoint["metadata"] = produced
        api.update_run(run["id"], **checkpoint)
        completed = name
        logger.info("stage %s: done in %.1fs", name, time.monotonic() - t)

    if completed != RUN_STAGES[-1]:
        # Every stage exists since Phase 4; reaching here means MEDIA_STAGES and RUN_STAGES
        # drifted apart. Never claim media_ready for a run whose posts may not exist.
        raise RuntimeError(f"pipeline ended at stage {completed!r}, not {RUN_STAGES[-1]!r}")
    api.update_run(run["id"], status="media_ready", finished=True)
    return "media_ready"


# ── main ──────────────────────────────────────────────────────────────────────


def main(argv: Optional[List[str]] = None) -> int:
    base_url = os.environ.get("MARKETING_API_BASE_URL", "").strip()
    token = os.environ.get("MARKETING_WORKER_TOKEN", "").strip()
    if not base_url or not token:
        logger.error("MARKETING_API_BASE_URL and MARKETING_WORKER_TOKEN must be set")
        return 1

    raw_lane = os.environ.get("MARKETING_RUN_LANE", "")
    only_lane = parse_run_lane(raw_lane)
    if only_lane is None:
        logger.error("MARKETING_RUN_LANE=%r is not a lane — set it to %s, or leave it blank for every lane; "
                     "nothing claimed", raw_lane[:40], " or ".join(LANES))
        return 1

    run_hour = int(os.environ.get("MARKETING_RUN_HOUR_ET", "16"))
    # The spotlight hour is read (and judged) only when this tick may claim the spotlight lane.
    spotlight_hour = (spotlight_hour_et(os.environ.get("MARKETING_SPOTLIGHT_HOUR_ET", "10"), run_hour=run_hour)
                      if only_lane != LANE_MAIN else None)
    worker_version = os.environ.get("MARKETING_WORKER_VERSION", "phase4").strip() or "phase4"
    dry_run = env_flag("MARKETING_DRY_RUN", True)
    force = env_flag("MARKETING_FORCE", False)
    now_et = datetime.now(ET)
    day = (
        date.fromisoformat(os.environ["MARKETING_RUN_DATE"])
        if os.environ.get("MARKETING_RUN_DATE")
        else now_et.date()
    )
    plan = tick_plan(now_et, day=day, run_hour=run_hour, spotlight_hour=spotlight_hour, force=force,
                     only_lane=only_lane)
    if not plan:
        # Only when MARKETING_RUN_LANE=spotlight and the spotlight hour is unusable (logged above).
        logger.error("no lane to claim this tick (MARKETING_RUN_LANE=%s) — nothing claimed", only_lane or "both")
        return 1
    logger.info("tick now_et=%s run_hour_et=%d spotlight_hour_et=%s — candidates: %s",
                now_et.strftime("%Y-%m-%d %H:%M"), run_hour, spotlight_hour,
                ", ".join(f"{lane} {d}{' (resume only)' if resume else ''}" for lane, d, resume in plan))

    ctx: Dict[str, Any] = {
        "worker_version": worker_version,
        "dry_run": dry_run,
        "fonts_dir": os.environ.get("MARKETING_FONTS_DIR", "/app/marketing/assets/fonts"),
        "apikey": os.environ.get("SUPABASE_PUBLISHABLE_KEY") or None,
        "t0": time.monotonic(),
    }

    api = BackendClient(base_url, token)
    claim_failed = False
    try:
        for lane, run_date, resume_only in plan:
            # A FRESH nonce per candidate claim: if the response to our own successful claim is lost,
            # the client's retry resends the same body and is recognised as ours instead of being told
            # "in_progress, someone else has it" — and two claims of one process never share a pair.
            claim_nonce = uuid.uuid4().hex
            if resume_only:
                # Before the lane's window the only legitimate work is finishing YESTERDAY's run of it
                # if it was killed after the last in-window tick. `resume_only` never creates a run.
                logger.info("tick before the %s window: checking %s for a resumable run", lane, run_date)
            try:
                claim = api.claim_run(run_date, worker_version, dry_run, claim_nonce=claim_nonce,
                                      resume_only=resume_only, lane=lane)
            except WorkerAPIError as e:
                if lane != LANE_MAIN and e.status in (404, 405):
                    logger.warning("the web does not serve the %s lane yet (%s) — skipping it this tick",
                                   lane, e)
                    continue
                logger.error("backend API error claiming lane=%s run_date=%s: %s", lane, run_date, e)
                claim_failed = True
                continue
            run = claim.get("run") or {}
            if not claim.get("claimed"):
                logger.info("lane=%s run_date=%s not claimed (reason=%s, status=%s, stage=%s)",
                            lane, run_date, claim.get("reason"), run.get("status"), run.get("stage"))
                continue
            if run_lane(run) != lane or not run.get("id"):
                # Never run another lane's pipeline (or one without a row): the claim answer is not the
                # run that was asked for. Nothing is written — the row is not provably ours to close.
                logger.error("claimed lane=%s run_date=%s but the server handed over run_id=%s of lane %r — "
                             "running nothing", lane, run_date, run.get("id"), run_lane(run))
                return 1
            ctx["lane"] = lane     # for the logs only: no stage branches on it
            code = _run_claimed(api, run, ctx, claim_nonce, lane=lane, dry_run=dry_run)
            # One pipeline per tick. A claim that failed before this one still fails the tick.
            return code or (1 if claim_failed else 0)
        return 1 if claim_failed else 0
    finally:
        api.close()


def _run_claimed(api: BackendClient, run: Dict[str, Any], ctx: Dict[str, Any], claim_nonce: str, *,
                 lane: str, dry_run: bool) -> int:
    """Run the pipeline of the run this tick claimed; the tick's exit code. A deferral closes the run
    `failed` for the next tick to resume (0); a run re-claimed underneath this tick is left to its new
    holder (0); any other failure is recorded on the run (1)."""
    logger.info(
        "lane=%s run_date=%s CLAIMED run_id=%s attempt=%s resume_after=%s dry_run=%s",
        lane, run.get("run_date"), run["id"], run.get("attempts"), run.get("stage"), dry_run,
    )
    api.hold(run, claim_nonce)
    try:
        final = run_pipeline(api, run, ctx)
    except WorkerDeferred as e:
        logger.warning("pipeline DEFERRED run_id=%s: %s", run["id"], e)
        try:
            api.update_run(run["id"], status="failed", finished=True,
                           last_error=f"deferred: {e}"[:2000])
        except Exception as e2:  # the deferral must still be visible somewhere
            logger.error("could not record deferral on run %s: %s: %s", run["id"], type(e2).__name__, e2)
        return 0
    except WorkerAPIError as e:
        if e.error_code != RUN_NOT_HELD:
            return _record_failure(api, run, e)
        logger.warning("run_id=%s is no longer held by this tick (%s) — exiting without a "
                       "failure write", run["id"], e)
        return 0
    except Exception as e:
        return _record_failure(api, run, e)
    logger.info("lane=%s run_date=%s finished status=%s in %.1fs", lane, run.get("run_date"), final,
                time.monotonic() - ctx["t0"])
    return 0


def _record_failure(api: BackendClient, run: Dict[str, Any], e: BaseException) -> int:
    """Log a pipeline failure with its stack and close the run `failed` (exit 1)."""
    logger.error("pipeline FAILED run_id=%s: %s: %s", run["id"], type(e).__name__, e, exc_info=e)
    try:
        api.update_run(
            run["id"], status="failed", finished=True,
            last_error=f"{type(e).__name__}: {e}"[:2000],
        )
    except Exception as e2:  # the failure must still be visible somewhere
        logger.error("could not record failure on run %s: %s: %s", run["id"], type(e2).__name__, e2)
    return 1


if __name__ == "__main__":
    sys.exit(main())
