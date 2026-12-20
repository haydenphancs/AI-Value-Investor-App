"""
Marketing run ledger — persistence for migration 170 (SYSTEM_DESIGN_GUIDELINES §12).

Who calls this
--------------
* `app/api/v1/endpoints/marketing_internal.py` — the token-gated API the MEDIA WORKER
  (`marketing/main.py`, a Railway cron service holding NO Supabase key) uses to
  claim the day, checkpoint stages, register artefacts and hand over the day's posts.
* `app/services/marketing/publisher_service.py` — the PUBLISHER loop in the web lifespan,
  which claims `approved` posts one at a time before any external call.
* The review bot (`review_service.py`: verdicts, reject reasons, retract requests), the measure step
  (`metrics_service.py`: `merge_post_metrics`, the ONE writer of `marketing_posts.metrics`) and the
  weekly digest / run-health alert (`digest_service.py`: reads only) — all inside that same loop or
  its webhook.

The two processes never share a clock or a filesystem; every "have I already done this"
question is answered by a row here, never by inference from the boot time (the lesson of
migration 147).

Idempotency shapes, all enforced by the database, not by check-then-act:
* `marketing_runs (run_date, lane)` UNIQUE (migration 210; `run_date` alone before it) — the
  worker's claim of a day's run in one LANE is the INSERT; a second worker (or the same one
  after a Railway-skipped slot) gets 23505 and reads the row. A day holds at most one MAIN run
  (claimed through `/runs/claim`, whose INSERT never sends `lane`) and one SPOTLIGHT run (the
  second, morning post on MARKETING_SPOTLIGHT_WEEKDAYS, claimed through `/lanes/spotlight/claim`).
  Since migration 215 the key is `(run_date, lane, replacement)`: a day's own run of a lane is replacement
  0 (every INSERT here omits the column, so the 23505 above still fires on (run_date, lane, 0)), and the
  owner's "🔄 Next company" (Money Map only, at most 2 a day over both lanes) adds replacement 1 or 2 of
  the same (day, lane) through ONE Postgres function (`request_replacement`), which the worker's next tick
  claims through this same claim — `get_run_by_date` hands it the (day, lane)'s NEWEST run. At most ONE
  run per (day, lane) ever PUBLISHES: the function refuses once any post of the run is decided, and the
  restore (`restore_replaced`) only while the replacement made no post.
* `marketing_assets.storage_path` UNIQUE — content-addressed, so re-registering the same
  bytes on a resumed run returns the existing row instead of a second object. A spotlight run's
  objects live under `<run_date>/spotlight/`, a replacement's under `<run_date>[/spotlight]/r<n>/`
  (migration 215), so the runs of one day never meet on a path, and an existing row of ANOTHER run is
  refused, never adopted.
* `marketing_posts (run_id, platform, format)` UNIQUE and `idempotency_key` UNIQUE — one
  ledger row per outlet, and the key the outlets themselves see
  (`<run_date>:<platform>:<format>`; a spotlight post's is `<run_date>:spotlight:<platform>:<format>`;
  a replacement's `<run_date>[:spotlight]:r<n>:<platform>:<format>`).
* `claim_post`: `UPDATE … WHERE status = 'approved'` returning the row — atomic, so two
  publisher ticks cannot both take the same post.
* Per-post art (workstream C, 2026-11-16): `art/<sha256[:32]>.jpg` objects (`store_art`) are content-addressed
  with NO asset row, like `logos/` — stat first, never overwritten, never deleted; the record and its spend live in
  `marketing_scripts.output.art` (no migration), read back by `art_usage_between` / `art_spend_between`.

Supabase is reached through `sb_exec` (never a bare `.execute()` on the loop —
`app/utils/supabase_async.py` explains why that matters on one uvicorn worker).
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Collection, Dict, FrozenSet, Iterator, List, Mapping, Optional, Tuple

from app.config import settings
from app.database import get_supabase
from app.schemas.marketing import (
    ASSET_EXTENSIONS,
    ASSET_KIND_EXTENSIONS,
    ASSET_KINDS,
    ASSET_METADATA_ART_SHA,
    ASSET_METADATA_BUILD_UP,
    ASSET_METADATA_BUILD_UP_FALLBACK,
    ASSET_METADATA_END_LINE,
    ASSET_METADATA_LESSON_ANIM,
    ASSET_METADATA_MM_ANIM,
    ASSET_METADATA_MM_ANIM_FALLBACK,
    ASSET_METADATA_MM_ANIM_STATS,
    ASSET_METADATA_MM_ANIM_TEACH,
    ASSET_METADATA_OPENING_ART_SHA,
    BUILD_UP_BARS_SERIES,
    BUILD_UP_KEY,
    BUILD_UP_SERIES,
    END_CARD_KEY,
    EXTRA_FORMATS_KEY,
    EXTRA_POST_FORMATS_BY_PLATFORM,
    EXTRA_VIDEO_PLATFORMS,
    FIRST_COMMENT_PLATFORMS,
    FROZEN_POST_FORMATS,
    IMAGE_FALLBACK_REASONS,
    IMAGE_ROLE_POST,
    LESSON_VIDEO_FEATURES,
    MEDIA_REQUIRED_FORMATS,
    MM_ANIM_KEY,
    NEWS_CLASSES,
    POST_FORMATS,
    POST_FORMATS_BY_PLATFORM,
    POST_IMAGE_EXT,
    POST_IMAGE_MAX_BYTES,
    POST_MEDIA_KINDS,
    POST_METADATA_ART,
    POST_METADATA_FIRST_COMMENT,
    POST_METADATA_IMAGE_FALLBACK,
    POST_METADATA_TEST,
    POST_METADATA_VIDEO_FEATURES,
    POST_METADATA_WRITTEN_BY,
    POST_PLATFORMS,
    POST_STATUSES,
    REPLACEABLE_SERIES,
    REPLACEMENT_EXPIRED_WHY,
    REPLACEMENT_MAX_ATTEMPTS,
    REPLACEMENT_OUTCOMES,
    REPLACEMENT_REQUEST_RPC,
    REPLACEMENT_RESTORE_RPC,
    REPLACEMENT_SKIP_REASON,
    REPLACEMENTS_PER_DAY,
    RESTORE_OUTCOMES,
    RUN_LANE_MAIN,
    RUN_LANE_SPOTLIGHT,
    LEDGER_LANES,
    RUN_LANES,
    STUDIO_LANES,
    RUN_META_REPLACED_BY,
    RUN_META_REPLACEMENT_EXPIRED,
    RUN_META_REPLACEMENT_REPORTED,
    RUN_META_RESTORED_FROM,
    RUN_REPLACEMENT_MAX,
    RUN_STAGES,
    RUN_STATUSES,
    RUNS_PER_DAY_MAX,
    RUN_WORKER_CAPABILITIES_KEY,
    SERVER_OWNED_RUN_METADATA,
    TEMPLATE_AUTHORSHIP,
    TEMPLATE_VIDEO_FEATURES,
    THREADS_VIDEO_CAPTION_MAX_BYTES,
    LESSON_BRAND_TEXT,
    PICTURE_BRAND_TEXT,
    SERIES_BADGE_KEYS,
    SERIES_BADGE_LESSON_IDS,
    SERIES_BADGES,
    VIDEO_BRAND_TEXT,
    VIDEO_DOWNLOAD_CTA,
    VIDEO_STORE_CTAS,
    VIDEO_FEATURE_BUILD_UP,
    VIDEO_FEATURE_DATA_CARD,
    VIDEO_FEATURE_HOOK_CARD,
    VIDEO_FEATURE_ENTRANCE,
    VIDEO_FEATURE_MM_ANIMATED,
    VIDEO_FEATURE_PUSH_IN,
    VIDEO_FEATURE_SERIES_BADGE,
    VIDEO_FEATURE_SFX,
    VIDEO_FEATURE_WALKER,
    VIDEO_FEATURE_SHORT_END,
    VIDEO_FEATURES_KEY,
    VIDEO_POSTS_KEY,
    WORKER_CAPABILITIES,
    WORKER_CAPABILITY_LAYOUT_FEATURE,
    WORKER_CAPABILITY_THEME_ANGLES,
    WORKER_LAYOUTS_FEATURE,
    WORKER_RUN_STATUSES,
    is_extra_format,
    layout_capabilities,
    normalize_image_post,
    parse_content_classes,
)
# Company Weekly (drop 2): the class a script's frozen template id decides, the template re-check and
# the on-screen allow-lists of a template's video and post image, the per-post AI flag, the logo path;
# Batch 2: the hook card's stand-alone compliance scan (`hook_card_problem`).
# All pure and FMP-free (tests/test_marketing_import_boundary.py PURE_MODULES).
from app.services.marketing import compliance, lesson_visuals, news_templates, post_copy, selection, template_onscreen
from app.services.marketing import company_news_rules as news_rules
# Per-post art (workstream C, 2026-11-16): the stored record's validation (`drawable_art`), its pricing
# (`estimated_micros`) and the storage constants. FMP-free and model-free at import (its clients load lazily).
from app.services.marketing import post_art
# The animated Money Map (2026-12-06): the app scene's code-owned strings and the teaching-line ids (pure, no I/O).
from app.services.marketing import money_map_anim
from app.services.marketing import post_tests
from app.services.marketing.logo_check import LogoInfo, logo_path
from app.utils.market_hours import ET
from app.utils.postgrest_paging import PAGE_SIZE as POSTGREST_MAX_ROWS
from app.utils.supabase_async import sb_exec
from app.utils.supabase_errors import is_unique_violation

logger = logging.getLogger(__name__)

RUNS = "marketing_runs"
ASSETS = "marketing_assets"
POSTS = "marketing_posts"
SCRIPTS = "marketing_scripts"
#: `/go/{campaign}` taps per (campaign, ET day) — written by `smart_link` (migration 173); read here
#: only for the weekly digest.
LINK_HITS = "marketing_link_hits"

# Claim reasons — the worker branches on these strings, so they are part of the wire contract.
CLAIMED = "claimed"
ALREADY_DONE = "already_done"
IN_PROGRESS = "in_progress"
MEDIA_READY = "media_ready"
ATTEMPTS_EXHAUSTED = "attempts_exhausted"
NO_RUN = "no_run"
#: The spotlight lane's claim only (migration 210, 2026-11-15): the lane is closed for that run date —
#: `selection.is_spotlight_day` is False (MARKETING_SPOTLIGHT_ENABLED off, the weekday not listed, the lane's
#: hours failing their rule, no news class enabled, or — C0, 2026-11-16 — no spotlight series left once the main
#: lane's series that day are dropped). Answered before any read or write.
NOT_SCHEDULED = "not_scheduled"

_TERMINAL_RUN_STATUSES = frozenset({"published", "skipped"})

#: Statuses the abandoned-run sweep may close. Never `media_ready` (the publisher owns it; closing
#: it would strand approved posts) and never a terminal or `failed` row.
_SWEEPABLE_RUN_STATUSES = ("in_progress", "planned")
#: Rows one sweep looks at, oldest run_date first. It runs inside the claim request on the single
#: uvicorn worker, so it is bounded; anything left over is closed by the next hourly claim. The
#: liveness check runs AFTER the limit, so an old row something touched recently still takes a
#: slot (and is skipped): the limit bounds rows READ, not rows closed — harmless at about one
#: abandoned run a day. Pinned (count and order) by
#: tests/test_marketing_run_service.py::test_one_sweep_closes_at_most_the_limit_and_the_oldest_first.
_SWEEP_LIMIT = 20

# Columns a post write may set (`transition_post` uses this minus `metadata`, which it only ever
# MERGES; the legacy `mark_post` takes it whole). A whitelist, so an adapter result dict
# can never smuggle a column (or a typo that PostgREST would 400 on) into the ledger.
# `metrics` is deliberately NOT here: its one writer is `merge_post_metrics`, fenced on its own
# `metrics->>rev` and never touching `updated_at` (the publisher's fence).
_POST_WRITABLE = frozenset({
    "external_id", "external_url", "attempts", "last_error", "cost_micros",
    "metadata", "claimed_at", "published_at", "approved_at", "approved_by",
})

#: The `metadata` keys that mark a post as already offered for review (the bundle stamp and the
#: review bot's notified stamps). `review_bundle` clears them from a member whose text changed after it
#: was shown, so the next sweep offers it again.
_REVIEW_OFFER_STAMPS: Tuple[str, ...] = ("review_bundle", "review_notified_at", "review_message_id",
                                         "review_message_ids")

#: Why the owner rejected a post (`metadata.review.reason`, written by `record_reject_reason` from the
#: review bot's reason keyboard). The bot's labels (`review_service.REJECT_REASONS`) are keyed by
#: exactly these codes — pinned equal by tests/test_marketing_review_bot.py.
REJECT_REASON_CODES = ("tone", "accuracy", "compliance", "weak", "other")

#: Why `close_finished_runs` closed a run (`metadata.closed.reason`, from `close_summary`). Migration 215 appends
#: `replaced` LAST: the owner's "🔄 Next company" rejected the run's waiting posts (nothing reached a platform).
CLOSE_REASONS = ("posted", "all_rejected", "expired_unreviewed", "approved_unsent", "failed", "no_posts",
                 "mixed", "replaced")

#: `link_hits_between` reads at most this many (campaign, day) rows — ~15 campaigns × a month is ~465.
_LINK_HITS_LIMIT = 2000


class MarketingRunError(Exception):
    """A ledger operation could not be completed. Carries the operation and ids so the log
    line is diagnosable without a repro."""


class MarketingRunNotFound(MarketingRunError):
    pass


class MarketingAssetNotFound(MarketingRunError):
    pass


class MarketingAssetMissingInStorage(MarketingRunError):
    """The worker said it uploaded, but the object is not there. Refuse to mark it ready:
    a `ready` asset that 404s would publish a broken post."""


class MarketingScriptNotReady(MarketingRunError):
    """`create_posts` before the run's script was accepted, or for an outlet the accepted
    script does not carry. The caption is SERVER-authored from the accepted script, so there is
    nothing to record until the writer is done (409, never retried as a 5xx)."""


class MarketingRunNotHeld(MarketingRunError):
    """A per-run write on a run the caller does not hold — not `in_progress`, outside the
    today/yesterday ET window, or a claim gone stale. 409 MARKETING_RUN_NOT_HELD: never retried;
    the next claim decides what happens to the day. Most importantly this is what stops a kick
    from starting writer spend for an arbitrary (old, closed) run id."""


class MarketingRequestInvalid(MarketingRunError):
    """The worker asked for something the contract forbids — a (platform, format) the server
    does not record, a media post with no media, a stage moving backwards, a status only the
    claim or the publisher may write — or `create_posts` met a script whose content class has no
    post gate (a template id `selection.content_class_of` does not know, or an output whose own
    class disagrees with it). 422
    MARKETING_REQUEST_INVALID: the same request can never succeed, so it must not be retried as a
    5xx."""


class MarketingJudgeNotEnforced(MarketingRunError):
    """`create_posts` for a class-A script the semantic judge did not check in `enforce` mode
    (`shadow` accepts drafts the judge flagged; `off` never asked it). Such a script may be voiced
    and rendered for inspection, but it never becomes a post — the judge is the gate that makes a
    reviewed, and later an auto-published, post safe (§12.5). 409 MARKETING_JUDGE_NOT_ENFORCED:
    deterministic for the run, so the worker closes the day `skipped` instead of retrying. The
    class-A branch only: a template class (C/F) has its own gate, `MarketingTemplateRefused`."""


class MarketingTemplateRefused(MarketingRunError):
    """`create_posts` for a Company Weekly TEMPLATE script (class C or F, drop 2) whose output no longer
    passes `news_templates.revalidate` against its stored fact sheet (a deploy changed the template
    version, a hand edit), whose class MARKETING_CONTENT_CLASSES no longer lists, whose series the
    per-series switch no longer leaves on (MARKETING_NEWS_SERIES ∩ the shipped series), or — a spotlight
    run (migration 210) — whose lane MARKETING_SPOTLIGHT_ENABLED no longer leaves on. 409
    MARKETING_TEMPLATE_REFUSED: deterministic for the run, so the worker closes the day `skipped`
    (skip_reason template_refused) instead of retrying it six times. Raised before any asset read or
    INSERT: nothing is recorded. Also raised by `register_asset` for a picture or video of a template output another
    TEMPLATE_VERSION composed (`stale_template_problem`, final review 2026-11-20) — before its on-screen checks, so
    the day ends the same 409 skip instead of six failed 422 attempts; nothing is registered."""


class MarketingAssetMismatch(MarketingRunError):
    """The object in the bucket is not what the worker registered (size or content type differ).
    The object has been DELETED and the row marked `failed`, so the immutable key is free again
    and a re-render re-uploads it; 409 MARKETING_ASSET_MISSING (the registered object is not
    there) — the next tick retries the stage."""


# ── pure helpers (unit-tested, no I/O) ─────────────────────────────────────────


def run_date_et(now: Optional[datetime] = None) -> date:
    """The ET calendar day a run belongs to. Marketing days are wall-clock days in New York,
    matching every other daily boundary in the app (`market_hours.ET`)."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(ET).date()


def _run_day_or_none(run: Any) -> Optional[date]:
    """The run's `run_date` as a date, or None when it does not read (the end card then reads as none). Pure."""
    try:
        return date.fromisoformat(str(run.get("run_date"))) if isinstance(run, dict) else None
    except ValueError:
        return None


def spotlight_start_closed(run_date: date, now: datetime) -> bool:
    """True once `now` is at or past MARKETING_RUN_HOUR_ET (ET) on `run_date`: from then on no NEW spotlight run of that
    date may be created — the lane is the MORNING post (owner, 2026-11-15: "its own morning slot"), and on 2026-11-26 the
    lane switched on at 20:00 ET of a spotlight day was claimed by the 20:16 ET tick and posted that evening. A run that
    already exists may still be re-claimed and finish (the owner's "Runs already in progress would still be allowed to
    finish"). An unreadable run hour closes the start (fail closed: no new spotlight run, the main lane unaffected)."""
    hour = settings.MARKETING_RUN_HOUR_ET
    if type(hour) is not int or not 0 <= hour <= 23:     # Settings holds a validated int: anything else closes
        logger.error("marketing claim: MARKETING_RUN_HOUR_ET=%r is not a whole ET hour 0-23 — no new spotlight run is "
                     "started", str(hour)[:40])
        return True
    closes = datetime(run_date.year, run_date.month, run_date.day, hour, tzinfo=ET)
    return now.astimezone(ET) >= closes


def claim_window_ok(run_date: date, today: date) -> bool:
    """A worker may claim only TODAY (ET) or YESTERDAY (the out-of-window resume). A future
    date would claim the real day before it arrives (the claim is UNIQUE (run_date, lane, replacement) — migration
    215, a day's own run is replacement 0 — so that day's run in that lane would later be skipped as already done);
    an older one is
    unbounded writer spend on demand. The same window bounds which runs a kick may start writer
    spend for (`held_problem`), in either lane."""
    return today - timedelta(days=1) <= run_date <= today


def held_problem(
    run: Dict[str, Any], *, now: datetime, today: date, stale_seconds: int
) -> Optional[str]:
    """Why `run` is NOT held by a live worker claim, or None when it is. Pure.

    Held = `in_progress`, dated inside the claim window, and touched (the later of
    `started_at` / `updated_at`, exactly `decide_claim`'s liveness) less than `stale_seconds`
    ago. The shipped worker always kicks inside its own tick, which is capped
    (WORKER_DEADLINE_SECONDS) below MARKETING_RUN_STALE_SECONDS, and its out-of-window resume
    runs for YESTERDAY before the run hour — so every legitimate kick passes. A run that
    `decide_claim` would re-claim as stale is exactly one that is not held."""
    status = run.get("status")
    if status != "in_progress":
        return f"status is {status!r}, not 'in_progress'"
    try:
        run_date = date.fromisoformat(str(run.get("run_date"))[:10])
    except ValueError:
        return f"run_date {run.get('run_date')!r} is unreadable"
    if not claim_window_ok(run_date, today):
        return f"run_date {run_date} is outside the claim window ({today - timedelta(days=1)}..{today} ET)"
    touched = max(
        (t for t in (_parse_ts(run.get("started_at")), _parse_ts(run.get("updated_at"))) if t is not None),
        default=None,
    )
    if touched is None:
        return "the run carries no claim time"
    if now - touched >= timedelta(seconds=max(stale_seconds, 0)):
        return f"the claim went stale (last touched {touched.isoformat()})"
    return None


@dataclass(frozen=True)
class CallerClaim:
    """The claim a worker call says it holds: the run's `attempts` at its claim and the nonce it
    minted for that claim (`X-Marketing-Claim: <attempts>.<nonce>`, SYSTEM_DESIGN_GUIDELINES
    §12.2). Every successful claim yields a distinct `attempts` (a re-claim increments it with a
    compare-and-swap; nonce recovery returns the same row), and the nonce is minted per CLAIM —
    since the spotlight lane (2026-11-15) the worker mints a fresh one for every candidate claim
    it makes in a tick (an older image minted one per process) — so the PAIR identifies the
    holder even across runs (attempts alone is 1-6 per run, and the two lanes of one day are two
    runs) and after a manual reset brings an old attempts value back. That matters most where a
    call names no run (`/assets/{id}/complete`)."""
    attempts: int
    nonce: str

    _NONCE_RE = re.compile(r"^[0-9a-f]{16,64}$")

    @classmethod
    def parse(cls, header: Optional[str]) -> "CallerClaim":
        """`<attempts>.<nonce>` → CallerClaim, or ValueError naming what is wrong."""
        if not header:
            raise ValueError("missing claim")
        head, sep, nonce = header.strip().partition(".")
        if not sep or not head.isdigit() or len(head) > 6:
            raise ValueError("malformed claim (expected <attempts>.<nonce>)")
        attempts = int(head)
        nonce = nonce.lower()
        if attempts < 1 or not cls._NONCE_RE.match(nonce):
            raise ValueError("malformed claim (attempts ≥ 1, nonce 16-64 hex)")
        return cls(attempts, nonce)

    def header(self) -> str:
        return f"{self.attempts}.{self.nonce}"


def claim_problem(run: Dict[str, Any], claim: CallerClaim) -> Optional[str]:
    """Why `run` is not held by `claim`, or None. Pure. Compares the CALLER's claim with the
    row's — the old fence compared the row with itself (the `attempts` it had just read), so a
    zombie tick whose run was re-claimed before its read passed it and wrote over the new
    holder (rules marketing.md §2)."""
    meta = run.get("metadata") if isinstance(run.get("metadata"), dict) else {}
    if int(run.get("attempts") or 0) != claim.attempts:
        return f"the run is at claim attempt {run.get('attempts')}, the caller holds {claim.attempts}"
    if meta.get("claim_nonce") != claim.nonce:
        return "the run's claim nonce is not the caller's"
    return None


_WORD_EDGE_PUNCT = "\"'“”‘’()[]{}.,;:!?…—–-"


def spoken_words(text: str) -> List[str]:
    """Whitespace words, edge punctuation stripped and case-folded: the unit the narration's
    word timings are compared in (a timing table is display words, one per whitespace word)."""
    out = []
    for tok in (text or "").split():
        w = tok.strip(_WORD_EDGE_PUNCT).casefold()
        if w:
            out.append(w)
    return out


def narration_words(script_output: Dict[str, Any]) -> List[str]:
    """What the voice stage narrates: the hook, then every script line, in order."""
    words = spoken_words(str(script_output.get("hook") or ""))
    for line in script_output.get("video_script") or []:
        words += spoken_words(str(line))
    return words


def next_stage(stage: str) -> Optional[str]:
    """The stage after `stage`, or None when the pipeline is complete."""
    if stage not in RUN_STAGES:
        raise ValueError(f"unknown stage {stage!r}")
    i = RUN_STAGES.index(stage)
    return RUN_STAGES[i + 1] if i + 1 < len(RUN_STAGES) else None


def storage_path_for(run_date: date, kind: str, sha256: str, ext: str, *, lane: str = RUN_LANE_MAIN,
                     replacement: int = 0) -> str:
    """Content-addressed object key: `<run_date>/<kind>-<sha256[:16]>.<ext>` for the MAIN lane (unchanged since
    migration 170), `<run_date>/spotlight/<kind>-<sha256[:16]>.<ext>` for the SPOTLIGHT lane (migration 210), and —
    a replacement run (migration 215, `replacement` 1 or 2) — the lane's folder plus `/r<n>`:
    `<run_date>/r1/…`, `<run_date>/spotlight/r2/…`. Replacement 0 is byte for byte the string it always was.

    Immutable by construction — the same bytes always land on the same key, different bytes
    never collide with it, and nothing is ever overwritten in place (podcast directories
    and Meta both cache by URL). The lane and the replacement are part of the key because the worker's deterministic
    objects (the preflight manifest) can be byte-identical in the runs of one day: on one key
    they would meet the UNIQUE `storage_path` and one run would be handed the other's row.
    ValueError for an unknown lane, replacement, kind or extension."""
    if lane not in RUN_LANES:
        raise ValueError(f"unknown lane {str(lane)[:40]!r}")
    replacement = _check_replacement(replacement)
    if kind not in ASSET_KINDS:
        raise ValueError(f"unknown asset kind {kind!r}")
    ext = ext.lower().lstrip(".")
    if ext not in ASSET_EXTENSIONS:
        raise ValueError(f"unknown extension {ext!r}")
    if ext not in ASSET_KIND_EXTENSIONS.get(kind, ()):
        raise ValueError(f"a {kind!r} asset cannot be a .{ext}")
    if len(sha256) != 64:
        raise ValueError("sha256 must be 64 hex chars")
    folder = run_date.isoformat() if lane == RUN_LANE_MAIN else f"{run_date.isoformat()}/{lane}"
    if replacement >= 1:
        folder = f"{folder}/{_replacement_segment(replacement)}"
    return f"{folder}/{kind}-{sha256[:16].lower()}.{ext}"


# ── lanes (migration 210, 2026-11-15) ─────────────────────────────────────────


def run_lane(run: Any) -> str:
    """The lane of a run row (RUN_LANES). A row that carries no `lane` — one read before migration 210 was
    applied, or a hand-built dict — is the MAIN lane, the column's own default. Pure. ValueError for anything
    else (not a dict, a lane the code does not know): a lane is never guessed, since keys, paths and the claim
    all depend on it."""
    if not isinstance(run, dict):
        raise ValueError(f"a run row is a dict, not {type(run).__name__}")
    raw = run.get("lane")
    if raw is None:
        return RUN_LANE_MAIN
    if not isinstance(raw, str) or raw not in LEDGER_LANES:
        raise ValueError(f"unknown lane {str(raw)[:40]!r}")
    return raw


def _lane_of(run: Dict[str, Any], *, op: str) -> str:
    """`run_lane` for a service method: an unreadable lane is a 422 (MarketingRequestInvalid — deterministic for
    the run, never retried as a 5xx), logged at ERROR with the run id."""
    try:
        return run_lane(run)
    except ValueError as e:
        logger.error("marketing %s REFUSED run_id=%s: %s — nothing written", op, run.get("id"), e)
        raise MarketingRequestInvalid(f"{op}: run {run.get('id')}: {e}") from e


def _check_lane(lane: Any, *, op: str) -> str:
    """A lane ARGUMENT: one of RUN_LANES, else MarketingRequestInvalid (a caller's bug, never a guessed lane)."""
    if not isinstance(lane, str) or lane not in RUN_LANES:
        raise MarketingRequestInvalid(f"{op}: unknown lane {str(lane)[:40]!r} (lanes: {', '.join(RUN_LANES)})")
    return lane


def lane_label(day: str, lane: Optional[str], replacement: Any = 0) -> str:
    """How a run is named to the owner: the day alone for the MAIN lane (byte for byte what every message said
    before the spotlight lane), `<day> · spotlight` for the SPOTLIGHT lane — and, for a replacement run (migration
    215), ` · replacement <n>` after either (`2026-11-27 · replacement 1`, `2026-11-27 · spotlight · replacement 2`).
    Replacement 0 (the default: every caller before 215) adds nothing; a value that is not a replacement number
    (`run_replacement` could not read it) is written ` · replacement ?`, never guessed. Pure, never raises."""
    text = f"{day} · {RUN_LANE_SPOTLIGHT}" if lane == RUN_LANE_SPOTLIGHT else day
    if lane in STUDIO_LANES:      # migration 222: a story approved at the weekend ("… · weekend" / "… · weekend 2")
        text = f"{day} · weekend" + ("" if lane == STUDIO_LANES[0] else " 2")
    if type(replacement) is int and replacement == 0:
        return text
    if type(replacement) is int and 1 <= replacement <= RUN_REPLACEMENT_MAX:
        return f"{text} · replacement {replacement}"
    return f"{text} · replacement ?"


def run_label(run: Any) -> str:
    """`lane_label` of a run row: its `run_date` (first 10 characters; '?' when it has none), its lane and its
    replacement number (migration 215; none for a day's own run). A lane that does not read back is named '?',
    never guessed as main; a replacement that does not read back is ` · replacement ?`. Pure, never raises."""
    day = str(run.get("run_date"))[:10] if isinstance(run, dict) and run.get("run_date") else "?"
    try:
        lane: Optional[str] = run_lane(run)
    except ValueError:
        return f"{day} · ?"
    try:
        replacement: Any = run_replacement(run)
    except ValueError:
        replacement = None
    return lane_label(day, lane, replacement)


def _post_key_shape(post: Any) -> Optional[Tuple[str, int]]:
    """(lane, replacement) of a post, from its idempotency key — the four shapes `idempotency_key_for` writes:
    `<run_date>:<platform>:<format>` → (main, 0), `<run_date>:spotlight:<platform>:<format>` → (spotlight, 0),
    `<run_date>:r<n>:<platform>:<format>` → (main, n), `<run_date>:spotlight:r<n>:<platform>:<format>` →
    (spotlight, n) — or None for anything else (a malformed key, an unknown platform or format, `r0`, `r01`, `R1`, a
    number past RUN_REPLACEMENT_MAX, a `main` segment). No platform and no lane is `r<digit>`, so the shapes never
    collide. Pure."""
    key = str(post.get("idempotency_key") or "") if isinstance(post, dict) else ""
    parts = key.split(":")
    try:
        date.fromisoformat(parts[0])
    except ValueError:
        return None
    replacement = 0
    if len(parts) == 3:
        lane, platform, fmt = RUN_LANE_MAIN, parts[1], parts[2]
    elif len(parts) == 4 and parts[1] in (RUN_LANE_SPOTLIGHT, *STUDIO_LANES):
        lane, platform, fmt = parts[1], parts[2], parts[3]
    elif len(parts) == 4 and _replacement_from_segment(parts[1]) is not None:
        lane, platform, fmt = RUN_LANE_MAIN, parts[2], parts[3]
        replacement = _replacement_from_segment(parts[1]) or 0
    elif len(parts) == 5 and parts[1] == RUN_LANE_SPOTLIGHT and _replacement_from_segment(parts[2]) is not None:
        lane, platform, fmt = RUN_LANE_SPOTLIGHT, parts[3], parts[4]
        replacement = _replacement_from_segment(parts[2]) or 0
    else:
        return None
    if platform not in POST_PLATFORMS or fmt not in POST_FORMATS:
        return None
    return lane, replacement


def post_lane(post: Any) -> Optional[str]:
    """The lane of a post, from its idempotency key: `<run_date>:<platform>:<format>` → main,
    `<run_date>:spotlight:<platform>:<format>` → spotlight (`idempotency_key_for`) — and, migration 215, the same
    two with an `r<n>` segment after the lane (a replacement run's) — anything else → None (a malformed key, an
    unknown platform or format). Pure."""
    shape = _post_key_shape(post)
    return shape[0] if shape is not None else None


def post_replacement(post: Any) -> Optional[int]:
    """The replacement number of a post's run, from its idempotency key (migration 215): 0 for the two shapes before
    it, n for `…:r<n>:…`, None for a key `post_lane` does not read either. Pure."""
    shape = _post_key_shape(post)
    return shape[1] if shape is not None else None


def _lane_rank(row: Any) -> int:
    """A row's position in RUN_LANES order (a row with no lane is main); a lane that does not read back sorts after
    every known lane. For a stable within-day order only — never a guess at the lane."""
    try:
        return LEDGER_LANES.index(run_lane(row))
    except ValueError:
        return len(LEDGER_LANES)


def post_run_label(post: Any) -> str:
    """`lane_label` of a post's run, from its idempotency key: the key's first 10 characters (the run date — the
    rendering every alert used before the spotlight lane, kept byte for byte for a main or malformed key), plus
    ` · spotlight` for a spotlight key and ` · replacement <n>` for a replacement run's (migration 215). Pure, never
    raises."""
    key = str(post.get("idempotency_key") or "") if isinstance(post, dict) else ""
    return lane_label(key[:10], post_lane(post), post_replacement(post) or 0)


# ── replacement runs (migration 215, owner decision 2026-11-27: "Full replacement … Max 2 replacements a day. Money Map
#    posts only … off until you switch it on") ─────────────────────────────────────────────────────────────────────
# A replacement is a NEW run of the same (ET day, lane), `replacement` 1 or 2, inserted `planned` by ONE Postgres
# function (`MarketingRunService.request_replacement`) and claimed by the worker's next hourly tick through the
# EXISTING claim. Every key, path and label below is byte for byte today's for replacement 0.

#: The `r<n>` key / path segment of a replacement run: one digit 1-9 (bounded by RUN_REPLACEMENT_MAX at the read),
#: never `r0`, `r01` or `R1`. No platform, format or lane matches it, so the key shapes never collide.
_REPLACEMENT_SEGMENT_RE = re.compile(r"r([1-9])", re.ASCII)

#: The worker's cron minute (`marketing/railway.toml` "15 * * * *", pinned equal by a test): every tick starts at :15.
WORKER_TICK_MINUTE = 15
#: The main lane's last tick that can START a replacement the owner asked for before its cutoff, with one same-day
#: retry left (22:15, then 23:15): taps close REPLACEMENT_TAP_MARGIN_MINUTES before it.
MAIN_REPLACEMENT_LAST_TICK_HOUR_ET = 22
#: Taps close this many minutes before a lane's last start tick (22:10 main; (run hour − 1):10 spotlight).
REPLACEMENT_TAP_MARGIN_MINUTES = 5
#: The last tick of an ET day (23:15): past it, only the next day's resume can claim the run — and that expires it.
LAST_TICK_HOUR_ET = 23
#: How long after a lane's LAST start tick the web's expiry step waits before it calls an unstarted replacement
#: "not started in its window" (`replacement_start_closes`): the tick claims within seconds of :15.
REPLACEMENT_START_GRACE_MINUTES = 20
#: How many ET days back the web's expiry step reads replacement runs (`expire_unclaimable_replacements`): the claim's
#: sweep (`_sweep_abandoned`, runs dated before yesterday) is the backstop for anything older.
REPLACEMENT_WEB_LOOKBACK_DAYS = 3
#: Run statuses a replacement may still leave unrun (`replacement_expiry_problem`): never media_ready (its posts are
#: the owner's to decide), never a terminal one.
_EXPIRABLE_REPLACEMENT_STATUSES = ("planned", "in_progress", "failed")
#: Why a replacement was closed unrun (`metadata.replacement_expired.why`, REPLACEMENT_EXPIRED_WHY) in log / last_error
#: words — operator words, never public copy.
_REPLACEMENT_EXPIRED_WORDS: Dict[str, str] = {
    "start_window_closed": "the worker did not start it before its lane's last start tick",
    "day_over": "its day ended before the worker finished it",
    "switched_off": "replacing was switched off (MARKETING_REPLACE_ENABLED) before the worker started it",
    "lane_closed": "its lane is closed for its date (the spotlight lane is off for that day now)",
}


def _replacement_from_segment(segment: Any) -> Optional[int]:
    """n of an `r<n>` key segment, 1..RUN_REPLACEMENT_MAX, else None. Pure."""
    m = _REPLACEMENT_SEGMENT_RE.fullmatch(segment) if isinstance(segment, str) else None
    if m is None:
        return None
    n = int(m.group(1))
    return n if 1 <= n <= RUN_REPLACEMENT_MAX else None


def _replacement_segment(n: int) -> str:
    """The `r<n>` segment of replacement n (≥ 1) — the one spelling keys and paths use."""
    return f"r{n}"


def _check_replacement(n: Any, *, op: str = "replacement") -> int:
    """A replacement-number ARGUMENT: a plain int (never a bool) in 0..RUN_REPLACEMENT_MAX, else ValueError — a key,
    a path and the claim depend on it, so it is never coerced or guessed."""
    if type(n) is not int or not 0 <= n <= RUN_REPLACEMENT_MAX:
        raise ValueError(f"{op}: replacement must be an int 0..{RUN_REPLACEMENT_MAX}, not {str(n)[:40]!r}")
    return n


def run_replacement(run: Any) -> int:
    """The replacement number of a run row (migration 215): 0 for a day's own run of its lane — and for a row that
    carries no `replacement` at all (one read before 215 was applied, or a hand-built dict: the column's own default)
    — 1 or 2 for a replacement the owner asked for. Pure. ValueError for anything else (not a dict, a bool, a string,
    a number outside 0..RUN_REPLACEMENT_MAX): never guessed, since keys, paths and the claim depend on it."""
    if not isinstance(run, dict):
        raise ValueError(f"a run row is a dict, not {type(run).__name__}")
    raw = run.get("replacement")
    if raw is None:
        return 0
    if type(raw) is not int or not 0 <= raw <= RUN_REPLACEMENT_MAX:
        raise ValueError(f"unknown replacement {str(raw)[:40]!r}")
    return raw


def _replacement_of(run: Dict[str, Any], *, op: str) -> int:
    """`run_replacement` for a service method: an unreadable value is a 422 (MarketingRequestInvalid — deterministic
    for the run, never retried as a 5xx), logged at ERROR with the run id (the mirror of `_lane_of`)."""
    try:
        return run_replacement(run)
    except ValueError as e:
        logger.error("marketing %s REFUSED run_id=%s: %s — nothing written", op, run.get("id"), e)
        raise MarketingRequestInvalid(f"{op}: run {run.get('id')}: {e}") from e


def _replacement_rank(row: Any) -> int:
    """A row's replacement number for a stable within-(day, lane) order; one that does not read back sorts after every
    known number. For ordering only — never a guess at the number."""
    try:
        return run_replacement(row)
    except ValueError:
        return RUN_REPLACEMENT_MAX + 1


def _closed_cutoff(run_date: date) -> datetime:
    """A cutoff that has always passed for any tap on `run_date`: the start of the day (ET)."""
    return datetime(run_date.year, run_date.month, run_date.day, tzinfo=ET)


def _spotlight_last_tick_hour(run_date: date, *, what: str) -> Optional[int]:
    """The spotlight lane's last START tick hour: MARKETING_RUN_HOUR_ET − 1 (the :15 tick before the hour at which
    `spotlight_start_closed` shuts the lane's new starts). None for an unreadable run hour (fail closed, ERROR)."""
    hour = settings.MARKETING_RUN_HOUR_ET
    if type(hour) is not int or not 1 <= hour <= 23:
        logger.error("marketing replacement %s run_date=%s: MARKETING_RUN_HOUR_ET=%r is not a whole ET hour 1-23 — the "
                     "spotlight lane's replacements are closed", what, run_date, str(hour)[:40])
        return None
    return hour - 1


def replacement_cutoff(run_date: date, lane: str) -> datetime:
    """The last moment (ET-aware) a replacement of a run of (`run_date`, `lane`) may be asked for — the `p_not_after`
    the request function also checks. MAIN: 22:10 ET (the 22:15 tick starts it, 23:15 leaves one retry). SPOTLIGHT:
    (MARKETING_RUN_HOUR_ET − 1):10 ET — 15:10 with the default 16 — the last tick before `spotlight_start_closed`
    shuts new spotlight starts. An unreadable run hour closes the spotlight's taps (the start of the day: always
    passed). ValueError for an unknown lane. Pure but for that setting."""
    if lane == RUN_LANE_MAIN:
        hour: Optional[int] = MAIN_REPLACEMENT_LAST_TICK_HOUR_ET
    elif lane == RUN_LANE_SPOTLIGHT:
        hour = _spotlight_last_tick_hour(run_date, what="cutoff")
    else:
        raise ValueError(f"unknown lane {str(lane)[:40]!r}")
    if hour is None:
        return _closed_cutoff(run_date)
    tick = datetime(run_date.year, run_date.month, run_date.day, hour, WORKER_TICK_MINUTE, tzinfo=ET)
    return tick - timedelta(minutes=REPLACEMENT_TAP_MARGIN_MINUTES)


def replacement_start_closes(run_date: date, lane: str) -> datetime:
    """When (ET-aware) an UNSTARTED replacement of (`run_date`, `lane`) can no longer be started: the lane's last start
    tick plus REPLACEMENT_START_GRACE_MINUTES — 23:15 + grace for MAIN (the day's last tick; the next one is the
    following day's resume, which expires it), (MARKETING_RUN_HOUR_ET − 1):15 + grace for SPOTLIGHT (at the run hour
    `spotlight_start_closed` turns every spotlight claim into a resume). An unreadable run hour: the start of the day
    (closed). ValueError for an unknown lane. Pure but for that setting."""
    if lane == RUN_LANE_MAIN:
        hour: Optional[int] = LAST_TICK_HOUR_ET
    elif lane == RUN_LANE_SPOTLIGHT:
        hour = _spotlight_last_tick_hour(run_date, what="start window")
    else:
        raise ValueError(f"unknown lane {str(lane)[:40]!r}")
    if hour is None:
        return _closed_cutoff(run_date)
    tick = datetime(run_date.year, run_date.month, run_date.day, hour, WORKER_TICK_MINUTE, tzinfo=ET)
    return tick + timedelta(minutes=REPLACEMENT_START_GRACE_MINUTES)


def restore_closes(run_date: date) -> datetime:
    """When (ET-aware) "↩ Post {SYM} after all" stops working for a run of `run_date`: the END of its own ET day
    (00:00 ET of the next day) — the day `marketing_restore_replaced` judges. Never the lane's tap cutoff
    (`replacement_cutoff`): a tap in the last hour before it starts its replacement only at the next :15 tick, past the
    cutoff, and an unstarted replacement is closed after it too (23:35 / 15:35 ET), so a cutoff-bound restore could
    never bring those originals back (review 2026-11-27). The original's posts stay fresh through the next ET day
    (`is_fresh`). Pure."""
    nxt = run_date + timedelta(days=1)
    return datetime(nxt.year, nxt.month, nxt.day, tzinfo=ET)


def replacement_request_landed(run: Any) -> bool:
    """Has a replacement request already landed on `run` — the request function stamped `metadata.replaced_by` with a
    canonical run id — and was the run never restored? Then a tap on it can only be answered from the ledger (the
    function's replay, or `already_replaced`), never by a new replacement, so the web's own gates (the switches, the
    tap cutoff, the lane) must not hide what already happened (review 2026-11-27: a lost response retried past the
    cutoff was told "too late" for a request that had rejected his posts). Pure."""
    meta = run.get("metadata") if isinstance(run, dict) and isinstance(run.get("metadata"), dict) else {}
    stamp = meta.get(RUN_META_REPLACED_BY)
    new_id = stamp.get("run_id") if isinstance(stamp, dict) else None
    return isinstance(new_id, str) and _canonical_uuid(new_id) == new_id and RUN_META_RESTORED_FROM not in meta


def next_worker_tick(now: datetime) -> datetime:
    """The worker's next tick strictly after `now` (ET-aware): the next :WORKER_TICK_MINUTE. Computed in UTC (every ET
    offset is a whole number of hours, so :15 ET is :15 UTC), so a DST change never shifts it. For the owner's text
    only ("the worker's next start is 22:15 ET"). A naive `now` is UTC."""
    utc = (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    tick = utc.replace(minute=WORKER_TICK_MINUTE, second=0, microsecond=0)
    if tick <= utc:
        tick += timedelta(hours=1)
    return tick.astimezone(ET)


def run_attempts_cap(run: Any) -> int:
    """The attempts cap `decide_claim` holds a run to: MARKETING_MAX_RUN_ATTEMPTS for a day's own run (unchanged); for
    a replacement, REPLACEMENT_MAX_ATTEMPTS — or the setting when it is lower and at least 1 (a setting of 0 means "no
    cap" for a day's run, never for a replacement). ValueError for an unreadable replacement (`run_replacement`)."""
    setting = settings.MARKETING_MAX_RUN_ATTEMPTS
    if run_replacement(run) == 0:
        return setting
    if type(setting) is int and setting >= 1:
        return min(REPLACEMENT_MAX_ATTEMPTS, setting)
    return REPLACEMENT_MAX_ATTEMPTS


def _attempts(run: Dict[str, Any]) -> Optional[int]:
    """A run's `attempts` when it reads back as a non-negative int (NULL is 0, the column default), else None."""
    raw = run.get("attempts")
    if raw is None:
        return 0
    return raw if type(raw) is int and raw >= 0 else None


def replacement_unstarted(run: Any) -> bool:
    """A replacement no worker ever claimed: replacement ≥ 1, still `planned`, attempts 0 (what the request function
    inserts). ValueError for an unreadable replacement. Pure."""
    return run_replacement(run) >= 1 and run.get("status") == "planned" and _attempts(run) == 0


def replacement_claim_problem(existing: Dict[str, Any], *, run_date: date, today: date, resume_only: bool,
                              switch_on: Callable[[], bool]) -> Optional[str]:
    """Why a claim that `decide_claim` would hand a REPLACEMENT run must close it unrun instead (a REPLACEMENT_EXPIRED_WHY
    value), or None. Pure but for `switch_on` (a zero-argument read of the switch, asked only when it decides).

    The pre-inserted `planned` row slips past `resume_only` / `spotlight_start_closed`, which gate only a claim's
    INSERT, so the claim gates it here:
    * a replacement whose run is at `assets_ready` (its posts exist) → None, on any day inside the claim window: the
      resume only PATCHes media_ready, with no render and no new post (review L1);
    * `run_date` before today (ET) → `day_over`: a replacement never runs on a later day, started or not (the worker's
      yesterday-resume);
    * unstarted and `resume_only` (which includes the spotlight's start window, `spotlight_start_closed`) →
      `start_window_closed`;
    * unstarted and the switch off now → `switched_off`;
    * otherwise None — a STARTED replacement on its own day may finish, within its own attempts cap."""
    if existing.get("stage") == "assets_ready":
        return None
    if run_date < today:
        return "day_over"
    if replacement_unstarted(existing):
        if resume_only:
            return "start_window_closed"
        if not switch_on():
            return "switched_off"
    return None


def replacement_expiry_problem(run: Dict[str, Any], *, now: datetime, switch_on: Callable[[], bool],
                               lane_problem: Callable[[date], Optional[str]], stale_seconds: int) -> Optional[str]:
    """Why the WEB's expiry step (review L2 / amendment A10, every review cycle) must close a replacement unrun NOW — a
    REPLACEMENT_EXPIRED_WHY value — or None. The claim-side gate (`replacement_claim_problem`) stays the second line:
    this one also runs when no claim ever comes (a spotlight lane closed for the date answers `not_scheduled` before
    reading anything; a worker that is down). Pure but for the two zero-argument reads it is given (`switch_on`, and
    `lane_problem(run_date)` = `selection.spotlight_day_problem` for a spotlight run, asked only when it decides).

    Never for a day's own run (replacement 0), for a status other than planned / in_progress / failed, for a run at
    `assets_ready` (its posts exist: the next resume completes it — review L1), or for one `failed` at its attempts cap
    (`run_attempts_cap`: it is over, and its notice is the owner's N4). Then:
    * STARTED (claimed at least once): a fresh `in_progress` (touched less than `stale_seconds` ago) is its holder's →
      None; otherwise `day_over` when its date is before today (ET) and `lane_closed` when its spotlight lane is closed
      for its date (no claim will ever re-claim it); else None (the next tick may still retry it today);
    * UNSTARTED (`replacement_unstarted`): `day_over`, `lane_closed`, then `switched_off` (MARKETING_REPLACE_ENABLED
      off now), then `start_window_closed` once its lane's last start tick and the grace have passed
      (`replacement_start_closes`).
    ValueError for an unreadable replacement, lane or run date (the caller logs it and leaves the row)."""
    if run_replacement(run) < 1:
        return None
    status = run.get("status")
    if status not in _EXPIRABLE_REPLACEMENT_STATUSES or run.get("stage") == "assets_ready":
        return None
    attempts = _attempts(run)
    if attempts is None:
        raise ValueError(f"attempts {str(run.get('attempts'))[:40]!r} is not a count")
    if status == "failed" and attempts >= run_attempts_cap(run):
        return None
    lane = run_lane(run)
    run_date = date.fromisoformat(str(run.get("run_date"))[:10])
    today = run_date_et(now)
    if not replacement_unstarted(run):
        if status == "in_progress":
            touched = _touched(run)
            if touched is not None and now - touched < timedelta(seconds=max(int(stale_seconds), 0)):
                return None
        if run_date < today:
            return "day_over"
        if lane == RUN_LANE_SPOTLIGHT and lane_problem(run_date) is not None:
            return "lane_closed"
        return None
    if run_date < today:
        return "day_over"
    if lane == RUN_LANE_SPOTLIGHT and lane_problem(run_date) is not None:
        return "lane_closed"
    if not switch_on():
        return "switched_off"
    if now >= replacement_start_closes(run_date, lane):
        return "start_window_closed"
    return None


def replaced_by_run_id(post: Any) -> Optional[str]:
    """The replacement run that rejected `post` (`metadata.review.replaced_by_run_id`, written only by the request
    function), when it reads back as a canonical uuid — else None (no replacement rejected it). Pure."""
    meta = post.get("metadata") if isinstance(post, dict) and isinstance(post.get("metadata"), dict) else {}
    review = meta.get("review")
    raw = review.get("replaced_by_run_id") if isinstance(review, dict) else None
    return raw if isinstance(raw, str) and _canonical_uuid(raw) == raw else None


@dataclass(frozen=True)
class ReplacementResult:
    """What `request_replacement` answers (one of REPLACEMENT_OUTCOMES, or a local refusal of
    REPLACEMENT_REFUSALS_LOCAL). `run_id` / `replacement` name the NEW run for `requested` (and the newest run for
    `already_replaced`, when the function said); `replayed` is True when the request had already landed (a lost
    response, a re-tap) and the payload was read back, never written twice. `status` is the run status the function
    read (`not_ready`: the tapped run's; `already_replaced`, and a replayed `requested`: the newest run's — the
    replacement — as it is NOW). `run` is the tapped run as read before
    the call (None when not read) and `cutoff` its lane's tap cutoff (ET)."""
    outcome: str
    run_id: Optional[str] = None
    replacement: Optional[int] = None
    replacements_today: Optional[int] = None
    rejected_post_ids: Tuple[str, ...] = ()
    review_message_ids: Tuple[int, ...] = ()
    from_source_ref: Optional[str] = None
    replayed: bool = False
    status: Optional[str] = None
    detail: Optional[str] = None
    run: Optional[Dict[str, Any]] = None
    cutoff: Optional[datetime] = None


@dataclass(frozen=True)
class RestoreResult:
    """What `restore_replaced` answers (one of RESTORE_OUTCOMES). `post_ids` are the posts put back to pending_review
    (read back on a replay: `replayed` True, nothing written twice). `status` / `attempts` are the replacement's when
    the function said it is still running. `run` is the replaced run as read before the call, `cutoff` when its
    restore closes (`restore_closes`: the end of its own ET day; None when its date does not read back)."""
    outcome: str
    post_ids: Tuple[str, ...] = ()
    replayed: bool = False
    status: Optional[str] = None
    attempts: Optional[int] = None
    run: Optional[Dict[str, Any]] = None
    cutoff: Optional[datetime] = None


def frozen_post_formats(output: Any) -> Optional[Dict[str, str]]:
    """The accepted output's frozen `post_formats` (drop 1: `{platform: "video"|"image"|"text"}`,
    written once by `script_service.freeze_post_formats`), or None when it carries none — a script
    accepted before image posts existed, which validates exactly as before. Pure.

    Raises ValueError when they are present but do not read back — not a dict, a format outside
    FROZEN_POST_FORMATS or outside the platform's POST_FORMATS_BY_PLATFORM, or an "image" format
    without a usable `image_post` and `image_footer` beside it (a hand-edited row). Never guessed:
    the caller refuses the run's posts."""
    if not isinstance(output, dict):
        return None
    raw = output.get("post_formats")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"post_formats is a {type(raw).__name__}, not an object")
    out: Dict[str, str] = {}
    for platform, fmt in raw.items():
        if (not isinstance(platform, str) or not isinstance(fmt, str) or fmt not in FROZEN_POST_FORMATS
                or fmt not in POST_FORMATS_BY_PLATFORM.get(platform, ())):
            raise ValueError(f"post_formats[{str(platform)[:40]!r}] = {str(fmt)[:40]!r} is not a format "
                             "the server records for that platform")
        out[platform] = fmt
    if "image" in out.values():
        footer = output.get("image_footer")
        if normalize_image_post(output.get("image_post")) is None or not isinstance(footer, str) or not footer.strip():
            raise ValueError("post_formats names an image post but the output carries no usable "
                             "image_post and image_footer")
    return out


def frozen_extra_formats(output: Any, formats: Optional[Dict[str, str]]) -> Dict[str, Dict[str, Any]]:
    """The accepted output's frozen EXTRA posts (Batch 3, 2026-10-20: written once, at write time, by
    `script_service.freeze_extra_formats`) as `{platform: {"format": "video", "caption": str}}`, in
    EXTRA_VIDEO_PLATFORMS order — {} when the output carries neither EXTRA_FORMATS_KEY nor VIDEO_POSTS_KEY:
    every output written before Batch 3, or with MARKETING_VIDEO_EXTRA_PLATFORMS empty. `formats` is the
    output's frozen PRIMARY formats (`frozen_post_formats`). Pure.

    Raises ValueError when they are present but do not read back (a hand-edited row; the freeze writes both,
    and only when non-empty): one key without the other; not objects, or empty; the two naming different
    platforms; a platform outside EXTRA_VIDEO_PLATFORMS (x and bluesky included) or a format outside its
    EXTRA_POST_FORMATS_BY_PLATFORM; a post that is not exactly `{"title": None, "caption": <non-empty str>}`;
    no frozen primary formats, or no video among them (the extras ride on the day's one video); a platform
    whose primary post is not frozen as image or text. Never guessed: `create_posts` then records no extra
    post — and every primary one."""
    if not isinstance(output, dict) or (EXTRA_FORMATS_KEY not in output and VIDEO_POSTS_KEY not in output):
        return {}
    if EXTRA_FORMATS_KEY not in output or VIDEO_POSTS_KEY not in output:
        raise ValueError(f"{EXTRA_FORMATS_KEY} and {VIDEO_POSTS_KEY} are written together, but only one is there")
    extra, video_posts = output[EXTRA_FORMATS_KEY], output[VIDEO_POSTS_KEY]
    if not isinstance(extra, dict) or not isinstance(video_posts, dict) or not extra or not video_posts:
        raise ValueError(f"{EXTRA_FORMATS_KEY} / {VIDEO_POSTS_KEY} are not non-empty objects")
    if set(extra) != set(video_posts):
        raise ValueError(f"{EXTRA_FORMATS_KEY} and {VIDEO_POSTS_KEY} name different platforms")
    if formats is None:
        raise ValueError("extra posts without frozen post_formats")
    if "video" not in formats.values():
        raise ValueError("extra posts on a day whose frozen formats hold no video")
    out: Dict[str, Dict[str, Any]] = {}
    for platform in extra:
        if not isinstance(platform, str) or platform not in EXTRA_VIDEO_PLATFORMS:
            raise ValueError(f"{EXTRA_FORMATS_KEY} names {str(platform)[:40]!r}, which takes no extra post")
        fmt = extra[platform]
        if not isinstance(fmt, str) or fmt not in EXTRA_POST_FORMATS_BY_PLATFORM[platform]:
            raise ValueError(f"{EXTRA_FORMATS_KEY}[{platform!r}] = {str(fmt)[:40]!r} is not an extra format of "
                             f"{platform}")
        post = video_posts[platform]
        if (not isinstance(post, dict) or set(post) != {"title", "caption"} or post.get("title") is not None
                or not isinstance(post.get("caption"), str) or not post["caption"].strip()):
            raise ValueError(f"{VIDEO_POSTS_KEY}[{platform!r}] is not a title-less post with a caption")
        if formats.get(platform) not in ("image", "text"):
            raise ValueError(f"an extra {platform} post, but {platform}'s primary post is frozen as "
                             f"{str(formats.get(platform))[:20]!r}")
    for platform in EXTRA_VIDEO_PLATFORMS:
        if platform in extra:
            out[platform] = {"format": extra[platform], "caption": video_posts[platform]["caption"]}
    return out


def frozen_video_features(output: Any, *, template: bool, run_id: Any = None) -> Tuple[str, ...]:
    """The accepted output's frozen `video_features` (Batch 2, 2026-10-19: written once, at write time, by
    `script_service.freeze_video_features`) as a sorted tuple — () when it carries none: a run frozen
    without features, or a script accepted before Batch 2 (today's video). Pure but for logging; never
    raises.

    `template`: is the script a Company Weekly template? Only the features of that kind read back
    (TEMPLATE_VIDEO_FEATURES / LESSON_VIDEO_FEATURES). A value that does not read back — not a list, a
    non-string, a duplicate, an entry outside VIDEO_FEATURES or a feature of the OTHER kind (a hook card on
    a template, a data card on a lesson: a hand-edited row) — is logged at ERROR and read as () WHOLE, never
    half-trusted: a feature only ever ALLOWS more on-screen text, so the safe reading of a row nobody can
    explain is today's video. The script read-back (`script_service.worker_video_fields`) and the on-screen
    check (`_check_onscreen_text`) both read it here, so the worker is never sent a feature the check
    would not allow."""
    if not isinstance(output, dict):
        return ()
    raw = output.get(VIDEO_FEATURES_KEY)
    if raw is None:
        return ()
    applicable = TEMPLATE_VIDEO_FEATURES if template else LESSON_VIDEO_FEATURES
    if (not isinstance(raw, list) or not all(isinstance(f, str) for f in raw) or len(set(raw)) != len(raw)
            or not set(raw) <= set(applicable)):
        logger.error("marketing run_id=%s: the accepted output's video_features do not read back for a %s "
                     "(%s) — read as none: today's video", run_id, "template" if template else "lesson",
                     str(raw)[:80])
        return ()
    return tuple(sorted(raw))


def build_up_block(output: Any, opening_card: Any = None, image_spec: Any = None) -> Optional[Dict[str, Any]]:
    """The BUILD-UP block (news-v26: a 13F list; news-v27: a Money Map — `output.video_build_up`: {"hook",
    "video_script", "rows"}) a video may narrate and draw over `opening_card` (a 13F) or `image_spec` (a Money Map) —
    the read-back's (`script_service.worker_video_fields`: what the worker is actually sent, DESIGN_REVIEW_2 M1) or,
    when None, the output's own stored one (the freeze and the server's narration check) — or None: not a template of
    BUILD_UP_SERIES, no block, or one `template_onscreen.build_up_problem_for` refuses against that card or picture (a
    malformed row; a card whose list was stripped for an older holder; a loss picture whose costs card was stripped).
    The ONE predicate: the freeze, the read-back and the narration check all read it here, so the server never accepts
    a build-up narration the read-back would not send. Pure; never raises."""
    if not isinstance(output, dict) or output.get("authorship") != TEMPLATE_AUTHORSHIP:
        return None
    series = output.get("series")
    if series not in BUILD_UP_SERIES:
        return None
    block = output.get(BUILD_UP_KEY)
    card = output.get("opening_card") if opening_card is None else opening_card
    spec = output.get("image_spec") if image_spec is None else image_spec
    if template_onscreen.build_up_problem_for(series, block, card, spec) is not None:
        return None
    return block


def build_up_frame_strings(output: Any) -> Optional[List[str]]:
    """Every string a Money Map BUILD-UP video's frames may draw (news-v27): the picture's three panels as frame 3 —
    the whole picture — draws them (`template_onscreen.build_up_frame_strings`, the run's own logos; never the
    picture's footer), or None: not a Money Map, no `build_up_block`, or a picture whose frames cannot be named (an
    unknown header logo — fail closed). A 13F build-up's frames draw a subset of its opening card's strings: None.
    Pure; never raises."""
    if not isinstance(output, dict) or output.get("series") not in BUILD_UP_BARS_SERIES:
        return None
    if build_up_block(output) is None:
        return None
    strings = template_onscreen.build_up_frame_strings(output.get("series"), output.get("image_spec"),
                                                       output.get("logos"),
                                                       template_onscreen.MONEY_MAP_BUILD_UP_ROWS[-1])
    return strings or None


def end_card_block(output: Any, run_date: Any) -> Optional[Dict[str, Any]]:
    """The frozen SHORT END CARD block (news-v26, `output.end_card`: {"note", "date", "voice", "icon"}) — or None
    unless `short_end` is frozen for the output's kind (`frozen_video_features`) AND the stored block is exactly the
    code-owned one for `run_date` and the output's own store state (`post_copy.end_card_problem`: a hand-edited row,
    another day's, or one whose store state moved, reads as no end card — today's disclaimer card). The ONE predicate
    of the read-back, the on-screen check and the narration check. Pure but for logging; never raises."""
    if not isinstance(output, dict):
        return None
    template = output.get("authorship") == TEMPLATE_AUTHORSHIP
    if VIDEO_FEATURE_SHORT_END not in frozen_video_features(output, template=template):
        return None
    block = output.get(END_CARD_KEY)
    problem = post_copy.end_card_problem(block, run_date, output.get("store_state"), series_badge_id(output))
    if problem is not None:
        logger.error("marketing: short_end is frozen but the stored end card %s — read as none (today's disclaimer "
                     "card)", problem)
        return None
    return block


def series_badge_id(output: Any) -> Optional[str]:
    """The SERIES BADGE's id of an accepted output (2026-12-05): a template's `series`, a lesson's `template_id` — the
    key SERIES_BADGES is read with — or None (neither is a string). Pure."""
    if not isinstance(output, dict):
        return None
    key = output.get("series") if output.get("authorship") == TEMPLATE_AUTHORSHIP else output.get("template_id")
    return key if isinstance(key, str) and key else None


def series_badge_names(output: Any) -> Tuple[str, ...]:
    """The SERIES_BADGES names of an output's badge id (`series_badge_id`) — () when it has none, or when the id is of
    the other kind (a lesson's must be a SERIES_BADGE_LESSON_IDS id, a template's never one). The ONE predicate of the
    write-time freeze and the read-back. Pure."""
    key = series_badge_id(output)
    names = SERIES_BADGES.get(key, ()) if key is not None else ()
    template = isinstance(output, dict) and output.get("authorship") == TEMPLATE_AUTHORSHIP
    return () if not names or (key in SERIES_BADGE_LESSON_IDS) is template else tuple(names)


def series_badge_block(output: Any, run_id: Any = None) -> Optional[Dict[str, str]]:
    """The read-back's SERIES BADGE block (2026-12-05): {"id", "text"} — the output's own badge id (`series_badge_id`)
    and its CURRENT name (the LAST entry of SERIES_BADGES[id]) — or None unless `series_badge` is frozen for the
    output's kind (`frozen_video_features`) AND the id is a SERIES_BADGES key (any other reads as no badge, ERROR: the
    write-time freeze leaves the feature out for one). Code-owned: nothing of it is read from the stored output but
    the id. Pure but for logging; never raises."""
    if not isinstance(output, dict):
        return None
    template = output.get("authorship") == TEMPLATE_AUTHORSHIP
    if VIDEO_FEATURE_SERIES_BADGE not in frozen_video_features(output, template=template, run_id=run_id):
        return None
    key = series_badge_id(output)
    names = series_badge_names(output)
    if not names:
        logger.error("marketing run_id=%s: series_badge is frozen but the output's %s %r names no series badge — read "
                     "as none (no badge)", run_id, "series" if template else "template_id", str(key)[:40])
        return None
    return dict(zip(SERIES_BADGE_KEYS, (key, names[-1])))


def series_badge_texts(output: Any, run_id: Any = None) -> Tuple[str, ...]:
    """Every name the output's video may draw as its series badge — EVERY entry of SERIES_BADGES[its id] (a rename
    between the read-back and the registration never 422s), only while `series_badge_block` reads; () otherwise.
    Never another id's names. Pure but for logging; never raises."""
    block = series_badge_block(output, run_id)
    return SERIES_BADGES[block["id"]] if block is not None else ()


#: The series whose video may be ANIMATED (2026-12-06, owner decision (a): the Clerk and the bills are Money Map only).
MM_ANIM_SERIES = news_templates.MM_ANIM_SERIES


def mm_anim_block(output: Any) -> Optional[Dict[str, Any]]:
    """The ANIMATED Money Map block (news-v28, `output.video_mm_anim`: {"variants": [...], "ghost": [...]}) a video may
    speak and draw — or None: not a template Money Map, a store state other than LIVE (the app line "Look up how a
    company makes money, in the app." is an availability claim, owner 2026-12-06 with the "Download" line of
    2026-12-03), no block, or one `news_templates.mm_anim_problem` refuses against the output's own picture, frozen
    input and lexicon (a hand-edited row). The ONE predicate of the write-time freeze, the read-back and the narration
    check — the server never accepts an animated narration the read-back would not send. Pure; never raises (the
    re-check itself logs a malformed row)."""
    if not isinstance(output, dict) or output.get("authorship") != TEMPLATE_AUTHORSHIP:
        return None
    if output.get("series") != MM_ANIM_SERIES or MM_ANIM_KEY not in output:
        return None
    if post_copy.normalize_store_state(output.get("store_state")) != post_copy.STORE_LIVE:
        return None
    if news_templates.mm_anim_problem(output) is not None:
        return None
    return output[MM_ANIM_KEY]


def mm_anim_frame_strings(output: Any) -> FrozenSet[str]:
    """Every string an ANIMATED Money Map video may draw besides its build-up frames (2026-12-06, owner: "Yes, as
    recommended"): the app scene's code-owned labels (`money_map_anim.APP_BEAT_TEXT`, SPEC N6) and its SAMPLE figures
    (`money_map_anim.APP_SAMPLE_VALUES`, N7 — the only drawn figures that are not the record's: allowed by POSITION,
    i.e. only on a video that declares the animation, never pattern-based), the app scene's footer
    (`post_copy.IMAGE_FOOTER_HEAD`, "Not investment advice"), the money_map series badge drawn big on the cover (every
    SERIES_BADGES["money_map"] name — never another series'), and the picture's year line (`image_spec.subtitle`).
    Empty unless `mm_anim_block` reads. Pure; never raises."""
    if mm_anim_block(output) is None:
        return frozenset()
    spec = output.get("image_spec")
    subtitle = spec.get("subtitle") if isinstance(spec, dict) else None
    return frozenset((*money_map_anim.APP_BEAT_TEXT, *money_map_anim.APP_SAMPLE_VALUES, post_copy.IMAGE_FOOTER_HEAD,
                      *SERIES_BADGES.get(MM_ANIM_SERIES, ()),
                      *([subtitle] if isinstance(subtitle, str) and subtitle else [])))


#: The narration variants a video may speak (news-v26): today's hook + video_script, or the frozen build-up block.
NARRATION_BASE = "base"
NARRATION_BUILD_UP = "build_up"
#: 2026-12-06: the ANIMATED Money Map's two narrations (`mm_anim_block`'s variants, the store line always LAST) — with
#: its teaching line, and without it (the worker's voice ladder may drop the teaching line to fit its budget). Mirrored
#: by name in `marketing/cards.py`.
NARRATION_MM_ANIM_TEACH = "mm_anim_teach"
NARRATION_MM_ANIM = "mm_anim"
NARRATION_MM_ANIM_VARIANTS: Tuple[str, ...] = (NARRATION_MM_ANIM_TEACH, NARRATION_MM_ANIM)
#: The narrations a BUILD-UP video speaks (its frames follow the lines): the static block's and the animated two.
NARRATION_BUILD_UP_VARIANTS: Tuple[str, ...] = (NARRATION_BUILD_UP, *NARRATION_MM_ANIM_VARIANTS)


def mm_anim_variant(output: Any, name: str) -> Optional[Dict[str, Any]]:
    """The `mm_anim_block` variant a narration NAME stands for — NARRATION_MM_ANIM_TEACH: the teaching one (the first,
    only when it carries a teaching id), NARRATION_MM_ANIM: the plain one (always the last) — or None. Pure."""
    block = mm_anim_block(output)
    if block is None:
        return None
    variants = block["variants"]
    if name == NARRATION_MM_ANIM:
        return variants[-1]
    if name == NARRATION_MM_ANIM_TEACH and len(variants) == 2 and variants[0].get("teach") is not None:
        return variants[0]
    return None


def narration_variants(output: Any, run_date: Any) -> List[Tuple[str, bool, List[str]]]:
    """Every narration the run's video may speak, as (variant, speaks the store line, its spoken words): today's
    (NARRATION_BASE: the hook, then every script line — `narration_words`) always; the 13F BUILD-UP block's hook and
    lines (NARRATION_BUILD_UP) when `build_up` is frozen and `build_up_block` holds on the stored card; and each of
    them followed by the frozen end card's store line ("Download Caydex on the App Store.") when `end_card_block`
    holds and carries one (prelaunch speaks none). The worker narrates the store line LAST, over the end card, and may
    leave it out when the narration would not fit its budget — so both forms are allowed, never a third.

    2026-12-06 (the animated Money Map): while `mm_animated` is frozen beside `build_up` and `mm_anim_block` reads, also
    the animated narrations — NARRATION_MM_ANIM_TEACH (the teaching variant, when the block has one) and
    NARRATION_MM_ANIM (the plain one): each variant's hook and lines, ALWAYS followed by the store line (the app line
    leads into it; never the form without it, and none at all when the end card speaks no store line). Today's two
    stay allowed beside them — the worker's voice fallback speaks the build-up's. Pure."""
    if not isinstance(output, dict):
        return []
    template = output.get("authorship") == TEMPLATE_AUTHORSHIP
    bases: List[Tuple[str, List[str]]] = [(NARRATION_BASE, narration_words(output))]
    features = frozen_video_features(output, template=True) if template else ()
    built_up = False
    if template and VIDEO_FEATURE_BUILD_UP in features:
        block = build_up_block(output)
        if block is not None:
            built_up = True
            words = spoken_words(block["hook"])
            for line in block["video_script"]:
                words += spoken_words(line)
            bases.append((NARRATION_BUILD_UP, words))
    end = end_card_block(output, run_date)
    voice = spoken_words(end["voice"]) if end is not None and isinstance(end.get("voice"), str) else []
    out: List[Tuple[str, bool, List[str]]] = []
    for name, words in bases:
        out.append((name, False, words))
        if voice:
            out.append((name, True, words + voice))
    if built_up and voice and VIDEO_FEATURE_MM_ANIMATED in features:
        for name in NARRATION_MM_ANIM_VARIANTS:
            variant = mm_anim_variant(output, name)
            if variant is None:
                continue
            words = spoken_words(variant["hook"])
            for line in variant["video_script"]:
                words += spoken_words(line)
            out.append((name, True, words + voice))
    return out


def match_narration(output: Any, got: List[str], run_date: Any) -> Optional[Tuple[str, bool]]:
    """(variant, speaks the store line) of the narration whose words `got` are exactly (`narration_variants`), or
    None when they are none of them. Pure."""
    for name, spoke_end, words in narration_variants(output, run_date):
        if got == words:
            return name, spoke_end
    return None


def _closest_narration(output: Any, got: List[str], run_date: Any) -> Tuple[str, int, int]:
    """(the variant, its word count, the first word where `got` differs from it) of the allowed narration that shares
    the LONGEST prefix with `got` — the first one on a tie, today's first — what a refusal names (DESIGN_REVIEW_2 L11:
    the narration the worker most likely meant, never always today's). Pure."""
    best: Optional[Tuple[str, int, int]] = None
    for name, spoke_end, words in narration_variants(output, run_date):
        at = next((i for i, (a, b) in enumerate(zip(got, words)) if a != b), min(len(got), len(words)))
        if best is None or at > best[2]:
            best = (f"{name}{' + store line' if spoke_end else ''}", len(words), at)
    return best or (NARRATION_BASE, 0, 0)


def hook_card_problem(output: Any) -> Optional[str]:
    """Why the accepted hook cannot be a LESSON video's HOOK CARD (Batch 2), worded to follow "the accepted
    hook " in a log line — or None when it can. Two reasons, each fail closed:

    * it is not one on-screen string (`template_onscreen.drawable_problem`: not a string, blank, padded, over
      ONSCREEN_TEXT_MAX_CHARS, more than one line, not canonical, a link or a hash);
    * B2-COMPL-1 (2026-10-20): it passes the compliance checks only BESIDE its first narration line. The
      writer scans the hook with `video_script[0]` as the field a reader meets next (round 3, W3CB-2): a
      closing claim that line debunks ("Index funds are risk-free." → "Not always. …") is exempt, as by a
      next sentence. A hook card draws the hook ALONE — card 0, its burned captions hidden, the platforms'
      pinned 500 ms cover — and the debunk is heard only after the card leaves. So a compliance hit the hook
      draws alone but not beside line 0 (`compliance.scan_text`, the SAME default arguments on both sides: a
      row the writer ran differently — strict instruments, the item's company and fact-sheet words — fires on
      both or neither, and cancels) refuses the card: the video opens as before, on its first card. No line 0
      (a missing or malformed `video_script`) is no context to lean on: both scans are the hook alone.
      RR-B2F-1 (2026-10-20): a HIT is its (code, detail) pair, never the code alone — a strict-only row of the
      same code ("reward patient investors", class_b_forward) firing on both scans used to hide a leaning hit
      of that code ("a recession is coming", debunked only by line 0), and the card froze.

    The codes are named, never the text (model text stays out of the logs). Pure; never raises."""
    hook = output.get("hook") if isinstance(output, dict) else None
    problem = template_onscreen.drawable_problem(hook)
    if problem is not None:
        return f"is not one drawable string ({problem})"
    lines = output.get("video_script")
    first = lines[0] if isinstance(lines, list) and lines and isinstance(lines[0], str) else ""
    alone = {(v.code, v.detail) for v in compliance.scan_text("hook", hook)}
    beside = {(v.code, v.detail) for v in compliance.scan_text("hook", hook, next_text=first)}
    leaning = sorted({code for code, _detail in alone - beside})
    if leaning:
        return f"passes the compliance checks only beside its first narration line ({', '.join(leaning)})"
    return None


def hook_card_text(output: Any) -> Optional[str]:
    """What a LESSON video's HOOK CARD (Batch 2) draws: the accepted hook, verbatim — or None when
    `hook_card_problem` names a reason (not one on-screen string, or compliant only beside its first narration
    line). The ONE predicate: `freeze_video_features` freezes `hook_card` only when this is not None, the
    read-back sends it only then, and the on-screen check allows the hook only then. Pure; never raises."""
    return output["hook"] if hook_card_problem(output) is None else None


def data_card_strings(output: Any) -> Optional[List[str]]:
    """What a TEMPLATE video's DATA CARD (Batch 2) may draw: the day's post image exactly as the server
    allows it on the post itself (`_check_template_image_text`) — its closed `image_spec`'s strings with each
    referenced logo's company name (the wordmark tile of a missing logo), the code-owned `image_footer` last
    (`template_onscreen.image_strings`). Never `image_post`: on a template that is the alt text.

    None when the run's script read-back cannot carry that picture to the worker, so no data card can be
    drawn from it: the frozen post formats do not read back (`script_service.worker_script` then sends no
    `image_footer`), there is no footer, the spec does not validate against the run's own logos and that
    footer, or its layout is never a data card (outside `template_onscreen.DATA_CARD_LAYOUTS`: the
    `feature` picture, whose facts carry the filing's cost per share — owner decision 5 of 2026-11-15 keeps
    that off every video surface). `freeze_video_features` freezes `data_card` only when this is not None,
    and the on-screen check allows these strings only then. Pure; never raises."""
    if not isinstance(output, dict):
        return None
    try:
        if frozen_post_formats(output) is None:
            return None
    except ValueError:
        return None
    footer = output.get("image_footer")
    if not isinstance(footer, str) or not footer.strip():
        return None
    spec, logos = output.get("image_spec"), output.get("logos")
    if template_onscreen.validate_image_spec(spec, template_onscreen.logo_keys(logos), footer=footer) is not None:
        return None
    if spec.get("layout") not in template_onscreen.DATA_CARD_LAYOUTS:      # a dict: the spec validated
        return None
    return template_onscreen.image_strings(spec, logos) or None


def _video_draws_picture(output: Any, video_asset: Any) -> bool:
    """Does the run's verified video draw the day's PICTURE (B3-LIVE-1)? True only when the accepted output froze
    `data_card` (`frozen_video_features`, read as a template's) AND the video asset itself says which text card the
    data card replaced (`metadata.data_card_slot`, an int — the worker records None when it kept the text card:
    a picture that would not fit legibly, an older worker). A template's EXTRA video post whose caption speaks of
    the picture's rows (a Form 4 roundup) is recorded only then (`news_templates.extra_video_problems`). Pure;
    never raises."""
    if VIDEO_FEATURE_DATA_CARD not in frozen_video_features(output, template=True):
        return False
    meta = video_asset.get("metadata") if isinstance(video_asset, dict) else None
    slot = meta.get("data_card_slot") if isinstance(meta, dict) else None
    return isinstance(slot, int) and not isinstance(slot, bool)


#: The platforms that could post the day's picture at all (an `image` format in the map): the only ones an
#: `image_fallback` may name.
_PICTURE_CAPABLE = frozenset(p for p, fmts in POST_FORMATS_BY_PLATFORM.items() if "image" in fmts)
#: Platforms MARKETING_FIRST_COMMENT_PLATFORMS may never list (schemas.FIRST_COMMENT_PLATFORMS: on X a
#: comment is another billed post; Bluesky is direct and its caption already carries a tappable link).
_NEVER_FIRST_COMMENT = frozenset({"x", "bluesky"})


def parse_first_comment_platforms(raw: Any) -> frozenset:
    """MARKETING_FIRST_COMMENT_PLATFORMS as the set of platforms whose posts carry the automatic first
    comment (Batch 1, 2026-10-15) — members of FIRST_COMMENT_PLATFORMS only. Re-validated here, at call
    time: the Settings validator normalises a deployed value, but a value set on the live object (a
    console, a test) skips it — so "x" / "bluesky" (refused) and unknown tokens are dropped with an ERROR
    here too, and a non-string is no platform (no comment: the fail-closed side). Never raises."""
    if not isinstance(raw, str):
        logger.error("marketing create_posts: MARKETING_FIRST_COMMENT_PLATFORMS is not a string (%s) — no first "
                     "comment", type(raw).__name__)
        return frozenset()
    tokens = {t.strip().lower() for t in raw.split(",") if t.strip()}
    refused = sorted(tokens & _NEVER_FIRST_COMMENT)
    if refused:
        logger.error("marketing create_posts: MARKETING_FIRST_COMMENT_PLATFORMS lists %s — refused, never a first "
                     "comment there", ",".join(refused))
    unknown = sorted(tokens - set(FIRST_COMMENT_PLATFORMS) - _NEVER_FIRST_COMMENT)
    if unknown:
        logger.error("marketing create_posts: MARKETING_FIRST_COMMENT_PLATFORMS ignored unknown platform(s) %s",
                     ",".join(t[:24] for t in unknown[:10]))
    return frozenset(tokens & set(FIRST_COMMENT_PLATFORMS))


def image_fallback_of(output: Any, *, run_id: Any = None) -> Optional[Tuple[str, frozenset]]:
    """The accepted output's `image_fallback` (Batch 1, 2026-10-15: written at write time by
    `script_service.freeze_post_formats`, or `_frozen_output` when the freeze raised) as (reason code,
    platforms), or None when it carries none. One that does not read back — not an object, a reason
    outside IMAGE_FALLBACK_REASONS, `platforms` not a list — is logged at ERROR and read as None; a
    platform entry that could never post a picture (not an image-capable post platform) is dropped
    (ERROR). The note explains a text day to
    the owner and never gates anything: a hand-edited row costs the stamp, never the posts. Pure but for
    logging."""
    # The OUTPUT key `script_service.IMAGE_FALLBACK_KEY` (that module imports this one, so the name is
    # spelled here; the end-to-end tests freeze with the real function and stamp with this one).
    if not isinstance(output, dict) or output.get("image_fallback") is None:
        return None
    raw = output["image_fallback"]
    reason = raw.get("reason") if isinstance(raw, dict) else None
    platforms = raw.get("platforms") if isinstance(raw, dict) else None
    if not isinstance(reason, str) or reason not in IMAGE_FALLBACK_REASONS or not isinstance(platforms, list):
        logger.error("marketing create_posts run_id=%s: the accepted output's image_fallback does not read back "
                     "(reason=%r) — no post is stamped with it", run_id, str(reason)[:40])
        return None
    bad = [p for p in platforms if not (isinstance(p, str) and p in _PICTURE_CAPABLE)]
    if bad:
        logger.error("marketing create_posts run_id=%s: the accepted output's image_fallback names %d entr(ies) "
                     "that could never post a picture — dropped", run_id, len(bad))
    return reason, frozenset(p for p in platforms if isinstance(p, str) and p in _PICTURE_CAPABLE)


_WRITTEN_BY_CAP = 80


def written_by_note(output: Any) -> Optional[Dict[str, str]]:
    """`metadata[POST_METADATA_WRITTEN_BY]` for every post of the run: the accepted output's
    `served_by` (the writer) and `judge.served_by`, each a capped one-line string — None when neither
    is there (every role on its default Gemini path: the rows stay byte-identical). Pure."""
    if not isinstance(output, dict):
        return None
    judge = output.get("judge") if isinstance(output.get("judge"), dict) else {}
    note: Dict[str, str] = {}
    for key, value in (("writer", output.get("served_by")), ("judge", judge.get("served_by"))):
        if isinstance(value, str) and value.strip():
            note[key] = " ".join(value.split())[:_WRITTEN_BY_CAP]
    return note or None


def video_features_note(output: Any, *, template: bool, run_id: Any = None,
                        video_asset: Any = None) -> Optional[List[str]]:
    """The note `create_posts` stamps on each VIDEO post as `metadata[POST_METADATA_VIDEO_FEATURES]` (Batch 2,
    B2-METRICS-ATTRIBUTION): the run's frozen video features, a sorted list (`frozen_video_features`, read with
    the script's own kind). None — nothing stamped — when the output carries none (absent, null or []: those
    rows stay byte-identical to a run before Batch 2) or when the stored list does not read back
    (`frozen_video_features` logs the ERROR; a WARNING here says the posts go without the note). It explains a
    video to the measure step and the digest and never gates anything: a hand-edited row costs the note,
    never a post. Pure but for logging.

    news-v26 (DESIGN_REVIEW_2 L8): given the run's VERIFIED `video_asset`, the note names what that video SHOWED,
    never only what was frozen: `build_up` only when the video declared its build-up frames
    (`metadata.build_up` True) with no fallback (`metadata.build_up_fallback` None — the plain opening card under
    every line is not a build-up), `short_end` only when it drew the short end card's note (the store line itself
    may have been left out for the narration's budget — `metadata.end_line` says whether it was spoken). Each loss
    is logged INFO. None (no note) when nothing is left."""
    raw = output.get(VIDEO_FEATURES_KEY) if isinstance(output, dict) else None
    if raw is None or (isinstance(raw, list) and not raw):
        return None
    features = frozen_video_features(output, template=template, run_id=run_id)
    if not features:
        logger.warning("marketing create_posts run_id=%s: the accepted output's video_features do not read back — "
                       "no video_features note on its video posts", run_id)
        return None
    shown = list(features)
    meta = video_asset.get("metadata") if isinstance(video_asset, dict) else None
    if isinstance(meta, dict):
        if VIDEO_FEATURE_BUILD_UP in shown and not (meta.get(ASSET_METADATA_BUILD_UP) is True
                                                    and meta.get(ASSET_METADATA_BUILD_UP_FALLBACK) is None):
            logger.info("marketing create_posts run_id=%s: build_up was frozen, but the verified video did not draw "
                        "the build-up frames (fallback=%s) — not in its video_features note", run_id,
                        str(meta.get(ASSET_METADATA_BUILD_UP_FALLBACK))[:40])
            shown.remove(VIDEO_FEATURE_BUILD_UP)
        drawn = meta.get("onscreen_text") if isinstance(meta.get("onscreen_text"), list) else []
        if VIDEO_FEATURE_SHORT_END in shown and post_copy.END_CARD_NOTE not in drawn:
            logger.info("marketing create_posts run_id=%s: short_end was frozen, but the verified video ends on the "
                        "disclaimer card — not in its video_features note", run_id)
            shown.remove(VIDEO_FEATURE_SHORT_END)
        # 2026-12-05 (review): the entrance and the SFX are named only when the video says it drew them — the
        # worker declares `entrance_frames` / `sfx_events` (0: nothing of it reached the render) and, after a failed
        # render, `effects_fallback` (the effects the second render left out)
        dropped = str(meta.get("effects_fallback") or "").split(",")
        # (fix-pass review) a fallback render also leaves the push-in out (render.FALLBACK_FEATURES) — and a
        # video whose metadata says push_in False never moved — so the note never credits a push-in it lacks
        if VIDEO_FEATURE_PUSH_IN in shown and (VIDEO_FEATURE_PUSH_IN in dropped or meta.get("push_in") is False):
            logger.info("marketing create_posts run_id=%s: push_in was frozen, but the verified video did not draw "
                        "it (push_in=%s, fallback=%s) — not in its video_features note", run_id,
                        str(meta.get("push_in"))[:8], str(meta.get("effects_fallback"))[:40])
            shown.remove(VIDEO_FEATURE_PUSH_IN)
        for feature, key in ((VIDEO_FEATURE_ENTRANCE, "entrance_frames"), (VIDEO_FEATURE_SFX, "sfx_events"),
                             (VIDEO_FEATURE_WALKER, "walker_frames")):
            count = meta.get(key)
            drew = isinstance(count, int) and not isinstance(count, bool) and count > 0 and feature not in dropped
            if feature in shown and not drew:
                logger.info("marketing create_posts run_id=%s: %s was frozen, but the verified video did not draw it "
                            "(%s=%s, fallback=%s) — not in its video_features note", run_id, feature, key,
                            str(count)[:12], str(meta.get("effects_fallback"))[:40])
                shown.remove(feature)
        # 2026-12-05: the series badge is named only when the verified video DREW it (one of its series' names among
        # the strings it declared — a video whose cards could not all fit it draws none)
        if VIDEO_FEATURE_SERIES_BADGE in shown and not any(t in drawn for t in series_badge_texts(output, run_id)):
            logger.info("marketing create_posts run_id=%s: series_badge was frozen, but the verified video did not "
                        "draw it — not in its video_features note", run_id)
            shown.remove(VIDEO_FEATURE_SERIES_BADGE)
        if VIDEO_FEATURE_SHORT_END in shown and meta.get(ASSET_METADATA_END_LINE) is not True:
            logger.info("marketing create_posts run_id=%s: the verified video shows the short end card without its "
                        "spoken store line (left out for the narration's budget, or prelaunch)", run_id)
    # 2026-12-06: the animated Money Map is named only when the verified video says it DREW the animation
    # (`metadata.mm_anim` True) — a static fallback (`mm_anim` False + its reason), a holder that rendered today's video
    # (no key) or no verified video at all never claims it
    if VIDEO_FEATURE_MM_ANIMATED in shown and not (isinstance(meta, dict) and meta.get(ASSET_METADATA_MM_ANIM) is True):
        logger.info("marketing create_posts run_id=%s: mm_animated was frozen, but the verified video did not draw the "
                    "animation (mm_anim=%s, fallback=%s) — not in its video_features note", run_id,
                    str(meta.get(ASSET_METADATA_MM_ANIM) if isinstance(meta, dict) else None)[:8],
                    str(meta.get(ASSET_METADATA_MM_ANIM_FALLBACK) if isinstance(meta, dict) else None)[:40])
        shown.remove(VIDEO_FEATURE_MM_ANIMATED)
    return shown or None


# ── per-post art (workstream C, owner decisions 2026-11-15) ────────────────────
#
# The art itself is made by `script_service._attach_art` (post_art.make_post_art) and stored here (`store_art`);
# the accepted output's `art` record is the ONE source of truth: what the worker may draw (`post_art.worker_art`),
# what a drawn surface may declare (`art_declared_problem` below: the post image's `art_sha256`, the video's
# `opening_art_sha256`), what the posts note (`art_note`) and what the month has spent (`art_spend_of`).

#: The art note's subject cap (model text: shown only to the owner, inside Telegram — the review line caps it again).
ART_NOTE_SUBJECT_MAX_CHARS = 300
#: The art note's statuses: the record's own two, or `unreadable` (a record that is not an object).
_ART_NOTE_STATUSES = (post_art.STATUS_OK, post_art.STATUS_FAILED)


def _fold_note(text: Any, cap: int) -> Optional[str]:
    """Model text as a note may carry it: one line, whitespace collapsed, printable only, capped; None when empty."""
    if not isinstance(text, str):
        return None
    folded = "".join(ch for ch in " ".join(text[: cap * 4].split()) if ch.isprintable())[:cap]
    return folded or None


def art_surfaces(output: Any) -> Tuple[str, ...]:
    """Where the accepted output's art may be DRAWN (decision 4, recorded at art time and narrowed to the surfaces the
    day's frozen formats carry, `script_service._on_the_day`): ("picture", "cover") for a spotlight series —
    ("cover",) on a spotlight day frozen without a picture post —, ("cover",) for the main lane's single-company
    records — and () when the output
    has no DRAWABLE art (`post_art.drawable_art`: none, a failed record, a lesson, a record that does not
    validate). Owner decisions 2026-11-20 ("Drop it from insider posts (Recommended)"): the PICTURE surface is allowed
    only for a series of `post_art.PICTURE_SERIES` (none today — the Money Map's art is its cover alone), whatever a
    hand-edited record lists. Pure but for drawable_art's ERROR on a broken ok record."""
    if not isinstance(output, Mapping) or post_art.drawable_art(output) is None:
        return ()
    raw = output["art"].get("surfaces")
    allowed = {post_art.SURFACE_COVER} | (
        {post_art.SURFACE_PICTURE} if output.get("series") in post_art.PICTURE_SERIES else set())
    return tuple(s for s in post_art.SURFACES if isinstance(raw, list) and s in raw and s in allowed)


def art_declared_problem(output: Any, declared: Any, drawn: Any, *, surface: str, template: bool) -> Optional[str]:
    """Why ONE drawn surface's art declaration is refused, or None — `template_onscreen.art_declaration_problem`
    against the accepted output's drawable art (`post_art.drawable_art`; None for a lesson, a failed record or no
    art — any declaration there is `art_not_accepted`, the label alone `art_label_without_art`), plus the surface
    rule of decision 4: a declaration on a surface the record does not allow (`art_surfaces`: the main lane's
    picture never carries art) is `art_surface_not_allowed`. Art is never REQUIRED: no declaration and no label is
    None whatever the output carries. Pure but for drawable_art's ERROR on a broken ok record."""
    accepted = (post_art.drawable_art(output) or {}).get("sha256") if template else None
    problem = template_onscreen.art_declaration_problem(declared, accepted, drawn)
    if problem is None and declared is not None and surface not in art_surfaces(output):
        return "art_surface_not_allowed"
    return problem


def art_note(output: Any, *, picture: bool, cover: bool, run_id: Any = None) -> Optional[Dict[str, Any]]:
    """`metadata[POST_METADATA_ART]` for every post of a run whose accepted output carries an `art` record — None
    (nothing stamped: switch-off rows stay byte-identical) when it carries none. A NOTE for the review message and
    the digest, never a gate: {status ok|failed|unreadable, reason (post_art.ART_REASONS or None), subject (folded,
    ≤ ART_NOTE_SUBJECT_MAX_CHARS, model text), treatment (post_art.MARKETING_TREATMENTS or None), redrawn (a
    second draw was made), flags (every check flag raised, distinct, in order), surfaces (where the record allows
    it), drawn {picture, cover} (what the run's VERIFIED post image / video declared drawing — the caller's
    reading)}. An `ok` record that does not validate reads `failed` / internal_error (drawable_art logs the ERROR).
    Never a model name, a url or the usage. Pure but for logging."""
    if not isinstance(output, Mapping) or output.get("art") is None:
        return None
    art = output.get("art")
    drawn = {"picture": picture is True, "cover": cover is True}
    if not isinstance(art, Mapping):
        logger.error("marketing create_posts run_id=%s: the accepted output's art record is not an object (%s) — "
                     "noted as unreadable", run_id, type(art).__name__)
        return {"status": "unreadable", "reason": None, "subject": None, "treatment": None, "redrawn": False,
                "flags": [], "surfaces": [], "drawn": drawn}
    status = art.get("status") if art.get("status") in _ART_NOTE_STATUSES else post_art.STATUS_FAILED
    reason = art.get("reason") if art.get("reason") in post_art.ART_REASONS else None
    if status == post_art.STATUS_OK and post_art.drawable_art(output) is None:
        status, reason = post_art.STATUS_FAILED, "internal_error"
    if status == post_art.STATUS_FAILED and reason is None:
        reason = "internal_error"
    if status == post_art.STATUS_OK:
        reason = None
    known_flags = (*post_art.CHECK_FLAGS, post_art.NOT_RECOGNISABLE)
    flags: List[str] = []
    for check in art.get("checks") if isinstance(art.get("checks"), list) else ():
        for flag in (check.get("flags") if isinstance(check, Mapping) and isinstance(check.get("flags"), list)
                     else ()):
            if flag in known_flags and flag not in flags:
                flags.append(flag)
    attempts = art.get("attempts")
    surfaces = art.get("surfaces")
    return {
        "status": status,
        "reason": reason,
        "subject": _fold_note(art.get("subject"), ART_NOTE_SUBJECT_MAX_CHARS),
        "treatment": art.get("treatment") if art.get("treatment") in post_art.MARKETING_TREATMENTS else None,
        "redrawn": isinstance(attempts, int) and not isinstance(attempts, bool) and attempts >= 2,
        "flags": flags,
        "surfaces": [s for s in post_art.SURFACES if isinstance(surfaces, list) and s in surfaces],
        "drawn": drawn,
    }


def art_spend_of(rows: Any) -> Optional[Dict[str, int]]:
    """{micros, images, images_uncertain, runs} that the art records of `rows` (`art_usage_between`: one per
    script, ANY number a day) stand for — or None when ANY record's spend cannot be read: a record that is not an
    object, a usage that is not one, a stored `estimated_micros` that is not a plain non-negative int (a minimal
    record whose Claude spend was lost), or a usage `post_art.estimated_micros` cannot price. Each record counts
    the LARGER of its stored estimate and today's re-pricing (fail closed: the cap never reads less than was
    recorded). A row without art (None) counts nothing. Pure."""
    micros = images = uncertain = runs = 0
    for row in rows if isinstance(rows, (list, tuple)) else [object()]:
        art = row.get("art") if isinstance(row, Mapping) else object()
        if art is None:
            continue
        usage = art.get("usage") if isinstance(art, Mapping) else None
        if not isinstance(usage, Mapping):
            return None
        stored = usage.get("estimated_micros")
        again = post_art.estimated_micros(usage)
        n_images, n_uncertain = usage.get("images", 0), usage.get("images_uncertain", 0)
        plain = [v for v in (stored, n_images, n_uncertain)
                 if isinstance(v, int) and not isinstance(v, bool) and v >= 0]
        if again is None or len(plain) != 3:
            return None
        micros += max(stored, again)
        images += n_images
        uncertain += n_uncertain
        runs += 1
    return {"micros": micros, "images": images, "images_uncertain": uncertain, "runs": runs}


def _template_script(run_id: str, script: Dict[str, Any], output: Dict[str, Any], *, what: str) -> bool:
    """Is the accepted script a Company Weekly TEMPLATE (drop 2)? Decided by the SCRIPT's frozen
    `template_id` (`selection.content_class_of`: a news series → C/F), never by the run's mirror or the
    worker. A template script must carry template authorship, and a lesson script must not — either
    disagreement is a hand-edited row whose on-screen check has no honest allow-list (422)."""
    klass = selection.content_class_of(script.get("template_id"))
    authorship = output.get("authorship")
    if klass in NEWS_CLASSES:
        if authorship != TEMPLATE_AUTHORSHIP:
            raise MarketingRequestInvalid(
                f"run {run_id}: the accepted script is class {klass} (template {script.get('template_id')!r}) "
                f"but its output's authorship is {str(authorship)[:20]!r}; no {what} is checked against it")
        return True
    if authorship == TEMPLATE_AUTHORSHIP:
        raise MarketingRequestInvalid(
            f"run {run_id}: the accepted output claims template authorship under the non-template id "
            f"{str(script.get('template_id'))[:40]!r}; no {what} is checked against it")
    return False


def stale_template_problem(output: Any) -> Optional[str]:
    """Why an accepted TEMPLATE output can never become a post under this code, or None: it was composed by another
    `news_templates.TEMPLATE_VERSION` (absent included) — the `template_changed` refusal `news_templates.revalidate`
    gives it at create_posts. Read at media registration too (final review 2026-11-20): a news-v21 day accepted before
    a deploy and resumed after it draws its stored LONG footer, which today's on-screen checks refuse with a 422 — a
    failed attempt, retried up to MARKETING_MAX_RUN_ATTEMPTS times, re-rendering each time — when the day can only
    end in create_posts' 409 skip anyway. Asked first, the day is skipped `template_refused` at once. Pure; never
    raises."""
    version = output.get("template_version") if isinstance(output, dict) else None
    if isinstance(version, str) and version == news_templates.TEMPLATE_VERSION:
        return None
    return f"composed by {str(version)[:20]!r}, this code is {news_templates.TEMPLATE_VERSION}"


def _refuse_stale_template(run_id: str, output: Dict[str, Any], *, what: str) -> None:
    """MarketingTemplateRefused (409: the worker skips the day `template_refused`) for a template output another
    TEMPLATE_VERSION composed (`stale_template_problem`), before any on-screen check of its `what` — logged ERROR."""
    problem = stale_template_problem(output)
    if problem is None:
        return
    logger.error("marketing %s TEMPLATE REFUSED run_id=%s: the accepted template was %s — it can never post "
                 "(create_posts' template_changed); nothing registered, the day is skipped", what, run_id, problem)
    raise MarketingTemplateRefused(
        f"run {run_id}: the accepted template was {problem}; no {what} is registered for it")


def picture_footer_problem(output: Any, *, template: bool) -> Optional[str]:
    """Why the accepted output's `image_footer` is not a short footer today's code writes (news-v23, the restyle of
    2026-11-19 — owner: "if we can't remove, then say it shortly"), or None. A lesson's is exactly
    `post_copy.IMAGE_FOOTER_HEAD`; a template's is a family form (`post_copy.image_footer_problem`: the closed source
    table, each source's date shape). Which family a series takes is `news_templates.validate_package`'s check (it
    runs at compose and again at create_posts' `revalidate`); this one fences what a picture may be registered
    under. The long footer of news-v22 and before ("Educational only · … · Caydex …") is refused: an output accepted
    before the restyle registers no picture (its template is refused at create_posts anyway — another
    TEMPLATE_VERSION), and a picture drawing it is not drawing today's footer. Pure; never raises."""
    footer = output.get("image_footer") if isinstance(output, dict) else None
    authorship = post_copy.AUTHORSHIP_TEMPLATE if template else post_copy.AUTHORSHIP_AI
    return post_copy.image_footer_problem(footer, authorship)


def _series_trail(script: Dict[str, Any]) -> List[Dict[str, str]]:
    """The fallback trail the selection recorded in the script's fact sheet (`fact_sheet.selection.trail`,
    drop 2), as JSON-safe `{series, outcome, reason?}` string entries — at most 8, anything malformed
    skipped. [] for a script with no selection block (a lesson-only plan, or written before drop 2)."""
    sheet = script.get("fact_sheet") if isinstance(script.get("fact_sheet"), dict) else {}
    block = sheet.get("selection") if isinstance(sheet.get("selection"), dict) else {}
    out: List[Dict[str, str]] = []
    for entry in block.get("trail") if isinstance(block.get("trail"), list) else []:
        if not isinstance(entry, dict):
            continue
        kept = {k: str(entry[k])[:60] for k in ("series", "outcome", "reason")
                if isinstance(entry.get(k), str) and entry[k]}
        if "series" in kept and "outcome" in kept:
            out.append(kept)
        if len(out) >= SERIES_TRAIL_MAX:
            break
    return out


#: How many fallback steps a run's / a post's `series_trail` keeps (the longest plan has 6 steps).
SERIES_TRAIL_MAX = 8

#: The trail-entry key a script records a CHECKED Form 4 window under (C0, 2026-11-16: ``{"start", "end"}`` ISO dates;
#: `script_service.TRAIL_WINDOW_KEY` is pinned equal). The run / post `series_trail` mirrors never carry it.
TRAIL_WINDOW_KEY = "window"
#: `_recorded_window`'s answer for a recorded window that does not read back (distinct from "none recorded").
_UNREADABLE_WINDOW: Any = object()


def _recorded_window(fact_sheet: Any, series: str, run_date: date) -> Any:
    """The checked window `(start, end)` a script's fact sheet records for `series` (its trail entry's
    TRAIL_WINDOW_KEY), None when it records none, or `_UNREADABLE_WINDOW` when one is there but is not a window of a run
    on `run_date`: two ISO dates, start ≤ end < run_date, at most `SPOTLIGHT_MAX_WINDOW_DAYS` days long. The LAST entry
    of `series` carrying the key wins. Pure, never raises."""
    sheet = fact_sheet if isinstance(fact_sheet, dict) else {}
    block = sheet.get("selection") if isinstance(sheet.get("selection"), dict) else {}
    found: Any = None
    for entry in block.get("trail") if isinstance(block.get("trail"), list) else []:
        if isinstance(entry, dict) and entry.get("series") == series and TRAIL_WINDOW_KEY in entry:
            found = entry[TRAIL_WINDOW_KEY]
    if found is None:
        return None
    try:
        start = date.fromisoformat(found["start"]) if isinstance(found.get("start"), str) else None
        end = date.fromisoformat(found["end"]) if isinstance(found.get("end"), str) else None
    except (AttributeError, ValueError, TypeError):
        return _UNREADABLE_WINDOW
    if (start is None or end is None or not start <= end < run_date
            or (end - start).days >= news_rules.SPOTLIGHT_MAX_WINDOW_DAYS):
        return _UNREADABLE_WINDOW
    return start, end


def run_worker_capabilities(run: Any) -> frozenset:
    """What the worker that HOLDS `run` declared it can render — `metadata.worker_capabilities`, written
    only by `claim_run` (server-owned) — limited to WORKER_CAPABILITIES. Empty for a run claimed by a
    worker that declared nothing (an older image), and for anything that does not read back. Pure."""
    meta = run.get("metadata") if isinstance(run, dict) and isinstance(run.get("metadata"), dict) else {}
    raw = meta.get(RUN_WORKER_CAPABILITIES_KEY)
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(c for c in raw if isinstance(c, str) and c in WORKER_CAPABILITIES)


def idempotency_key_for(run_date: date, platform: str, fmt: str, *, lane: str = RUN_LANE_MAIN,
                        replacement: int = 0) -> str:
    """The post's ledger key, which the outlets see too (Upload-Post's request id, Bluesky's record key):
    `<run_date>:<platform>:<format>` for the MAIN lane (unchanged since migration 170) and
    `<run_date>:spotlight:<platform>:<format>` for the SPOTLIGHT lane (migration 210) — so the two runs of one day
    never share a key, and `key[:10]` is still the run date everywhere it is read (`post_run_date`, `is_fresh`,
    the publish feed, the review bot, Bluesky's record key). A replacement run (migration 215, `replacement` 1 or 2)
    adds an `r<n>` segment after the lane: `<run_date>:r1:<platform>:<format>`,
    `<run_date>:spotlight:r2:<platform>:<format>` (still `key[:10]` = the run date); replacement 0 is byte for byte
    the key it always was. ValueError for an unknown lane, replacement, platform or format."""
    if lane not in LEDGER_LANES:
        raise ValueError(f"unknown lane {str(lane)[:40]!r}")
    replacement = _check_replacement(replacement)
    if lane in STUDIO_LANES and replacement != 0:
        raise ValueError("a weekend-review run has no replacement")
    if platform not in POST_PLATFORMS:
        raise ValueError(f"unknown platform {platform!r}")
    if fmt not in POST_FORMATS:
        raise ValueError(f"unknown format {fmt!r}")
    head = run_date.isoformat() if lane == RUN_LANE_MAIN else f"{run_date.isoformat()}:{lane}"
    if replacement >= 1:
        head = f"{head}:{_replacement_segment(replacement)}"
    return f"{head}:{platform}:{fmt}"


#: Post statuses that are not yet final — a run is never closed while one remains.
_OPEN_POST_STATUSES = frozenset({"pending_review", "approved", "queued"})


def post_run_date(post: Dict[str, Any]) -> Optional[date]:
    """The run day a post belongs to, from its idempotency key (`<run_date>:<platform>:<format>`, or
    `<run_date>:spotlight:<platform>:<format>` for a spotlight post — both written by `create_posts`; the date
    is the first 10 characters of either). None when the key is malformed — such a post is never fresh."""
    key = str(post.get("idempotency_key") or "")
    try:
        return date.fromisoformat(key[:10])
    except ValueError:
        return None


def is_fresh(post: Dict[str, Any], today: date) -> bool:
    """May this post still go out? Only on its run day or the next (ET) — the owner's expiry rule
    (2026-09-30), the same window a worker may claim (`claim_window_ok`)."""
    run_day = post_run_date(post)
    if run_day is None or not claim_window_ok(run_day, today):
        return False
    # A weekend story (2026-12-19) also carries the last moment its chosen time still makes sense.
    meta = post.get("metadata")
    send_by = _parse_ts(meta.get("send_by")) if isinstance(meta, dict) else None
    return send_by is None or datetime.now(timezone.utc) <= send_by


def month_start_utc(now: Optional[datetime] = None) -> datetime:
    """00:00:00 UTC on the first day of `now`'s UTC month — the X spend cap's window."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


#: The op a journal entry is counted under when it carries none (or junk): it still counts, so the
#: per-op breakdown always sums to `charges_since`.
UNKNOWN_CHARGE_OP = "unknown"
_CHARGE_OP_MAX_CHARS = 64


#: One journal entry beyond ±$1,000 is a hand edit, not a charge (X's dearest op is $0.20). Only the
#: digest's weekly cost line applies this bound — it reads such an entry as UNREADABLE; the X cap
#: never does (it keeps counting every readable amount: fail-closed).
CHARGE_MICROS_BOUND = 10 ** 9


def _journal(post: Dict[str, Any]) -> List[Any]:
    """A post's `metadata.charges` journal, or [] when there is none (or it is not a list)."""
    meta = post.get("metadata") if isinstance(post.get("metadata"), dict) else {}
    journal = meta.get("charges")
    return journal if isinstance(journal, list) else []


def _charge_entry(entry: Any) -> Optional[Tuple[str, Optional[int], Optional[datetime]]]:
    """(op, micros, at) of ONE journal entry — the reading rule shared by the X cap
    (`_dated_charges`) and the weekly cost line (`charges_between`). None for a non-dict entry.
    `micros` is None when the amount is missing or cannot be read (a bool, not a number, one too
    large for an int); `at` is None when the time cannot be read; a missing or junk op is
    `UNKNOWN_CHARGE_OP`."""
    if not isinstance(entry, dict):
        return None
    raw = entry.get("micros")
    micros: Optional[int] = None
    if raw is not None and not isinstance(raw, bool):
        try:
            micros = int(raw)
        except (TypeError, ValueError, OverflowError):
            micros = None
    op = entry.get("op")
    op = op[:_CHARGE_OP_MAX_CHARS] if isinstance(op, str) and op.strip() else UNKNOWN_CHARGE_OP
    return op, micros, _parse_ts(entry.get("at"))


def _dated_charges(post: Dict[str, Any], since: datetime) -> Iterator[Tuple[str, int]]:
    """(op, micros) of every `metadata.charges` entry of `post` dated at or after `since` — the ONE
    reading rule behind `charges_since` and `charges_by_op_since`. An entry whose time cannot be read
    is COUNTED (an over-count can only pause X early); one whose amount is missing or cannot be read
    (a bool, not a number, one too large for an int) is skipped — never an `op: 0` line in the
    digest; a missing or junk op is `UNKNOWN_CHARGE_OP`. Entries are parsed by `_charge_entry`, the
    rule the weekly cost line shares."""
    journal = _journal(post)
    if not journal:
        return
    if since.tzinfo is None:   # naive = UTC, as everywhere here (an aware/naive compare would raise)
        since = since.replace(tzinfo=timezone.utc)
    for entry in journal:
        parsed = _charge_entry(entry)
        if parsed is None or parsed[1] is None:
            continue
        op, micros, at = parsed
        if at is None or at >= since:
            yield op, micros


@dataclass(frozen=True)
class ChargeWindow:
    """What one post's journal holds for a half-open window: `micros` summed over the readable
    entries dated inside it, `undated` entries whose time cannot be read (never summed into ANY
    window — a weekly figure that counted them would count them every week), and `unreadable`
    entries dated inside it whose amount cannot be read or is beyond `CHARGE_MICROS_BOUND`."""

    micros: int = 0
    undated: int = 0
    unreadable: int = 0


def charges_between(post: Dict[str, Any], start: datetime, end: datetime) -> ChargeWindow:
    """A post's journal over [start, end) — the weekly cost line's reader. Pure and never raises;
    naive instants are UTC. Unlike the X cap's `_dated_charges` it has an upper bound, it NEVER
    counts an undated entry (it reports how many there were), and an in-window amount it cannot read
    makes the window unreadable instead of being skipped — the cost line says "unreadable", never a
    wrong number."""
    journal = _journal(post)
    if not journal:
        return ChargeWindow()
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    micros_sum = undated = unreadable = 0
    for entry in journal:
        parsed = _charge_entry(entry)
        if parsed is None:
            continue
        _op, micros, at = parsed
        if at is None:
            undated += 1
        elif start <= at < end:
            if micros is None or abs(micros) > CHARGE_MICROS_BOUND:
                unreadable += 1
            else:
                micros_sum += micros
    return ChargeWindow(micros=micros_sum, undated=undated, unreadable=unreadable)


def charges_since(post: Dict[str, Any], since: datetime) -> int:
    """Sum of a post's `metadata.charges` entries dated at or after `since` (micro-dollars). An
    entry whose time cannot be read is COUNTED — an over-count can only pause X early."""
    return sum(micros for _op, micros in _dated_charges(post, since))


def charges_by_op_since(post: Dict[str, Any], since: datetime) -> Dict[str, int]:
    """`charges_since` broken down by journal op (`x_create`, `x_metrics_read`, …). The same reading
    rule, so the values always sum to `charges_since(post, since)`."""
    out: Dict[str, int] = {}
    for op, micros in _dated_charges(post, since):
        out[op] = out.get(op, 0) + micros
    return out


def journal_entries(charge: Any = None, charges: Any = ()) -> Tuple[Tuple[str, int, Optional[Any]], ...]:
    """The cost-journal entries ONE `transition_post` writes, as (op, micros, at) — the writer's half of
    the reading rule above, checked BEFORE any I/O. `charge` is one entry and `charges` a list of them
    (Batch 1, 2026-10-15: an X image post journals its media upload AND its alt text in one fenced write,
    so a lost write can never leave half of them journaled); pass one or the other. An entry is
    `(op, micros)` or `(op, micros, at)`: op a non-empty string of at most `_CHARGE_OP_MAX_CHARS`
    characters (the readers keep no more), micros an int — negative for a refund or a correction, never a
    bool (True would journal one micro-dollar) — and `at` the instant a reversal is dated at (the charge
    it reverses; None or empty = the write's own time). Anything else raises ValueError: the journal is
    the X cap's ledger of record, and a guessed amount in it is worse than a refused write. Pure."""
    if charge is not None and charges:
        raise ValueError("transition_post: pass charge OR charges, not both")
    if charge is not None:
        raw: Tuple[Any, ...] = (charge,)
    elif charges is None:
        raw = ()
    elif isinstance(charges, (str, bytes, bytearray, dict)) or not isinstance(charges, (tuple, list)):
        raise ValueError(f"transition_post: charges must be a list of (op, micros[, at]) entries, not "
                         f"{type(charges).__name__}")
    else:
        raw = tuple(charges)
    out = []
    for entry in raw:
        if not isinstance(entry, (tuple, list)) or len(entry) not in (2, 3):
            raise ValueError(f"transition_post: charge {str(entry)[:80]!r} is not (op, micros) or (op, micros, at)")
        op, micros = entry[0], entry[1]
        if not isinstance(op, str) or not op.strip() or len(op) > _CHARGE_OP_MAX_CHARS:
            raise ValueError(f"transition_post: charge op {str(op)[:80]!r} is not a non-empty string of at most "
                             f"{_CHARGE_OP_MAX_CHARS} characters")
        if not isinstance(micros, int) or isinstance(micros, bool):
            raise ValueError(f"transition_post: charge {op} micros {str(micros)[:40]!r} is not an int")
        out.append((op, micros, entry[2] if len(entry) > 2 and entry[2] else None))
    return tuple(out)


def metrics_rev(metrics: Any) -> Tuple[Optional[str], int]:
    """(fence, next rev) for a write of `marketing_posts.metrics` whose stored value is `metrics`.

    `fence` is `metrics->>rev` exactly as PostgREST's `->>` renders the stored JSON value as text (a
    string as itself, anything else as its JSON), or None for a missing / JSON-null rev (`IS NULL`).
    The next rev is the stored one + 1 when it is a non-negative int, else 1: a hand-edited rev (a
    string, a bool, a float, a negative) is still fenced on exactly what is stored — or the write could
    never land — and the counter restarts. Pure."""
    if not isinstance(metrics, dict) or metrics.get("rev") is None:
        return None, 1
    rev = metrics["rev"]
    fence = rev if isinstance(rev, str) else json.dumps(rev)
    if type(rev) is int and rev >= 0:
        return fence, rev + 1
    return fence, 1


def expired_unreviewed(post: Dict[str, Any]) -> bool:
    """Did `post` expire WITHOUT a review decision? `metadata.expired_from` (the status it expired
    from, written by `expire_stale_posts` since 2026-10-01) decides; an older row without it is
    unreviewed when it carries no `metadata.review` decision. A post the publisher expired after an
    unknown outcome (queued → skipped) was approved, so it is not unreviewed."""
    if post.get("status") != "skipped":
        return False
    meta = post.get("metadata") if isinstance(post.get("metadata"), dict) else {}
    if meta.get("skip_reason") != "expired":
        return False
    was = meta.get("expired_from")
    if was is not None:
        return was == "pending_review"
    review = meta.get("review")
    return not (isinstance(review, dict) and review.get("decision"))


#: The statuses an APPROVED post expires from without being sent: `approved` (never claimed —
#: the X cap, a dry run, an unwired platform; `expire_stale_posts`) and `queued` (an unknown
#: outcome the platform turned out not to hold, past its day; the publisher's reconcile).
_APPROVED_UNSENT_FROM = ("approved", "queued")


def expired_approved_unsent(post: Dict[str, Any]) -> bool:
    """Did `post` expire after the owner APPROVED it, without ever reaching a platform?
    `metadata.expired_from` in (`approved`, `queued`) decides; an older row without it counts when
    it carries a review decision `approved` (`expired_unreviewed`'s legacy rule, the other way
    round). A junk `expired_from` is neither this nor unreviewed. Pure."""
    if post.get("status") != "skipped":
        return False
    meta = post.get("metadata") if isinstance(post.get("metadata"), dict) else {}
    if meta.get("skip_reason") != "expired":
        return False
    was = meta.get("expired_from")
    if was is not None:
        return was in _APPROVED_UNSENT_FROM
    review = meta.get("review")
    return isinstance(review, dict) and review.get("decision") == "approved"


_SUMMARY_KEY_RE = re.compile(r"[a-z0-9_]{1,40}", re.ASCII)


def _summary_key(value: Any) -> str:
    """A status / skip reason as a digest-safe key: code-written values pass, anything else (a hand
    edit, a newline, a non-string) is `unknown`."""
    return value if isinstance(value, str) and _SUMMARY_KEY_RE.fullmatch(value) else "unknown"


def _offered_for_review(post: Dict[str, Any]) -> bool:
    """Was the owner asked about `post` — sent it with buttons, or recorded a decision on it? A
    read-only preview (an unwired platform) never was."""
    meta = post.get("metadata") if isinstance(post.get("metadata"), dict) else {}
    return bool(meta.get("review_notified_at")) or isinstance(meta.get("review"), dict)


def close_summary(posts: List[Dict[str, Any]], *, now: Optional[str] = None) -> Dict[str, Any]:
    """What `close_finished_runs` records as `metadata.closed` on a run it closes. Pure.

    `{"at", "reason", "posts": {status: n}, "skip_reasons": {reason: n}}`; `reason` is one of
    CLOSE_REASONS:

    * `no_posts` — the run recorded none;
    * `posted` — at least one post reached a platform (published, or published then retracted);
    * otherwise judged over the posts the owner was ASKED about (sent with buttons or decided; all of
      them when none was) — read-only previews of unwired platforms always expire unreviewed, and
      would otherwise turn every day into `mixed`:
      `all_rejected` (every one rejected), `failed` (every one failed), `expired_unreviewed` (every
      one expired without a decision — `expired_unreviewed()`), `approved_unsent` (every one was
      approved and expired unsent: the X cap, a dry run, an unwired platform, or an unknown outcome
      the platform did not hold — `expired_approved_unsent()`), else `mixed`.
    * `replaced` (migration 215) — checked before `all_rejected`: every post of that basis is rejected and at least
      one was rejected by the owner's "🔄 Next company" (`replaced_by_run_id`). A run with no such post gives exactly
      the reasons it always did."""
    rows = [p for p in (posts or []) if isinstance(p, dict)]
    statuses = Counter(_summary_key(p.get("status")) for p in rows)
    skip_reasons: Counter = Counter()
    for p in rows:
        if p.get("status") == "skipped":
            meta = p.get("metadata") if isinstance(p.get("metadata"), dict) else {}
            skip_reasons[_summary_key(meta.get("skip_reason"))] += 1
    if not rows:
        reason = "no_posts"
    elif any(p.get("status") in ("published", "retracted") for p in rows):
        reason = "posted"
    else:
        basis = [p for p in rows if _offered_for_review(p)] or rows
        if all(p.get("status") == "rejected" for p in basis):
            reason = "replaced" if any(replaced_by_run_id(p) is not None for p in basis) else "all_rejected"
        elif all(p.get("status") == "failed" for p in basis):
            reason = "failed"
        elif all(expired_unreviewed(p) for p in basis):
            reason = "expired_unreviewed"
        elif all(expired_approved_unsent(p) for p in basis):
            reason = "approved_unsent"
        else:
            reason = "mixed"
    return {"at": now or _now_iso(), "reason": reason, "posts": dict(statuses),
            "skip_reasons": dict(skip_reasons)}


def _as_date(value: Any, name: str) -> date:
    """A calendar date argument (ET days, as the ledger stores them): a `date` or an ISO string. A
    datetime is refused — which day it falls on depends on a time zone the caller did not say."""
    if isinstance(value, datetime):
        raise ValueError(f"{name} must be a calendar date, not a datetime ({value!r})")
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise ValueError(f"{name} {value!r} is not an ISO date") from None
    raise ValueError(f"{name} must be a date, not {type(value).__name__}")


def _as_instant(value: Any, name: str) -> datetime:
    """An instant argument: an aware datetime (a naive one is UTC, as everywhere in this module) or
    an ISO timestamp string. A bare date is refused — midnight WHERE?"""
    if isinstance(value, datetime) or (isinstance(value, str) and "T" in value):
        parsed = _parse_ts(value)
        if parsed is not None:
            return parsed
    raise ValueError(f"{name} must be a datetime or an ISO timestamp, not {value!r}")


def decide_claim(
    existing: Optional[Dict[str, Any]],
    *,
    now: datetime,
    stale_seconds: int,
    max_attempts: int = 0,
    claim_nonce: Optional[str] = None,
) -> str:
    """Given the row already holding the claimed (`run_date`, lane) (or None), decide what the worker
    may do. Pure, so the whole matrix is unit-tested — and lane-blind: each lane's run is judged on
    its own row, by the same rules.

    * no row → CLAIMED (insert)
    * published / skipped → ALREADY_DONE
    * media_ready → MEDIA_READY (the worker's half is done; the publisher owns the rest)
    * in_progress carrying OUR `claim_nonce` → CLAIMED (our own claim whose response was
      lost; the retry must not conclude "someone else has it")
    * in_progress, last touched less than `stale_seconds` ago → IN_PROGRESS (another
      worker, or a manual run beside the cron — leave it alone). Liveness is the LATER of
      `started_at` and `updated_at`: every stage checkpoint bumps `updated_at`, so a long
      healthy run keeps itself alive, and a killed one goes quiet.
    * `attempts` ≥ `max_attempts` (when > 0) → ATTEMPTS_EXHAUSTED: a deterministically
      failing day must not re-run every hourly tick until midnight.
    * in_progress but stale, planned, or failed → CLAIMED (re-claim and resume)
    """
    if existing is None:
        return CLAIMED
    status = existing.get("status")
    if status in _TERMINAL_RUN_STATUSES:
        return ALREADY_DONE
    if status == "media_ready":
        return MEDIA_READY
    if status == "in_progress":
        meta = existing.get("metadata") or {}
        if claim_nonce and isinstance(meta, dict) and meta.get("claim_nonce") == claim_nonce:
            return CLAIMED
        touched = max(
            (t for t in (_parse_ts(existing.get("started_at")), _parse_ts(existing.get("updated_at")))
             if t is not None),
            default=None,
        )
        if touched is not None and now - touched < timedelta(seconds=max(stale_seconds, 0)):
            return IN_PROGRESS
    if max_attempts > 0 and int(existing.get("attempts") or 0) >= max_attempts:
        return ATTEMPTS_EXHAUSTED
    # stale in_progress, planned, failed, or an unknown value written by a newer migration:
    # let the worker take it.
    return CLAIMED


def _parse_ts(value: Any) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ts_filter(value: Any) -> str:
    """An observed timestamp re-rendered for an equality FILTER: the same instant (Postgres
    compares timestamptz by value, to the microsecond) in the UTC `Z` form — never `+00:00`,
    which PostgREST decodes to a space and answers 503 (the notifications-cursor incident)."""
    parsed = _parse_ts(value)
    if parsed is None:
        return str(value)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _touched(row: Dict[str, Any]) -> Optional[datetime]:
    """A run's liveness: the LATER of `started_at` / `updated_at` (what `decide_claim` and
    `held_problem` read)."""
    return max(
        (t for t in (_parse_ts(row.get("started_at")), _parse_ts(row.get("updated_at"))) if t is not None),
        default=None,
    )


def _is_worker_replay(row: Dict[str, Any], *, status: Optional[str], stage: Optional[str]) -> bool:
    """Does `row` already hold everything a worker PATCH that could not be applied asks for?
    Only a TERMINAL request can be a replay (`status` is always a WORKER_RUN_STATUSES value, never
    `in_progress`): a bare checkpoint on a run that left `in_progress` is a lost claim, and the
    worker must stop, not carry on against a closed day."""
    if status is None or row.get("status") != status:
        return False
    return stage is None or row.get("stage") == stage


def _replayed(run_id: str, row: Dict[str, Any]) -> Dict[str, Any]:
    """Answer a replayed worker PATCH with the row as it is. Nothing is written — which is also
    why this says "already", not "recorded": a stale tick can confirm a status it did not write."""
    logger.info(
        "marketing update_run: run %s is already %r (stage=%s) — the worker's PATCH is a replay (a "
        "retried write whose first response was lost, or a stale tick's); nothing written",
        run_id, row.get("status"), row.get("stage"),
    )
    return row


async def _exec(query: Any, *, op: str, **ids: Any) -> Any:
    """`sb_exec` with every failure re-raised as `MarketingRunError` carrying the operation
    and ids — except a 23505, which is re-raised as-is so callers can adopt the winner.
    Without this a raw postgrest `APIError` (22P02 on a non-UUID id, a 520 from the edge)
    reaches the endpoint classifier's generic tail and is reported as a REPORT failure."""
    try:
        return await sb_exec(query)
    except Exception as e:
        if is_unique_violation(e):
            raise
        raise MarketingRunError(
            f"{op} failed ({', '.join(f'{k}={v}' for k, v in ids.items())}): "
            f"{type(e).__name__}: {e}"
        ) from e


def _one(result: Any) -> Optional[Dict[str, Any]]:
    data = getattr(result, "data", None)
    if isinstance(data, list):
        return data[0] if data else None
    return data or None


# ── review bundles (drop 1, 2026-10-09; MARKETING_REVIEW_BUNDLES) ──────────────────────────────
# The review bot (`review_service`) may offer a run's posts as two BUNDLES — its video posts, and its
# image/text posts — each decided with ONE tap. Each member carries `metadata.review_bundle` =
# {id, kind, members, caption_sha}, written by the bot's fenced stamp BEFORE the decision message is
# sent; `review_bundle` below decides exactly the members that still carry that id.

#: `metadata.review_bundle.kind`: "video" = the run's video posts, "post" = its image / text posts.
REVIEW_BUNDLE_KINDS = ("video", "post")
#: Posts one bundle read returns. A bundle holds at most one post per platform (8 today).
_BUNDLE_READ_LIMIT = 50


def _canonical_uuid(value: Any) -> Optional[str]:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        return None


def review_caption_sha(post: Dict[str, Any]) -> str:
    """sha256 (hex) of the title and caption the owner is shown for `post` — stamped into
    `metadata.review_bundle.caption_sha` when its bundle is sent, and compared again by
    `review_bundle`: a decision never applies to text the owner did not see. Pure."""
    title = post.get("title") if isinstance(post.get("title"), str) else ""
    caption = post.get("caption") if isinstance(post.get("caption"), str) else ""
    return hashlib.sha256(json.dumps([title, caption], ensure_ascii=False).encode("utf-8")).hexdigest()


def review_bundle_of(post: Any) -> Optional[Dict[str, Any]]:
    """`metadata.review_bundle` of `post` when it reads back — a canonical uuid `id`, a kind from
    REVIEW_BUNDLE_KINDS, `members` a list of canonical uuids, `caption_sha` a string — else None (a
    hand-edited or half-written stamp is no bundle at all). Pure."""
    meta = post.get("metadata") if isinstance(post, dict) and isinstance(post.get("metadata"), dict) else {}
    raw = meta.get("review_bundle")
    if not isinstance(raw, dict):
        return None
    bid, kind, members, sha = raw.get("id"), raw.get("kind"), raw.get("members"), raw.get("caption_sha")
    if not isinstance(bid, str) or _canonical_uuid(bid) != bid or kind not in REVIEW_BUNDLE_KINDS:
        return None
    if not isinstance(members, list) or not isinstance(sha, str):
        return None
    ids = [m for m in members if isinstance(m, str) and _canonical_uuid(m) == m]
    if len(ids) != len(members):
        return None
    return {"id": bid, "kind": kind, "members": ids, "caption_sha": sha}


# ── the service ────────────────────────────────────────────────────────────────


class MarketingRunService:
    """Stateless; every call is one or two PostgREST round trips off the loop."""

    def __init__(self, supabase=None) -> None:
        self._sb = supabase

    @property
    def sb(self):
        return self._sb or get_supabase()

    # runs ------------------------------------------------------------------

    async def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        return _one(
            await _exec(
                self.sb.table(RUNS).select("*").eq("id", run_id).limit(1),
                op="get_run", run_id=run_id,
            )
        )

    async def get_run_by_date(self, run_date: date, lane: str = RUN_LANE_MAIN, *,
                              replacement: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """The NEWEST run of one (ET day, lane) — or None. Filtered on the lane IN the query: without the filter a day
        holding both lanes' runs would answer whichever PostgREST returned first. Needs 210 applied (42703 without
        the column — the documented deploy order).

        Since migration 215 a (day, lane) holds its own run (replacement 0) and up to two replacements the owner
        asked for (UNIQUE (run_date, lane, replacement)); every caller (the claim's 23505 path, every resume, the
        nightly check and the final word) wants the newest — the one a claim must take or judge. Ordered by
        `created_at` DESC, then `id` DESC (review L7a): the request function stamps a replacement's created_at with
        the clock read AFTER its per-day lock, so replacement numbers and created_at rise together, and this read
        works before AND after 215 (it names no new column). On a day with no replacement it is the same row as
        before. `replacement=n` reads exactly that run of the (day, lane) instead (needs 215;
        MarketingRequestInvalid for a number outside 0..RUN_REPLACEMENT_MAX, before any read)."""
        lane = _check_lane(lane, op="get_run_by_date")
        query = self.sb.table(RUNS).select("*").eq("run_date", run_date.isoformat()).eq("lane", lane)
        if replacement is None:
            query = query.order("created_at", desc=True).order("id", desc=True)
        else:
            try:
                replacement = _check_replacement(replacement, op="get_run_by_date")
            except ValueError as e:
                raise MarketingRequestInvalid(str(e)) from e
            query = query.eq("replacement", replacement)
        return _one(
            await _exec(
                query.limit(1),
                op="get_run_by_date", run_date=run_date, lane=lane,
            )
        )

    async def claim_run(
        self,
        run_date: date,
        *,
        worker_version: str,
        dry_run: bool,
        now: Optional[datetime] = None,
        claim_nonce: Optional[str] = None,
        resume_only: bool = False,
        capabilities: Tuple[str, ...] = (),
        lane: str = RUN_LANE_MAIN,
    ) -> Tuple[Optional[Dict[str, Any]], str]:
        """INSERT the (day, lane)'s row, or decide against the one that exists. Returns (row, reason).

        `lane` (migration 210, 2026-11-15): the MAIN lane's INSERT never sends the column (it defaults to
        'main'), so its body is byte for byte what it was before the lanes; a SPOTLIGHT claim sends
        `lane: spotlight`. Every read of the existing row is the lane's own (`get_run_by_date(run_date, lane)`),
        and a row of another lane is never handed back as this one's (MarketingRunError, logged). The SPOTLIGHT
        lane first asks `selection.spotlight_day_problem(run_date)` — read now: the lane's switch, its weekdays, its
        hours rule, a news class and a spotlight series left once the main lane's are dropped (C0) — and answers
        (None, NOT_SCHEDULED) when it is not one, BEFORE the sweep or any
        other read or write — when the LANE is closed for the date — `resume_only` included (a resume of yesterday's spotlight run is allowed exactly
        while yesterday is still a spotlight day; one closed under it is swept later like any abandoned run).

        `capabilities` (drop 1) is what the CLAIMING worker declared it can render
        (WORKER_CAPABILITIES). A claim that takes the run records it as the server-owned
        `metadata.worker_capabilities`, REPLACING the previous holder's (an older worker that
        declares nothing removes the key), so `run_worker_capabilities` always answers for the
        worker that holds the run. A worker that declares nothing leaves the row exactly as before.

        The INSERT is the claim: a UNIQUE violation means someone got there first and we
        fall through to the decision matrix on THEIR row. A re-claim of a stale/failed row is
        a compare-and-swap conditioned on the `attempts` value we observed — a column the
        re-claim itself increments — so two workers racing on the same abandoned row cannot
        both win (conditioning on `status` alone was a no-op: the observed and the new value
        were both `in_progress`).

        `resume_only` never inserts: it is the out-of-window tick finishing a run that was
        killed after the last in-window tick, and (None, NO_RUN) means there is nothing.

        A SPOTLIGHT claim at or after MARKETING_RUN_HOUR_ET (ET) of its date (`spotlight_start_closed`, 2026-11-26) is
        treated as a resume: an existing spotlight run of that date may still be re-claimed and finish, but no new one
        is inserted, and with none to take the answer is (None, NOT_SCHEDULED) — after the sweep, which a late claim
        still runs.

        Every claim — of any date and lane, resume or not — first sweeps runs abandoned OUTSIDE the claim
        window (`_sweep_abandoned`, every lane): nothing else could ever close them. A NOT_SCHEDULED
        spotlight claim of a closed lane sweeps nothing (it reads and writes nothing at all); a late spotlight START
        (`spotlight_start_closed`) answers NOT_SCHEDULED after the sweep and its row read. MARKETING_FORCE on the
        worker bypasses only the WORKER's hour gate: no new spotlight run starts at or after MARKETING_RUN_HOUR_ET ET.

        Replacement runs (migration 215): the INSERT body is unchanged (no `replacement` key — a day's own run is 0),
        so a day holding an owner-requested replacement still meets 23505 on (run_date, lane, 0), and the read hands the
        matrix the (day, lane)'s NEWEST run (`get_run_by_date`) — the `planned` replacement, which `decide_claim` claims
        with the existing re-claim CAS. A replacement is held to its own attempts cap (`run_attempts_cap`), and one the
        matrix would hand over is first checked by `replacement_claim_problem` (read only for a replacement): one that
        may not run now (its day is over; unstarted outside its start window; unstarted with MARKETING_REPLACE_ENABLED
        off) is closed unrun (`skipped`, replacement_expired) and answered ALREADY_DONE — or, when that close loses to
        a concurrent write, the re-read row is judged instead (`_claim_expired_replacement`). An unreadable replacement
        number is a 422 for that lane's claim (MarketingRequestInvalid).
        """
        lane = _check_lane(lane, op="claim_run")
        problem = selection.spotlight_day_problem(run_date) if lane == RUN_LANE_SPOTLIGHT else None
        if problem is not None:
            # The lane is closed for this date (its switch, its weekdays, its hours, no news class — the
            # predicate logs a misconfiguration itself, once — or no spotlight series left once the main lane's
            # are dropped: C0). Nothing read, nothing written.
            logger.info("marketing run NOT claimed run_date=%s lane=%s reason=%s (the spotlight lane is not "
                        "scheduled for that day: %s)", run_date, lane, NOT_SCHEDULED, problem)
            return None, NOT_SCHEDULED
        now = now or datetime.now(timezone.utc)
        start_closed = lane == RUN_LANE_SPOTLIGHT and not resume_only and spotlight_start_closed(run_date, now)
        if start_closed:
            # Past the main run hour of that date: a spotlight run that already exists may be re-claimed (below), but no
            # new one is inserted (`spotlight_start_closed`); with none to take, the day is not scheduled.
            resume_only = True
        planned = False
        if not resume_only and settings.MARKETING_STUDIO_ENABLED:
            # 2026-12-19 ("Build it, replace daily"): a day the owner planned on the weekend page starts no daily run,
            # so nothing is written, rendered or asked about. A run that already exists (a replacement the owner
            # asked for included) may still go on. A failed read
            # raises (the worker asks again next hour): never two sets of posts on a guess.
            from app.services.marketing import studio_service
            planned = await studio_service.day_is_planned(run_date)
        stamp = now.isoformat()
        claim_meta: Dict[str, Any] = {"claim_nonce": claim_nonce} if claim_nonce else {}
        declared = sorted({c for c in capabilities if c in WORKER_CAPABILITIES})
        if declared:
            claim_meta[RUN_WORKER_CAPABILITIES_KEY] = declared
        await self._sweep_abandoned(now=now)

        if not resume_only and not planned:
            fresh = {
                "run_date": run_date.isoformat(),
                "status": "in_progress",
                "stage": "planned",
                "worker_version": worker_version,
                "dry_run": bool(dry_run),
                "attempts": 1,
                "started_at": stamp,
                "updated_at": stamp,
                "metadata": claim_meta,
            }
            if lane != RUN_LANE_MAIN:
                # Only a non-main claim names its lane: the main INSERT stays byte for byte today's (the column
                # defaults to 'main', migration 210).
                fresh["lane"] = lane
            try:
                inserted = _one(await _exec(self.sb.table(RUNS).insert(fresh), op="claim_run.insert",
                                            run_date=run_date, lane=lane))
                if inserted:
                    self._own_lane(inserted, lane, op="claim_run.insert")
                    logger.info(
                        "marketing run CLAIMED (new) run_date=%s lane=%s run_id=%s worker=%s dry_run=%s",
                        run_date, lane, inserted.get("id"), worker_version, dry_run,
                    )
                    return inserted, CLAIMED
            except Exception as e:
                if not is_unique_violation(e):
                    raise

        existing = await self.get_run_by_date(run_date, lane)
        if existing is None:
            if start_closed or planned:
                logger.info("marketing run NOT claimed run_date=%s lane=%s reason=%s (no new spotlight run starts at or "
                            "after %s:00 ET of its day, and no daily run starts on a day planned on the weekend page; "
                            "nothing to resume)", run_date, lane, NOT_SCHEDULED, settings.MARKETING_RUN_HOUR_ET)
                return None, NOT_SCHEDULED
            if resume_only:
                return None, NO_RUN
            # the row vanished between the 23505 and the read — treat as busy
            raise MarketingRunError(f"claim_run: run for {run_date} (lane {lane}) raced away")
        self._own_lane(existing, lane, op="claim_run.read")
        # Migration 215: `existing` is the (day, lane)'s NEWEST run — a replacement the owner asked for, when there is
        # one. An unreadable replacement number is a 422 for THIS lane's claim, every tick, on purpose (review L9): a
        # key, a path and the gate below depend on it, and the CHECK makes such a row a hand edit.
        n = _replacement_of(existing, op="claim_run.read")
        cap = run_attempts_cap(existing)
        reason = decide_claim(
            existing,
            now=now,
            stale_seconds=settings.MARKETING_RUN_STALE_SECONDS,
            max_attempts=cap,
            claim_nonce=claim_nonce,
        )
        if n >= 1 and reason == CLAIMED:
            # The pre-inserted `planned` replacement slips past `resume_only` / `spotlight_start_closed`, which gate only
            # the INSERT above: close it unrun instead when it may not run now (`replacement_claim_problem`). The switch
            # is read only on this branch — a day's own run reads and logs nothing new.
            why = replacement_claim_problem(existing, run_date=run_date, today=run_date_et(now),
                                            resume_only=resume_only, switch_on=selection.replacement_on)
            if why is not None:
                return await self._claim_expired_replacement(existing, why=why, now=now, cap=cap,
                                                             claim_nonce=claim_nonce, lane=lane)
        if reason == ATTEMPTS_EXHAUSTED and existing.get("status") != "failed":
            # A stale in_progress (or planned) row at the cap: its last worker was killed, so no
            # `failed` was ever written and the day would read "in_progress" forever.
            existing = await self._close_exhausted(existing, now=now)
        if reason != CLAIMED:
            logger.info(
                "marketing run NOT claimed run_date=%s lane=%s run_id=%s status=%s attempts=%s reason=%s",
                run_date, lane, existing.get("id"), existing.get("status"), existing.get("attempts"),
                reason,
            )
            return existing, reason

        meta = existing.get("metadata") or {}
        if claim_nonce and isinstance(meta, dict) and meta.get("claim_nonce") == claim_nonce \
                and existing.get("status") == "in_progress":
            # Our own claim; the response was lost. Nothing to re-claim.
            logger.info(
                "marketing run claim RECOVERED by nonce run_date=%s lane=%s run_id=%s",
                run_date, lane, existing.get("id"),
            )
            return existing, CLAIMED

        observed_status = existing.get("status")
        observed_attempts = int(existing.get("attempts") or 0)
        reclaim = {
            "status": "in_progress",
            "attempts": observed_attempts + 1,
            "started_at": stamp,
            "finished_at": None,
            "last_error": None,
            "worker_version": worker_version,
            "dry_run": bool(dry_run),
            "updated_at": stamp,
            # The previous holder's capabilities never outlive its claim: this worker's replace them.
            "metadata": {**{k: v for k, v in (meta if isinstance(meta, dict) else {}).items()
                            if k != RUN_WORKER_CAPABILITIES_KEY}, **claim_meta},
        }
        updated = _one(
            await _exec(
                self.sb.table(RUNS)
                .update(reclaim)
                .eq("id", existing["id"])
                .eq("status", observed_status)
                .eq("attempts", observed_attempts),
                op="claim_run.reclaim", run_id=existing["id"],
            )
        )
        if updated is None:
            # Lost the race: someone else re-claimed between our read and our write.
            current = await self.get_run(existing["id"]) or existing
            logger.info(
                "marketing run re-claim LOST race run_date=%s lane=%s run_id=%s now status=%s",
                run_date, lane, existing["id"], current.get("status"),
            )
            return current, IN_PROGRESS
        logger.info(
            "marketing run RE-CLAIMED run_date=%s lane=%s run_id=%s from status=%s attempt=%s stage=%s",
            run_date, lane, updated.get("id"), observed_status, updated.get("attempts"),
            updated.get("stage"),
        )
        return updated, CLAIMED

    @staticmethod
    def _own_lane(row: Dict[str, Any], lane: str, *, op: str) -> None:
        """A claim hands back only a row of the lane it claims. A row of another lane (a read that lost its lane
        filter, a hand edit) would let one lane's worker run — and post — the other lane's day: logged at ERROR
        and refused as a ledger error (MarketingRunError → 503), never returned."""
        try:
            got: Optional[str] = run_lane(row)
        except ValueError:
            got = None
        if got != lane:
            logger.error("marketing %s REFUSED run_id=%s: the row's lane is %r, the claim is for %r — not handed back",
                         op, row.get("id"), str(row.get("lane"))[:40], lane)
            raise MarketingRunError(f"{op}: run {row.get('id')} is lane {str(row.get('lane'))[:40]!r}, not {lane!r}")

    async def _claim_expired_replacement(self, existing: Dict[str, Any], *, why: str, now: datetime, cap: int,
                                         claim_nonce: Optional[str], lane: str) -> Tuple[Dict[str, Any], str]:
        """The claim's answer for a replacement it closes unrun (`replacement_claim_problem` said `why`): ALREADY_DONE
        with the closed row. A lost close CAS (another writer moved the row first — a manual run beside the cron, the
        web's expiry step) re-reads the row and judges THAT (review L3): ALREADY_DONE only for a terminal row,
        IN_PROGRESS for a held one, MEDIA_READY / ATTEMPTS_EXHAUSTED as they are — and a row the matrix would still
        hand over is answered IN_PROGRESS (busy) without a write, exactly like a lost re-claim; the next tick judges
        it again."""
        closed = await self._expire_replacement(existing, now=now, why=why, op="claim_run.expire_replacement")
        if closed is not None:
            logger.info("marketing run NOT claimed run_date=%s lane=%s run_id=%s replacement=%s reason=%s (closed "
                        "unrun: %s)", existing.get("run_date"), lane, existing.get("id"), existing.get("replacement"),
                        ALREADY_DONE, why)
            return closed, ALREADY_DONE
        current = await self.get_run(existing["id"])
        if current is None:
            raise MarketingRunError(f"claim_run: replacement run {existing.get('id')} raced away")
        reason = decide_claim(current, now=now, stale_seconds=settings.MARKETING_RUN_STALE_SECONDS,
                              max_attempts=cap, claim_nonce=claim_nonce)
        if reason == CLAIMED:
            reason = IN_PROGRESS
        logger.info("marketing run NOT claimed run_date=%s lane=%s run_id=%s replacement=%s: its close (%s) lost to a "
                    "concurrent write — now status=%s attempts=%s reason=%s", existing.get("run_date"), lane,
                    existing.get("id"), existing.get("replacement"), why, current.get("status"),
                    current.get("attempts"), reason)
        return current, reason

    async def _expire_replacement(self, row: Dict[str, Any], *, now: datetime, why: str,
                                  op: str = "expire_replacement") -> Optional[Dict[str, Any]]:
        """Close a REPLACEMENT run that will never run (or finish) as `skipped` — one compare-and-swap on the observed
        (status, attempts, updated_at), the same fence as `_close_failed_cas`: a claim, a checkpoint or another closer
        landing in between makes it miss (None; the caller re-reads). It writes `finished_at` (kept when set),
        `updated_at`, `last_error` ("replacement not run: <why>" for one no worker started, "replacement not finished:
        <why>" for one that was; an earlier `last_error` kept after " — last error: "), and merges into the observed
        metadata `skip_reason` = REPLACEMENT_SKIP_REASON and `replacement_expired` = {why, at, was, stage, attempts}
        (`was`/`stage`/`attempts` = the row as judged, so a notice can tell an unstarted run from a failed one). Logged
        at INFO — never "needs a human": the owner hears it once, from the review bot's notice. ValueError for a `why`
        outside REPLACEMENT_EXPIRED_WHY (a caller's bug, before any write); a ledger error raises MarketingRunError."""
        if why not in REPLACEMENT_EXPIRED_WHY:
            raise ValueError(f"unknown replacement expiry reason {str(why)[:40]!r}")
        run_id = row.get("id")
        stamp = now.isoformat()
        unstarted = replacement_unstarted(row)
        words = f"replacement {'not run' if unstarted else 'not finished'}: {_REPLACEMENT_EXPIRED_WORDS[why]}"
        previous = row.get("last_error")
        if isinstance(previous, str) and previous:
            words = f"{words} — last error: {previous}"
        meta = dict(row["metadata"]) if isinstance(row.get("metadata"), dict) else {}
        meta["skip_reason"] = REPLACEMENT_SKIP_REASON
        meta[RUN_META_REPLACEMENT_EXPIRED] = {"why": why, "at": stamp, "was": str(row.get("status"))[:40],
                                             "stage": str(row.get("stage"))[:40], "attempts": _attempts(row)}
        patch: Dict[str, Any] = {"status": "skipped", "updated_at": stamp, "last_error": words[:2000], "metadata": meta}
        if not row.get("finished_at"):
            patch["finished_at"] = stamp
        query = (
            self.sb.table(RUNS).update(patch)
            .eq("id", run_id)
            .eq("status", row.get("status"))
            .eq("attempts", int(row.get("attempts") or 0))
        )
        observed_touch = row.get("updated_at")
        query = (query.is_("updated_at", "null") if observed_touch is None
                 else query.eq("updated_at", _ts_filter(observed_touch)))
        closed = _one(await _exec(query, op=op, run_id=run_id))
        if closed is None:
            logger.info("marketing replacement run_id=%s run_date=%s lane=%s: its close (%s) lost to a concurrent write "
                        "— left as it is now", run_id, row.get("run_date"), row.get("lane") or RUN_LANE_MAIN, why)
            return None
        logger.info("marketing replacement CLOSED UNRUN run_id=%s run_date=%s lane=%s replacement=%s was=%s stage=%s "
                    "attempts=%s why=%s", run_id, row.get("run_date"), row.get("lane") or RUN_LANE_MAIN,
                    row.get("replacement"), row.get("status"), row.get("stage"), row.get("attempts"), why)
        return closed

    async def _close_failed_cas(
        self, existing: Dict[str, Any], *, now: datetime, last_error: str, op: str
    ) -> Optional[Dict[str, Any]]:
        """Close an ABANDONED run `failed`: one compare-and-swap on exactly the row that was
        judged abandoned — the observed (status, attempts), the same guard the re-claim uses and
        never `status` alone, plus the observed `updated_at` (the liveness the judgement read: a
        worker checkpoint landing in between proves it alive, and makes this miss). `attempts`
        is left as it is, so the cap still holds. Returns the closed row, or None when another
        writer moved the row first; a ledger error raises MarketingRunError."""
        run_id = existing.get("id")
        stamp = now.isoformat()
        query = (
            self.sb.table(RUNS)
            .update({"status": "failed", "finished_at": stamp, "updated_at": stamp,
                     "last_error": last_error[:2000]})
            .eq("id", run_id)
            .eq("status", existing.get("status"))
            .eq("attempts", int(existing.get("attempts") or 0))
        )
        observed_touch = existing.get("updated_at")
        query = (query.is_("updated_at", "null") if observed_touch is None
                 else query.eq("updated_at", _ts_filter(observed_touch)))
        return _one(await _exec(query, op=op, run_id=run_id))

    async def _sweep_abandoned(self, *, now: datetime) -> int:
        """Close runs abandoned OUTSIDE the claim window. `_close_exhausted` runs only from a
        claim of the run's own date, and the window stops admitting that date after yesterday
        ET — so a run killed on its last claimable tick (the D+1 resume, an interrupted manual
        FORCE run, one that crossed midnight) used to read `in_progress` forever with nothing
        ever logging it. Every claim (the hourly cron claims one date or another on every tick)
        sweeps them: an `in_progress`/`planned` run dated STRICTLY before yesterday ET — never
        yesterday, which is still resumable until the run hour — whose liveness is older than
        MARKETING_RUN_STALE_SECONDS, in EITHER lane (the window and the liveness are the same for both).
        Each close is the same fenced CAS as the attempts-cap close; only the transition logs WARNING. Bounded (`_SWEEP_LIMIT`, on the (status, run_date)
        index) and best effort: a failure here never fails the claim. Returns how many closed.

        A REPLACEMENT run (migration 215) is closed unrun instead — `skipped`, replacement_expired, why `day_over`
        (`_expire_replacement`, INFO) — unless it stands at `assets_ready` (its posts exist: today's close, review L1);
        its number is read inside the row's own try, so an unreadable one leaves only that row alone (review L9)."""
        today = run_date_et(now)
        cutoff = today - timedelta(days=1)
        stale = timedelta(seconds=max(int(settings.MARKETING_RUN_STALE_SECONDS), 0))
        try:
            res = await _exec(
                self.sb.table(RUNS).select("*")
                .in_("status", list(_SWEEPABLE_RUN_STATUSES))
                .lt("run_date", cutoff.isoformat())
                .order("run_date")
                .limit(_SWEEP_LIMIT),
                op="sweep_abandoned.select", before=cutoff,
            )
        except Exception as e:
            (logger.warning if isinstance(e, MarketingRunError) else logger.error)(
                "marketing run: abandoned-run sweep could not read (%s: %s) — the next claim retries",
                type(e).__name__, e, exc_info=not isinstance(e, MarketingRunError),
            )
            return 0
        closed = 0
        # The window and the status are decided by the query above ONLY (one guard, not two
        # that would each hide the other's regression); liveness is decided here.
        for row in list(getattr(res, "data", None) or []):
            run_id, run_date = row.get("id"), row.get("run_date")
            lane = str(row.get("lane") or RUN_LANE_MAIN)[:40]
            touched = _touched(row)
            if touched is not None and now - touched < stale:
                continue  # something touched it recently: not provably abandoned yet
            # Migration 215: a REPLACEMENT dated before yesterday never runs again (its day is over) — closed unrun
            # (`skipped`, replacement_expired, why day_over), the owner told once by the review bot's notice, never
            # "failed, needs a human". One at `assets_ready` (its posts exist) keeps today's close (review L1). The
            # number is read INSIDE this row's try (review L9): an unreadable one leaves THIS row alone, logged, and
            # never stops the sweep — the claim of every lane runs it first.
            try:
                replacement = run_replacement(row)
            except ValueError as e:
                logger.error("marketing run: sweep left run_id=%s run_date=%s lane=%s alone — its replacement number "
                             "does not read back (%s)", run_id, run_date, lane, e)
                continue
            if replacement >= 1 and row.get("stage") != "assets_ready":
                try:
                    expired = await self._expire_replacement(row, now=now, why="day_over",
                                                             op="sweep_abandoned.expire_replacement")
                except Exception as e:
                    (logger.warning if isinstance(e, MarketingRunError) else logger.error)(
                        "marketing run: sweep could not close replacement run_id=%s run_date=%s lane=%s (%s: %s) — the "
                        "next claim retries", run_id, run_date, lane, type(e).__name__, e,
                        exc_info=not isinstance(e, MarketingRunError),
                    )
                    continue
                if expired is not None:
                    closed += 1
                continue
            # The lane is named only off the main lane: a main run's `last_error` stays what it was.
            lane_note = "" if lane == RUN_LANE_MAIN else f" lane {lane}"
            try:
                done = await self._close_failed_cas(
                    row, now=now, op="sweep_abandoned.close",
                    last_error=(f"abandoned outside the claim window: run_date {run_date}{lane_note} (today "
                                f"{today} ET) was last touched "
                                f"{touched.isoformat() if touched else 'never'} at "
                                f"stage={row.get('stage')} status={row.get('status')} "
                                f"attempts={row.get('attempts')}"),
                )
            except Exception as e:
                (logger.warning if isinstance(e, MarketingRunError) else logger.error)(
                    "marketing run: sweep could not close run_id=%s run_date=%s lane=%s (%s: %s) — the next "
                    "claim retries", run_id, run_date, lane, type(e).__name__, e,
                    exc_info=not isinstance(e, MarketingRunError),
                )
                continue
            if done is None:
                logger.info("marketing run: sweep of run_id=%s run_date=%s lane=%s lost to a concurrent write "
                            "— left as it is now", run_id, run_date, lane)
                continue
            closed += 1
            logger.warning(
                "marketing run ABANDONED outside the claim window run_date=%s lane=%s run_id=%s attempts=%s "
                "stage=%s was=%s last_touched=%s — closed failed; the day needs a human",
                run_date, lane, run_id, row.get("attempts"), row.get("stage"), row.get("status"),
                touched.isoformat() if touched else None,
            )
        return closed

    async def _close_exhausted(self, existing: Dict[str, Any], *, now: datetime) -> Dict[str, Any]:
        """Move an abandoned run at the attempts cap to `failed`, once (`_close_failed_cas`).
        Only the call that made the transition logs WARNING; every later tick sees `failed` and
        stays at INFO. Best effort: a ledger blip here must not turn the claim answer into a 503."""
        run_id = existing.get("id")
        observed_status = existing.get("status")
        observed_attempts = int(existing.get("attempts") or 0)
        try:
            closed = await self._close_failed_cas(
                existing, now=now, op="claim_run.close_exhausted",
                last_error=(f"attempts exhausted ({observed_attempts}): the last attempt was "
                            f"abandoned at stage={existing.get('stage')} status={observed_status}"),
            )
        except MarketingRunError as e:
            logger.warning(
                "marketing run: could not close an exhausted run run_id=%s run_date=%s lane=%s (%s: %s) — "
                "the next tick retries", run_id, existing.get("run_date"), existing.get("lane") or RUN_LANE_MAIN,
                type(e).__name__, e,
            )
            return existing
        if closed is None:
            # Someone moved it first (a late worker's own `failed`); report what is there now.
            try:
                return await self.get_run(run_id) or existing
            except MarketingRunError as e:
                logger.warning("marketing run: re-read after a lost close failed run_id=%s (%s: %s)",
                               run_id, type(e).__name__, e)
                return existing
        logger.warning(
            "marketing run ABANDONED at the attempts cap run_date=%s lane=%s run_id=%s attempts=%s "
            "stage=%s was=%s — closed failed; the day needs a human", existing.get("run_date"),
            existing.get("lane") or RUN_LANE_MAIN, run_id, observed_attempts, existing.get("stage"), observed_status,
        )
        return closed

    async def update_run(
        self,
        run_id: str,
        *,
        stage: Optional[str] = None,
        status: Optional[str] = None,
        content_class: Optional[str] = None,
        template_id: Optional[str] = None,
        source_ref: Optional[str] = None,
        last_error: Optional[str] = None,
        timings: Optional[Dict[str, float]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        finished: bool = False,
        worker: bool = False,
        claim: Optional[CallerClaim] = None,
        cas: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Write the fields that were given; merge `timings`/`metadata` into the JSONB
        rather than replacing it, so each stage reports only its own numbers.

        `cas=True` (a SERVER write only — the selection mirror, drop 2) fences the UPDATE on the
        `updated_at` this call read: the metadata merge is read-then-write, and a claim or a worker
        PATCH landing in between would otherwise be overwritten with the stale copy (a reverted
        `claim_nonce` locks the run's new holder out). A miss writes nothing and returns None — the
        caller retries on its next pass; every other path returns the row or raises, as before.

        `worker=True` is the internal PATCH route: the least-trusted process in the engine
        may only write its OWN live run — `in_progress`, fenced in the UPDATE itself, not
        read-then-checked — may set only WORKER_RUN_STATUSES, may only move `stage` forward
        (also fenced on the observed stage), and may not write the server-owned metadata keys
        (SERVER_OWNED_RUN_METADATA: `claim_nonce` is trusted by `decide_claim` ahead of the
        attempts cap; `closed` is `close_finished_runs`' record of why it closed the run).

        The worker RETRIES every call after a transport error or a 502/503/504, so a worker
        write must be idempotent: a PATCH whose effect is already there — the run already holds
        the terminal `status` it asks for (and the `stage`, if it names one) — is a REPLAY of a
        write whose response was lost (or a stale tick's), and answers the row unchanged with
        200 instead of 409. It writes NOTHING: merging its last_error/metadata/timings into a
        closed run would reopen the hole the fence closes. A stage checkpoint is fenced on the
        observed stage OR the one it asks for, so a retry whose read ran before its own first
        attempt committed still lands; never "any stage ahead", which would let a stale tick
        write over a newer holder's progress."""
        if stage is not None and stage not in RUN_STAGES:
            raise ValueError(f"unknown stage {stage!r}")
        if status is not None and status not in RUN_STATUSES:
            raise ValueError(f"unknown status {status!r}")
        if worker:
            if claim is None:
                raise MarketingRequestInvalid(f"run {run_id}: a worker write must name its claim")
            if status is not None and status not in WORKER_RUN_STATUSES:
                raise MarketingRequestInvalid(
                    f"run {run_id}: the worker may set status to {WORKER_RUN_STATUSES}, not {status!r}"
                )
            if metadata:
                reserved = sorted(k for k in metadata if k in SERVER_OWNED_RUN_METADATA)
                if reserved:
                    logger.warning("marketing update_run: ignoring server-owned metadata key(s) %s "
                                   "from the worker run_id=%s", reserved, run_id)
                    metadata = {k: v for k, v in metadata.items() if k not in SERVER_OWNED_RUN_METADATA}

        current = await self.get_run(run_id)
        if current is None:
            raise MarketingRunNotFound(f"run {run_id} not found")
        observed_stage = current.get("stage")
        if worker:
            # The CALLER's claim first, whatever the status: a zombie tick is refused even for
            # a replay (it did not write the terminal state it would "confirm").
            problem = claim_problem(current, claim)
            if problem is not None:
                raise MarketingRunNotHeld(f"run {run_id} is not held by this caller: {problem}")
            if current.get("status") != "in_progress":
                if _is_worker_replay(current, status=status, stage=stage):
                    return _replayed(run_id, current)
                raise MarketingRunNotHeld(
                    f"run {run_id} is {current.get('status')!r}; the worker writes only an in_progress run"
                )
            if stage is not None:
                was = RUN_STAGES.index(observed_stage) if observed_stage in RUN_STAGES else -1
                if RUN_STAGES.index(stage) < was:
                    raise MarketingRequestInvalid(
                        f"run {run_id}: stage may only move forward ({observed_stage!r} → {stage!r})"
                    )

        patch: Dict[str, Any] = {"updated_at": _now_iso()}
        if stage is not None:
            patch["stage"] = stage
        if status is not None:
            patch["status"] = status
        if content_class is not None:
            patch["content_class"] = content_class
        if template_id is not None:
            patch["template_id"] = template_id
        if source_ref is not None:
            patch["source_ref"] = source_ref
        if last_error is not None:
            patch["last_error"] = last_error[:2000]
        if timings:
            merged = dict(current.get("timings") or {})
            merged.update({k: float(v) for k, v in timings.items()})
            patch["timings"] = merged
        if metadata:
            merged_md = dict(current.get("metadata") or {})
            merged_md.update(metadata)
            patch["metadata"] = merged_md
        if finished:
            patch["finished_at"] = _now_iso()

        query = self.sb.table(RUNS).update(patch).eq("id", run_id)
        if worker:
            # The fence lives in the UPDATE: a re-check after the read would let a claim or a
            # close that lands in between be overwritten. It is the CALLER's claim — attempts
            # and nonce — so a re-claim between the read and this write (it keeps `in_progress`,
            # and may already stand at the stage we ask for) matches nothing.
            query = query.eq("status", "in_progress")
            query = query.eq("attempts", claim.attempts).eq("metadata->>claim_nonce", claim.nonce)
            if stage is not None and observed_stage is not None:
                query = (query.eq("stage", stage) if observed_stage == stage
                         else query.in_("stage", [observed_stage, stage]))
        elif cas:
            observed_touch = current.get("updated_at")
            query = (query.is_("updated_at", "null") if observed_touch is None
                     else query.eq("updated_at", _ts_filter(observed_touch)))
        updated = _one(await _exec(query, op="update_run", run_id=run_id))
        if updated is None and cas and not worker:
            logger.info("marketing update_run: run %s changed between the read and the fenced write "
                        "(updated_at %s) — nothing written; the caller retries", run_id,
                        current.get("updated_at"))
            return None
        if updated is None:
            fresh = await self.get_run(run_id) if worker else None
            if fresh is not None:
                if claim_problem(fresh, claim) is None and _is_worker_replay(fresh, status=status, stage=stage):
                    return _replayed(run_id, fresh)
                raise MarketingRunNotHeld(f"run {run_id} changed under the worker's write; nothing written")
            raise MarketingRunNotFound(f"run {run_id} vanished during update")
        logger.info(
            "marketing run updated run_id=%s stage=%s status=%s finished=%s",
            run_id, updated.get("stage"), updated.get("status"), finished,
        )
        return updated

    # assets ----------------------------------------------------------------

    async def register_asset(
        self,
        run_id: str,
        *,
        kind: str,
        ext: str,
        sha256: str,
        size_bytes: int,
        duration_seconds: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
        claim: CallerClaim,
    ) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        """Insert the asset row and mint a signed upload URL for it.

        Returns (row, upload) where `upload` is None if the row already exists and is
        `ready` — a resumed run re-registering identical bytes must NOT re-upload (the
        object is immutable and Spotify/Meta cache it by URL).

        The path carries the run's lane and replacement number (`storage_path_for`: a spotlight run's objects live
        under `<run_date>/spotlight/`, a replacement's under `<run_date>[/spotlight]/r<n>/`, migration 215), and an
        existing row on the path is adopted ONLY when it belongs to THIS run: another run's row is refused
        (MarketingRequestInvalid, logged at ERROR) — never handed over, so one run can never verify, point at or
        post another run's media.
        """
        run = await self.get_run(run_id)
        if run is None:
            raise MarketingRunNotFound(f"run {run_id} not found")
        if run.get("status") != "in_progress":
            # Media is rendered inside the worker's live tick; a closed or never-claimed run
            # gets no new object in the PUBLIC bucket.
            raise MarketingRunNotHeld(f"run {run_id} is {run.get('status')!r}; assets register only on an in_progress run")
        # Check-then-insert (an INSERT cannot be fenced on another row): a zombie that loses the
        # claim between this read and its INSERT leaves an orphan pending_upload row, which is
        # harmless — completing it is fenced, and only `ready` rows are ever used.
        problem = claim_problem(run, claim)
        if problem is not None:
            raise MarketingRunNotHeld(f"run {run_id} is not held by this caller: {problem}")
        run_date = date.fromisoformat(str(run["run_date"]))
        lane = _lane_of(run, op="register_asset")
        replacement = _replacement_of(run, op="register_asset")
        if kind == "audio" and isinstance(metadata, dict) and metadata.get("words"):
            await self._check_timed_words(run_id, metadata["words"], run_date)
        if kind == "video":
            await self._check_onscreen_text(run, metadata if isinstance(metadata, dict) else {})
        if kind == "card" and isinstance(metadata, dict) and (
                "image_role" in metadata or "onscreen_text" in metadata):
            await self._check_post_image_text(run, metadata, ext=ext, size_bytes=size_bytes)
        try:
            path = storage_path_for(run_date, kind, sha256, ext, lane=lane, replacement=replacement)
        except ValueError as e:
            # The request schema checks the same things first; a ValueError here must still be a
            # 422, not the classifier's generic 502 (which the worker would retry).
            raise MarketingRequestInvalid(f"register_asset run {run_id}: {e}") from e
        content_type = ASSET_EXTENSIONS[ext.lower().lstrip(".")]

        row = {
            "run_id": run_id,
            "kind": kind,
            "storage_path": path,
            "content_type": content_type,
            "bytes": int(size_bytes),
            "sha256": sha256.lower(),
            "duration_seconds": duration_seconds,
            "status": "pending_upload",
            "metadata": metadata or {},
            "updated_at": _now_iso(),
        }
        asset: Optional[Dict[str, Any]] = None
        try:
            asset = _one(await _exec(self.sb.table(ASSETS).insert(row), op="register_asset.insert", run_id=run_id, path=path))
        except Exception as e:
            if not is_unique_violation(e):
                raise
            asset = _one(
                await _exec(
                    self.sb.table(ASSETS).select("*").eq("storage_path", path).limit(1),
                    op="register_asset.select", path=path,
                )
            )
        if asset is None:
            raise MarketingRunError(f"register_asset: no row for {path}")
        if str(asset.get("run_id")) != str(run_id):
            # No cross-run adoption: the path is content-addressed per (day, lane, replacement), so another run's row
            # here — the other lane's, or another replacement of this lane's — is a hand edit or a bug: handing it over
            # would let this run verify and post the other's media.
            logger.error("marketing register_asset REFUSED run_id=%s kind=%s path=%s: the existing row %s "
                         "belongs to run %s — not adopted", run_id, kind, path, asset.get("id"), asset.get("run_id"))
            raise MarketingRequestInvalid(
                f"register_asset run {run_id}: {path} is already registered by another run; not adopted")
        if asset.get("status") == "ready":
            logger.info(
                "marketing asset already READY, no re-upload run_id=%s kind=%s path=%s",
                run_id, kind, path,
            )
            return asset, None

        # The wedge this closes: the worker's PUT landed but the process died before
        # `complete_asset`. The object exists, the row says pending_upload, and every later
        # `x-upsert: false` PUT to the same immutable key would 409 forever. So check the
        # bucket BEFORE minting a URL and finish the row here if the bytes are already there —
        # through the SAME verification as `complete_asset` (size + content type), or this
        # branch would be a second path to `ready` that skips it.
        try:
            stat = await self._object_stat(path)
        except MarketingRunError as e:
            # Not fatal: fall through to minting a URL; a real outage surfaces on the PUT.
            logger.warning(
                "register_asset: existence pre-check failed for %s (%s) — minting anyway", path, e,
            )
            stat = None
        if stat is not None:
            await self._verify_object(asset, stat)
            ready = _one(
                await _exec(
                    self.sb.table(ASSETS)
                    .update({"status": "ready", "updated_at": _now_iso()})
                    .eq("id", asset["id"]),
                    op="register_asset.ready", asset_id=asset["id"],
                )
            ) or {**asset, "status": "ready"}
            logger.info(
                "marketing asset object already in bucket (verified), marked READY without "
                "re-upload run_id=%s kind=%s path=%s", run_id, kind, path,
            )
            return ready, None

        try:
            signed = await sb_exec_storage(
                lambda: self.sb.storage.from_(settings.MARKETING_MEDIA_BUCKET)
                .create_signed_upload_url(path)
            )
        except Exception as e:
            raise MarketingRunError(
                f"register_asset: signed upload URL failed for {path}: {type(e).__name__}: {e}"
            ) from e
        upload = {
            "method": "PUT",
            "url": signed["signed_url"],
            "token": signed["token"],
            "bucket": settings.MARKETING_MEDIA_BUCKET,
            "path": path,
            "content_type": content_type,
        }
        logger.info(
            "marketing asset registered run_id=%s kind=%s path=%s bytes=%s",
            run_id, kind, path, size_bytes,
        )
        return asset, upload

    async def _check_timed_words(self, run_id: str, words: List[Dict[str, Any]], run_date: Any = None) -> None:
        """The first check of WHAT THE VIDEO SAYS: an audio asset's timing table (one entry per
        spoken display word) must be exactly one narration the accepted script allows
        (`narration_variants`): its hook + lines — or, news-v26, the frozen 13F build-up block's — each with or
        without the frozen end card's store line LAST (`run_date`: the run's day, which the stored end card must
        carry; None reads as no end card). The worker cannot choose the words it narrates any more than the
        captions it posts. The request schema already validated the table's shape (`validate_audio_words`). A
        refusal names the first difference against the CLOSEST allowed narration (DESIGN_REVIEW_2 L11)."""
        script = await self.get_script(run_id)
        output = (script or {}).get("output")
        if not script or script.get("status") != "accepted" or not isinstance(output, dict):
            raise MarketingScriptNotReady(f"run {run_id}: no accepted script to check the narration against")
        got = [w for entry in words for w in spoken_words(str(entry.get("w", "")))]
        if match_narration(output, got, run_date) is None:
            variant, n, at = _closest_narration(output, got, run_date)
            raise MarketingRequestInvalid(
                f"run {run_id}: the narration's timed words are not the accepted script "
                f"({len(got)} vs {n} words of its closest narration, {variant}; first difference at word {at})")

    async def _check_onscreen_text(self, run: Dict[str, Any], metadata: Dict[str, Any]) -> None:
        """The check of WHAT A VIDEO DRAWS (§12.8), mirroring `_check_timed_words` for what it
        says. The worker declares every string it drew (`metadata.onscreen_text`); each must be one
        of the accepted script's card titles or bodies, its disclaimer card, or the code-owned end
        card (`VIDEO_BRAND_TEXT`) — and the disclaimer card MUST be among them. The burned
        captions are the narration's timed words, so the video must name a ready, checked audio
        asset of the run (`metadata.voice_asset_id`). The server still cannot read pixels; this bounds what a
        well-behaved worker can claim, and it is what a later media auto-publish rests on.

        Batch 2 (2026-10-19): the run's FROZEN video features (`frozen_video_features`, read with the
        script's own class) widen the allow-list, never the requirements — a LESSON with `hook_card` may
        also draw the accepted hook verbatim (its hook card) when it can stand alone (`hook_card_text`: one
        drawable string, not compliant only beside its first narration line — B2-COMPL-1; a row frozen
        before that check keeps the flag and the hook is refused here), a TEMPLATE with `data_card` may also
        draw the day's post image (`data_card_strings`: its image_spec's strings, logo names and footer,
        never the alt text — whichever card the read-back's `data_card_slot` names it replaces). Without the
        feature frozen, those strings are refused like any other (422). The end card
        may be any CTA of VIDEO_BRAND_TEXT; an App Store one (VIDEO_STORE_CTAS) on a run whose accepted output is
        not on the store (store state prelaunch) is allowed but logged WARNING — owner decision 6 shows it only
        while the app is on the store, and the read-back named the legacy one (`end_card_cta`) — and so is
        VIDEO_DOWNLOAD_CTA on a pre-order day (owner 2026-12-03: "Download" only while the app is live).

        news-v26 (owner decisions 2026-11-28): a frozen `short_end` (`end_card_block`) also allows the short end
        card's note and date, and either form of the end satisfies the requirement — the disclaimer card, or the note
        AND the date. And the video DECLARES its timeline (DESIGN_REVIEW_1 R1-3: the fence reads the declaration,
        never which end card was drawn): `metadata.build_up` must be True exactly when its narration (the ready
        voice asset's timed words, `match_narration`) is the build-up's, `metadata.end_line` exactly when it speaks
        the store line — else 422 (a worker that drew today's per-line cards over a build-up narration, or timed the
        cards as if the store line were not there: a misaligned video is never registered). A build-up video draws
        none of the script's text cards.

        news-v27 (owner 2026-12-04): a Money Map video that DECLARES its build-up (`metadata.build_up` True, the feature
        frozen) may also draw its picture's three panels (`build_up_frame_strings`, which never grant the footer: the
        frames draw the short footer every template video card may draw, allowed above for all) — only then; any
        other Money Map video drawing them is refused like any foreign string.

        2026-12-06 (the animated Money Map): a video that declares the animation drew (`metadata.mm_anim` True, with
        `mm_animated` and `build_up` frozen) may also draw `mm_anim_frame_strings` — the app scene's labels and SAMPLE
        figures, its footer, the series badge and the year line — only then."""
        run_id = run["id"]
        script = await self.get_script(run_id)
        output = (script or {}).get("output")
        if not script or script.get("status") != "accepted" or not isinstance(output, dict):
            raise MarketingScriptNotReady(f"run {run_id}: no accepted script to check the video against")
        drawn = metadata.get("onscreen_text")
        if not isinstance(drawn, list) or not drawn:   # the request schema requires it; defence in depth
            raise MarketingRequestInvalid(f"run {run_id}: a video must declare metadata.onscreen_text")
        template = _template_script(run_id, script, output, what="video")
        if template:
            _refuse_stale_template(run_id, output, what="video")       # 409 before any 422 (final review 2026-11-20)
        features = frozen_video_features(output, template=template, run_id=run_id)
        allowed = set(VIDEO_BRAND_TEXT)
        # news-v23 (restyle 2026-11-19): every video card may carry the brand row ("Caydex", already in
        # VIDEO_BRAND_TEXT), its kicker pill and the picture's short footer line — exact strings, never required. A
        # lesson: LESSON_KICKER and the lesson footer; a template: its opening card's kicker (allowed with the
        # opening card below) and its own image_footer, only while that is today's short footer for its series.
        if not template:
            allowed.update(LESSON_BRAND_TEXT)
            allowed.add(post_copy.IMAGE_FOOTER_HEAD)            # = post_copy.image_footer(<any day>) of a lesson
        elif picture_footer_problem(output, template=True) is None:
            allowed.add(output["image_footer"])
        for card in output.get("cards") or []:
            if isinstance(card, dict):
                allowed.update(str(card.get(k)) for k in ("title", "body") if card.get(k))
        disclaimer = str(output.get("disclaimer_card") or "")
        if disclaimer:
            allowed.add(disclaimer)
        # What a frozen feature lets this video draw besides (Batch 2) — named in the 422 below.
        feature_sources: List[str] = []
        # news-v26: the short end card's note and date (owner 2026-11-28, "keep it simple"), only while short_end is
        # frozen and the stored block is the code-owned one for this day and store state
        end = end_card_block(output, _run_day_or_none(run))
        if end is not None:
            allowed.update((end["note"], end["date"]))
            feature_sources.append("its end card")
        # 2026-12-05 (owner: "series names and badges: yes"): a frozen series_badge allows the names of the video's OWN
        # series (a lesson: only while the stored template id is the row's own — never another id's badge)
        badges = series_badge_texts(output, run_id)
        if badges and not template and output.get("template_id") != script.get("template_id"):
            logger.error("marketing video run_id=%s: series_badge is frozen, but the output's template_id %r is not "
                         "the script row's %r — no series badge is allowed on screen", run_id,
                         str(output.get("template_id"))[:40], str(script.get("template_id"))[:40])
            badges = ()
        if badges:
            allowed.update(badges)
            feature_sources.append("its series badge")
        if not template and VIDEO_FEATURE_HOOK_CARD in features:
            hook = hook_card_text(output)
            if hook is None:
                # A hand-edited row, or one frozen before B2-COMPL-1: the hook cannot stand alone on a card
                logger.error("marketing video run_id=%s: hook_card is frozen, but the accepted hook %s — the hook "
                             "is not allowed on screen", run_id, hook_card_problem(output))
            else:
                allowed.add(hook)
                feature_sources.append("its hook card")
        if (template and VIDEO_FEATURE_BUILD_UP in features and metadata.get(ASSET_METADATA_BUILD_UP) is True
                and output.get("series") in BUILD_UP_BARS_SERIES):
            # news-v27 (owner 2026-12-04): a Money Map BUILD-UP video draws its picture's three panels as its frames —
            # allowed only on a video that DECLARES its build-up (the timeline fence below holds that declaration to
            # its narration); the short footer the frames also draw is allowed above, for every template video
            frames = build_up_frame_strings(output)
            if frames is None:
                logger.error("marketing video run_id=%s: build_up is frozen and declared, but the accepted Money Map's "
                             "picture frames cannot be named — no frame string is allowed", run_id)
            else:
                allowed.update(frames)
                feature_sources.append("its build-up frames")
        if (template and VIDEO_FEATURE_MM_ANIMATED in features and VIDEO_FEATURE_BUILD_UP in features
                and metadata.get(ASSET_METADATA_MM_ANIM) is True and metadata.get(ASSET_METADATA_BUILD_UP) is True):
            # 2026-12-06 (owner: "Yes, as recommended"): an ANIMATED Money Map also draws its app scene (code-owned
            # labels and SAMPLE figures, "Not investment advice"), the series badge big on its cover and the year line
            # — allowed only on a video that DECLARES the animation drew (the timeline fence below holds `mm_anim` to
            # its narration); a static fallback, another series or a video without the feature frozen draws none of
            # them (422 like any foreign string). The sample figures pass ONLY here: a positional exemption.
            anim = mm_anim_frame_strings(output)
            if not anim:
                logger.error("marketing video run_id=%s: mm_animated is frozen and declared, but the accepted Money "
                             "Map's animated block does not read (%s) — no app-scene string is allowed", run_id,
                             news_templates.mm_anim_problem(output) or "its store state is not live")
            else:
                # A sample figure is granted only BESIDE its label (licence §1: a screenshot's figures are SAMPLE values
                # labelled "Sample data") — the worker's per-frame guard draws them under the pill; the server holds the
                # pairing on what is declared. A sample literal that is also a record figure ("$1.2B") still needs it:
                # every animated video draws the app scene, so a well-behaved worker always declares the label.
                samples = [s for s in money_map_anim.APP_SAMPLE_VALUES if s in drawn]
                if samples and money_map_anim.APP_SAMPLE_LABEL not in drawn:
                    logger.error("marketing video REFUSED run_id=%s: it declares %d sample figure(s) of the app scene "
                                 "but not their %r label", run_id, len(samples), money_map_anim.APP_SAMPLE_LABEL)
                    raise MarketingRequestInvalid(
                        f"run {run_id}: the video declares the app scene's sample figures (first: {samples[0]!r}) "
                        f"without their {money_map_anim.APP_SAMPLE_LABEL!r} label")
                allowed.update(anim)
                feature_sources.append("its animation")
        if not template and metadata.get(ASSET_METADATA_LESSON_ANIM) is True:
            # 2026-12-12 (owner: "Two-lane animated"): a lesson video that declares the animation drew may draw its
            # frozen reviewed scene's strings (`lesson_visuals.scene_strings`) — only then, only a scene that reads
            scene = output.get(lesson_visuals.LESSON_ANIM_KEY)
            problem = lesson_visuals.scene_problem(scene) if scene is not None else "no lesson_anim block is frozen"
            if problem is not None:
                logger.error("marketing video REFUSED run_id=%s: it declares the lesson animation, but %s", run_id,
                             problem)
                raise MarketingRequestInvalid(f"run {run_id}: the video declares the lesson animation, but its "
                                              f"scene does not read ({problem})")
            allowed.update(lesson_visuals.scene_strings(scene))
            feature_sources.append("its lesson animation")
        if template and VIDEO_FEATURE_DATA_CARD in features:
            data = data_card_strings(output)
            if data is None:
                logger.error("marketing video run_id=%s: data_card is frozen, but the accepted template's post "
                             "image cannot be drawn from its read-back — no data-card string is allowed", run_id)
            else:
                allowed.update(data)
                feature_sources.append("its data card")
        opening: Dict[str, Any] = {}
        if template:
            # Drop 2 (contract D12): a template video also draws its OPENING card — the kicker, each
            # referenced logo's company name (its wordmark when the logo is missing), the chip, the
            # figure and the headline. Never a URL or a hash: they are not drawable. A card that does
            # not validate against the run's own logos allows nothing — fail closed, 422.
            opening = output.get("opening_card") if isinstance(output.get("opening_card"), dict) else {}
            problem = template_onscreen.validate_opening_card(
                output.get("opening_card"), template_onscreen.logo_keys(output.get("logos")))
            if problem is not None:
                logger.error("marketing video REFUSED run_id=%s: the accepted template's opening_card does not "
                             "validate (%s)", run_id, str(problem)[:200])
                raise MarketingRequestInvalid(
                    f"run {run_id}: the accepted template's opening_card does not validate "
                    f"({str(problem)[:120]}); no template video can be checked against it")
            allowed.update(template_onscreen.opening_strings(opening, output.get("logos")))
        # Per-post art (workstream C): the opening card's art is DECLARED (`opening_art_sha256`) — it must be the
        # accepted output's checked art, on a template whose record allows the cover, with the burned ART_LABEL; the
        # label is allowed only beside that declaration. A lesson never draws art. Never required (no declaration).
        declared_art = metadata.get(ASSET_METADATA_OPENING_ART_SHA)
        art_refused = art_declared_problem(output, declared_art, drawn, surface=post_art.SURFACE_COVER,
                                           template=template)
        if art_refused is not None:
            logger.error("marketing video REFUSED run_id=%s: its art declaration is refused (%s; declared %s)",
                         run_id, art_refused, str(declared_art)[:16] if declared_art is not None else "none")
            raise MarketingRequestInvalid(
                f"run {run_id}: the video's opening-card art is refused ({art_refused}); a video may draw only the "
                "accepted output's checked art, declared as metadata.opening_art_sha256 with its label")
        if template:
            allowed.update(template_onscreen.art_allowed(declared_art))
        extra = [t for t in drawn if t not in allowed]
        if extra:
            sources = "".join(f", {s}" for s in (["its opening card"] if template else []) + feature_sources)
            raise MarketingRequestInvalid(
                f"run {run_id}: the video declares {len(extra)} on-screen string(s) that are not the "
                f"accepted script's cards, its disclaimer card{sources} or the end card "
                f"(first: {str(extra[0])[:80]!r})")
        drew_short_end = end is not None and end["note"] in drawn and end["date"] in drawn
        if not drew_short_end and (not disclaimer or disclaimer not in drawn):
            raise MarketingRequestInvalid(f"run {run_id}: the video does not draw the disclaimer card"
                                          + (" or its end card's note and date" if end is not None else ""))
        if template:
            # The opening card MUST be drawn — its kicker and headline, the two strings it always draws
            # (a verified logo draws no wordmark name, so the whole `opening_strings` set is not
            # required). A worker that renders the template as a LESSON (an older image that ignores
            # `video_layout` / `opening_card`) opens on cards[0] — on a Form 4 day, the person's name,
            # which then becomes the platforms' cover frame. Refused: the day fails closed.
            missing = [opening[k] for k in ("kicker", "headline") if opening[k] not in drawn]
            if missing:
                logger.error("marketing video REFUSED run_id=%s: a template video that does not draw its opening "
                             "card (%d of its kicker/headline missing) — a worker that drew the template as a "
                             "lesson?", run_id, len(missing))
                raise MarketingRequestInvalid(
                    f"run {run_id}: the template video does not draw its opening card "
                    f"(first missing: {str(missing[0])[:80]!r})")
        # The captions it burns: a READY audio asset of THIS run carrying a timing table — which
        # `_check_timed_words` compared with the script when that asset registered. Not the run's
        # `metadata.voice_asset_id`: the worker writes that itself.
        voice_id = metadata.get("voice_asset_id")
        voice = next((a for a in await self.list_assets(run_id) if voice_id and a.get("id") == voice_id), None)
        voice_md = (voice or {}).get("metadata") if isinstance((voice or {}).get("metadata"), dict) else {}
        if voice is None or voice.get("kind") != "audio" or voice.get("status") != "ready" or not voice_md.get("words"):
            raise MarketingRequestInvalid(
                f"run {run_id}: the video's captions must come from a ready, checked narration of this "
                f"run (voice_asset_id={voice_id!r})")
        self._check_declared_timeline(run_id, run, output, metadata, voice_md, drawn, opening)
        state = output.get("store_state")
        store_ctas = [c for c in VIDEO_STORE_CTAS if c in drawn]
        if store_ctas and post_copy.store_line(state) is None:
            logger.warning("marketing video run_id=%s draws the App Store end card (%r) while the accepted output's "
                           "store state is %r — allowed (VIDEO_BRAND_TEXT), but owner decision 6 shows it only "
                           "while the app is on the store: the worker should draw the read-back's end_card_cta",
                           run_id, store_ctas[0], str(state)[:20])
        elif VIDEO_DOWNLOAD_CTA in drawn and post_copy.normalize_store_state(state) != post_copy.STORE_LIVE:
            # news-v26 (owner 2026-12-03): "Download" only while the app is live — a pre-order cannot be downloaded
            logger.warning("marketing video run_id=%s draws %r while the accepted output's store state is %r — allowed "
                           "(VIDEO_BRAND_TEXT), but the web names it only on a live day: the worker should draw the "
                           "read-back's end_card_cta", run_id, VIDEO_DOWNLOAD_CTA, str(state)[:20])

    @staticmethod
    def _check_declared_timeline(run_id: str, run: Dict[str, Any], output: Dict[str, Any], metadata: Dict[str, Any],
                                 voice_md: Dict[str, Any], drawn: List[Any], opening: Dict[str, Any]) -> None:
        """news-v26's fences (DESIGN_REVIEW_1 R1-3, DESIGN_REVIEW_2 M2): what the VIDEO declares about its timeline
        against what its narration — the ready voice asset's timed words, checked when it registered — says:

        * `metadata.build_up` (absent = False: every video before news-v26) is True exactly when the narration is the
          frozen build-up block's (`match_narration` → NARRATION_BUILD_UP), and a build-up video draws none of the
          script's text cards (its frames draw the cover's list — news-v27: a Money Map's, its picture's panels,
          `build_up_frame_strings`; `build_up_fallback` names a cover that could not be drawn, the plain opening card
          under every line);
        * `metadata.end_line` (absent = False) is True exactly when the narration speaks the frozen store line LAST
          (the end card's segment starts at it);
        * 2026-12-06: an ANIMATED Money Map narration (NARRATION_MM_ANIM_TEACH / NARRATION_MM_ANIM) is a build-up
          narration too (its frames, animated or the static fallback, follow its lines), and the animation's own
          declarations follow it (`_check_mm_anim_declaration`).

        A mismatch is a 422: a worker that would time today's per-line cards over a build-up narration, or a
        narration one line longer than its cards — a misaligned video, never registered. The narration's words were
        checked against the accepted script when the voice asset registered (`_check_timed_words`); one that matches
        none of the allowed narrations here (a row seeded or edited outside that check) is read as today's, without
        the store line (WARNING) — so a video declaring the build-up or the store line over it is refused, and one
        declaring neither is checked exactly as before news-v26. Pure but for logging; raises only
        MarketingRequestInvalid."""
        got = [w for entry in (voice_md.get("words") or []) if isinstance(entry, dict)
               for w in spoken_words(str(entry.get("w", "")))]
        match = match_narration(output, got, _run_day_or_none(run))
        if match is None:
            logger.warning("marketing video run_id=%s: its narration (%d words) matches none the accepted script "
                           "allows — it was checked when it registered; read as today's, without the store line",
                           run_id, len(got))
            match = (NARRATION_BASE, False)
        variant, spoke_end = match
        build_up = metadata.get(ASSET_METADATA_BUILD_UP) is True
        end_line = metadata.get(ASSET_METADATA_END_LINE) is True
        built = variant in NARRATION_BUILD_UP_VARIANTS
        if built != build_up:
            logger.error("marketing video REFUSED run_id=%s: narration=%s but metadata.build_up=%s", run_id, variant,
                         build_up)
            raise MarketingRequestInvalid(
                f"run {run_id}: the video's narration is {'the build-up' if built else 'not the build-up'}"
                f" narration but it declares build_up={build_up} — its cards would not follow its voice")
        MarketingRunService._check_mm_anim_declaration(run_id, output, metadata, variant)
        if spoke_end != end_line:
            logger.error("marketing video REFUSED run_id=%s: the narration %s the store line but metadata.end_line=%s",
                         run_id, "speaks" if spoke_end else "does not speak", end_line)
            raise MarketingRequestInvalid(
                f"run {run_id}: the video's narration {'speaks' if spoke_end else 'does not speak'} the store line but "
                f"it declares end_line={end_line} — its end card would not follow its voice")
        if build_up:
            opening_drawn = set(template_onscreen.opening_strings(opening, output.get("logos"))) if opening else set()
            # news-v27: a Money Map's frames are its picture's panels — a panel string that happens to equal a card's
            # ("Revenue", "Net income") is the frame's, never a text card
            opening_drawn |= set(build_up_frame_strings(output) or ())
            if metadata.get(ASSET_METADATA_MM_ANIM) is True:
                # 2026-12-06: an animated video's app scene is its own (a label equal to a card's is the scene's)
                opening_drawn |= mm_anim_frame_strings(output)
            cards = {str(c.get(k)) for c in output.get("cards") or [] if isinstance(c, dict)
                     for k in ("title", "body") if c.get(k)}
            text_cards = [t for t in drawn if t in cards and t not in opening_drawn]
            if text_cards:
                raise MarketingRequestInvalid(
                    f"run {run_id}: a build-up video draws its cover's list or its picture's panels, never the "
                    f"script's text cards (first: {str(text_cards[0])[:80]!r})")

    @staticmethod
    def _check_mm_anim_declaration(run_id: str, output: Dict[str, Any], metadata: Dict[str, Any],
                                   variant: str) -> None:
        """2026-12-06 (the animated Money Map, CONTRACT item 4): what the video declares about the ANIMATION
        (`mm_anim`, `mm_anim_fallback`, `mm_anim_teach`, `mm_anim_stats` — their shape is the request schema's) against
        what its narration says (`variant`, `match_narration`) and the run's STORED features. The keys are tied to the
        NARRATION, never to the stored feature alone: the stored set can hold `mm_animated` while the read-back sent
        none (a video_v5 holder re-claiming a run a video_v6 worker froze; a read-back that dropped the block), and that
        worker renders today's video declaring no key —

        * `mm_anim` absent: not drawn — accepted over any narration but an animated one (which only a video_v6 worker
          that was sent the block can speak: a silent one is a 422);
        * `mm_anim` True: the narration is an animated variant, `mm_animated` is stored, and `mm_anim_teach` (absent =
          null) names that variant's teaching line exactly (null for the plain variant);
        * `mm_anim` False (+ its reason, the schema's): `mm_animated` is stored; any matched narration (a `voice`
          fallback speaks today's build-up narration; a render fallback draws the static frames under the animated one);
        * any of the keys while `mm_animated` is NOT stored: 422.

        Pure but for logging; raises only MarketingRequestInvalid."""
        keys = [k for k in (ASSET_METADATA_MM_ANIM, ASSET_METADATA_MM_ANIM_FALLBACK, ASSET_METADATA_MM_ANIM_TEACH,
                            ASSET_METADATA_MM_ANIM_STATS) if k in metadata]
        animated_voice = variant in NARRATION_MM_ANIM_VARIANTS
        stored = VIDEO_FEATURE_MM_ANIMATED in frozen_video_features(
            output, template=output.get("authorship") == TEMPLATE_AUTHORSHIP, run_id=run_id)
        problem: Optional[str] = None
        if keys and not stored:
            problem = f"it declares metadata.{keys[0]} but mm_animated is not frozen for this run"
        elif ASSET_METADATA_MM_ANIM not in metadata:
            if animated_voice:
                problem = "its narration is the animated Money Map's but it declares no metadata.mm_anim"
        elif metadata[ASSET_METADATA_MM_ANIM] is True:
            if not animated_voice:
                problem = f"it declares mm_anim=true over the {variant} narration (not an animated one)"
            else:
                want = (mm_anim_variant(output, variant) or {}).get("teach")
                got = metadata.get(ASSET_METADATA_MM_ANIM_TEACH)
                if got != want:
                    problem = (f"it declares mm_anim_teach={str(got)[:40]!r} but its narration speaks "
                               f"{str(want)[:40]!r}")
        if problem is not None:
            logger.error("marketing video REFUSED run_id=%s: %s", run_id, problem)
            raise MarketingRequestInvalid(f"run {run_id}: the video's animation declaration does not follow its "
                                          f"narration — {problem}")
        if metadata.get(ASSET_METADATA_MM_ANIM) is False:
            logger.warning("marketing video run_id=%s: the animated Money Map fell back to today's video "
                           "(mm_anim_fallback=%s, narration=%s)", run_id,
                           str(metadata.get(ASSET_METADATA_MM_ANIM_FALLBACK))[:40], variant)

    async def _check_post_image_text(self, run: Dict[str, Any], metadata: Dict[str, Any], *,
                                     ext: str, size_bytes: int) -> None:
        """The check of WHAT THE POST IMAGE DRAWS (drop 1, contract C6) — `_check_onscreen_text` for
        the one card every image post of the run carries. The worker declares every string it drew
        (`metadata.onscreen_text`); each must be the accepted output's `image_post` title or one of
        its paragraphs, or its code-owned `image_footer` — and the footer MUST be among them (it is
        the image's disclaimer). A card declaring text is only ever a post image. As for video, the
        server cannot read pixels: this bounds what a well-behaved worker can claim. The request
        schema checks the same shape first; this is the service's own fence (422, never retried)."""
        run_id = run["id"]
        if metadata.get("image_role") != IMAGE_ROLE_POST:
            raise MarketingRequestInvalid(
                f"run {run_id}: a card declares on-screen text only as the post image "
                f"(image_role {IMAGE_ROLE_POST!r}, got {str(metadata.get('image_role'))[:40]!r})")
        if str(ext).lower().lstrip(".") != POST_IMAGE_EXT or int(size_bytes) > POST_IMAGE_MAX_BYTES:
            raise MarketingRequestInvalid(
                f"run {run_id}: a post image must be a .{POST_IMAGE_EXT} of at most "
                f"{POST_IMAGE_MAX_BYTES} bytes (got .{ext}, {size_bytes} bytes)")
        script = await self.get_script(run_id)
        output = (script or {}).get("output")
        if not script or script.get("status") != "accepted" or not isinstance(output, dict):
            raise MarketingScriptNotReady(f"run {run_id}: no accepted script to check the post image against")
        drawn = metadata.get("onscreen_text")
        if not isinstance(drawn, list) or not drawn:
            raise MarketingRequestInvalid(f"run {run_id}: a post image must declare metadata.onscreen_text")
        if _template_script(run_id, script, output, what="post image"):
            _refuse_stale_template(run_id, output, what="post image")  # 409 before any 422 (final review 2026-11-20)
            self._check_template_image_text(run_id, output, drawn,
                                            capabilities=run_worker_capabilities(run),
                                            declared_art=metadata.get(ASSET_METADATA_ART_SHA))
            return
        # A LESSON's picture never draws per-post art (workstream C): a declaration, or the label alone, is refused
        # by name before the allow-list below would refuse the label as foreign text.
        art_refused = art_declared_problem(output, metadata.get(ASSET_METADATA_ART_SHA), drawn,
                                           surface=post_art.SURFACE_PICTURE, template=False)
        if art_refused is not None:
            logger.error("marketing post image REFUSED run_id=%s: a lesson picture declares art (%s)", run_id,
                         art_refused)
            raise MarketingRequestInvalid(
                f"run {run_id}: a lesson's post image never draws art ({art_refused})")
        image_post = normalize_image_post(output.get("image_post"))
        footer = output.get("image_footer")
        if image_post is None or not isinstance(footer, str) or not footer.strip():
            raise MarketingRequestInvalid(
                f"run {run_id}: the accepted script carries no image post (image_post + image_footer) "
                "to check the post image against")
        # news-v23 (restyle 2026-11-19): a lesson picture's footer is the CODE-OWNED constant IMAGE_FOOTER_HEAD, not
        # the stored copy — the read-back sends it (`script_service.worker_script`), so a lesson accepted before the
        # restyle (its stored footer the long one) that resumes after the deploy re-renders with today's footer and
        # registers, instead of failing every retry and losing the day's media.
        if picture_footer_problem(output, template=False) is not None:
            logger.warning("marketing post image run_id=%s: the accepted lesson stores a footer from before the "
                           "news-v23 restyle — checked against today's short lesson footer", run_id)
        footer = post_copy.IMAGE_FOOTER_HEAD
        # news-v23 (restyle 2026-11-19): the brand row ("Caydex") and the lesson's kicker pill may be drawn too —
        # exact strings, never required (LESSON_BRAND_TEXT)
        allowed = {image_post["title"], *image_post["paragraphs"], footer, *LESSON_BRAND_TEXT}
        # 2026-12-12 (owner: "Split MYTH vs FACT panel"): a lesson that froze the SPLIT picture may draw it instead —
        # its block's strings and the code-owned constants, with the education footer as the footer it must draw
        split = output.get(lesson_visuals.LESSON_PICTURE_KEY)
        split_ok = split is not None and lesson_visuals.split_picture_problem(split) is None
        if split is not None and not split_ok:
            logger.error("marketing post image run_id=%s: the frozen lesson picture does not read (%s) — only today's "
                         "picture is allowed", run_id, lesson_visuals.split_picture_problem(split))
        drew_split = split_ok and lesson_visuals.LESSON_EDU_FOOTER in drawn
        if drew_split:
            allowed = {*lesson_visuals.split_picture_strings(split), *LESSON_BRAND_TEXT}
            footer = lesson_visuals.LESSON_EDU_FOOTER
        extra = [t for t in drawn if not isinstance(t, str) or t not in allowed]
        if extra:
            raise MarketingRequestInvalid(
                f"run {run_id}: the post image declares {len(extra)} on-screen string(s) that are not the "
                f"accepted image post's title, paragraphs or footer, or the brand row "
                f"(first: {str(extra[0])[:80]!r})")
        if footer not in drawn:
            raise MarketingRequestInvalid(f"run {run_id}: the post image does not draw its footer")

    @staticmethod
    def _check_template_image_text(run_id: str, output: Dict[str, Any], drawn: List[Any], *,
                                   capabilities: Collection[str] = (), declared_art: Any = None) -> None:
        """The template branch of `_check_post_image_text` (drop 2, contract D12). A template post image
        draws its closed `image_spec` (`template_onscreen`): the allowed strings are exactly that spec's
        drawable strings — each referenced logo's company name included, for its wordmark tile — plus
        the code-owned `image_footer`, which MUST be drawn. Never `image_post`: on a template that is the
        name-free ALT TEXT, which may describe more than the picture shows, so a Drop-1-shaped image
        (alt title + paragraphs drawn) is refused. A spec that does not validate against the run's own
        logos and footer allows nothing (422).

        `capabilities`: what the worker HOLDING the run declared on its claim (`run_worker_capabilities`,
        read with the run at registration). A `feature` picture (2026-11-15) is accepted only from a holder
        that declared WORKER_CAPABILITY_LAYOUT_FEATURE: `script_service` never freezes an image post for any
        other holder, so a feature picture registered by one is contract drift — 422, logged at ERROR, never
        accepted on its word. The default () accepts no feature picture (fail closed). Every other layout is
        checked exactly as before — the drop-2b `pair` / `grid` included: they predate this check, and the
        main lane's registrations stay byte for byte what they were.

        `declared_art` (workstream C, owner decisions 2026-11-15): the sha256 of the per-post art the picture says
        it drew (`metadata.art_sha256`, None = no art). It must be the accepted output's checked art on a record
        whose surfaces include the picture (the spotlight series' `feature` band — a main-lane picture never
        carries art), drawn WITH the code-owned ART_LABEL (`art_declared_problem`, 422 otherwise); only then is the
        label allowed. Art is never required: no declaration is checked exactly as before."""
        footer = output.get("image_footer")
        if not isinstance(footer, str) or not footer.strip():
            raise MarketingRequestInvalid(
                f"run {run_id}: the accepted template script carries no image_footer to check the post "
                "image against")
        footer_problem = picture_footer_problem(output, template=True)
        if footer_problem is not None:
            logger.error("marketing post image REFUSED run_id=%s: the accepted template's image_footer is not its "
                         "series' short footer (%s)", run_id, footer_problem)
            raise MarketingRequestInvalid(
                f"run {run_id}: the accepted template's image_footer is not its series' short footer "
                f"({footer_problem}); no post image is checked against it")
        spec, logos = output.get("image_spec"), output.get("logos")
        problem = template_onscreen.validate_image_spec(spec, template_onscreen.logo_keys(logos), footer=footer)
        if problem is not None:
            logger.error("marketing post image REFUSED run_id=%s: the accepted template's image_spec does not "
                         "validate (%s)", run_id, str(problem)[:200])
            raise MarketingRequestInvalid(
                f"run {run_id}: the accepted template's image_spec does not validate ({str(problem)[:120]}); "
                "no post image can be checked against it")
        layout = spec.get("layout")                                         # a dict: the spec validated
        # the `feature` picture (WORKER_LAYOUTS_FEATURE) and, news-v23 phase 3, the theme's `ranked` picture
        # (WORKER_LAYOUTS_THEME): only a holder that declared the layout's own capability registers one
        missing = [c for c in layout_capabilities(layout)
                   if c in (WORKER_CAPABILITY_LAYOUT_FEATURE, WORKER_CAPABILITY_THEME_ANGLES) and c not in capabilities]
        if missing:
            logger.error("marketing post image REFUSED run_id=%s: a %r picture registered by a worker that did "
                         "not declare %r on its claim (declared %s)", run_id, layout,
                         missing[0], sorted(capabilities) or "nothing")
            raise MarketingRequestInvalid(
                f"run {run_id}: a {layout!r} post image needs a worker that declared "
                f"{missing[0]!r} on its claim; the worker holding the run did not")
        art_refused = art_declared_problem(output, declared_art, drawn, surface=post_art.SURFACE_PICTURE,
                                           template=True)
        if art_refused is not None:
            logger.error("marketing post image REFUSED run_id=%s: its art declaration is refused (%s; declared %s, "
                         "layout %r)", run_id, art_refused,
                         str(declared_art)[:16] if declared_art is not None else "none", layout)
            raise MarketingRequestInvalid(
                f"run {run_id}: the post image's art is refused ({art_refused}); a picture may draw only the "
                "accepted output's checked art, declared as metadata.art_sha256 with its label")
        # news-v23 (restyle 2026-11-19): the brand row's word may be drawn too (PICTURE_BRAND_TEXT, exact, never
        # required); the kicker pill is the spec's own `kicker`, already among its strings
        allowed = (set(template_onscreen.image_strings(spec, logos)) | {footer}
                   | set(template_onscreen.art_allowed(declared_art)) | set(PICTURE_BRAND_TEXT))
        extra = [t for t in drawn if not isinstance(t, str) or t not in allowed]
        if extra:
            raise MarketingRequestInvalid(
                f"run {run_id}: the template post image declares {len(extra)} on-screen string(s) that are "
                f"not its image_spec's strings, its logos' names, its footer or the brand row "
                f"(first: {str(extra[0])[:80]!r})")
        if footer not in drawn:
            raise MarketingRequestInvalid(f"run {run_id}: the template post image does not draw its footer")

    @staticmethod
    def _verified_pointer(run: Dict[str, Any], ready: List[Dict[str, Any]], key: str, kind: str,
                          *, role: Optional[str] = None) -> Optional[str]:
        """`run.metadata[key]` if it names a `ready` asset of `kind` of THIS run — and, with `role`,
        one whose `metadata.image_role` is `role` — else None (logged)."""
        meta = run.get("metadata") if isinstance(run.get("metadata"), dict) else {}
        pointer = meta.get(key)
        if not pointer:
            return None
        match = next((a for a in ready if a.get("id") == pointer), None)
        match_md = (match or {}).get("metadata") if isinstance((match or {}).get("metadata"), dict) else {}
        if match is not None and match.get("kind") == kind and (role is None or match_md.get("image_role") == role):
            return pointer
        logger.warning("marketing run %s: metadata.%s=%r is not a ready %s asset%s of this run — "
                       "ignored", run.get("id"), key, pointer, kind,
                       f" with image_role {role!r}" if role else "")
        return None

    async def read_back(self, run_id: str, *, claim: CallerClaim) -> Dict[str, Any]:
        """`{voice_asset_id, video_asset_id, image_asset_id, assets, lane}` for the run's HOLDER — the
        read-back a resumed or re-claimed stage derives its media from (rules marketing.md §2). Each
        pointer comes from the run's metadata and is returned only if it names a `ready` asset of the
        right kind of THIS run (the image: a `card` whose image_role is the post image); anything
        else is logged and returned as None. `assets` are the run's ready rows with their public URL.
        `lane` (migration 210) is the run's lane — an additive echo a stage may check its own lane against
        (an unreadable lane is a 422, never guessed)."""
        run = await self.get_run(run_id)
        if run is None:
            raise MarketingRunNotFound(f"run {run_id} not found")
        problem = claim_problem(run, claim)
        if problem is not None:
            raise MarketingRunNotHeld(f"run {run_id} is not held by this caller: {problem}")
        lane = _lane_of(run, op="read_back")
        ready = [a for a in await self.list_assets(run_id) if a.get("status") == "ready"]
        for a in ready:
            a["public_url"] = self.public_url(str(a.get("storage_path")))
        return {"voice_asset_id": self._verified_pointer(run, ready, "voice_asset_id", "audio"),
                "video_asset_id": self._verified_pointer(run, ready, "video_asset_id", "video"),
                "image_asset_id": self._verified_pointer(run, ready, "image_asset_id", "card",
                                                         role=IMAGE_ROLE_POST),
                "assets": ready, "lane": lane}

    async def list_ready_assets(self, run_id: str, *, claim: CallerClaim) -> Tuple[Optional[str], List[Dict[str, Any]]]:
        """(voice_asset_id, ready assets with their public URL) — `read_back` without the video
        pointer, kept for its callers."""
        back = await self.read_back(run_id, claim=claim)
        return back["voice_asset_id"], back["assets"]

    @staticmethod
    def public_url(storage_path: str) -> str:
        """The unsigned public URL of an object in the media bucket (PUBLIC by design, §12.3)."""
        base = f"{settings.SUPABASE_URL.rstrip('/')}/storage/v1/object/public/{settings.MARKETING_MEDIA_BUCKET}"
        return f"{base}/{storage_path}"

    async def _object_stat(self, path: str) -> Optional[Dict[str, Any]]:
        """`{"size", "mimetype"}` of `path` as Storage recorded the upload, or None when the object
        is ABSENT. Read from a prefix LIST (the listing carries each object's `metadata`; a HEAD
        does not), which raises on an outage — that raise becomes `MarketingRunError` (503, the
        worker retries), never "absent". `size`/`mimetype` are None when the listing omits them."""
        bucket = settings.MARKETING_MEDIA_BUCKET
        prefix, _, name = path.rpartition("/")
        try:
            listing = await sb_exec_storage_retrying(
                lambda: self.sb.storage.from_(bucket).list(prefix, {"limit": 100, "search": name}),
                what=f"LIST {path}",
            )
        except Exception as e:
            raise MarketingRunError(f"storage LIST failed for {path}: {type(e).__name__}: {e}") from e
        for item in listing or []:
            if (item or {}).get("name") == name:
                md = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
                size = md.get("size", md.get("contentLength"))
                return {"size": size, "mimetype": md.get("mimetype")}
        return None

    async def store_logo(self, data: bytes, info: LogoInfo) -> Optional[Dict[str, Any]]:
        """Store a company logo the template build fetched and `logo_check.inspect_logo` accepted (drop 2,
        contract D10): `{path, url, sha256, bytes, width, height}`, or None — the caller then draws the
        company's wordmark tile. Never raises for a logo (a logo never refuses a candidate).

        Content-addressed at `logos/<sha256[:32]>.<png|jpg>` in the PUBLIC media bucket, with NO asset
        row: one object serves every run that names the company. So it is never overwritten and never
        deleted — the object is shared and may already be in a published post. Stat first: the same size
        and content type → reuse it; anything else at that key → None + ERROR (left in place). Absent →
        upload with `x-upsert: false` and a one-year cache; a conflict (another process won the race) is
        stat'ed again under the same rule. The bytes are stored exactly as fetched."""
        if not isinstance(data, (bytes, bytearray)) or not data or not isinstance(info, LogoInfo):
            logger.warning("marketing logo: nothing storable (data %s, info %s) — wordmark",
                           type(data).__name__, type(info).__name__)
            return None
        data = bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        if digest != info.sha256:
            logger.error("marketing logo: the bytes' sha256 %s… is not the inspected logo's %s… — not stored, "
                         "wordmark", digest[:12], str(info.sha256)[:12])
            return None
        try:
            path, content_type = logo_path(info), info.content_type
            entry = {"path": path, "url": self.public_url(path), "sha256": digest, "bytes": len(data),
                     "width": int(info.width), "height": int(info.height)}
        except Exception as e:  # noqa: BLE001 — a malformed LogoInfo is a wordmark, never a 500
            logger.warning("marketing logo: no storage path for sha256 %s… (%s: %s) — wordmark",
                           digest[:12], type(e).__name__, e)
            return None

        async def _existing() -> Optional[bool]:
            """True: the object at `path` is these bytes (size + type); False: something else is there
            (ERROR); None: absent. Raises MarketingRunError when Storage cannot be read."""
            stat = await self._object_stat(path)
            if stat is None:
                return None
            size, mimetype = stat.get("size"), stat.get("mimetype")
            got_type = str(mimetype or "").split(";", 1)[0].strip().lower()
            try:
                same_size = size is not None and int(size) == len(data)
            except (TypeError, ValueError):
                same_size = False
            if same_size and got_type == content_type:
                return True
            logger.error("marketing logo: %s already holds another object (size %r, type %r; want %d bytes "
                         "of %s) — left in place (shared, maybe published), wordmark instead", path, size,
                         mimetype, len(data), content_type)
            return False

        bucket = settings.MARKETING_MEDIA_BUCKET
        try:
            there = await _existing()
            if there is True:
                logger.info("marketing logo: reusing %s (%d bytes)", path, len(data))
                return entry
            if there is False:
                return None
            try:
                await sb_exec_storage_retrying(lambda: self.sb.storage.from_(bucket).upload(
                    path, data, {"content-type": content_type, "cache-control": "31536000", "upsert": "false"}),
                    what=f"upload {path}")
            except Exception as e:
                if not _is_storage_conflict(e):
                    logger.warning("marketing logo: upload of %s failed (%s: %s) — wordmark", path,
                                   type(e).__name__, str(e)[:200])
                    return None
                logger.info("marketing logo: %s was stored by a concurrent writer — checking it", path)
                there = await _existing()
                if there is not True:
                    if there is None:
                        logger.warning("marketing logo: %s answered a conflict but is not listed — wordmark", path)
                    return None
                return entry
        except MarketingRunError as e:
            logger.warning("marketing logo: Storage could not be read for %s (%s) — wordmark", path, e)
            return None
        logger.info("marketing logo: stored %s (%d bytes, %dx%d)", path, len(data), entry["width"], entry["height"])
        return entry

    async def store_art(self, data: bytes, *, width: int, height: int) -> Optional[Dict[str, Any]]:
        """Store one per-post ART picture that PASSED its check (workstream C, owner decisions 2026-11-15 —
        `post_art.make_post_art` calls it last, and only for a passed picture): `{path, url, sha256, bytes, width,
        height}` of exactly these bytes, or None — no art this run, the day goes on with today's drawing. Never
        raises (cancellation aside).

        `store_logo`'s protocol exactly (marketing.md §4): content-addressed at `art/<sha256[:32]>.jpg`
        (`post_art.art_path`) in the PUBLIC media bucket, `image/jpeg`, a one-year cache, `x-upsert: false`, and NO
        `marketing_assets` row — an object any run with the same bytes reuses, never under a run's own folder (two
        lanes cannot adopt each other's object: the key is the content). So it is NEVER overwritten and NEVER
        deleted (a published post may reference it). Stat first: the same size and content type → reuse it;
        anything else at that key → None + ERROR (left in place). Absent → upload; a conflict (a concurrent writer
        won the race) is stat'ed again under the same rule. Refused before any I/O, logged: not bytes or empty,
        over `post_art.ART_MAX_BYTES`, not a JPEG (its FF D8 FF magic), or an entry `post_art.art_problem` would
        refuse (size bounds, 16:9) — a picture the worker could never draw is never stored. The bytes are stored
        exactly as given; the url is `public_url(path)`, which `post_art.expected_art_url` mirrors."""
        try:
            if not isinstance(data, (bytes, bytearray)) or not data:
                logger.error("marketing art: nothing storable (%s) — no art", type(data).__name__)
                return None
            data = bytes(data)
            if len(data) > post_art.ART_MAX_BYTES:
                logger.error("marketing art: %d bytes is over the %d-byte cap — not stored, no art", len(data),
                             post_art.ART_MAX_BYTES)
                return None
            if data[:3] != b"\xff\xd8\xff":
                logger.error("marketing art: the bytes are not a JPEG (magic %s) — not stored, no art", data[:3].hex())
                return None
            digest = hashlib.sha256(data).hexdigest()
            path = post_art.art_path(digest)
            entry = {"path": path, "url": self.public_url(path), "sha256": digest, "bytes": len(data),
                     "width": width, "height": height}
            problem = post_art.art_problem({**entry, "status": post_art.STATUS_OK, "version": post_art.ART_VERSION})
            if problem is not None:
                logger.error("marketing art: sha256 %s… cannot be a drawable art entry (%s) — not stored, no art",
                             digest[:12], problem)
                return None
        except Exception as e:  # noqa: BLE001 — a malformed input is no art, never a 500
            logger.error("marketing art: the picture could not be checked before storing (%s: %s) — no art",
                         type(e).__name__, e, exc_info=True)
            return None
        content_type = post_art.ART_CONTENT_TYPE

        async def _existing() -> Optional[bool]:
            """True: the object at `path` is these bytes (size + type); False: something else is there (ERROR);
            None: absent. Raises MarketingRunError when Storage cannot be read."""
            stat = await self._object_stat(path)
            if stat is None:
                return None
            size, mimetype = stat.get("size"), stat.get("mimetype")
            got_type = str(mimetype or "").split(";", 1)[0].strip().lower()
            try:
                same_size = size is not None and int(size) == len(data)
            except (TypeError, ValueError):
                same_size = False
            if same_size and got_type == content_type:
                return True
            logger.error("marketing art: %s already holds another object (size %r, type %r; want %d bytes of %s) — "
                         "left in place (shared, maybe published), no art", path, size, mimetype, len(data),
                         content_type)
            return False

        bucket = settings.MARKETING_MEDIA_BUCKET
        try:
            there = await _existing()
            if there is True:
                logger.info("marketing art: reusing %s (%d bytes)", path, len(data))
                return entry
            if there is False:
                return None
            try:
                await sb_exec_storage_retrying(lambda: self.sb.storage.from_(bucket).upload(
                    path, data, {"content-type": content_type, "cache-control": "31536000", "upsert": "false"}),
                    what=f"upload {path}")
            except Exception as e:
                if not _is_storage_conflict(e):
                    logger.warning("marketing art: upload of %s failed (%s: %s) — no art", path, type(e).__name__,
                                   str(e)[:200])
                    return None
                logger.info("marketing art: %s was stored by a concurrent writer — checking it", path)
                there = await _existing()
                if there is not True:
                    if there is None:
                        logger.warning("marketing art: %s answered a conflict but is not listed — no art", path)
                    return None
                return entry
        except MarketingRunError as e:
            logger.warning("marketing art: Storage could not be read for %s (%s) — no art", path, e)
            return None
        except Exception as e:  # noqa: BLE001 — never raises: art is optional, and the caller logs the outcome too
            logger.error("marketing art: storing %s failed unexpectedly (%s: %s) — no art", path, type(e).__name__,
                         e, exc_info=True)
            return None
        logger.info("marketing art: stored %s (%d bytes, %dx%d)", path, len(data), width, height)
        return entry

    async def _verify_object(self, asset: Dict[str, Any], stat: Dict[str, Any]) -> None:
        """The object in the bucket must be the one registered: same byte size, same content type
        (parameters such as `; charset` ignored). Shared by BOTH paths to `ready`.

        On a MISMATCH the object is deleted and the row marked `failed` before raising
        `MarketingAssetMismatch`: the key is immutable (`x-upsert: false`), so a wrong object left in
        place would block its own re-upload forever. When Storage does not report a size or type,
        nothing is deleted — an unknown is not a mismatch — and the ledger error is retried.

        sha256 is NOT re-computed here (decision 2026-09-29, §12.3): it would mean downloading every
        MP4 into the single uvicorn worker. Size + type + the worker's own ffprobe gate + the
        registration checks of what the video says and draws are the verification."""
        path = str(asset.get("storage_path"))
        size, mimetype = stat.get("size"), stat.get("mimetype")
        if size is None or not mimetype:
            raise MarketingRunError(
                f"storage reported no size/content type for {path} (size={size!r}, "
                f"mimetype={mimetype!r}); not marking it ready")
        want_size = asset.get("bytes")
        want_type = str(asset.get("content_type") or "").split(";", 1)[0].strip().lower()
        got_type = str(mimetype).split(";", 1)[0].strip().lower()
        try:
            got_size = int(size)
        except (TypeError, ValueError):
            raise MarketingRunError(f"storage reported a non-numeric size {size!r} for {path}") from None
        problems = []
        if want_size is not None and got_size != int(want_size):
            problems.append(f"size {got_size} != registered {want_size}")
        if got_type != want_type:
            problems.append(f"content type {got_type!r} != registered {want_type!r}")
        if not problems:
            return
        logger.error("marketing asset MISMATCH id=%s path=%s: %s — deleting the object and failing "
                     "the row", asset.get("id"), path, "; ".join(problems))
        bucket = settings.MARKETING_MEDIA_BUCKET
        try:
            await sb_exec_storage(lambda: self.sb.storage.from_(bucket).remove([path]))
        except Exception as e:
            raise MarketingRunError(
                f"asset {asset.get('id')} at {path} does not match ({'; '.join(problems)}) and could "
                f"not be deleted: {type(e).__name__}: {e}") from e
        await _exec(
            self.sb.table(ASSETS).update({"status": "failed", "updated_at": _now_iso()}).eq("id", asset.get("id")),
            op="verify_object.fail", asset_id=asset.get("id"),
        )
        raise MarketingAssetMismatch(
            f"asset {asset.get('id')} at {path} is not what was registered ({'; '.join(problems)}); "
            "object deleted, row failed")

    async def complete_asset(self, asset_id: str, *, claim: CallerClaim) -> Dict[str, Any]:
        """Flip `pending_upload` → `ready` ONLY after the object is verifiably in the bucket.
        The worker's word is not enough: a `ready` row whose object 404s would publish a
        broken post, and nothing downstream re-checks. Only the holder of the asset's RUN may
        complete it (the route carries no run id, so the asset's own run is the one checked)."""
        asset = _one(
            await _exec(
                self.sb.table(ASSETS).select("*").eq("id", asset_id).limit(1),
                op="complete_asset.select", asset_id=asset_id,
            )
        )
        if asset is None:
            raise MarketingAssetNotFound(f"asset {asset_id} not found")
        run = await self.get_run(str(asset.get("run_id")))
        if run is None:
            raise MarketingRunNotFound(f"asset {asset_id}: run {asset.get('run_id')} not found")
        problem = claim_problem(run, claim)
        if problem is not None:
            raise MarketingRunNotHeld(f"asset {asset_id}: run {run.get('id')} is not held by this caller: {problem}")
        if asset.get("status") == "ready":
            return asset
        if run.get("status") != "in_progress":
            raise MarketingRunNotHeld(
                f"asset {asset_id}: run {run.get('id')} is {run.get('status')!r}; assets complete "
                "only on an in_progress run")
        path = asset["storage_path"]
        stat = await self._object_stat(path)
        if stat is None:
            raise MarketingAssetMissingInStorage(
                f"asset {asset_id} at {path} is not in bucket "
                f"{settings.MARKETING_MEDIA_BUCKET}"
            )
        await self._verify_object(asset, stat)
        updated = _one(
            await _exec(
                self.sb.table(ASSETS)
                .update({"status": "ready", "updated_at": _now_iso()})
                .eq("id", asset_id),
                op="complete_asset.ready", asset_id=asset_id,
            )
        )
        if updated is None:
            raise MarketingAssetNotFound(f"asset {asset_id} vanished during complete")
        logger.info("marketing asset READY id=%s path=%s", asset_id, path)
        return updated

    async def get_asset(self, asset_id: str) -> Optional[Dict[str, Any]]:
        """One asset row by id (the publisher resolves a video post's verified MP4 by it)."""
        return _one(
            await _exec(self.sb.table(ASSETS).select("*").eq("id", asset_id).limit(1),
                        op="get_asset", asset_id=asset_id)
        )

    async def list_assets(self, run_id: str) -> List[Dict[str, Any]]:
        res = await _exec(self.sb.table(ASSETS).select("*").eq("run_id", run_id), op="list_assets", run_id=run_id)
        return list(getattr(res, "data", None) or [])

    async def _recorded_formats(self, run_id: str) -> Dict[str, set]:
        """{platform: {formats}} of the posts already recorded for `run_id` (any status) — what
        `create_posts`' one-post-per-platform rule is checked against. A failed read raises
        (`MarketingRunError`, retried by the worker), never reads as "nothing recorded"."""
        res = await _exec(self.sb.table(POSTS).select("platform,format").eq("run_id", run_id),
                          op="create_posts.recorded", run_id=run_id)
        out: Dict[str, set] = {}
        for row in getattr(res, "data", None) or []:
            if isinstance(row, dict) and row.get("platform"):
                out.setdefault(str(row["platform"]), set()).add(str(row.get("format")))
        return out

    # posts -----------------------------------------------------------------

    async def create_posts(
        self, run_id: str, specs: List[Dict[str, Any]], *, claim: CallerClaim
    ) -> List[Dict[str, Any]]:
        """One ledger row per (platform, format). Born `pending_review` unless
        MARKETING_AUTO_PUBLISH is on. Re-creating an existing pair returns the existing row
        untouched — a resumed run must never reset a post an admin already approved.

        The worker names the OUTLET (platform, format, asset ids) and nothing else. The caption
        and title come from the run's ACCEPTED script (`marketing_scripts.output.posts`), which
        passed every server-side compliance check (§12.5); the worker's `caption`, `title` and
        `metadata` are ignored. That is what makes MARKETING_AUTO_PUBLISH safe to turn on later:
        the least-trusted process in the engine can no longer choose the words that get posted.
        Posts that carry media are always born `pending_review` — the server cannot yet verify
        what a worker-rendered video says (Phase 7 adds that check).

        The worker does not choose how many posts one caption becomes either: the (platform,
        format) pair must be in POST_FORMATS_BY_PLATFORM, a media format must carry a READY asset
        of a matching kind (POST_MEDIA_KINDS), and only a media-less `text` post can be born
        `approved`. EVERY spec is validated before the first INSERT, so a deterministic refusal
        (409/422, never retried) leaves no partial ledger behind — a later spec that is invalid
        used to leave the earlier ones recorded, and publishable, under a run that then failed.
        A transient failure mid-loop can still leave a prefix; the re-send adopts those rows
        through the idempotency key, so that heals itself.

        Drop 1 (contract C7): when the accepted output froze `post_formats`, each spec's format must
        be its platform's frozen one; an `image` post carries exactly the run's verified post image
        (`metadata.image_asset_id` → a ready card whose image_role is the post image) and is born
        `pending_review` like any media post; an output with no frozen formats takes no image post.
        A `video` post is pinned the same way, to exactly the run's verified `metadata.video_asset_id`
        (without frozen formats its video posts must at least all name the same assets): the review
        bundle shows ONE video and one tap approves every video post.
        At most one PRIMARY post per (run, platform), in the request and against the ledger (a read
        before the INSERTs — not atomic with them, but the claim fence makes the holder the only writer
        and the frozen formats leave each platform one valid format anyway); Batch 3's frozen extras
        (below) are a platform's only other row.

        Drop 2 (contract D12): the post gate is dispatched on the SCRIPT's class (its frozen
        `template_id`): "A" → the judge gate; "C"/"F" (a Company Weekly template) → the class switch, the
        per-series switch (drop 2b), the template authorship and `news_templates.revalidate` (409
        `MarketingTemplateRefused` on a miss; 422 for the authorship);
        anything else → 422. A template post is never auto-approved. Every post's metadata records its
        `content_class`, `series`, `authorship`, `series_trail` and its `made_with_ai` flag.

        Batch 1 (2026-10-15), two notes that never gate anything: `first_comment` (the code-owned store line of
        the accepted output's store state, `post_copy.store_line`: "Download Caydex on the App Store." live since
        news-v26, "Search Caydex on the App Store." pre-order) on each post whose platform is in
        MARKETING_FIRST_COMMENT_PLATFORMS — read now — while that state is live or preorder; and `image_fallback` (the
        reason code) on each text post of a platform the output's `image_fallback` names. Batch 2
        (B2-METRICS-ATTRIBUTION) adds a third: `video_features` (`video_features_note`, the run's frozen
        features as a sorted list) on each VIDEO post — only when there are some.

        Batch 3 (2026-10-20, owner decision 2): ONE PRIMARY post per (run, platform) — the worker's specs,
        validated exactly as above against POST_FORMATS_BY_PLATFORM — PLUS the platform's frozen EXTRA posts
        (`frozen_extra_formats`: the accepted output's `extra_post_formats` / `video_posts`, written at write
        time; MARKETING_VIDEO_EXTRA_PLATFORMS is never read here). The server appends those ITSELF, after every
        spec passed and before the first INSERT: a Facebook / LinkedIn / Threads post of the run's one verified
        video (`metadata.video_asset_id`, key `<run_date>:<platform>:video`), always `pending_review`, its
        caption re-derived now (`post_copy.extra_video_caption` of the platform's accepted caption) and equal
        to the frozen one — and, for a template, re-checked (`news_templates.extra_video_problems`, told whether
        the run's video draws the day's picture: `_video_draws_picture`, B3-LIVE-1); its notes
        are the primary posts' plus `made_with_ai` of a video, the platform's first comment and the video
        features. A worker spec naming an extra pair is still a 422 (it is not in the primary map); an extra
        that does not hold — no verified video, a caption that does not re-derive, a failed re-check, a
        conflicting ledger row, extras that do not read back — is skipped with an ERROR (WARNING for a missing
        video) and never costs the day's other posts. The ledger's other-format check subtracts the frozen
        extra format, so a retry adopts both of a platform's rows. An output without the keys records exactly
        the posts it did, with the same reads.

        The spotlight lane (migration 210, 2026-11-15): a SPOTLIGHT run's keys are
        `<run_date>:spotlight:<platform>:<format>` (`idempotency_key_for`), so the two runs of one day never
        share a ledger row; a key that already holds ANOTHER run's post is refused (MarketingRequestInvalid),
        never adopted. A spotlight run posts only a TEMPLATE (class C/F — a class-A script there is a 422: the
        lane never writes a lesson), only while MARKETING_SPOTLIGHT_ENABLED is on — read now: a lane switched
        off after its day was built records nothing (409 MarketingTemplateRefused, the worker skips the day
        `template_refused`) — and through the SAME gates as the main lane: the class switch, the per-series
        kill switch MARKETING_NEWS_SERIES ∩ the shipped series, the authorship and `news_templates.revalidate`.
        A main run is unchanged.

        A REPLACEMENT run (migration 215, replacement 1 or 2): its keys carry `r<n>`
        (`<run_date>[:spotlight]:r<n>:<platform>:<format>`, `idempotency_key_for`), it posts only the replaceable series
        (Money Map: any other template is a 422 — the build never writes one) and only while MARKETING_REPLACE_ENABLED is
        on, read now (off → 409 MarketingTemplateRefused, the worker skips the run `template_refused`), then through every
        gate a template shares. Replacement 0 is unchanged.

        Per-post art (workstream C, owner decisions 2026-11-15) — never a gate: when a TEMPLATE output carries an
        `art` record, every post of the run gets the art note (`art_note`, `metadata[POST_METADATA_ART]`), and an
        image post's `made_with_ai` is True when the run's VERIFIED post image declared drawing the accepted art
        (`post_copy.made_with_ai(..., ai_art=)`: owner decision 2026-11-15, reversing 2026-10-09's "False on
        template image posts" for such a picture). The run's assets are read for that even when no spec names
        one. An output without `art` (the switch off) records exactly what it did, with the same reads."""
        run = await self.get_run(run_id)
        if run is None:
            raise MarketingRunNotFound(f"run {run_id} not found")
        if run.get("status") not in ("in_progress", "media_ready"):
            raise MarketingRunNotHeld(
                f"run {run_id} is {run.get('status')!r}; posts are recorded only for an in_progress "
                "or media_ready run"
            )
        problem = claim_problem(run, claim)
        if problem is not None:
            raise MarketingRunNotHeld(f"run {run_id} is not held by this caller: {problem}")
        run_date = date.fromisoformat(str(run["run_date"]))
        lane = _lane_of(run, op="create_posts")
        replacement = _replacement_of(run, op="create_posts")
        script = await self.get_script(run_id)
        output = (script or {}).get("output")
        if not script or script.get("status") != "accepted" or not isinstance(output, dict):
            raise MarketingScriptNotReady(
                f"run {run_id} has no accepted script (status={(script or {}).get('status')})"
            )
        # Every content class needs its OWN post gate, dispatched explicitly — never "not A → pass".
        # Drop 2 (contract D12): the class is the SCRIPT's — `selection.content_class_of` of its frozen
        # `template_id` (a lesson template → "A", a news series → "C"/"F") — and the output must say
        # the same (`output.content_class`; a writer package carries none, which reads as "A" only for
        # a lesson id). `marketing_runs.content_class` is a MIRROR nothing gates on: a mismatch is
        # logged, never obeyed. Anything else (an unknown or retired id, a NULL, a class the output
        # contradicts) is refused before any asset read or INSERT.
        template_id = script.get("template_id")
        klass = selection.content_class_of(template_id)
        stored_class = output.get("content_class") or ("A" if klass == "A" else None)
        if klass is None or stored_class != klass:
            shown_id = str(template_id)[:40]
            shown_class = None if stored_class is None else str(stored_class)[:20]
            logger.error("marketing create_posts REFUSED run_id=%s: the script's template %r gives content "
                         "class %r and its output says %r — no post gate; nothing recorded",
                         run_id, shown_id, klass, shown_class)
            raise MarketingRequestInvalid(
                f"run {run_id}: the script's template {shown_id!r} (class {klass!r}, output class "
                f"{shown_class!r}) has no post gate; nothing recorded")
        if run.get("content_class") != klass:
            logger.warning("marketing create_posts run_id=%s: the run mirrors content_class %r but its script "
                           "is class %r (template %r) — the script decides", run_id,
                           str(run.get("content_class"))[:20], klass, str(template_id)[:40])
        if lane == RUN_LANE_SPOTLIGHT:
            # The spotlight lane's own gates, before the class gates both lanes share (below). It never writes a
            # lesson (its chain ends in a skip), so a class-A script on it is a contract breach, never a post.
            if klass not in NEWS_CLASSES:
                logger.error("marketing create_posts REFUSED run_id=%s lane=%s: a class-%s script (template %r) on "
                             "the spotlight lane, which posts templates only — nothing recorded", run_id, lane,
                             klass, str(template_id)[:40])
                raise MarketingRequestInvalid(
                    f"run {run_id}: a class-{klass} script on the spotlight lane (templates only); nothing recorded")
            # The lane's master switch, read NOW like the class and series switches.
            if not selection.spotlight_on():
                logger.error("marketing create_posts TEMPLATE REFUSED run_id=%s lane=%s series=%s: "
                             "MARKETING_SPOTLIGHT_ENABLED is off — nothing recorded", run_id, lane,
                             str(template_id)[:40])
                raise MarketingTemplateRefused(
                    f"run {run_id}: the spotlight lane is switched off (MARKETING_SPOTLIGHT_ENABLED); nothing recorded")
        if replacement >= 1:
            # A REPLACEMENT run (migration 215): it only ever posts the replaceable series (Money Map) — anything else
            # is a contract breach, never a post — and only while MARKETING_REPLACE_ENABLED is on, read NOW: one
            # switched off after it started rendering records nothing (409, the worker skips the run
            # `template_refused`, and the owner gets one notice). Then the gates every template shares (below).
            if template_id not in REPLACEABLE_SERIES:
                logger.error("marketing create_posts REFUSED run_id=%s lane=%s replacement=%s: a %r script on a "
                             "replacement run, which posts %s only — nothing recorded", run_id, lane, replacement,
                             str(template_id)[:40], ",".join(REPLACEABLE_SERIES))
                raise MarketingRequestInvalid(
                    f"run {run_id}: a {str(template_id)[:40]!r} script on replacement {replacement} "
                    f"({', '.join(REPLACEABLE_SERIES)} only); nothing recorded")
            if not selection.replacement_on():
                logger.error("marketing create_posts TEMPLATE REFUSED run_id=%s lane=%s replacement=%s: "
                             "MARKETING_REPLACE_ENABLED is off — nothing recorded", run_id, lane, replacement)
                raise MarketingTemplateRefused(
                    f"run {run_id}: replacing is switched off (MARKETING_REPLACE_ENABLED); nothing recorded")
        authorship = post_copy.AUTHORSHIP_AI
        series = selection.LESSON
        if klass == "A":
            # The semantic judge (§12.5): `shadow` accepts drafts it flagged and `off` never asks it,
            # so a package it did not check in `enforce` mode never becomes a post — whatever
            # MARKETING_AUTO_PUBLISH or a reviewer later says. The writer records the mode IN the
            # package (`output.judge.mode`; absent means off).
            if output.get("authorship") not in (None, post_copy.AUTHORSHIP_AI):
                logger.error("marketing create_posts REFUSED run_id=%s: a lesson script whose output claims "
                             "authorship %r — nothing recorded", run_id, str(output.get("authorship"))[:20])
                raise MarketingRequestInvalid(
                    f"run {run_id}: a lesson script's output claims authorship "
                    f"{str(output.get('authorship'))[:20]!r}; nothing recorded")
            judge = output.get("judge") if isinstance(output.get("judge"), dict) else {}
            if judge.get("mode") != "enforce":
                raise MarketingJudgeNotEnforced(
                    f"run {run_id}: the accepted script was judged in mode {judge.get('mode') or 'off'!r}, "
                    "not 'enforce' — no post is recorded (set MARKETING_JUDGE_MODE=enforce on the web)")
        elif klass in NEWS_CLASSES:
            # A Company Weekly TEMPLATE (drop 2): never judged — composed by code from an as-filed record.
            # Its gate is the switch, the authorship and a full re-check: `news_templates.revalidate`
            # re-composes the stored output from the stored fact sheet on this run date and compares every
            # public field, then re-runs every template rule (placement, Congress names, the verb table,
            # banned words, the disclaimer, the footer). A template the current code would not write is
            # never recorded (409, the worker skips the day `template_refused`).
            enabled = parse_content_classes(settings.MARKETING_CONTENT_CLASSES)
            if klass not in enabled:
                logger.error("marketing create_posts TEMPLATE REFUSED run_id=%s series=%s: class %s is not in "
                             "MARKETING_CONTENT_CLASSES (%s) — nothing recorded", run_id, str(template_id)[:40],
                             klass, ",".join(sorted(enabled)))
                raise MarketingTemplateRefused(
                    f"run {run_id}: content class {klass} is switched off (MARKETING_CONTENT_CLASSES); "
                    "nothing recorded")
            # news-v23 phase 3 (2026-11-20): a theme post of FILINGS (the insider scorecard, Congress —
            # `company_news_rules.THEME_ANGLE_CLASSES`) states class-C facts under the class-F series: class C must be
            # on NOW too (read like the class switch above). An unreadable fact sheet is refused by the re-check below.
            try:
                needed = news_rules.record_content_classes(news_rules.record_from_fact_sheet(script.get("fact_sheet")))
            except ValueError:
                needed = frozenset()
            if not needed <= enabled:
                logger.error("marketing create_posts TEMPLATE REFUSED run_id=%s series=%s: its facts need class(es) "
                             "%s and MARKETING_CONTENT_CLASSES is %s — nothing recorded", run_id,
                             str(template_id)[:40], ",".join(sorted(needed - enabled)), ",".join(sorted(enabled)))
                raise MarketingTemplateRefused(
                    f"run {run_id}: its facts need content class(es) {','.join(sorted(needed - enabled))}, switched "
                    "off (MARKETING_CONTENT_CLASSES); nothing recorded")
            # The per-series switch (drop 2b), read NOW like the class switch: the series must still be
            # listed in MARKETING_NEWS_SERIES AND shipped (`selection.parse_news_series` is that
            # intersection). A series switched off after its day was built — or one this deploy no longer
            # ships — is never recorded (409, the worker skips the day `template_refused`).
            series_on = selection.parse_news_series(settings.MARKETING_NEWS_SERIES)
            if template_id not in series_on:
                logger.error("marketing create_posts TEMPLATE REFUSED run_id=%s series=%s: the series is not "
                             "on (MARKETING_NEWS_SERIES ∩ shipped = %s) — nothing recorded", run_id,
                             str(template_id)[:40], ",".join(sorted(series_on)) or "none")
                raise MarketingTemplateRefused(
                    f"run {run_id}: series {str(template_id)[:40]} is switched off (MARKETING_NEWS_SERIES) "
                    "or not shipped; nothing recorded")
            if output.get("authorship") != TEMPLATE_AUTHORSHIP:
                logger.error("marketing create_posts REFUSED run_id=%s: a class-%s script whose output's "
                             "authorship is %r — nothing recorded", run_id, klass,
                             str(output.get("authorship"))[:20])
                raise MarketingRequestInvalid(
                    f"run {run_id}: a class-{klass} script must carry template authorship "
                    f"(got {str(output.get('authorship'))[:20]!r}); nothing recorded")
            if output.get("series") != template_id:
                codes = ["series_mismatch"]
            else:
                codes = sorted({str(v.get("code")) for v in news_templates.revalidate(
                    output, fact_sheet=script.get("fact_sheet"), run_date=run_date)})
            if codes:
                logger.error("create_posts TEMPLATE REFUSED run_id=%s series=%s codes=%s — nothing recorded",
                             run_id, str(template_id)[:40], codes)
                raise MarketingTemplateRefused(
                    f"run {run_id}: the {str(template_id)[:40]} template failed its re-check ({', '.join(codes)[:200]}); "
                    "nothing recorded")
            authorship = TEMPLATE_AUTHORSHIP
            series = str(template_id)
        else:   # unreachable: content_class_of answers "A", a NEWS_CLASSES value or None (refused above)
            logger.error("marketing create_posts REFUSED run_id=%s: content class %r has no post gate — "
                         "nothing recorded", run_id, klass)
            raise MarketingRequestInvalid(f"run {run_id}: content class {klass!r} has no post gate; nothing recorded")
        series_trail = _series_trail(script)
        copy_by_platform = output.get("posts") if isinstance(output.get("posts"), dict) else {}
        # Drop 1 (contract C7): the formats frozen into the accepted output at write time. None = a
        # script accepted before image posts existed: validated exactly as before, and never an
        # image post. Present but unreadable (a hand-edited row) = nothing is recorded.
        try:
            formats = frozen_post_formats(output)
        except ValueError as e:
            logger.error("marketing create_posts REFUSED run_id=%s: the accepted script's post_formats "
                         "do not read back (%s) — nothing recorded", run_id, e)
            raise MarketingRequestInvalid(
                f"run {run_id}: the accepted script's post_formats do not read back ({e}); nothing recorded"
            ) from e
        # Batch 3: the EXTRA posts frozen at write time ({} for an output without them — every output before
        # Batch 3, or with the switch empty). Extras that do not read back cost the extras only.
        try:
            extras = frozen_extra_formats(output, formats)
        except ValueError as e:
            logger.error("marketing create_posts run_id=%s: the accepted script's extra formats do not read back "
                         "(%s) — no extra video post (the day's other posts are recorded)", run_id, e)
            extras = {}
        # Per-post art (workstream C): the run's art record — a TEMPLATE output's only (the build never gives a
        # lesson one; a lesson row carrying one is a hand edit, ignored loudly). None on every day the switch was
        # off: the reads and the rows below are then exactly what they were.
        art_record = output.get("art") if klass in NEWS_CLASSES else None
        if klass == "A" and output.get("art") is not None:
            logger.error("marketing create_posts run_id=%s: a LESSON output carries an art record — ignored (a lesson "
                         "never draws art; no art note, no AI-art flag)", run_id)
        wants_assets = any(spec.get("asset_ids") for spec in specs)
        wants_image = any(spec.get("format") == "image" for spec in specs)
        wants_video = any(spec.get("format") == "video" for spec in specs)
        asset_rows = (await self.list_assets(run_id)
                      if (wants_assets or wants_image or (wants_video and formats is not None) or extras
                          or art_record is not None) else [])
        assets = {a.get("id"): a for a in asset_rows}
        ready_rows = [a for a in asset_rows if a.get("status") == "ready"]
        # The ONE image every image post of the run carries: the run's verified post-image pointer
        # (`metadata.image_asset_id` → a ready card of this run whose image_role is the post image,
        # whose drawn text `_check_post_image_text` checked at registration).
        image_id = (self._verified_pointer(run, ready_rows, "image_asset_id", "card", role=IMAGE_ROLE_POST)
                    if wants_image and formats is not None else None)
        # The ONE video every video post of the run carries, pinned the same way: the run's verified
        # `metadata.video_asset_id` (a ready video of this run, whose on-screen text and voice
        # `_check_onscreen_text` checked). The review bundle shows the owner ONE video for all the
        # video posts and one "Approve all" decides them — the server cannot read pixels, so a second
        # ready video on another post would be approved unseen. A script accepted before drop 1 (no
        # frozen formats) is not pinned to the pointer, but its video posts must still agree. The frozen
        # EXTRA posts (Batch 3) carry the same one video.
        video_id = (self._verified_pointer(run, ready_rows, "video_asset_id", "video")
                    if (wants_video or extras) and formats is not None else None)
        # What the run's VERIFIED picture and video say they drew (their registration checked each declaration
        # against the accepted art): the picture's decides the image posts' AI flag (owner decision 2026-11-15:
        # `made_with_ai` True on a template image post whose picture drew the art), both feed the art note.
        drew_picture = drew_cover = False
        if art_record is not None:
            accepted_art = (post_art.drawable_art(output) or {}).get("sha256")
            art_image = image_id if image_id is not None else self._verified_pointer(
                run, ready_rows, "image_asset_id", "card", role=IMAGE_ROLE_POST)
            art_video = video_id if video_id is not None else self._verified_pointer(
                run, ready_rows, "video_asset_id", "video")

            def _declared(asset_id: Optional[str], key: str) -> Any:
                md = (assets.get(asset_id) or {}).get("metadata") if asset_id is not None else None
                return md.get(key) if isinstance(md, dict) else None

            drew_picture = accepted_art is not None and _declared(art_image, ASSET_METADATA_ART_SHA) == accepted_art
            drew_cover = (accepted_art is not None
                          and _declared(art_video, ASSET_METADATA_OPENING_ART_SHA) == accepted_art)
        video_lists: set = set()
        # At most ONE post per (run, platform): the ledger's UNIQUE is (run, platform, format), so
        # a platform already recorded in another format would otherwise take a second post.
        recorded = await self._recorded_formats(run_id)

        # ── validate EVERYTHING first ──────────────────────────────────────────
        bad_pairs: List[str] = []
        no_copy: List[str] = []
        not_ready: List[str] = []
        bad_media: List[str] = []
        seen: Dict[Tuple[str, str], Tuple[str, ...]] = {}
        ai_flags: Dict[Tuple[str, str], bool] = {}
        formats_named: Dict[str, set] = {}
        planned: List[Tuple[str, str, Dict[str, Any], List[str]]] = []
        for spec in specs:
            platform, fmt = spec["platform"], spec["format"]
            allowed = POST_FORMATS_BY_PLATFORM.get(platform, ())
            copy = copy_by_platform.get(platform)
            has_copy = isinstance(copy, dict) and bool(copy.get("caption"))
            if fmt not in allowed:
                bad_pairs.append(f"{platform}/{fmt} (allowed: {', '.join(allowed) or 'none'})")
            elif formats is not None and (platform in formats or has_copy) and formats.get(platform) != fmt:
                # (An outlet the script dropped has neither copy nor a frozen format: that stays the
                # `no_copy` refusal below, exactly as before.)
                bad_pairs.append(f"{platform}/{fmt} (this run's format for {platform} is "
                                 f"{formats.get(platform) or 'none'})")
            elif formats is None and fmt == "image":
                bad_pairs.append(f"{platform}/{fmt} (the accepted script froze no post formats; an "
                                 "image post needs them)")
            if not has_copy:
                no_copy.append(platform)
            if fmt in allowed:
                # The post's platform "made with AI" flag (drop 2): an AI-written lesson always; a
                # template only as a narrated video. Decided here, before any INSERT, so a format no
                # template post takes is a refusal of the whole request — never a guessed flag.
                try:
                    # `ai_art`: the run's verified picture drew the accepted per-post art (an image post only)
                    ai_flags[(platform, fmt)] = post_copy.made_with_ai(authorship, fmt, ai_art=drew_picture)
                except ValueError as e:
                    bad_pairs.append(f"{platform}/{fmt} ({e})")
            asset_ids = list(dict.fromkeys(spec.get("asset_ids") or []))
            previous = seen.setdefault((platform, fmt), tuple(asset_ids))
            if previous != tuple(asset_ids):
                bad_media.append(f"{platform}/{fmt} named twice with different assets")
            formats_named.setdefault(platform, set()).add(fmt)
            # A platform's frozen EXTRA format (Batch 3) is its second post of the run, never "another format".
            extra_fmt = {extras[platform]["format"]} if platform in extras else set()
            other = sorted(recorded.get(platform, set()) - {fmt} - extra_fmt)
            if other:
                bad_media.append(f"{platform}/{fmt}: this run already recorded {platform} as {other}")
            if fmt == "image" and formats is not None:
                if image_id is None:
                    bad_media.append(f"{platform}/image: the run has no verified post image")
                elif asset_ids != [image_id]:
                    bad_media.append(f"{platform}/image must carry exactly the run's post image ({image_id})")
            if fmt == "video" and formats is not None:
                if video_id is None:
                    bad_media.append(f"{platform}/video: the run has no verified video")
                elif asset_ids != [video_id]:
                    bad_media.append(f"{platform}/video must carry exactly the run's video ({video_id})")
            elif fmt == "video":
                video_lists.add(tuple(asset_ids))
            kinds = POST_MEDIA_KINDS.get(fmt, ())
            matching = 0
            for aid in asset_ids:
                asset = assets.get(aid)
                if asset is None or asset.get("status") != "ready":
                    not_ready.append(aid)
                elif asset.get("kind") not in kinds:
                    bad_media.append(f"{platform}/{fmt} cannot carry a {asset.get('kind')!r} asset ({aid})")
                else:
                    matching += 1
            if fmt in MEDIA_REQUIRED_FORMATS and not matching and not any(a in not_ready for a in asset_ids):
                bad_media.append(f"{platform}/{fmt} carries no ready {'/'.join(kinds)} asset")
            if isinstance(copy, dict):
                planned.append((platform, fmt, copy, asset_ids))
        for platform, named in formats_named.items():
            if len(named) > 1:
                bad_media.append(f"{platform} named in {len(named)} formats {sorted(named)} (one post per platform)")
        if len(video_lists) > 1:
            bad_media.append(f"the video posts name {len(video_lists)} different asset lists "
                             "(every video post of a run carries the same video)")
        if bad_pairs:
            raise MarketingRequestInvalid(
                f"run {run_id}: the server records no post for {sorted(set(bad_pairs))}"
            )
        if no_copy:
            raise MarketingScriptNotReady(
                f"run {run_id}: the accepted script carries no copy for {sorted(set(no_copy))}"
            )
        if not_ready:
            raise MarketingAssetMissingInStorage(
                f"run {run_id}: asset(s) {sorted(set(not_ready))} are not ready assets of this run"
            )
        if bad_media:
            raise MarketingRequestInvalid(f"run {run_id}: {sorted(set(bad_media))}")

        # ── Batch 3: the frozen EXTRA posts, appended by the server — every spec above already passed ──
        # Each is checked again NOW (its caption re-derived, a template's re-run, the run's verified video,
        # the ledger) and SKIPPED, logged, when one does not hold: an extra never costs the day's other posts.
        extra_planned: List[Tuple[str, str, Dict[str, Any], List[str]]] = []
        for platform in EXTRA_VIDEO_PLATFORMS:
            frozen = extras.get(platform)
            if frozen is None:
                continue
            try:
                caption, why, level = self._extra_post_caption(
                    platform, frozen, run_date=run_date, klass=klass, authorship=authorship, output=output,
                    script=script, formats=formats or {}, copy_by_platform=copy_by_platform, video_id=video_id,
                    recorded=recorded, video_asset=assets.get(video_id) if video_id is not None else None)
                if caption is not None:
                    ai_flags[(platform, frozen["format"])] = post_copy.made_with_ai(authorship, frozen["format"])
            except Exception as e:  # noqa: BLE001 — an extra post never costs the day's other posts
                logger.error("marketing create_posts run_id=%s: the extra %s video post could not be checked "
                             "(%s: %s) — SKIPPED (the day's other posts are recorded)", run_id, platform,
                             type(e).__name__, e, exc_info=True)
                continue
            if caption is None:
                logger.log(level, "marketing create_posts run_id=%s: the extra %s video post is SKIPPED — %s (the "
                           "day's other posts are recorded)", run_id, platform, why)
                continue
            extra_planned.append((platform, frozen["format"], {"title": None, "caption": caption}, [video_id]))
        extra_pairs = {(p, f) for p, f, _copy, _ids in extra_planned}

        # A dry-run RUN never auto-approves, whatever the web process's switch says: the
        # worker's rehearsal must not become a real post because a different service flipped
        # MARKETING_AUTO_PUBLISH. The flag rides on every row so the publisher sees it too.
        run_dry = bool(run.get("dry_run"))
        auto = settings.MARKETING_AUTO_PUBLISH and not run_dry
        # Batch 1 (2026-10-15): two notes per post, decided HERE from the accepted output and the switch
        # read now — never from the worker — and read by the review message and the weekly digest:
        # * `first_comment` — the code-owned App Store store line, on each post whose platform is in
        #   MARKETING_FIRST_COMMENT_PLATFORMS, only while the output's store state (the one its captions
        #   were worded with) says the app is on the store, live or preorder (`post_copy.store_line`: news-v26,
        #   owner 2026-12-03 — "Download Caydex on the App Store." live, "Search Caydex on the App Store."
        #   pre-order). Decided from the state, never copied from a caption: a script accepted before news-v26 (its
        #   stored YouTube description still says "Search …", and is posted as accepted) gets the live line too —
        #   both are true while the app is live. The Upload-Post outlet sends exactly this text as the platform's
        #   automatic first comment (`outlet_upload_post.FIRST_COMMENT_TEXTS`, which also keeps sending the "Search
        #   …" comment a post created before the deploy carries).
        # * `image_fallback` — on each TEXT post of a platform the output says should have posted the
        #   day's picture but froze as text: the reason code (schemas.IMAGE_FALLBACK_REASONS).
        comment = post_copy.store_line(output.get("store_state"))
        comment_platforms = parse_first_comment_platforms(settings.MARKETING_FIRST_COMMENT_PLATFORMS)
        if comment is None and comment_platforms:
            logger.info("marketing create_posts run_id=%s: no first comment for %s — the accepted output's store "
                        "state is %r (the store line rides only while the app is on the store)", run_id,
                        ",".join(sorted(comment_platforms)), str(output.get("store_state"))[:20])
        fallback = image_fallback_of(output, run_id=run_id)
        # Batch 2 (B2-METRICS-ATTRIBUTION): a third note, on each VIDEO post — the run's frozen video features,
        # so the measure step and the digest can tell a first-seconds video from an older one (never a gate).
        video_note = video_features_note(output, template=klass in NEWS_CLASSES, run_id=run_id,
                                         video_asset=assets.get(video_id) if video_id is not None else None)
        written_by = written_by_note(output)
        test_note = post_tests.arm_note(output, settings.MARKETING_POST_TEST)     # which arm of the running test
        # Per-post art (workstream C): the art note on EVERY post of the run, only when the output carries an art
        # record (switch off: no key, byte-identical rows) — what the record says and what was drawn.
        art_stamp = (json.dumps(art_note(output, picture=drew_picture, cover=drew_cover, run_id=run_id))
                     if art_record is not None else None)
        out: List[Dict[str, Any]] = []
        for platform, fmt, copy, asset_ids in [*planned, *extra_planned]:
            # Only a media-less TEXT post of a class-A (judged) script is born approved: the server
            # has verified every word of it, and the format map allows `text` only on text-native
            # outlets. A template post (C/F) is NEVER auto-approved — a human approves every one; so
            # is every EXTRA post (Batch 3): its video is reviewed with the day's other video posts.
            initial = ("approved" if (auto and fmt == "text" and not asset_ids and klass == "A"
                                      and (platform, fmt) not in extra_pairs)
                       else "pending_review")
            key = idempotency_key_for(run_date, platform, fmt, lane=lane, replacement=replacement)
            metadata: Dict[str, Any] = {
                "dry_run": run_dry,
                "generation_id": script.get("generation_id"),
                "source_ref": script.get("source_ref"),
                "template_id": script.get("template_id"),
                # Drop 2: what the post is (the script decides) and the platform AI flag it
                # carries (`post_copy.made_with_ai`; the X outlet ANDs it with its setting).
                "content_class": klass,
                "series": series,
                "authorship": authorship,
                "series_trail": [dict(step) for step in series_trail],   # flat str entries
                "made_with_ai": ai_flags[(platform, fmt)],
            }
            if comment is not None and platform in comment_platforms:
                metadata[POST_METADATA_FIRST_COMMENT] = comment
            if fallback is not None and fmt == "text" and platform in fallback[1]:
                metadata[POST_METADATA_IMAGE_FALLBACK] = fallback[0]
            if video_note is not None and fmt == "video":
                metadata[POST_METADATA_VIDEO_FEATURES] = list(video_note)
            if test_note is not None and fmt == "video":
                metadata[POST_METADATA_TEST] = dict(test_note)
            if written_by is not None:
                metadata[POST_METADATA_WRITTEN_BY] = dict(written_by)
            if art_stamp is not None:
                metadata[POST_METADATA_ART] = json.loads(art_stamp)      # one fresh copy per post
            row = {
                "run_id": run_id,
                "platform": platform,
                "format": fmt,
                "status": initial,
                "title": copy.get("title"),
                "caption": copy["caption"],
                "asset_ids": asset_ids,
                "idempotency_key": key,
                "metadata": metadata,
                "approved_at": _now_iso() if initial == "approved" else None,
                "approved_by": "auto" if initial == "approved" else None,
                "updated_at": _now_iso(),
            }
            try:
                created = _one(await _exec(self.sb.table(POSTS).insert(row), op="create_posts.insert", key=key))
            except Exception as e:
                if not is_unique_violation(e):
                    raise
                created = _one(
                    await _exec(
                        self.sb.table(POSTS).select("*").eq("idempotency_key", key).limit(1),
                        op="create_posts.select", key=key,
                    )
                )
            if created is None:
                raise MarketingRunError(f"create_posts: no row for {key}")
            if str(created.get("run_id")) != str(run_id):
                # No cross-run adoption: keys are per (day, lane, replacement), so another run's post on this key is
                # a hand edit or a bug — handing it back would record (and let the review bot offer) the other's post.
                logger.error("marketing create_posts REFUSED run_id=%s lane=%s: key %s already holds post %s of run "
                             "%s — not adopted", run_id, lane, key, created.get("id"), created.get("run_id"))
                raise MarketingRequestInvalid(
                    f"run {run_id}: post key {key} already belongs to another run; not adopted")
            out.append(created)
        # What the recorded rows carry (an adopted existing row keeps its own notes, whatever this call
        # would have stamped).
        notes = [(r.get("platform"), r["metadata"]) for r in out if isinstance(r.get("metadata"), dict)]
        logger.info(
            "marketing posts recorded run_id=%s lane=%s n=%d auto_publish=%s class=%s series=%s authorship=%s "
            "first_comment=%s image_fallback=%s video_features=%s extras=%s art=%s",
            run_id, lane, len(out), auto, klass, series, authorship,
            ",".join(str(p) for p, m in notes if m.get(POST_METADATA_FIRST_COMMENT)) or "-",
            ",".join(f"{p}:{m[POST_METADATA_IMAGE_FALLBACK]}" for p, m in notes
                     if m.get(POST_METADATA_IMAGE_FALLBACK)) or "-",
            ",".join(sorted({str(p) for p, m in notes if m.get(POST_METADATA_VIDEO_FEATURES)})) or "-",
            ",".join(p for p, _f, _copy, _ids in extra_planned) or "-",
            "-" if art_record is None else (
                f"{(str(art_record.get('status'))[:20] if isinstance(art_record, Mapping) else 'unreadable')}"
                f" picture={drew_picture} cover={drew_cover}"),
        )
        return out

    @staticmethod
    def _extra_post_caption(platform: str, frozen: Dict[str, Any], *, run_date: date, klass: str, authorship: str,
                            output: Dict[str, Any], script: Dict[str, Any], formats: Dict[str, str],
                            copy_by_platform: Dict[str, Any], video_id: Optional[str],
                            recorded: Dict[str, set], video_asset: Optional[Dict[str, Any]] = None
                            ) -> Tuple[Optional[str], str, int]:
        """(caption, "", 0) when `platform`'s frozen EXTRA post (Batch 3, `frozen_extra_formats`) may be recorded
        now; else (None, why, the log level). Checked in this order: the platform's accepted copy exists; its
        caption re-derives as the video caption (`post_copy.extra_video_caption`) and equals the frozen one; a
        Threads caption fits THREADS_VIDEO_CAPTION_MAX_BYTES UTF-8 bytes; the run has its one verified video
        (WARNING when not: a request reaches here without it only when it names no video post); a template's
        video caption passes `news_templates.extra_video_problems` against the script's stored fact sheet, told
        whether that video draws the day's picture (`_video_draws_picture`, B3-LIVE-1: a Form 4 roundup's
        caption speaks of the picture's rows — without the picture in the video that is `picture_caption`,
        WARNING: the worker kept the text card, a designed degradation); and the ledger holds no other row of
        the platform than its primary and extra formats (a hand-made conflicting row). ERROR for every other
        miss. Never names caption text."""
        primary = copy_by_platform.get(platform)
        accepted = primary.get("caption") if isinstance(primary, dict) else None
        if not isinstance(accepted, str) or not accepted:
            return None, "the accepted script carries no copy for the platform", logging.ERROR
        try:
            derived = post_copy.extra_video_caption(platform, accepted, run_date, authorship)
        except ValueError as e:
            return None, f"its accepted caption does not re-derive as a video caption ({str(e)[:200]})", logging.ERROR
        if derived != frozen["caption"]:
            return None, "the frozen video caption is not the one its accepted caption re-derives", logging.ERROR
        if platform == "threads" and len(derived.encode("utf-8")) > THREADS_VIDEO_CAPTION_MAX_BYTES:
            why = f"the Threads video caption is over {THREADS_VIDEO_CAPTION_MAX_BYTES} UTF-8 bytes"
            return None, why, logging.ERROR
        if video_id is None:
            return None, "the run has no verified video", logging.WARNING
        if klass in NEWS_CLASSES:
            problems = news_templates.extra_video_problems(
                output, fact_sheet=script.get("fact_sheet"), run_date=run_date, platform=platform, caption=derived,
                video_draws_picture=_video_draws_picture(output, video_asset))
            if problems:
                codes = sorted({str(p.get("code"))[:40] for p in problems if isinstance(p, dict)})
                if codes == ["picture_caption"]:
                    return None, ("the template's caption speaks of the picture's rows, and the run's video does "
                                  "not draw the picture (no data card)"), logging.WARNING
                return None, f"the template's video caption fails its re-check (codes {codes})", logging.ERROR
        conflicting = sorted(recorded.get(platform, set()) - {frozen["format"], formats.get(platform)})
        if conflicting:
            return None, f"this run already recorded {platform} as {conflicting}", logging.ERROR
        return derived, "", 0

    async def list_posts(
        self, status: str, *, limit: int = 50, platforms: Optional[List[str]] = None,
        live_only: bool = False,
    ) -> List[Dict[str, Any]]:
        """Oldest first. `platforms` and `live_only` filter IN the query, before the LIMIT: the
        publisher used to fetch the 100 oldest rows and filter them afterwards, so 100 approved rows
        it could never send (a platform with no adapter, a rehearsal) starved every sendable post
        behind them. `live_only` keeps rows whose `metadata.dry_run` is exactly false (`create_posts`
        writes it on every row; a row without it is treated as a rehearsal — never sent)."""
        query = self.sb.table(POSTS).select("*").eq("status", status)
        if platforms is not None:
            if not platforms:
                return []
            query = query.in_("platform", list(platforms))
        if live_only:
            query = query.eq("metadata->>dry_run", "false")
        res = await _exec(query.order("created_at").limit(limit), op="list_posts", status=status)
        return list(getattr(res, "data", None) or [])

    async def get_post(self, post_id: str) -> Optional[Dict[str, Any]]:
        return _one(
            await _exec(self.sb.table(POSTS).select("*").eq("id", post_id).limit(1),
                        op="get_post", post_id=post_id)
        )

    async def review_post(self, post_id: str, decision: str, *, reviewed_by: str) -> Tuple[str, Optional[Dict[str, Any]]]:
        """A human's verdict on a `pending_review` post: `approve` → `approved` (approved_at /
        approved_by), `reject` → `rejected`. ONE conditional UPDATE on `status = pending_review`,
        so a double tap, a second reviewer or a race with anything else that moves the row can
        never flip a decided post (the publisher's writes are the fenced `transition_post`).

        Returns (outcome, row): `approved` / `rejected` when this call decided it,
        `already_<status>` when the post was no longer pending, `not_found` when it does not exist.
        The verdict is also kept in `metadata.review` ({decision, by, at})."""
        if decision not in ("approve", "reject"):
            raise ValueError(f"unknown review decision {decision!r}")
        current = await self.get_post(post_id)
        if current is None:
            return "not_found", None
        if current.get("status") != "pending_review":
            return f"already_{current.get('status')}", current
        now = _now_iso()
        status = "approved" if decision == "approve" else "rejected"
        meta = dict(current.get("metadata") or {}) if isinstance(current.get("metadata"), dict) else {}
        meta["review"] = {"decision": status, "by": reviewed_by, "at": now}
        patch: Dict[str, Any] = {"status": status, "metadata": meta, "updated_at": now}
        if status == "approved":
            patch.update({"approved_at": now, "approved_by": reviewed_by})
        updated = _one(
            await _exec(
                self.sb.table(POSTS).update(patch).eq("id", post_id).eq("status", "pending_review"),
                op="review_post", post_id=post_id,
            )
        )
        if updated is None:   # decided by someone else between the read and this write
            again = await self.get_post(post_id)
            return (f"already_{(again or {}).get('status')}" if again else "not_found"), again
        logger.info("marketing post %s post_id=%s platform=%s by=%s", status.upper(), post_id,
                    updated.get("platform"), reviewed_by)
        return status, updated

    async def bundle_posts(self, bundle_id: str) -> List[Dict[str, Any]]:
        """Every post stamped with review bundle `bundle_id` (`metadata->review_bundle->>id`, the
        filter IN the query), any status, oldest first — only rows whose stamp reads back
        (`review_bundle_of`). A bundle id that is not a canonical uuid raises ValueError before any
        read; a failed read raises MarketingRunError (never "no such bundle")."""
        bid = _canonical_uuid(bundle_id)
        if bid is None or bid != bundle_id:
            raise ValueError(f"bundle id {str(bundle_id)[:60]!r} is not a canonical uuid")
        res = await _exec(
            self.sb.table(POSTS).select("*").eq("metadata->review_bundle->>id", bid)
            .order("created_at").limit(_BUNDLE_READ_LIMIT),
            op="bundle_posts", bundle_id=bid,
        )
        return [r for r in (getattr(res, "data", None) or [])
                if isinstance(r, dict) and (review_bundle_of(r) or {}).get("id") == bid]

    async def _posts_by_id(self, ids: List[str], *, op: str, bundle_id: str) -> Dict[str, Dict[str, Any]]:
        if not ids:
            return {}
        res = await _exec(self.sb.table(POSTS).select("*").in_("id", list(ids)).limit(_BUNDLE_READ_LIMIT),
                          op=op, bundle_id=bundle_id)
        return {(_canonical_uuid(r.get("id")) or str(r.get("id"))): r
                for r in (getattr(res, "data", None) or []) if isinstance(r, dict)}

    @staticmethod
    def _bundle_member_outcome(row: Optional[Dict[str, Any]], bundle_id: str) -> str:
        """Why a member was NOT decided by this bundle's tap: `not_found`; `moved` (still pending but it
        carries no stamp or another bundle's — it was, or will be, offered in a newer message);
        `already_<status>`; `changed` (pending, this bundle's, but its text is no longer what was shown)."""
        if row is None:
            return "not_found"
        if row.get("status") != "pending_review":
            return f"already_{row.get('status')}"
        if (review_bundle_of(row) or {}).get("id") != bundle_id:
            return "moved"
        return "changed"

    async def review_bundle(self, bundle_id: str, decision: str, *,
                            reviewed_by: str) -> Tuple[str, List[Dict[str, Any]]]:
        """The owner's ONE verdict on a review bundle (the review bot's ✅ Approve all / ❌ Reject all):
        `approve` → `approved` (approved_at / approved_by), `reject` → `rejected`, for every member
        that is still `pending_review`, still carries THIS bundle's stamp and, when the members are
        read, still shows the text the owner was shown (its `caption_sha`).

        A member whose text CHANGED since it was shown (only a hand edit in Studio can do that: caption
        and title are not in `_POST_WRITABLE`) is not decided, and its review stamps are cleared
        (`_release_changed_member`) so the next sweep offers its new text as a new bundle — the tap's
        keyboard is gone, so without that it could never be approved and would expire unseen. Best
        effort: a release that does not land is logged and reported (`reoffered` False).
        Residual, accepted: the text is compared at READ time only. An edit landing between that read
        and the UPDATE below is decided unseen; an `updated_at` fence would not catch it either (a
        Studio edit does not bump `updated_at`, and `marketing_posts` must never get a trigger).

        The decision is ONE conditional UPDATE — `id IN (those members) AND status = pending_review AND
        metadata->review_bundle->>id = <bundle id>` — so a member decided meanwhile (its own ✂ drop, a
        per-post button), re-sent in a newer bundle, or expired, is never flipped, and a replayed tap
        decides nothing. That UPDATE writes columns only: PostgREST cannot MERGE a different metadata
        document into each row of one statement, and replacing it would drop each row's own
        `dry_run` / `review_bundle` / review stamps. The `metadata.review` record ({decision, by, at,
        bundle_id}) is then merged into each decided row by the fenced `transition_post` — best effort:
        a member the publisher claimed in between keeps its decision without the record (logged).

        Returns (outcome, results). outcome: `decided` (this call decided at least one member),
        `nothing` (no member was left to decide), `not_found` (no post carries the bundle). results:
        one per member, in the bundle's own order — {post_id, platform, format, outcome, row, reoffered}
        with outcome `approved` / `rejected` / `already_<status>` / `moved` / `changed` / `not_found`;
        `reoffered` is True only for a `changed` member whose review stamps were cleared.
        A failed read or UPDATE raises MarketingRunError (nothing was decided by a failed UPDATE)."""
        if decision not in ("approve", "reject"):
            raise ValueError(f"unknown review decision {decision!r}")
        carriers = await self.bundle_posts(bundle_id)
        bid = bundle_id
        if not carriers:
            return "not_found", []
        by_id = {(_canonical_uuid(r.get("id")) or str(r.get("id"))): r for r in carriers}
        order: List[str] = []
        for row in carriers:
            for pid in (review_bundle_of(row) or {}).get("members", []):
                if pid not in order:
                    order.append(pid)
        order += [pid for pid in by_id if pid not in order]
        others = await self._posts_by_id([pid for pid in order if pid not in by_id],
                                         op="review_bundle.members", bundle_id=bid)

        eligible: List[str] = []
        for pid in order:
            row = by_id.get(pid)
            if row is None or row.get("status") != "pending_review":
                continue
            if review_caption_sha(row) != (review_bundle_of(row) or {}).get("caption_sha"):
                logger.warning("marketing bundle %s: post_id=%s platform=%s changed since it was shown "
                               "(caption_sha differs) — not decided", bid, pid, row.get("platform"))
                continue
            eligible.append(pid)

        status = "approved" if decision == "approve" else "rejected"
        now = _now_iso()
        decided: Dict[str, Dict[str, Any]] = {}
        if eligible:
            patch: Dict[str, Any] = {"status": status, "updated_at": now}
            if status == "approved":
                patch.update({"approved_at": now, "approved_by": reviewed_by})
            res = await _exec(
                self.sb.table(POSTS).update(patch).in_("id", eligible).eq("status", "pending_review")
                .eq("metadata->review_bundle->>id", bid),
                op="review_bundle", bundle_id=bid,
            )
            decided = {(_canonical_uuid(r.get("id")) or str(r.get("id"))): r
                       for r in (getattr(res, "data", None) or []) if isinstance(r, dict)}
            review = {"decision": status, "by": reviewed_by, "at": now, "bundle_id": bid}
            for pid, row in list(decided.items()):
                try:
                    merged = await self.transition_post(pid, expect_status=status, observed=row,
                                                        meta={"review": review}, retries=1)
                except Exception as e:   # the decision stands; only its record is missing
                    logger.warning("marketing bundle %s: post_id=%s is %s but its review record was not "
                                   "written (%s: %s)", bid, pid, status, type(e).__name__, e)
                    continue
                if merged is None:
                    logger.warning("marketing bundle %s: post_id=%s is %s but moved on before its review "
                                   "record was written (the publisher took it) — record skipped", bid, pid, status)
                else:
                    decided[pid] = merged
        lost = [pid for pid in eligible if pid not in decided]
        fresh = await self._posts_by_id(lost, op="review_bundle.reread", bundle_id=bid)

        results: List[Dict[str, Any]] = []
        for pid in order:
            if pid in decided:
                row, outcome = decided[pid], status
            elif pid in lost:
                row = fresh.get(pid)
                outcome = self._bundle_member_outcome(row, bid)
            else:
                row = by_id.get(pid) or others.get(pid)
                outcome = self._bundle_member_outcome(row, bid)
            reoffered = False
            if outcome == "changed" and row is not None:
                released = await self._release_changed_member(pid, row, bid)
                if released is not None:
                    row, reoffered = released, True
            results.append({"post_id": pid, "platform": (row or {}).get("platform"),
                            "format": (row or {}).get("format"), "outcome": outcome, "row": row,
                            "reoffered": reoffered})
        logger.info("marketing bundle %s bundle_id=%s decided=%d of %d by=%s (%s)", status.upper(), bid,
                    len(decided), len(order), reviewed_by,
                    ", ".join(f"{r['platform']}={r['outcome']}" for r in results))
        return ("decided" if decided else "nothing"), results

    async def _release_changed_member(self, post_id: str, row: Dict[str, Any],
                                      bundle_id: str) -> Optional[Dict[str, Any]]:
        """Clear the review stamps of a bundle member that was NOT decided because its text changed
        after it was shown, so the next review sweep (which offers only posts with no
        `review_notified_at`) offers the new text under a new bundle. Fenced on the row as it was read
        (status AND updated_at, no retry): a member that moved meanwhile — decided, or re-stamped in a
        newer bundle — is left alone. Best effort: returns the released row, or None (logged WARNING)."""
        try:
            released = await self.transition_post(post_id, expect_status="pending_review", observed=row,
                                                  unset=_REVIEW_OFFER_STAMPS, retries=0)
        except Exception as e:
            logger.warning("marketing bundle %s: post_id=%s changed since it was shown and its review stamps "
                           "were NOT cleared (%s: %s) — it will not be offered again by itself", bundle_id,
                           post_id, type(e).__name__, e)
            return None
        if released is None:
            logger.warning("marketing bundle %s: post_id=%s changed since it was shown but moved on before its "
                           "review stamps were cleared — not re-offered from here", bundle_id, post_id)
            return None
        logger.info("marketing bundle %s: post_id=%s platform=%s changed since it was shown — review stamps "
                    "cleared; the next sweep offers its new text", bundle_id, post_id, released.get("platform"))
        return released

    async def claim_post(
        self, post_id: str, *, observed: Optional[Dict[str, Any]] = None,
        publish: Optional[Dict[str, Any]] = None, charge: Optional[Tuple[str, int]] = None,
    ) -> Optional[Dict[str, Any]]:
        """approved → queued, atomically. None means another tick took it (or an admin
        rejected it between the list and the claim).

        With `observed` (the publisher's path since Phase 5) the claim IS the write-ahead: ONE
        conditional UPDATE, fenced on `status = approved` AND the observed `updated_at`, that also
        bumps `attempts`, charges the attempt's cost (`charge`) and merges `publish` into
        `metadata.publish` (state `sending`, the text hash, a Bluesky record key …). So a crash
        after the claim leaves a row that SAYS a send may have started — reconcile treats it as
        an unknown outcome — and two containers can never both claim it."""
        if observed is None:
            now = _now_iso()
            return _one(
                await _exec(
                    self.sb.table(POSTS)
                    .update({"status": "queued", "claimed_at": now, "updated_at": now})
                    .eq("id", post_id)
                    .eq("status", "approved"),
                    op="claim_post", post_id=post_id,
                )
            )
        return await self.transition_post(
            post_id, expect_status="approved", observed=observed, status="queued",
            publish=publish, charge=charge, retries=0,
            claimed_at=_now_iso(), attempts=int(observed.get("attempts") or 0) + 1,
        )

    async def mark_post(self, post_id: str, status: str, **fields: Any) -> Dict[str, Any]:
        """LEGACY — no caller since Phase 5. Unconditional, and a `metadata=` field REPLACES the whole
        document (the review record, the dry-run flag, the cost journal the X cap sums). Every
        publisher write goes through `transition_post`; do not use this for a publish outcome."""
        if status not in POST_STATUSES:
            raise ValueError(f"unknown post status {status!r}")
        unknown = set(fields) - _POST_WRITABLE
        if unknown:
            raise ValueError(f"mark_post: not writable: {sorted(unknown)}")
        patch = {"status": status, "updated_at": _now_iso(), **fields}
        updated = _one(
            await _exec(self.sb.table(POSTS).update(patch).eq("id", post_id), op="mark_post", post_id=post_id)
        )
        if updated is None:
            raise MarketingRunError(f"mark_post: post {post_id} not found")
        return updated

    # publisher ledger (Phase 5, design doc §12.10) ---------------------------------------------
    # Every publisher write is a FENCED, MERGING transition: conditional on the status (and the
    # updated_at) it observed, and it merges into `metadata` instead of replacing it — the
    # unconditional, metadata-replacing `mark_post` dropped `review` / `review_notified_at` /
    # `dry_run` and could overwrite a concurrent transition.

    @staticmethod
    def _merged_post_patch(
        row: Dict[str, Any], *, status: Optional[str], meta: Optional[Dict[str, Any]],
        publish: Optional[Dict[str, Any]], unset: Tuple[str, ...],
        charges: Tuple[Tuple[str, int, Optional[Any]], ...], fields: Dict[str, Any],
    ) -> Dict[str, Any]:
        now = _now_iso()
        merged = dict(row["metadata"]) if isinstance(row.get("metadata"), dict) else {}
        for key in unset:
            merged.pop(key, None)
        if meta:
            merged.update(meta)
        if publish:
            current = merged.get("publish")
            pub = dict(current) if isinstance(current, dict) else {}
            pub.update(publish)
            merged["publish"] = pub
        patch: Dict[str, Any] = {"metadata": merged, "updated_at": now, **fields}
        if charges:
            # `journal_entries` checked them: (op, micros, at). A refund or correction is dated at the
            # charge it REVERSES, so a reversal written just after 00:00 UTC on the 1st lands in the same
            # month as its charge — otherwise the new month would start below zero. Every entry lands in
            # THIS write, in order, and `cost_micros` moves by their sum: the journal and the column never
            # disagree, and a write-ahead of several billed calls is all or nothing.
            journal = merged.get("charges")
            journal = list(journal) if isinstance(journal, list) else []
            for op, micros, at in charges:
                journal.append({"at": at or now, "op": op, "micros": micros})
            merged["charges"] = journal
            patch["cost_micros"] = int(row.get("cost_micros") or 0) + sum(micros for _op, micros, _at in charges)
        if status is not None:
            patch["status"] = status
        return patch

    async def transition_post(
        self, post_id: str, *, expect_status: Any, observed: Optional[Dict[str, Any]] = None,
        status: Optional[str] = None, meta: Optional[Dict[str, Any]] = None,
        publish: Optional[Dict[str, Any]] = None, unset: Tuple[str, ...] = (),
        charge: Optional[Tuple[Any, ...]] = None, retries: int = 1, charges: Any = (), **fields: Any,
    ) -> Optional[Dict[str, Any]]:
        """Move a post (or just annotate it) ONLY while it is still in `expect_status` (a status or
        a tuple of them) and unchanged since it was read: one UPDATE fenced on `status` AND the
        observed `updated_at`.

        * `meta` merges top-level keys into `metadata`; `publish` merges into `metadata.publish`;
          `unset` removes top-level keys first. Everything else in `metadata` is kept.
        * `charge=(op, micros)` appends `{at, op, micros}` to `metadata.charges` (the cost journal
          the X spend cap sums) and adds `micros` to `cost_micros` in the same write;
          `charge=(op, micros, at)` dates a reversal at the charge it reverses.
        * `charges=[…]` (Batch 1) journals SEVERAL such entries, in order, in this one write — all or
          none (the publisher's pre-send write-ahead of an X image post: its upload and its alt text).
          Pass `charge` or `charges`, not both; `journal_entries` checks every entry before any I/O.
        * `fields` are columns from `_POST_WRITABLE`.

        Returns the updated row, or None when the post is gone or no longer in `expect_status`.
        A lost fence (someone wrote in between) re-reads and retries up to `retries` times —
        each retry re-derives the patch from the FRESH row. Ledger errors raise
        `MarketingRunError`."""
        # `metadata` is written ONLY through the merge (`meta` / `publish` / `charge`): a raw
        # `metadata=` field would replace the whole document — the review record, the dry-run flag
        # and the cost journal the X cap sums.
        if "metrics" in fields:
            # Its only writer is `merge_post_metrics` (fenced on `metrics->>rev`); a write from here
            # would race the measure step's merge and drop its history.
            raise ValueError("transition_post: `metrics` is written only by merge_post_metrics")
        unknown = set(fields) - (_POST_WRITABLE - {"metadata"})
        if unknown:
            raise ValueError(f"transition_post: not writable: {sorted(unknown)}")
        if status is not None and status not in POST_STATUSES:
            raise ValueError(f"unknown post status {status!r}")
        # Checked ONCE, before any read or write; every retry journals exactly these entries again on the
        # fresh row (the lost attempt wrote nothing).
        entries = journal_entries(charge, charges)
        if entries and "cost_micros" in fields:
            raise ValueError("transition_post: pass a charge OR cost_micros, not both")
        expected = (expect_status,) if isinstance(expect_status, str) else tuple(expect_status)
        row = observed
        for attempt in range(max(retries, 0) + 1):
            if row is None or attempt > 0:
                row = await self.get_post(post_id)
            if row is None or row.get("status") not in expected:
                return None
            patch = self._merged_post_patch(row, status=status, meta=meta, publish=publish,
                                            unset=tuple(unset), charges=entries, fields=fields)
            query = self.sb.table(POSTS).update(patch).eq("id", post_id).eq("status", row["status"])
            if row.get("updated_at"):
                query = query.eq("updated_at", _ts_filter(row["updated_at"]))
            else:
                query = query.is_("updated_at", "null")
            updated = _one(await _exec(query, op="transition_post", post_id=post_id,
                                       to=status or row.get("status")))
            if updated is not None:
                return updated
        return None

    async def spend_since(self, platform: str, since: datetime) -> int:
        """Micro-dollars charged to `platform` posts since `since` — the X spend cap's input.
        Sums the timestamped `metadata.charges` journal (not `cost_micros`, which also holds
        last month's charges). Any charge bumps the row's `updated_at`, so reading only rows
        touched since `since` loses nothing. A journal entry with an unreadable time counts
        (fail-closed: an over-count can only pause X early)."""
        res = await _exec(
            self.sb.table(POSTS).select("id,cost_micros,metadata,updated_at")
            .eq("platform", platform).gte("updated_at", _ts_filter(since)).limit(1000),
            op="spend_since", platform=platform,
        )
        return sum(charges_since(r, since) for r in (getattr(res, "data", None) or []) if isinstance(r, dict))

    async def any_post_with_meta(self, platform: str, key: str, value: str) -> bool:
        """Does any `platform` post carry `metadata.<key> = value`? (The once-a-month X cap alert
        marker survives restarts this way.)"""
        res = await _exec(
            self.sb.table(POSTS).select("id").eq("platform", platform)
            .eq(f"metadata->>{key}", value).limit(1),
            op="any_post_with_meta", platform=platform, key=key,
        )
        return bool(getattr(res, "data", None))

    async def expire_stale_posts(self, today: date, *, limit: int = 100) -> int:
        """Close `approved` / `pending_review` posts whose run day is neither today nor yesterday
        (ET) as `skipped` (`metadata.skip_reason = expired`, `metadata.expired_from` = the status it
        had) — the owner's rule: a post goes out
        on its day or the next, never as part of a backlog. Oldest first and bounded, so a large
        backlog is drained over a few ticks. `queued` rows are never expired (their outcome may
        be live on a platform — reconcile owns them). Returns how many were closed."""
        res = await _exec(
            self.sb.table(POSTS).select("*").in_("status", ["approved", "pending_review"])
            .order("created_at").limit(limit),
            op="expire_stale_posts.list",
        )
        closed = 0
        for row in getattr(res, "data", None) or []:
            if not isinstance(row, dict) or is_fresh(row, today):
                continue
            meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            # `expired_from`: the status it expired FROM — the digest tells "the owner never looked"
            # (pending_review) from "approved but never sent" (approved). The write is fenced on
            # exactly this status, so it is the status the post had when it closed.
            patch_meta: Dict[str, Any] = {"skip_reason": "expired", "expired_at": _now_iso(),
                                          "expired_from": row.get("status")}
            unset: Tuple[str, ...] = ()
            if row.get("status") == "approved" and meta.get("dry_run") is False:
                # A post the owner APPROVED that never went out: say so in Telegram (the publish feed
                # sends `alert_*`), never close it silently.
                pub = meta.get("publish") if isinstance(meta.get("publish"), dict) else {}
                why = pub.get("category") or row.get("last_error")
                if (not why and is_extra_format(row.get("platform"), row.get("format"))
                        and settings.MARKETING_ENABLED and not settings.MARKETING_DRY_RUN):
                    # B3S-2: a held extra is never claimed, so it carries no publish record — say what it waited for.
                    # Only the publisher's LIVE pass holds one (MARKETING_ENABLED, and never in web dry run — B3S-3):
                    # with publishing off or in dry run it was never held, so it keeps the generic reason its primary
                    # carries (round 2, RR2-DRY-EXPIRY-ALERT). Read now, as the publisher reads them on each tick.
                    why = await self._extra_wait_reason(row)
                why = why or "publishing was off, dry-run, capped or not wired"
                patch_meta.update({
                    "alert_kind": "expired",
                    # The run is named by its key: the date (the text every main post's alert always had) plus
                    # " · spotlight" for a spotlight post (`post_run_label`).
                    "alert_text": (f"⏰ {str(row.get('platform')).upper()} post expired UNPUBLISHED (run "
                                   f"{post_run_label(row)}) — it was approved but never "
                                   f"went out ({str(why)[:200]})."),
                    "alert_at": _now_iso(),
                })
                unset = ("alert_notified_at",)
            try:
                updated = await self.transition_post(
                    str(row["id"]), expect_status=("approved", "pending_review"), observed=row,
                    status="skipped", meta=patch_meta, unset=unset, retries=0,
                )
            except MarketingRunError as e:
                # One row's ledger error must not stop the rows behind it (the next tick retries).
                logger.error("marketing post expiry NOT recorded post_id=%s (%s)", row.get("id"), e)
                continue
            if updated is not None:
                closed += 1
                logger.info("marketing post EXPIRED post_id=%s platform=%s key=%s was=%s",
                            row["id"], row.get("platform"), row.get("idempotency_key"), row.get("status"))
        return closed

    #: B3S-2: how the expiry alert names the state an extra's primary post was left in when the day ended.
    _PRIMARY_LEFT = {"pending_review": "waiting for your review", "approved": "approved but not yet sent",
                     "queued": "sent with its outcome still unknown"}

    async def _extra_wait_reason(self, row: Dict[str, Any]) -> Optional[str]:
        """Why an approved, live EXTRA post (Batch 3) with no publish record never went out (B3S-2) — or None when
        one read cannot say, and the alert keeps its generic reason. The publisher holds an extra while its
        platform's PRIMARY post of the run is open (pending review, approved, or sent with its outcome open: the
        publisher's D8 hold) and writes nothing on it then, so the primary is read once: open, or expired at the
        day's end from an open state (`expired_from` — the expiry closes the older primary first) → "it waited for
        its <PLATFORM> picture/text post, …". A read that fails is logged (WARNING) and changes nothing else;
        never raises but for a cancellation. Never names caption text. Asked only while the publisher's LIVE pass
        runs (MARKETING_ENABLED and not MARKETING_DRY_RUN): no other pass holds an extra (RR2-DRY-EXPIRY-ALERT)."""
        platform, run_id, post_id = row.get("platform"), row.get("run_id"), row.get("id")
        try:
            if not run_id:
                raise ValueError("the post names no run")
            res = await _exec(self.sb.table(POSTS).select("id,format,status,metadata").eq("run_id", str(run_id))
                              .eq("platform", str(platform)), op="expire_extra_siblings", post_id=post_id)
            rows = getattr(res, "data", None)
            if not isinstance(rows, list):
                raise ValueError(f"the read answered {type(rows).__name__}, not a list of rows")
        except Exception as e:  # noqa: BLE001 — the alert still goes out, with the generic reason
            logger.warning("marketing post expiry post_id=%s platform=%s run_id=%s: its picture/text post could not "
                           "be read (%s: %s) — the alert gives the generic reason", post_id, platform, run_id,
                           type(e).__name__, e)
            return None
        for sib in rows:
            if (not isinstance(sib, dict) or str(sib.get("id")) == str(post_id)
                    or is_extra_format(platform, sib.get("format"))):
                continue
            status = sib.get("status")
            sib_meta = sib.get("metadata") if isinstance(sib.get("metadata"), dict) else {}
            if status == "skipped" and sib_meta.get("skip_reason") == "expired":
                status = sib_meta.get("expired_from")
            left = self._PRIMARY_LEFT.get(status) if isinstance(status, str) else None
            if left is not None:
                return (f"it waited for its {str(platform).upper()} picture/text post, which goes first and was "
                        f"still {left} when the day ended")
        return None

    async def demote_auto_approved(self, *, limit: int = 50) -> int:
        """Send every `approved_by = "auto"` post back to `pending_review` (approval cleared), so the
        review sweep shows it with buttons. While the semantic judge misses its gate a human approves
        every post; with MARKETING_AUTO_PUBLISH flipped by mistake, auto-approved text posts would
        otherwise never reach Telegram, be refused by the publisher and expire unseen."""
        res = await _exec(
            self.sb.table(POSTS).select("*").eq("status", "approved").eq("approved_by", "auto")
            .order("created_at").limit(limit),
            op="demote_auto_approved.list",
        )
        moved = 0
        for row in getattr(res, "data", None) or []:
            if not isinstance(row, dict):
                continue
            try:
                updated = await self.transition_post(
                    str(row["id"]), expect_status="approved", observed=row, status="pending_review",
                    meta={"auto_demoted_at": _now_iso()}, retries=0, approved_by=None, approved_at=None,
                )
            except MarketingRunError as e:
                logger.error("marketing post auto-demotion NOT recorded post_id=%s (%s)", row.get("id"), e)
                continue
            if updated is not None:
                moved += 1
                logger.warning("marketing post AUTO-APPROVED → back to review post_id=%s platform=%s "
                               "(human approval is required while the judge misses its gate)",
                               row.get("id"), row.get("platform"))
        return moved

    async def request_retract(self, post_id: str, *, by: str) -> Tuple[str, Optional[Dict[str, Any]]]:
        """Record the owner's confirmed Retract on a `published` post — nothing else: the publisher
        loop performs the delete (rules/marketing.md §2: only the publisher calls a platform).
        Returns `requested`, `already_requested`, `already_<status>` or `not_found`."""
        for _ in range(2):
            row = await self.get_post(post_id)
            if row is None:
                return "not_found", None
            if row.get("status") != "published":
                return f"already_{row.get('status')}", row
            meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            if meta.get("retract_requested_at") and not meta.get("retract_closed_at"):
                return "already_requested", row
            # A request that ENDED without a delete (gave up / by hand — `retract_closed_at`) may be
            # made again: the owner retrying after fixing what made the delete fail.
            now = _now_iso()
            updated = await self.transition_post(
                post_id, expect_status="published", observed=row, retries=0,
                meta={"retract_requested_at": now,
                      "retract": {"requested_at": now, "by": by, "attempts": 0, "state": "requested"}},
                unset=("retract_closed_at",),
            )
            if updated is not None:
                logger.info("marketing post RETRACT REQUESTED post_id=%s platform=%s by=%s",
                            post_id, row.get("platform"), by)
                return "requested", updated
        row = await self.get_post(post_id)
        return ("not_found", None) if row is None else ("busy", row)

    async def resolve_unknown(self, post_id: str, decision: str, *, by: str) -> Tuple[str, Optional[Dict[str, Any]]]:
        """The owner's answer to an ESCALATED unknown outcome (a post whose publish could not be
        confirmed or refuted automatically). `live` → `published` (its id may be unknown);
        `not_posted` → `failed`. There is deliberately no "retry": it is the one answer that could
        double-post. Returns the new status, `not_escalated`, `already_<status>` or `not_found`."""
        if decision not in ("live", "not_posted"):
            raise ValueError(f"unknown resolution {decision!r}")
        row = await self.get_post(post_id)
        if row is None:
            return "not_found", None
        if row.get("status") != "queued":
            return f"already_{row.get('status')}", row
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        publish = meta.get("publish") if isinstance(meta.get("publish"), dict) else {}
        if publish.get("state") != "escalated":
            return "not_escalated", row
        now = _now_iso()
        outcome = {"decision": decision, "by": by, "at": now}
        if decision == "live":
            updated = await self.transition_post(
                post_id, expect_status="queued", observed=row, status="published", retries=1,
                meta={"owner_outcome": outcome}, publish={"state": "published"},
                published_at=now, last_error="owner confirmed it is live; the platform id is unknown",
            )
        else:
            updated = await self.transition_post(
                post_id, expect_status="queued", observed=row, status="failed", retries=1,
                meta={"owner_outcome": outcome}, publish={"state": "owner_not_posted"},
                last_error="owner confirmed it was not posted",
            )
        if updated is None:
            again = await self.get_post(post_id)
            return (f"already_{(again or {}).get('status')}" if again else "not_found"), again
        logger.info("marketing post RESOLVED BY OWNER post_id=%s decision=%s by=%s", post_id, decision, by)
        return str(updated.get("status")), updated

    async def list_posts_filtered(
        self, *, status: str, order: str = "updated_at", limit: int = 20,
        not_null: Tuple[str, ...] = (), null: Tuple[str, ...] = (),
        platforms: Optional[List[str]] = None, not_platforms: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """Posts in `status`, with JSON-path / column NULL filters applied IN the query (before
        the LIMIT — the starvation lesson of `list_posts`), oldest `order` first."""
        query = self.sb.table(POSTS).select("*").eq("status", status)
        for col in not_null:
            query = query.not_.is_(col, "null")
        for col in null:
            query = query.is_(col, "null")
        if platforms is not None:
            if not platforms:
                return []
            query = query.in_("platform", list(platforms))
        if not_platforms:
            query = query.not_.in_("platform", list(not_platforms))
        res = await _exec(query.order(order).limit(limit), op="list_posts_filtered", status=status)
        return [r for r in (getattr(res, "data", None) or []) if isinstance(r, dict)]

    async def close_finished_runs(self, today: date, *, limit: int = 50) -> int:
        """Close `media_ready` runs dated BEFORE yesterday (ET) whose posts are all terminal:
        `published` if any post reached a platform (published or later retracted), otherwise
        `skipped`. Only outside the claim window, so it can never meet `decide_claim`; never
        `failed`; never while a post is still pending, approved or queued. One compare-and-swap
        per run on its status and updated_at.

        It also says WHY (`metadata.closed`, `close_summary`: the reason, the post counts by status
        and the skip reasons), merged into the metadata it observed — safe under the CAS, since
        every run write moves `updated_at`. `finished_at` is KEPT when the worker set it (the run's
        own wall time); it is filled only when NULL. The close time is `metadata.closed.at`."""
        res = await _exec(
            self.sb.table(RUNS).select("*").eq("status", "media_ready")
            .lt("run_date", (today - timedelta(days=1)).isoformat()).order("run_date").limit(limit),
            op="close_finished_runs.list",
        )
        closed = 0
        for run in getattr(res, "data", None) or []:
            if not isinstance(run, dict):
                continue
            posts = await _exec(self.sb.table(POSTS).select("status,metadata").eq("run_id", run["id"]),
                                op="close_finished_runs.posts", run_id=run["id"])
            rows = [p for p in (getattr(posts, "data", None) or []) if isinstance(p, dict)]
            statuses = [str(p.get("status")) for p in rows]
            if any(s in _OPEN_POST_STATUSES for s in statuses):
                continue
            final = "published" if any(s in ("published", "retracted") for s in statuses) else "skipped"
            now = _now_iso()
            summary = close_summary(rows, now=now)
            meta = dict(run["metadata"]) if isinstance(run.get("metadata"), dict) else {}
            meta["closed"] = summary
            patch: Dict[str, Any] = {"status": final, "updated_at": now, "metadata": meta}
            if not run.get("finished_at"):
                patch["finished_at"] = now
            query = self.sb.table(RUNS).update(patch).eq("id", run["id"]).eq("status", "media_ready")
            # The fence the metadata merge rests on: an observed NULL is fenced as NULL, never skipped.
            query = (query.eq("updated_at", _ts_filter(run["updated_at"])) if run.get("updated_at")
                     else query.is_("updated_at", "null"))
            if _one(await _exec(query, op="close_finished_runs.update", run_id=run["id"])) is not None:
                closed += 1
                logger.info("marketing run CLOSED run_id=%s run_date=%s lane=%s status=%s reason=%s posts=%s "
                            "skip_reasons=%s", run["id"], run.get("run_date"), run.get("lane") or RUN_LANE_MAIN,
                            final, summary["reason"], summary["posts"], summary["skip_reasons"])
        return closed

    # measurement + digest (2026-10-01) ------------------------------------------------------------
    # `merge_post_metrics` is the ONLY writer of `marketing_posts.metrics`; `record_reject_reason`
    # records the review bot's reason keyboard; everything else here is a bounded read for the weekly
    # digest and the run-health alert, every filter IN the query (before its LIMIT).

    async def merge_post_metrics(
        self, post_id: str, *, observed: Optional[Dict[str, Any]],
        merge: Callable[[Dict[str, Any]], Dict[str, Any]], expect_status: Any = "published",
        retries: int = 1,
    ) -> Optional[Dict[str, Any]]:
        """Write a post's `metrics` document — and nothing else: one UPDATE of the `metrics` column
        only (never `metadata`, never `updated_at`, so the publisher's `updated_at` fence on the same
        row is untouched — marketing_posts has no trigger, which tests/test_marketing_run_service.py
        pins against the schema snapshot and every migration), fenced on the status (`expect_status`, a
        status or a tuple) AND the observed `metrics->>rev` (IS NULL on the first write).

        `merge(old_metrics) -> new_metrics` is a pure function of the stored document (`{}` when it is
        missing or not an object); it gets a deep copy. The writer owns `rev`: the new document's
        `rev` is the old one + 1 (1 when there was none — `metrics_rev`). A lost fence re-reads the
        row and re-applies `merge` to the FRESH document, up to `retries` times.

        Returns the updated row, or None when the post is gone, not in `expect_status`, or the fence
        was lost every time (logged WARNING). A ledger error raises `MarketingRunError`; a `merge`
        that returns anything but a dict raises ValueError before any write."""
        expected = (expect_status,) if isinstance(expect_status, str) else tuple(expect_status)
        row = observed
        tries = max(retries, 0) + 1
        for attempt in range(tries):
            if row is None or attempt > 0:
                row = await self.get_post(post_id)
            if row is None or row.get("status") not in expected:
                return None
            old = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
            fence, next_rev = metrics_rev(old)
            new = merge(copy.deepcopy(old))
            if not isinstance(new, dict):
                raise ValueError(f"merge_post_metrics: merge returned a {type(new).__name__}, not a dict "
                                 f"(post {post_id})")
            new = {**new, "rev": next_rev}
            query = self.sb.table(POSTS).update({"metrics": new}).eq("id", post_id).eq("status", row["status"])
            query = (query.is_("metrics->>rev", "null") if fence is None
                     else query.eq("metrics->>rev", fence))
            updated = _one(await _exec(query, op="merge_post_metrics", post_id=post_id, rev=next_rev))
            if updated is not None:
                return updated
        logger.warning("marketing post metrics NOT written post_id=%s: the rev fence was lost %d time(s) — "
                       "another writer kept moving it; the next measure retries", post_id, tries)
        return None

    async def list_measurable_posts(
        self, *, since: Any, platforms: Optional[List[str]] = None, limit: int = 200,
    ) -> List[Dict[str, Any]]:
        """`published` posts with `published_at` at or after `since`, oldest published first. Every
        filter is in the query, before the LIMIT. `platforms=[]` is nothing (no read)."""
        since_at = _as_instant(since, "since")
        if limit <= 0:
            return []
        query = (self.sb.table(POSTS).select("*").eq("status", "published")
                 .gte("published_at", _ts_filter(since_at)))
        if platforms is not None:
            if not platforms:
                return []
            query = query.in_("platform", list(platforms))
        res = await _exec(query.order("published_at").limit(limit), op="list_measurable_posts",
                          since=_ts_filter(since_at))
        return [r for r in (getattr(res, "data", None) or []) if isinstance(r, dict)]

    async def list_posts_created_between(self, start: Any, end: Any, *, limit: int = 500) -> List[Dict[str, Any]]:
        """Posts of any status created in [start, end) — instants, a naive one being UTC — oldest
        first. An empty or inverted window reads nothing."""
        start_at, end_at = _as_instant(start, "start"), _as_instant(end, "end")
        if limit <= 0 or start_at >= end_at:
            return []
        res = await _exec(
            self.sb.table(POSTS).select("*")
            .gte("created_at", _ts_filter(start_at)).lt("created_at", _ts_filter(end_at))
            .order("created_at").limit(limit),
            op="list_posts_created_between", start=_ts_filter(start_at), end=_ts_filter(end_at),
        )
        rows = [r for r in (getattr(res, "data", None) or []) if isinstance(r, dict)]
        if len(rows) >= limit:
            logger.warning("marketing list_posts_created_between: %d rows hit the limit for %s..%s — the "
                           "newest may be missing", len(rows), _ts_filter(start_at), _ts_filter(end_at))
        return rows

    async def last_checked_window(self, lane: str, series: str, *, before: Any,
                                  within_days: int) -> Optional[Tuple[date, date]]:
        """The Form 4 window ``(start, end)`` the newest script of `lane` dated in [before − within_days, before)
        recorded as CHECKED for `series` — or None when no such script recorded one (C0, 2026-11-16: the insider
        spotlight's next window starts the day after its end, never at the previous RUN's date — a 13F-led Saturday
        checks no Form 4 window, and a Thursday filing fell between two spotlights). The script flow records it on the
        series' trail entry of `fact_sheet.selection.trail` (`script_service.TRAIL_WINDOW_KEY`: ``{"start", "end"}``
        ISO dates) whenever the collector checked a window — chosen, refused or nothing qualified.

        Newest script first; one with no recorded window (a 13F-led day, a rest day, a failed feed, a row written
        before C0) is passed over for the next older one. A recorded window that does not read back as a window of
        that run (start ≤ end < its run date, at most `SPOTLIGHT_MAX_WINDOW_DAYS` long) is passed over with a WARNING —
        an older one, or none (the caller's window then starts a week back: an overlap, harmless under the issuer
        cooldown), never a guessed later start that could skip filings. One bounded read of the lane's OWN runs —
        replacement 0 only (migration 215: a replacement builds Money Map alone and never records a Form 4 window), so
        one script per run and one such run per (day, lane) still bound it to `within_days` rows; a failed read, a row
        past that bound or a run date that does not read back RAISES (MarketingRunError, with the lane and the day). A lane outside RUN_LANES is
        MarketingRequestInvalid, a bad `series` / `within_days` a ValueError — both before any read."""
        lane = _check_lane(lane, op="last_checked_window")
        if not isinstance(series, str) or series not in selection.SERIES_BY_ID:
            raise ValueError(f"series must be a news series id, not {str(series)[:40]!r}")
        day = _as_date(before, "before")
        if type(within_days) is not int or within_days < 1:
            raise ValueError(f"within_days must be a positive int, not {within_days!r}")
        start = day - timedelta(days=within_days)
        res = await _exec(
            self.sb.table(SCRIPTS).select("run_id,run_date,fact_sheet")
            .eq("lane", lane).eq("replacement", 0).gte("run_date", start.isoformat()).lt("run_date", day.isoformat())
            .order("run_date", desc=True).limit(within_days + 1),
            op="last_checked_window", lane=lane, before=day,
        )
        rows = [r for r in (getattr(res, "data", None) or []) if isinstance(r, dict)]
        if len(rows) > within_days:
            raise MarketingRunError(f"last_checked_window: lane {lane} before {day}: more than {within_days} scripts in "
                                    f"{within_days} days — one run per (day, lane) cannot hold that many")
        dated: List[Tuple[date, Dict[str, Any]]] = []
        for r in rows:
            raw = r.get("run_date")
            try:
                row_day = _as_date(str(raw)[:10] if raw is not None else None, "run_date")
            except ValueError as e:
                raise MarketingRunError(f"last_checked_window: lane {lane} before {day}: the run_date {raw!r:.40} "
                                        f"does not read back as a day ({e})") from e
            if not (start <= row_day < day):
                raise MarketingRunError(f"last_checked_window: lane {lane} before {day}: the read answered {row_day}, "
                                        f"outside [{start}, {day})")
            dated.append((row_day, r))
        dated.sort(key=lambda t: t[0], reverse=True)
        for row_day, r in dated:
            window = _recorded_window(r.get("fact_sheet"), series, row_day)
            if window is _UNREADABLE_WINDOW:
                logger.warning("marketing last_checked_window: lane %s run_date %s run_id %s recorded a %s window that "
                               "does not read back — passed over for an older one", lane, row_day,
                               str(r.get("run_id"))[:40], series)
                continue
            if window is not None:
                return window
        return None

    async def get_run_for_date(self, run_date: Any, *, lane: str = RUN_LANE_MAIN,
                               replacement: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """The NEWEST run of one (ET day, lane) — or, with `replacement=n`, exactly that run (migration 215) — or None:
        `get_run_by_date` with its argument checked (a `date` or an ISO date string; never a datetime).
        The MAIN lane unless told otherwise."""
        day = _as_date(run_date, "run_date")
        if replacement is None:
            return await self.get_run_by_date(day, lane)
        return await self.get_run_by_date(day, lane, replacement=replacement)

    async def list_runs_between(self, start_date: Any, end_date: Any) -> List[Dict[str, Any]]:
        """Runs of EVERY lane dated `start_date`..`end_date` INCLUSIVE (ET days), oldest day first and, within a
        day, in RUN_LANES order (main, then spotlight), each lane's own run before its replacements (migration 215).
        The read is bounded by the window's day count × RUNS_PER_DAY_MAX (a day's own run of each lane plus the
        owner's REPLACEMENTS_PER_DAY replacements over both lanes). Review L7(c), accepted: that bound is looser than
        the old days × lanes for a window with no replacement, so a hand-edited extra row no longer meets it as soon;
        past it the read TRUNCATES (the newest days drop), as it always did. An inverted window reads nothing."""
        start, end = _as_date(start_date, "start_date"), _as_date(end_date, "end_date")
        if start > end:
            return []
        res = await _exec(
            self.sb.table(RUNS).select("*")
            .gte("run_date", start.isoformat()).lte("run_date", end.isoformat())
            .order("run_date").limit(((end - start).days + 1) * (RUNS_PER_DAY_MAX + len(STUDIO_LANES))),
            op="list_runs_between", start=start, end=end,
        )
        rows = [r for r in (getattr(res, "data", None) or []) if isinstance(r, dict)]
        # Within a day, main before spotlight, each lane's own run before its replacements (a lane or a number that does
        # not read back sorts last, never dropped).
        rows.sort(key=lambda r: (str(r.get("run_date") or ""), _lane_rank(r), _replacement_rank(r)))
        return rows

    async def spend_by_op_since(self, platform: str, since: Any) -> Dict[str, int]:
        """`spend_since` broken down by journal op ({op: micro-dollars}): the same read (rows of
        `platform` touched since `since` — any charge bumps `updated_at`) and the same entry rule
        (`charges_by_op_since`), so the values always sum to `spend_since(platform, since)`."""
        since_at = _as_instant(since, "since")
        res = await _exec(
            self.sb.table(POSTS).select("id,cost_micros,metadata,updated_at")
            .eq("platform", platform).gte("updated_at", _ts_filter(since_at)).limit(1000),
            op="spend_by_op_since", platform=platform,
        )
        out: Dict[str, int] = {}
        for r in getattr(res, "data", None) or []:
            if not isinstance(r, dict):
                continue
            for op, micros in charges_by_op_since(r, since_at).items():
                out[op] = out.get(op, 0) + micros
        return out

    async def list_charge_rows_since(self, platform: str, since: Any, *, limit: int = 500) -> List[Dict[str, Any]]:
        """`{id, metadata, updated_at}` of every `platform` post touched at or after `since` (an
        instant; a naive one is UTC), oldest touch first — the weekly cost line's charge read.
        Every journal write bumps `updated_at` in the same UPDATE (`_merged_post_patch`), and a
        reversal dated at the charge it reverses is still WRITTEN now, so every entry dated at or
        after `since` sits on a returned row. Unlike the cap's reads this one is never a partial
        sum: it asks for `limit + 1` rows and RAISES when more than `limit` come back. The probe
        must fit in ONE response: PostgREST cuts every answer at its max-rows (≈1,000 here,
        `postgrest_paging.PAGE_SIZE`) whatever `.limit()` asks, so at a limit of 1,000 the probe row
        could never arrive and a cut answer would read as complete — a limit whose probe does not
        fit is a ValueError, before any read."""
        since_at = _as_instant(since, "since")
        if type(limit) is not int or limit <= 0:
            raise ValueError(f"limit must be a positive int, not {limit!r}")
        if limit + 1 > POSTGREST_MAX_ROWS:
            raise ValueError(f"limit {limit} + 1 does not fit in one PostgREST response ({POSTGREST_MAX_ROWS} "
                             "rows) — the probe row could never arrive")
        res = await _exec(
            self.sb.table(POSTS).select("id,metadata,updated_at")
            .eq("platform", platform).gte("updated_at", _ts_filter(since_at))
            .order("updated_at").limit(limit + 1),
            op="list_charge_rows_since", platform=platform, since=_ts_filter(since_at),
        )
        rows = [r for r in (getattr(res, "data", None) or []) if isinstance(r, dict)]
        if len(rows) > limit:
            raise MarketingRunError(
                f"list_charge_rows_since: more than {limit} {platform} posts touched since "
                f"{_ts_filter(since_at)} — the cost line is never a partial sum")
        return rows

    async def link_hits_between(self, start_day: Any, end_day: Any) -> List[Dict[str, Any]]:
        """`/go` taps — `{campaign, day, hits}` rows of `marketing_link_hits` for ET days
        `start_day`..`end_day` INCLUSIVE, oldest day first. Raw values: the caller sanitises `hits`.
        An inverted window reads nothing."""
        start, end = _as_date(start_day, "start_day"), _as_date(end_day, "end_day")
        if start > end:
            return []
        res = await _exec(
            self.sb.table(LINK_HITS).select("campaign,day,hits")
            .gte("day", start.isoformat()).lte("day", end.isoformat())
            .order("day").order("campaign").limit(_LINK_HITS_LIMIT),
            op="link_hits_between", start=start, end=end,
        )
        rows = [{"campaign": r.get("campaign"), "day": r.get("day"), "hits": r.get("hits")}
                for r in (getattr(res, "data", None) or []) if isinstance(r, dict)]
        if len(rows) >= _LINK_HITS_LIMIT:
            logger.warning("marketing link_hits_between: %d rows hit the limit for %s..%s — counts may be "
                           "short", len(rows), start, end)
        return rows

    async def record_reject_reason(self, post_id: str, reason: str, *, by: str,
                                   bundle_id: Optional[str] = None) -> str:
        """The owner's reason for a rejection (the review bot's reason keyboard) — only on a
        `rejected` post. `metadata.review` is rebuilt from a FRESH read (its decision / by / at kept)
        with `reason`, `reason_at` and `reason_by`, written by the fenced, merging `transition_post`;
        two tries.

        With `bundle_id` (a bundle reason after ❌ Reject all) the FRESH row must be that bundle's
        rejection: a review record naming `bundle_id`, or NO review record at all on a row stamped with
        that bundle — `review_bundle`'s record merge is best effort, and only it (fenced on the stamp)
        and `review_post` (which writes the record in the same UPDATE) ever write `rejected`. Such a row
        gets `decision` rejected and `bundle_id` in the same write as the reason, so a later reason still
        matches it. Anything else (a ✂ drop's record, another bundle) answers `not_this_bundle`, writing
        nothing.

        Returns `recorded`, `unchanged` (that reason is already there — a double tap writes nothing),
        `already_<status>` (the post is not rejected; nothing written), `not_found`, `not_this_bundle`,
        or `busy` (the fence was lost twice). A different later reason wins. A reason outside
        REJECT_REASON_CODES raises ValueError before any read."""
        if reason not in REJECT_REASON_CODES:
            raise ValueError(f"unknown reject reason {reason!r} (expected one of {REJECT_REASON_CODES})")

        def _of_bundle(row: Dict[str, Any], meta: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            """The review record to build on for `bundle_id`, or None when the row is not its rejection."""
            if isinstance(meta.get("review"), dict):
                return dict(meta["review"]) if meta["review"].get("bundle_id") == bundle_id else None
            if meta.get("review") is None and (review_bundle_of(row) or {}).get("id") == bundle_id:
                return {"decision": "rejected", "bundle_id": bundle_id}
            return None

        for _ in range(2):
            row = await self.get_post(post_id)
            if row is None:
                return "not_found"
            if row.get("status") != "rejected":
                return f"already_{row.get('status')}"
            meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            review = dict(meta["review"]) if isinstance(meta.get("review"), dict) else {}
            if bundle_id is not None:
                owned = _of_bundle(row, meta)
                if owned is None:
                    return "not_this_bundle"
                review = owned
            was = review.get("reason")
            if was == reason:
                return "unchanged"
            review.update({"reason": reason, "reason_at": _now_iso(), "reason_by": str(by)[:64]})
            updated = await self.transition_post(post_id, expect_status="rejected", observed=row, retries=0,
                                                 meta={"review": review})
            if updated is not None:
                logger.info("marketing post REJECT REASON post_id=%s platform=%s reason=%s by=%s (was %r)",
                            post_id, row.get("platform"), reason, by, was)
                if bundle_id is not None and not isinstance(meta.get("review"), dict):
                    logger.warning("marketing post post_id=%s platform=%s: rejected by bundle %s with no review "
                                   "record (its best-effort write had failed) — rebuilt with the reason", post_id,
                                   row.get("platform"), bundle_id)
                return "recorded"
        row = await self.get_post(post_id)
        if row is None:
            return "not_found"
        if row.get("status") != "rejected":
            return f"already_{row.get('status')}"
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        if bundle_id is not None and _of_bundle(row, meta) is None:
            return "not_this_bundle"
        review = meta.get("review") if isinstance(meta.get("review"), dict) else {}
        return "unchanged" if review.get("reason") == reason else "busy"


    # scripts (migration 173) --------------------------------------------------
    # Written ONLY by the web side (`script_service.py`). Every state change after the first
    # INSERT is a compare-and-swap on the observed columns, so two writers — a redeploy's
    # overlapping containers, a retried kick — can never both win.

    async def get_script(self, run_id: str) -> Optional[Dict[str, Any]]:
        return _one(
            await _exec(
                self.sb.table(SCRIPTS).select("*").eq("run_id", run_id).limit(1),
                op="get_script", run_id=run_id,
            )
        )

    async def insert_script(self, row: Dict[str, Any], *,
                            run: Optional[Dict[str, Any]] = None) -> Tuple[Dict[str, Any], bool]:
        """First write wins: (row, True) if ours, (existing row, False) on a 23505.

        The script's `lane` (migration 210) is derived HERE, and only here, from its RUN row — `run` when the
        caller holds it (it must be the script's own run), else one read of it — never from a caller's literal:
        nothing in the schema ties `marketing_scripts.lane` to `marketing_runs.lane`, so this is the one writer
        that keeps them equal. A row that already names a lane must name the run's (MarketingRunError
        otherwise). A MAIN script's INSERT never sends the column (it defaults to 'main'), so its body is byte
        for byte what it was before the lanes; a SPOTLIGHT script's carries `lane: spotlight`. A run that cannot
        be found raises MarketingRunNotFound (the FK would refuse the INSERT anyway).

        The script's `replacement` (migration 215) is copied the same way, from the run, and SENT only for a
        replacement (1 or 2): a day's own run's script INSERT is byte for byte what it was. A row that already names a
        replacement must name the run's (a plain int equal to it — MarketingRunError otherwise); an unreadable number on
        the run is a 422 (MarketingRequestInvalid)."""
        run_id = row["run_id"]
        if run is None:
            run = await self.get_run(str(run_id))
            if run is None:
                raise MarketingRunNotFound(f"insert_script: run {run_id} not found")
        elif str(run.get("id")) != str(run_id):
            logger.error("marketing insert_script REFUSED: the run passed (%s) is not the script's run (%s)",
                         run.get("id"), run_id)
            raise MarketingRunError(f"insert_script: the run passed ({run.get('id')}) is not run {run_id}")
        lane = _lane_of(run, op="insert_script")
        if "lane" in row and row["lane"] != lane:
            logger.error("marketing insert_script REFUSED run_id=%s: the row names lane %r, its run is %r",
                         run_id, str(row["lane"])[:40], lane)
            raise MarketingRunError(f"insert_script: run {run_id} is lane {lane!r}, the row says "
                                    f"{str(row['lane'])[:40]!r}")
        replacement = _replacement_of(run, op="insert_script")
        if "replacement" in row and not (type(row["replacement"]) is int and row["replacement"] == replacement):
            logger.error("marketing insert_script REFUSED run_id=%s: the row names replacement %r, its run is %r",
                         run_id, str(row["replacement"])[:40], replacement)
            raise MarketingRunError(f"insert_script: run {run_id} is replacement {replacement}, the row says "
                                    f"{str(row['replacement'])[:40]!r}")
        row = {k: v for k, v in row.items() if k not in ("lane", "replacement")}
        if lane != RUN_LANE_MAIN:
            row["lane"] = lane
        if replacement >= 1:
            # Only a replacement's script names it: every other INSERT stays byte for byte (the column defaults to 0).
            row["replacement"] = replacement
        try:
            created = _one(await _exec(self.sb.table(SCRIPTS).insert(row), op="insert_script",
                                       run_id=run_id))
            if created:
                return created, True
        except Exception as e:
            if not is_unique_violation(e):
                raise
        existing = await self.get_script(run_id)
        if existing is None:
            raise MarketingRunError(f"insert_script: row for run {run_id} raced away")
        return existing, False

    async def update_script_where(
        self, run_id: str, patch: Dict[str, Any], *, expect: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """UPDATE … WHERE run_id AND every `expect` column equals its value (None = IS NULL).
        Returns the new row, or None when another writer changed the row first."""
        query = self.sb.table(SCRIPTS).update({**patch, "updated_at": _now_iso()}).eq("run_id", run_id)
        for col, val in expect.items():
            query = query.is_(col, "null") if val is None else query.eq(col, val)
        return _one(await _exec(query, op="update_script", run_id=run_id,
                                expect=",".join(sorted(expect))))

    async def recent_source_refs(self, before: date, limit: int, *, lane: Optional[str] = None) -> List[str]:
        """`source_ref` of the days before `before`, newest first — what selection must not
        repeat. Read from `marketing_scripts` ITSELF (its `run_date` is written in the same
        first-write-wins INSERT as the selection), never from the best-effort mirror on
        `marketing_runs`: one lost mirror write used to drop that day's pick out of the window,
        and with the window at pool-1 the rotation then picked it again on the very next posting
        day. Rejected days still count (the pick was made); rest days (NULL) never do. Both lanes'
        scripts are read (migration 210): a day may hold two picks, ordered newest first by
        (run_date, created_at) so the order of a day's two picks is deterministic.

        `lane` (the CALLER's lane, migration 210): when given, the SAME day's picks of the OTHER lane come
        first — the spotlight's 10:00 pick must not be the main lane's 16:00 pick, nor the other way round —
        read by a second, bounded query (at most RUNS_PER_DAY_MAX rows: a day's own run of each lane and the owner's
        replacements, migration 215 — the other lane's replacements included); the caller's own lane on that day is
        never read (its pick is the one being made; a replacement reads its own lane's earlier picks through
        `replaced_scripts`). A same-day row whose lane does not read back counts as the other
        lane's (excluding more is the safe side). None (the digest's runway, and every caller before the lanes)
        reads exactly what it always did: strictly before `before`."""
        if limit <= 0:
            return []
        if lane is not None:
            lane = _check_lane(lane, op="recent_source_refs")
        res = await _exec(
            self.sb.table(SCRIPTS).select("run_date,source_ref,created_at")
            .lt("run_date", before.isoformat())
            .not_.is_("source_ref", "null")
            .order("run_date", desc=True)
            .limit(limit),
            op="recent_source_refs", before=before,
        )
        rows = [r for r in (getattr(res, "data", None) or []) if isinstance(r, dict) and r.get("source_ref")]
        rows.sort(key=lambda r: (str(r.get("run_date") or ""), str(r.get("created_at") or "")), reverse=True)
        refs = [str(r["source_ref"]) for r in rows]
        if lane is not None:
            same = await _exec(
                self.sb.table(SCRIPTS).select("run_date,source_ref,lane,created_at")
                .eq("run_date", before.isoformat())
                .not_.is_("source_ref", "null")
                .limit(RUNS_PER_DAY_MAX),
                op="recent_source_refs.same_day", before=before, lane=lane,
            )
            others = [r for r in (getattr(same, "data", None) or [])
                      if isinstance(r, dict) and r.get("source_ref") and _lane_rank(r) != RUN_LANES.index(lane)]
            others.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
            refs = [str(r["source_ref"]) for r in others] + refs
        return refs[:limit]

    async def script_tokens_between(self, start_date: Any, end_date: Any) -> List[Dict[str, Any]]:
        """`{run_date, lane, tokens_used, claude_usage}` (plus `replacement` for a replacement run's script, migration
        215 — a day's own run's row is byte for byte what it was) of the scripts dated `start_date`..`end_date`
        INCLUSIVE (ET days), oldest first (main before spotlight within a day) — the weekly cost line's Gemini
        and Claude read (Claude's tokens are inside `tokens_used`; `claude_usage` is NULL unless Claude billed —
        migration 206, which must be applied before this read is deployed; `lane` is migration 210's, the same
        for 210, and `replacement` 215's). Raw values: the caller validates them. One script per run (PK run_id) and
        one run per (day, lane, replacement) (UNIQUE (run_date, lane, replacement), migration 215) bound the read by
        the day count × RUNS_PER_DAY_MAX (review L7(c), accepted: looser than the old days × lanes for a window with no
        replacement); more rows than that, or two rows on one (day, lane, replacement) (a hand edit — possible in a
        sparse window too), cannot be told apart from a double count, so it RAISES instead of returning a sum that
        might count one twice. A row with no lane is the main lane's, one with no replacement a day's own run's (the
        column defaults); one whose replacement does not read back RAISES too. An inverted window reads nothing."""
        start, end = _as_date(start_date, "start_date"), _as_date(end_date, "end_date")
        if start > end:
            return []
        days = (end - start).days + 1
        bound = days * RUNS_PER_DAY_MAX
        res = await _exec(
            self.sb.table(SCRIPTS).select("run_date,lane,replacement,tokens_used,claude_usage")
            .gte("run_date", start.isoformat()).lte("run_date", end.isoformat())
            .order("run_date").limit(bound + 1),
            op="script_tokens_between", start=start, end=end,
        )
        rows: List[Dict[str, Any]] = []
        slots = []
        for r in getattr(res, "data", None) or []:
            if not isinstance(r, dict):
                continue
            try:
                replacement = run_replacement(r)
            except ValueError as e:
                raise MarketingRunError(f"script_tokens_between: a script dated {str(r.get('run_date'))[:10]} has a "
                                        f"replacement number that does not read back ({e}) — the cost line refuses to "
                                        "sum it") from e
            row = {"run_date": r.get("run_date"), "lane": r.get("lane") or RUN_LANE_MAIN,
                   "tokens_used": r.get("tokens_used"), "claude_usage": r.get("claude_usage")}
            if replacement >= 1:
                row["replacement"] = replacement
            rows.append(row)
            slots.append((str(row["run_date"]), str(row["lane"]), replacement))
        if len(rows) > bound or len(set(slots)) != len(slots):
            raise MarketingRunError(
                f"script_tokens_between: {len(rows)} scripts for the {days} days {start}..{end} and a (day, lane) "
                "holds two of one replacement number — the cost line refuses to sum them")
        rows.sort(key=lambda r: (str(r["run_date"]), _lane_rank(r), _replacement_rank(r)))
        return rows

    async def lane_scripts_between(self, start_date: Any, end_date: Any) -> List[Dict[str, Any]]:
        """The ACCEPTED scripts of EVERY lane dated `start_date`..`end_date` INCLUSIVE (ET days) — `{run_id,
        run_date, lane, replacement, source_ref, template_id, output}`, oldest day first, main before spotlight
        within a day and each lane's own run before its replacements — what the cross-lane exclusion reads
        (migration 210): the series another lane posted that day, and the lead company it drew in the last days.
        A row with no lane is the main lane's, one with no replacement a day's own run's (0); a replacement number
        that does not read back RAISES. Bounded by the day count × RUNS_PER_DAY_MAX (one script per run; a day's own
        run per lane plus the owner's replacements, migration 215 — review L7(c), accepted: looser than the old
        days × lanes for a window with no replacement): one row past that bound (a hand edit or a double count)
        RAISES (MarketingRunError) rather than return a list a caller could mistake for the whole window; so does a
        failed read — never a silent empty. An inverted window reads nothing."""
        start, end = _as_date(start_date, "start_date"), _as_date(end_date, "end_date")
        if start > end:
            return []
        bound = ((end - start).days + 1) * RUNS_PER_DAY_MAX
        res = await _exec(
            self.sb.table(SCRIPTS).select("run_id,run_date,lane,replacement,source_ref,template_id,output")
            .eq("status", "accepted")
            .gte("run_date", start.isoformat()).lte("run_date", end.isoformat())
            .order("run_date").limit(bound + 1),
            op="lane_scripts_between", start=start, end=end,
        )
        rows: List[Dict[str, Any]] = []
        for r in getattr(res, "data", None) or []:
            if not isinstance(r, dict):
                continue
            try:
                replacement = run_replacement(r)
            except ValueError as e:
                raise MarketingRunError(f"lane_scripts_between: run {str(r.get('run_id'))[:40]} has a replacement "
                                        f"number that does not read back ({e})") from e
            rows.append({"run_id": r.get("run_id"), "run_date": r.get("run_date"),
                         "lane": r.get("lane") or RUN_LANE_MAIN, "replacement": replacement,
                         "source_ref": r.get("source_ref"), "template_id": r.get("template_id"),
                         "output": r.get("output")})
        if len(rows) > bound:
            raise MarketingRunError(
                f"lane_scripts_between: more than {bound} accepted scripts for {start}..{end} — a day's own run per "
                "lane and its replacements cannot hold that many; refusing a list that may not be the whole window")
        rows.sort(key=lambda r: (str(r["run_date"]), _lane_rank(r), _replacement_rank(r)))
        return rows

    async def theme_scripts_between(self, start_date: Any, end_date: Any) -> List[Dict[str, Any]]:
        """`{run_id, run_date, lane, source_ref}` of every THEME script (`template_id` = theme_explainer, any status: a
        pick is a pick, as in `recent_source_refs`) with a ledger key, dated `start_date`..`end_date` INCLUSIVE (ET
        days), oldest first — the weekly theme post's ONE ledger read (`script_service._theme_ledger`), both lanes:
        the rotation's keys (news-v23 phase 3, `company_news_rules.THEME_HISTORY_DAYS` back) and, from each row's
        day and lane, the quiet-week backups the week already made (owner decision 2026-11-27: one a week,
        `selection.THEME_FALLBACKS_PER_WEEK`). A row with no lane is the main lane's (the column default). Its own
        bounded read, so the rotation sees its whole window whatever the other series post and however the posting days
        changed: at most one THEME script per (day, lane) — the bound (unchanged by migration 215: a replacement builds
        Money Map alone and never writes a theme script); one row past it (a hand edit) RAISES (MarketingRunError), as
        does a failed read — never a silent empty. An inverted window reads nothing."""
        start, end = _as_date(start_date, "start_date"), _as_date(end_date, "end_date")
        if start > end:
            return []
        bound = ((end - start).days + 1) * len(RUN_LANES)
        res = await _exec(
            self.sb.table(SCRIPTS).select("run_id,run_date,lane,source_ref")
            .eq("template_id", "theme_explainer")
            .gte("run_date", start.isoformat()).lte("run_date", end.isoformat())
            .not_.is_("source_ref", "null")
            .order("run_date").limit(bound + 1),
            op="theme_scripts_between", start=start, end=end,
        )
        rows = [r for r in (getattr(res, "data", None) or []) if isinstance(r, dict)]
        if len(rows) > bound:
            raise MarketingRunError(
                f"theme_scripts_between: more than {bound} theme scripts for {start}..{end} — one run per (day, lane) "
                "cannot hold that many; refusing a list that may not be the whole window")
        rows.sort(key=lambda r: str(r.get("run_date") or ""))
        return [{"run_id": r.get("run_id"), "run_date": r.get("run_date"), "lane": r.get("lane") or RUN_LANE_MAIN,
                 "source_ref": str(r["source_ref"])}
                for r in rows if isinstance(r.get("source_ref"), str) and r["source_ref"]]

    #: How many Money Map runs one step of `mm_anim_spoken_teach` reads at a time (bounds each `in` filter's URL).
    _MM_TEACH_CHUNK = 12

    async def mm_anim_spoken_teach(self, run_date: Any, *, exclude_run_id: Optional[str] = None) -> List[str]:
        """The teaching lines (`money_map_anim.TEACH_ORDER` ids) the last `money_map_anim.TEACH_HISTORY_POSTS` Money Map
        VIDEOS spoke (2026-12-06, the animated Money Map: a teaching line spoken in the last three posts is skipped —
        SPEC §8), newest first; a video that spoke none (static, a fallback, the plain variant) still counts as one of
        the three and adds nothing. No migration: three bounded reads of what is already stored —

        1. the ACCEPTED `money_map` scripts dated [run_date − TEACH_HISTORY_DAYS, run_date] (both lanes, replacements
           included; `exclude_run_id` — the run being built — never), newest first by (day, the lane's posting order:
           the spotlight is the morning post, the main lane later, a replacement after the run it replaced);
        2. those runs' `metadata.video_asset_id` — the video the run's `rendered` checkpoint NAMED (never "any ready
           video": a re-render can leave two);
        3. those assets: a `ready` VIDEO of that very run; its `metadata.mm_anim_teach` (absent or null: none spoken) —
           but a FALLBACK video (`mm_anim` False) is read by its NARRATION, which may still be the animated teaching
           variant (`_mm_teach_spoken_by_fallbacks`: what was spoken, never what was drawn).

        Walked in chunks of `_MM_TEACH_CHUNK` runs until three named videos are found. Every read through `_exec`: a
        failed read, an over-bound list or a row that does not read back RAISES (MarketingRunError) — the caller
        (`script_service._build_template_day`) turns that into "no teaching line today", never a lost day."""
        day = _as_date(run_date, "run_date")
        start = day - timedelta(days=money_map_anim.TEACH_HISTORY_DAYS)
        bound = ((day - start).days + 1) * RUNS_PER_DAY_MAX
        res = await _exec(
            self.sb.table(SCRIPTS).select("run_id,run_date,lane,replacement,template_id,status")
            .eq("template_id", MM_ANIM_SERIES).eq("status", "accepted")
            .gte("run_date", start.isoformat()).lte("run_date", day.isoformat())
            .order("run_date", desc=True).limit(bound + 1),
            op="mm_anim_spoken_teach.scripts", run_date=day,
        )
        rows = [r for r in (getattr(res, "data", None) or []) if isinstance(r, dict)]
        if len(rows) > bound:
            raise MarketingRunError(
                f"mm_anim_spoken_teach: more than {bound} Money Map scripts for {start}..{day} — refusing a history "
                "that may not be the whole window")
        for r in rows:
            if not isinstance(r.get("run_id"), str) or not r["run_id"]:
                raise MarketingRunError(f"mm_anim_spoken_teach: a Money Map script dated {str(r.get('run_date'))[:12]} "
                                        "has no run_id — its video cannot be read")
        rows = [r for r in rows if exclude_run_id is None or str(r["run_id"]) != str(exclude_run_id)]
        # newest first: the day, then the lane's posting order (spotlight = the morning post), then the replacement
        rows.sort(key=lambda r: (str(r.get("run_date") or ""), 0 if _lane_rank(r) else 1, _replacement_rank(r)),
                  reverse=True)
        spoken: List[str] = []
        counted = 0
        for at in range(0, len(rows), self._MM_TEACH_CHUNK):
            chunk = [str(r["run_id"]) for r in rows[at:at + self._MM_TEACH_CHUNK]]
            runs = await _exec(self.sb.table(RUNS).select("id,metadata").in_("id", chunk),
                               op="mm_anim_spoken_teach.runs", run_date=day)
            pointers: Dict[str, str] = {}
            for run in getattr(runs, "data", None) or []:
                meta = run.get("metadata") if isinstance(run, dict) else None
                pointer = meta.get("video_asset_id") if isinstance(meta, dict) else None
                if isinstance(pointer, str) and pointer:
                    pointers[str(run.get("id"))] = pointer
            videos: Dict[str, Dict[str, Any]] = {}
            if pointers:
                assets = await _exec(
                    self.sb.table(ASSETS).select("id,run_id,kind,status,metadata")
                    .in_("id", sorted(set(pointers.values()))),
                    op="mm_anim_spoken_teach.assets", run_date=day)
                videos = {str(a.get("id")): a for a in getattr(assets, "data", None) or [] if isinstance(a, dict)}
            named: Dict[str, Dict[str, Any]] = {}
            for run_id in chunk:
                video = videos.get(pointers.get(run_id, ""))
                if (video is None or video.get("kind") != "video" or video.get("status") != "ready"
                        or str(video.get("run_id")) != run_id):
                    continue            # no rendered video named (a skipped or failed day): not a post that spoke
                named[run_id] = video.get("metadata") if isinstance(video.get("metadata"), dict) else {}
                if counted + len(named) >= money_map_anim.TEACH_HISTORY_POSTS:
                    break               # only the videos this walk COUNTS are resolved: an older fallback past the
                                        # third post is never read, so it can never cost today's teaching line
            fallback_spoke = await self._mm_teach_spoken_by_fallbacks(named, day)
            for run_id in chunk:
                if run_id not in named:
                    continue
                meta = named[run_id]
                teach = (fallback_spoke.get(run_id) if meta.get(ASSET_METADATA_MM_ANIM) is False
                         else meta.get(ASSET_METADATA_MM_ANIM_TEACH))
                if isinstance(teach, str) and teach in money_map_anim.TEACH_ORDER:
                    spoken.append(teach)
                counted += 1
                if counted >= money_map_anim.TEACH_HISTORY_POSTS:
                    return spoken
        return spoken

    async def _mm_teach_spoken_by_fallbacks(self, named: Dict[str, Dict[str, Any]], day: date) -> Dict[str, Optional[str]]:
        """{run_id: the teaching line its narration SPOKE (or None)} for the named videos that declare `mm_anim` False
        — a FALLBACK video (fix pass 2026-12-06). A render fallback (`render_failed`, `timeout`, `oom`, `loudness`,
        `refused`, `interrupted`) draws the static frames over the ANIMATED narration, teaching line included, and its
        declaration cannot carry `mm_anim_teach` (the schema: a drawn animation only) — so what was SPOKEN is read from
        the narration itself: the video's `metadata.voice_asset_id` (a ready audio asset of that run, its words checked
        against the script when it registered), matched (`match_narration`) against that run's accepted script; the
        teaching variant (NARRATION_MM_ANIM_TEACH) spoke `mm_anim_variant(...)["teach"]`, any other narration (the
        `voice` fallback speaks today's build-up) spoke none. Two bounded reads, only when a fallback is among the
        named videos (none on an ordinary day). A pointer that does not resolve — no voice id, no ready audio asset
        of that run, no accepted script, words that match no allowed narration — RAISES (MarketingRunError): the
        caller then speaks no teaching line today, never a possible repeat."""
        fallbacks = {rid: meta for rid, meta in named.items() if meta.get(ASSET_METADATA_MM_ANIM) is False}
        if not fallbacks:
            return {}
        voice_ids = {rid: meta.get("voice_asset_id") for rid, meta in fallbacks.items()}
        bad = sorted(rid for rid, vid in voice_ids.items() if not (isinstance(vid, str) and vid))
        if bad:
            raise MarketingRunError(f"mm_anim_spoken_teach: the fallback video of run {bad[0]} names no voice asset — "
                                    "what its narration spoke cannot be read")
        runs = sorted(fallbacks)
        voices_res = await _exec(
            self.sb.table(ASSETS).select("id,run_id,kind,status,metadata").in_("id", sorted(set(voice_ids.values()))),
            op="mm_anim_spoken_teach.voices", run_date=day)
        voices = {str(a.get("id")): a for a in getattr(voices_res, "data", None) or [] if isinstance(a, dict)}
        scripts_res = await _exec(
            self.sb.table(SCRIPTS).select("run_id,run_date,output")
            .in_("run_id", runs).eq("template_id", MM_ANIM_SERIES).eq("status", "accepted"),
            op="mm_anim_spoken_teach.outputs", run_date=day)
        outputs = {str(r.get("run_id")): r for r in getattr(scripts_res, "data", None) or [] if isinstance(r, dict)}
        spoke: Dict[str, Optional[str]] = {}
        for rid in runs:
            voice = voices.get(str(voice_ids[rid]))
            voice_md = voice.get("metadata") if isinstance(voice, dict) and isinstance(voice.get("metadata"),
                                                                                       dict) else {}
            if (voice is None or voice.get("kind") != "audio" or voice.get("status") != "ready"
                    or str(voice.get("run_id")) != rid or not voice_md.get("words")):
                raise MarketingRunError(f"mm_anim_spoken_teach: the fallback video of run {rid} names a voice asset "
                                        "that is not a ready narration of that run")
            script = outputs.get(rid)
            output = script.get("output") if isinstance(script, dict) else None
            if not isinstance(output, dict):
                raise MarketingRunError(f"mm_anim_spoken_teach: run {rid} has no readable accepted Money Map script")
            got = [w for entry in voice_md["words"] if isinstance(entry, dict)
                   for w in spoken_words(str(entry.get("w", "")))]
            match = match_narration(output, got, _run_day_or_none(script))
            if match is None:
                raise MarketingRunError(f"mm_anim_spoken_teach: the narration of run {rid}'s fallback video matches "
                                        "none its script allows")
            variant = mm_anim_variant(output, match[0]) if match[0] == NARRATION_MM_ANIM_TEACH else None
            spoke[rid] = variant.get("teach") if variant is not None else None
        return spoke

    async def art_usage_between(self, start_date: Any, end_date: Any) -> List[Dict[str, Any]]:
        """`{run_date, lane, art}` of EVERY script dated `start_date`..`end_date` INCLUSIVE (ET days), whatever its
        status, oldest day first and main before spotlight within a day — the per-post art's spend read (workstream
        C: the monthly cap, `art_spend_between`; the weekly digest's art part). `art` is the raw `output.art` (None
        when the output is NULL or carries no art; an output that is not an object is passed through as `art`, so
        `art_spend_of` reads it as unreadable). The record and its usage ride in `marketing_scripts.output.art` (no
        migration), so this selects `run_date,lane,output` and extracts in Python — no PostgREST JSON-path alias
        (which the in-memory fakes could not model). NO one-row-per-day assumption: two lanes post on one day, and the
        owner's replacements add runs (migration 215). Bounded by the day count × RUNS_PER_DAY_MAX (one script per run;
        review L7(c), accepted: looser than the old days × lanes for a window with no replacement): one row past that
        bound RAISES (MarketingRunError) rather than return a sum that may miss rows — as does a failed read; never a
        silent empty. An inverted window reads nothing."""
        start, end = _as_date(start_date, "start_date"), _as_date(end_date, "end_date")
        if start > end:
            return []
        bound = ((end - start).days + 1) * RUNS_PER_DAY_MAX
        res = await _exec(
            self.sb.table(SCRIPTS).select("run_date,lane,output")
            .gte("run_date", start.isoformat()).lte("run_date", end.isoformat())
            .order("run_date").limit(bound + 1),
            op="art_usage_between", start=start, end=end,
        )
        rows: List[Dict[str, Any]] = []
        for r in getattr(res, "data", None) or []:
            if not isinstance(r, dict):
                rows.append({"run_date": None, "lane": RUN_LANE_MAIN, "art": r})     # unreadable, never skipped
                continue
            output = r.get("output")
            art = output.get("art") if isinstance(output, dict) else output
            rows.append({"run_date": r.get("run_date"), "lane": r.get("lane") or RUN_LANE_MAIN, "art": art})
        if len(rows) > bound:
            raise MarketingRunError(
                f"art_usage_between: more than {bound} scripts for {start}..{end} — a day's own run per lane and its "
                "replacements cannot hold that many; refusing a sum that may not be the whole window")
        rows.sort(key=lambda r: (str(r["run_date"] or ""), _lane_rank(r)))
        return rows

    async def art_spend_between(self, start_date: Any, end_date: Any) -> Dict[str, int]:
        """{micros, images, images_uncertain, runs} the per-post art of the scripts dated `start_date`..`end_date`
        INCLUSIVE spent (`art_usage_between` → `art_spend_of`) — the monthly cap's read (`script_service`).
        RAISES MarketingRunError on a failed or truncated read AND on any record whose spend cannot be read (a cap
        must never sum a guess: the caller makes no art, `budget_unreadable`). Two runs a day both count."""
        rows = await self.art_usage_between(start_date, end_date)
        spent = art_spend_of(rows)
        if spent is None:
            raise MarketingRunError(
                f"art_spend_between: an art record dated {start_date}..{end_date} has a spend that cannot be read — "
                "the month's art spend is unknown")
        return spent

    # replacement runs (migration 215, owner decision 2026-11-27: "🔄 Next company") ---------------------------------
    # The ONE writer of a replacement row is `public.marketing_request_replacement` (`request_replacement`); the ONE way
    # a rejected post returns to pending_review is `public.marketing_restore_replaced` (`restore_replaced`). Everything
    # else here is a bounded read, or the web's expiry step (amendment A10).

    async def replaced_scripts(self, run_date: Any, lane: str, *, below: int) -> List[Dict[str, Any]]:
        """`{run_id, replacement, source_ref, output}` of the scripts of the (`run_date`, `lane`) runs a replacement
        `below` replaces — replacements 0..below−1, oldest first — so its build excludes every record the day's lane
        already drew (`recent_source_refs` never reads the caller's own lane on its run date). One bounded read; it
        RAISES (MarketingRunError, naming the day, the lane and what is wrong) unless it holds EXACTLY `below` rows
        numbered 0..below−1, each with a non-empty `source_ref` — a replacement is never built on a guess about what it
        replaces (each replaced run was media_ready with an accepted script, which the request function requires). A
        failed read raises too. `below` must be an int 1..RUN_REPLACEMENT_MAX and `lane` one of RUN_LANES (ValueError /
        MarketingRequestInvalid, before any read)."""
        lane = _check_lane(lane, op="replaced_scripts")
        day = _as_date(run_date, "run_date")
        if type(below) is not int or not 1 <= below <= RUN_REPLACEMENT_MAX:
            raise ValueError(f"below must be an int 1..{RUN_REPLACEMENT_MAX}, not {str(below)[:40]!r}")
        res = await _exec(
            self.sb.table(SCRIPTS).select("run_id,replacement,source_ref,output")
            .eq("run_date", day.isoformat()).eq("lane", lane).lt("replacement", below)
            .order("replacement").limit(below + 1),
            op="replaced_scripts", run_date=day, lane=lane, below=below,
        )
        rows = [r for r in (getattr(res, "data", None) or []) if isinstance(r, dict)]
        out: List[Dict[str, Any]] = []
        for r in rows:
            try:
                number = run_replacement(r)
            except ValueError as e:
                raise MarketingRunError(f"replaced_scripts {day} lane {lane}: run {str(r.get('run_id'))[:40]} has a "
                                        f"replacement number that does not read back ({e})") from e
            ref = r.get("source_ref")
            if not isinstance(ref, str) or not ref.strip():
                raise MarketingRunError(f"replaced_scripts {day} lane {lane}: the script of replacement {number} (run "
                                        f"{str(r.get('run_id'))[:40]}) records no source_ref — what it drew is unknown")
            out.append({"run_id": r.get("run_id"), "replacement": number, "source_ref": ref, "output": r.get("output")})
        out.sort(key=lambda r: r["replacement"])
        numbers = [r["replacement"] for r in out]
        if numbers != list(range(below)):
            raise MarketingRunError(f"replaced_scripts {day} lane {lane}: replacement {below} replaces 0..{below - 1}, "
                                    f"the ledger holds scripts of {numbers} — refusing to build on a guess")
        return out

    async def count_replacements(self, run_date: Any) -> int:
        """How many replacement runs (replacement ≥ 1, both lanes) `run_date` holds — the review bot's best-effort read
        to hide "🔄 Next company" once the day's cap (REPLACEMENTS_PER_DAY) is spent. One indexed read bounded at
        RUNS_PER_DAY_MAX + 1 rows; the request function counts again under its lock and is the authority. A failed read
        raises MarketingRunError (the bot then shows the button and lets the tap decide)."""
        day = _as_date(run_date, "run_date")
        res = await _exec(
            self.sb.table(RUNS).select("id").eq("run_date", day.isoformat()).gte("replacement", 1)
            .limit(RUNS_PER_DAY_MAX + 1),
            op="count_replacements", run_date=day,
        )
        return len([r for r in (getattr(res, "data", None) or []) if isinstance(r, dict)])

    async def replacement_runs_between(self, start_date: Any, end_date: Any, *,
                                       statuses: Optional[Collection[str]] = None,
                                       unreported: bool = False) -> List[Dict[str, Any]]:
        """Every REPLACEMENT run (replacement ≥ 1, both lanes) dated `start_date`..`end_date` INCLUSIVE (ET days) —
        optionally only those in `statuses` (RUN_STATUSES values) and, with `unreported`, only those whose owner notice
        is not stamped yet (no `metadata.replacement_reported`): the web's expiry step and the review bot's notices read
        by STATE through it (amendment A10), never by date alone. Oldest day first, main before spotlight, by number.
        Bounded by the day count × REPLACEMENTS_PER_DAY (the request function's per-day cap over both lanes): one row
        past it (a hand edit) RAISES (MarketingRunError), as does a failed read — never a partial list. ValueError for
        an unknown status; an inverted window reads nothing."""
        start, end = _as_date(start_date, "start_date"), _as_date(end_date, "end_date")
        wanted: Optional[List[str]] = None
        if statuses is not None:
            if isinstance(statuses, str) or not all(isinstance(x, str) and x in RUN_STATUSES for x in statuses):
                raise ValueError(f"statuses must be RUN_STATUSES values, not {str(statuses)[:80]!r}")
            wanted = sorted(set(statuses))
        if start > end or wanted == []:
            return []
        bound = ((end - start).days + 1) * REPLACEMENTS_PER_DAY
        query = (self.sb.table(RUNS).select("*")
                 .gte("run_date", start.isoformat()).lte("run_date", end.isoformat()).gte("replacement", 1))
        if wanted is not None:
            query = query.in_("status", wanted)
        if unreported:
            query = query.is_(f"metadata->>{RUN_META_REPLACEMENT_REPORTED}", "null")
        res = await _exec(query.order("run_date").limit(bound + 1), op="replacement_runs_between",
                          start=start, end=end)
        rows = [r for r in (getattr(res, "data", None) or []) if isinstance(r, dict)]
        if len(rows) > bound:
            raise MarketingRunError(
                f"replacement_runs_between: more than {bound} replacement runs for {start}..{end} — "
                f"{REPLACEMENTS_PER_DAY} a day cannot hold that many; refusing a list that may not be the whole window")
        rows.sort(key=lambda r: (str(r.get("run_date") or ""), _lane_rank(r), _replacement_rank(r)))
        return rows

    async def expire_unclaimable_replacements(self, *, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """The web's expiry step (review L2 / amendment A10), run by the review cycle before its notices: close unrun
        (`skipped`, replacement_expired) every replacement of the last REPLACEMENT_WEB_LOOKBACK_DAYS ET days that no
        claim will ever run or finish — `replacement_expiry_problem`: an unstarted one whose spotlight lane is closed
        for its date, whose switch is off, or whose start window has passed (with a grace); any non-fresh one whose day
        is over or whose lane is closed — each by the same fenced CAS as the claim's gate (`_expire_replacement`), so a
        claim landing in between wins. The claim-side gate stays the second line, the claim's sweep the third. Never a
        run at `assets_ready` (its posts exist) and never one failed at its attempts cap. Returns the rows it closed.
        Best effort per row: a row whose number, lane, date or attempts do not read back is left alone (ERROR), a close
        that fails is retried next cycle (WARNING); a failed READ raises MarketingRunError (the caller logs it). The
        switch and each spotlight date's predicate are read at most once per call, and only when a row needs them."""
        now = now or datetime.now(timezone.utc)
        today = run_date_et(now)
        rows = await self.replacement_runs_between(today - timedelta(days=REPLACEMENT_WEB_LOOKBACK_DAYS), today,
                                                   statuses=_EXPIRABLE_REPLACEMENT_STATUSES)
        switch: List[bool] = []
        lane_problems: Dict[date, Optional[str]] = {}

        def switch_on() -> bool:
            if not switch:
                switch.append(selection.replacement_on())
            return switch[0]

        def lane_problem(day: date) -> Optional[str]:
            if day not in lane_problems:
                lane_problems[day] = selection.spotlight_day_problem(day)
            return lane_problems[day]

        closed: List[Dict[str, Any]] = []
        for row in rows:
            run_id = row.get("id")
            try:
                why = replacement_expiry_problem(row, now=now, switch_on=switch_on, lane_problem=lane_problem,
                                                 stale_seconds=int(settings.MARKETING_RUN_STALE_SECONDS))
            except ValueError as e:
                logger.error("marketing replacement expiry left run_id=%s run_date=%s alone — it does not read back "
                             "(%s)", run_id, str(row.get("run_date"))[:10], e)
                continue
            if why is None:
                continue
            try:
                done = await self._expire_replacement(row, now=now, why=why,
                                                      op="expire_unclaimable_replacements.close")
            except MarketingRunError as e:
                logger.warning("marketing replacement expiry could not close run_id=%s (%s: %s) — the next review "
                               "cycle retries", run_id, type(e).__name__, e)
                continue
            if done is not None:
                closed.append(done)
        return closed

    async def _replacement_rpc(self, name: str, params: Dict[str, Any], *, run_id: str) -> Any:
        """Call one of migration 215's functions and return its JSON answer. Every failure is a MarketingRunError
        (the review bot answers "Could not record that — tap again"), logged at ERROR with what to do: a 23505 means
        UNIQUE (run_date, lane) is back (migration 210 re-run after 215 — review L5; `_exec` re-raises a unique
        violation raw so a claim can adopt its winner, so it is caught HERE); PGRST202 / 42883 means the function is
        missing (215 not applied). Any other failure — a transport error after the COMMIT included — may have
        committed: the request function then answers the retry `requested` again with `replayed` (amendment A5)."""
        try:
            res = await _exec(self.sb.rpc(name, params), op=name, run_id=run_id)
        except Exception as e:
            if is_unique_violation(e):
                logger.error("marketing %s run_id=%s FAILED: UNIQUE (run_date, lane) is back — was 210 re-run after "
                             "215? (%s) — nothing was recorded", name, run_id, type(e).__name__)
                raise MarketingRunError(f"{name} run {run_id}: a unique violation on the replacement's claim key "
                                        "(UNIQUE (run_date, lane) is back — was 210 re-run after 215?)") from e
            if _missing_function(e):
                logger.error("marketing %s run_id=%s FAILED: the function is missing — apply migration 215 (%s: %s)",
                             name, run_id, type(e).__name__, e)
                raise MarketingRunError(f"{name} run {run_id}: the function is missing (apply migration 215)") from e
            logger.error("marketing %s run_id=%s FAILED (%s: %s) — it may have committed; a retry is answered from the "
                         "ledger", name, run_id, type(e).__name__, e, exc_info=not isinstance(e, MarketingRunError))
            if isinstance(e, MarketingRunError):
                raise
            raise MarketingRunError(f"{name} run {run_id}: {type(e).__name__}: {e}") from e
        return getattr(res, "data", None)

    async def request_replacement(self, run_id: str, *, by: str, now: datetime) -> ReplacementResult:
        """The owner's confirmed "🔄 Next company" on a Money Map run's review bundle (owner decision 2026-11-27).

        The web's own refusals come first, each before the function is called and none written:
        `switched_off` (MARKETING_REPLACE_ENABLED off), `money_map_off` (amendment A2: Money Map is switched off —
        MARKETING_NEWS_SERIES / MARKETING_CONTENT_CLASSES — so a replacement could never post), `not_found` (no such
        run, or not a run id — nothing read), `too_late` (now is past the lane's tap cutoff, `replacement_cutoff`, or
        not the run's own ET day), `lane_closed` (a spotlight run whose lane is closed for its date now: no claim would
        ever read the replacement). Then ONE call of `marketing_request_replacement(run, by, cutoff)`: in one
        transaction it rejects every pending post of the run and inserts the planned replacement row that the worker's
        next tick claims — or answers why not (REPLACEMENT_OUTCOMES).

        EXCEPT for a request that already LANDED (`replacement_request_landed`: the response was lost, or a second
        phone taps): it is answered from the ledger past every local refusal (review 2026-11-27) — the function is
        called with `p_not_after` = the start of the run's ET day whenever a local gate refused, so it can only read
        the replay back (or answer `too_late` / `already_replaced`), never plan a replacement the web refused. A
        replayed `requested` is returned as such; any other answer to that call returns the local refusal. The run is
        therefore read even when a switch is off; a failed read then answers the switch refusal (WARNING), never an
        error.

        Its answer is parsed strictly: an unknown outcome, or a `requested` answer without a canonical new run id,
        replacement n+1 and a day count in 1..REPLACEMENTS_PER_DAY, is a MarketingRunError (ERROR); a decision message
        id that is not a whole number, or a post id that is not a uuid, is dropped (WARNING) — the request stands.
        Every outcome is logged at INFO. MarketingRequestInvalid for an empty `by` or an unreadable lane / replacement
        on the run; MarketingRunError for a ledger or function failure (`_replacement_rpc`)."""
        if not isinstance(by, str) or not by.strip():
            raise MarketingRequestInvalid("request_replacement: `by` must name who asked")
        now = _as_instant(now, "now")
        switch_refusal: Optional[Tuple[str, str]] = None
        if not selection.replacement_on():
            switch_refusal = ("switched_off", "MARKETING_REPLACE_ENABLED is off")
        elif selection.replacement_chain_now() == (selection.SKIP,):
            switch_refusal = ("money_map_off", "Money Map is switched off: MARKETING_NEWS_SERIES / "
                                               "MARKETING_CONTENT_CLASSES")
        if not isinstance(run_id, str) or _canonical_uuid(run_id) != run_id:
            if switch_refusal is not None:
                logger.info("marketing replacement REFUSED run_id=%r outcome=%s by=%s (%s) — nothing read or written",
                            str(run_id)[:40], switch_refusal[0], by[:64], switch_refusal[1])
                return ReplacementResult(switch_refusal[0])
            logger.warning("marketing replacement REFUSED run_id=%r outcome=not_found by=%s: not a run id — nothing "
                           "read", str(run_id)[:40], by[:64])
            return ReplacementResult("not_found")
        try:
            run = await self.get_run(run_id)
        except MarketingRunError as e:
            if switch_refusal is None:
                raise
            logger.warning("marketing replacement REFUSED run_id=%s outcome=%s by=%s (%s) — the run could not be read "
                           "to tell a request that already landed (%s: %s); answered with the switch", run_id,
                           switch_refusal[0], by[:64], switch_refusal[1], type(e).__name__, e)
            return ReplacementResult(switch_refusal[0])
        if run is None:
            outcome = switch_refusal[0] if switch_refusal is not None else "not_found"
            logger.info("marketing replacement REFUSED run_id=%s outcome=%s by=%s", run_id, outcome, by[:64])
            return ReplacementResult(outcome)
        landed = replacement_request_landed(run)
        if switch_refusal is not None and not landed:
            logger.info("marketing replacement REFUSED run_id=%s outcome=%s by=%s (%s) — nothing written", run_id,
                        switch_refusal[0], by[:64], switch_refusal[1])
            return ReplacementResult(switch_refusal[0])
        lane = _lane_of(run, op="request_replacement")
        n = _replacement_of(run, op="request_replacement")
        run_date = self._run_day(run, op="request_replacement")
        cutoff = replacement_cutoff(run_date, lane)
        local: Optional[ReplacementResult] = None
        if switch_refusal is not None:
            local = ReplacementResult(switch_refusal[0])
        elif now >= cutoff or run_date_et(now) != run_date:
            local = ReplacementResult("too_late", run=run, cutoff=cutoff)
        elif lane == RUN_LANE_SPOTLIGHT:
            problem = selection.spotlight_day_problem(run_date)
            if problem is not None:
                local = ReplacementResult("lane_closed", detail=problem, run=run, cutoff=cutoff)
        if local is not None and not landed:
            logger.info("marketing replacement REFUSED run_id=%s run_date=%s lane=%s outcome=%s by=%s (taps closed %s; "
                        "%s)", run_id, run_date, lane, local.outcome, by[:64], cutoff.isoformat(), local.detail)
            return local
        # A local refusal of a request that already landed: the function may only read the replay back — a cutoff at
        # the start of the run's own ET day makes any other path `too_late` (or `already_replaced`), never a write.
        not_after = cutoff if local is None else _closed_cutoff(run_date)
        data = await self._replacement_rpc(
            REPLACEMENT_REQUEST_RPC,
            {"p_run_id": run_id, "p_by": by[:64], "p_not_after": not_after.isoformat()},
            run_id=run_id,
        )
        try:
            result = _parse_replacement_answer(data, n=n, run=run, cutoff=cutoff)
        except ValueError as e:
            logger.error("marketing replacement run_id=%s run_date=%s lane=%s: the request function's answer does not "
                         "read back (%s) — treated as not recorded", run_id, run_date, lane, e)
            raise MarketingRunError(f"request_replacement run {run_id}: unreadable answer ({e})") from e
        if local is not None and not (result.outcome == "requested" and result.replayed):
            logger.info("marketing replacement REFUSED run_id=%s run_date=%s lane=%s outcome=%s by=%s (taps closed %s; "
                        "%s) — the ledger answered %s, nothing written", run_id, run_date, lane, local.outcome, by[:64],
                        cutoff.isoformat(), local.detail, result.outcome)
            return local
        if result.outcome == "requested":
            logger.info("marketing replacement REQUESTED run_id=%s run_date=%s lane=%s new_run_id=%s replacement=%s "
                        "today=%s rejected=%d replayed=%s status=%s by=%s%s", run_id, run_date, lane, result.run_id,
                        result.replacement, result.replacements_today, len(result.rejected_post_ids), result.replayed,
                        result.status, by[:64],
                        f" (answered from the ledger past the local refusal {local.outcome})" if local else "")
        else:
            logger.info("marketing replacement REFUSED run_id=%s run_date=%s lane=%s outcome=%s status=%s detail=%s "
                        "by=%s", run_id, run_date, lane, result.outcome, result.status, result.detail, by[:64])
        return result

    async def restore_replaced(self, run_id: str, *, by: str, now: datetime) -> RestoreResult:
        """"↩ Post {SYM} after all" (amendment A1): put back to pending_review exactly the posts a replacement request
        rejected on run `run_id`, through ONE call of `marketing_restore_replaced(run, by, now)` — only while the run is
        still media_ready, its replacement is over with NO post, and it is still the run's own ET day (until its end,
        `restore_closes` — never the tap cutoff; the function's own checks; RESTORE_OUTCOMES). Reads NO switch: the
        original may be posted after replacing was switched off. A replay answers `restored` with `replayed`, never a
        second write.
        `not_found` (no such run, or not a run id) never calls the function. Its answer is parsed strictly (an unknown
        outcome or a non-bool `replayed` is a MarketingRunError, ERROR); a post id that is not a uuid is dropped
        (WARNING). Every outcome logged at INFO. MarketingRequestInvalid for an empty `by`; MarketingRunError for a
        ledger or function failure (`_replacement_rpc`)."""
        if not isinstance(by, str) or not by.strip():
            raise MarketingRequestInvalid("restore_replaced: `by` must name who asked")
        now = _as_instant(now, "now")
        if not isinstance(run_id, str) or _canonical_uuid(run_id) != run_id:
            logger.warning("marketing restore REFUSED run_id=%r outcome=not_found by=%s: not a run id — nothing read",
                           str(run_id)[:40], by[:64])
            return RestoreResult("not_found")
        run = await self.get_run(run_id)
        if run is None:
            logger.info("marketing restore REFUSED run_id=%s outcome=not_found by=%s", run_id, by[:64])
            return RestoreResult("not_found")
        try:
            cutoff: Optional[datetime] = restore_closes(date.fromisoformat(str(run.get("run_date"))[:10]))
        except ValueError:
            cutoff = None    # only the toast's time; the function judges the day itself
        data = await self._replacement_rpc(
            REPLACEMENT_RESTORE_RPC, {"p_run_id": run_id, "p_by": by[:64], "p_now": now.isoformat()}, run_id=run_id)
        try:
            result = _parse_restore_answer(data, run=run, cutoff=cutoff)
        except ValueError as e:
            logger.error("marketing restore run_id=%s: the restore function's answer does not read back (%s) — treated "
                         "as not recorded", run_id, e)
            raise MarketingRunError(f"restore_replaced run {run_id}: unreadable answer ({e})") from e
        logger.info("marketing restore run_id=%s run_date=%s lane=%s outcome=%s posts=%d replayed=%s status=%s by=%s",
                    run_id, str(run.get("run_date"))[:10], run.get("lane") or RUN_LANE_MAIN, result.outcome,
                    len(result.post_ids), result.replayed, result.status, by[:64])
        return result

    @staticmethod
    def _run_day(run: Dict[str, Any], *, op: str) -> date:
        """A run row's `run_date` as a date — a ledger row whose date does not read back is a MarketingRunError
        (logged at ERROR with the run id), never a guessed day."""
        try:
            return date.fromisoformat(str(run.get("run_date"))[:10])
        except ValueError as e:
            logger.error("marketing %s run_id=%s: run_date %r does not read back", op, run.get("id"),
                         str(run.get("run_date"))[:40])
            raise MarketingRunError(f"{op}: run {run.get('id')} has an unreadable run_date") from e


#: SQLSTATE / PostgREST codes meaning a function does not exist (migration 215 not applied).
_MISSING_FUNCTION_CODES = frozenset({"PGRST202", "42883"})


def _missing_function(exc: BaseException) -> bool:
    """Does the exception (or one it was raised from) carry a STRUCTURED code saying the called function does not exist
    — never its text (a Cloudflare Ray ID can hold "42883": `smart_link._looks_missing`)."""
    seen = 0
    cur: Optional[BaseException] = exc
    while cur is not None and seen < 8:
        code = getattr(cur, "code", None)
        if isinstance(code, str) and code.strip().upper() in _MISSING_FUNCTION_CODES:
            return True
        cur = cur.__cause__ or cur.__context__
        seen += 1
    return False


def _uuid_list(raw: Any, *, what: str) -> Tuple[str, ...]:
    """A JSON list of canonical uuids from a 215 function's answer; anything else in it is dropped with a WARNING (the
    decision it describes was already recorded). None / absent is the empty list; a non-list is a ValueError."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError(f"{what} is {type(raw).__name__}, not a list")
    kept = tuple(x for x in raw if isinstance(x, str) and _canonical_uuid(x) == x)
    if len(kept) != len(raw):
        logger.warning("marketing replacement answer: dropped %d %s entr(ies) that are not uuids", len(raw) - len(kept),
                       what)
    return kept


def _message_ids(raw: Any) -> Tuple[int, ...]:
    """Decision message ids from the request's answer (amendment A6): whole numbers only (never a bool, a string or a
    float) — anything else is dropped with a WARNING; a non-list is a ValueError."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError(f"review_message_ids is {type(raw).__name__}, not a list")
    kept = tuple(x for x in raw if type(x) is int)
    if len(kept) != len(raw):
        logger.warning("marketing replacement answer: dropped %d decision message id(s) that are not whole numbers",
                       len(raw) - len(kept))
    return kept


def _known_status(raw: Any) -> Optional[str]:
    return raw if isinstance(raw, str) and raw in RUN_STATUSES else None


def _parse_replacement_answer(data: Any, *, n: int, run: Dict[str, Any], cutoff: datetime) -> ReplacementResult:
    """`marketing_request_replacement`'s JSON answer as a ReplacementResult. ValueError when it does not read back: not
    an object, an outcome outside REPLACEMENT_OUTCOMES, or a `requested` answer without a canonical new run id,
    replacement n + 1, a day count in 1..REPLACEMENTS_PER_DAY and a bool `replayed`. A replay's `status` (the
    replacement's now) outside RUN_STATUSES reads as None (unknown — the bot then words it as still coming)."""
    if not isinstance(data, dict):
        raise ValueError(f"the answer is {type(data).__name__}, not an object")
    outcome = data.get("outcome")
    if outcome not in REPLACEMENT_OUTCOMES:
        raise ValueError(f"unknown outcome {str(outcome)[:40]!r}")
    if outcome == "requested":
        new_id = data.get("run_id")
        if not isinstance(new_id, str) or _canonical_uuid(new_id) != new_id:
            raise ValueError(f"run_id {str(new_id)[:40]!r} is not a canonical uuid")
        replacement = data.get("replacement")
        if type(replacement) is not int or replacement != n + 1:
            raise ValueError(f"replacement {str(replacement)[:40]!r} is not {n + 1}")
        today = data.get("replacements_today")
        if type(today) is not int or not 1 <= today <= REPLACEMENTS_PER_DAY:
            raise ValueError(f"replacements_today {str(today)[:40]!r} is not 1..{REPLACEMENTS_PER_DAY}")
        replayed = data.get("replayed")
        if type(replayed) is not bool:
            raise ValueError(f"replayed {str(replayed)[:40]!r} is not a bool")
        ref = data.get("from_source_ref")
        return ReplacementResult(
            "requested", run_id=new_id, replacement=replacement, replacements_today=today,
            rejected_post_ids=_uuid_list(data.get("rejected_post_ids"), what="rejected_post_ids"),
            review_message_ids=_message_ids(data.get("review_message_ids")),
            from_source_ref=ref if isinstance(ref, str) else None, replayed=replayed,
            # a replay says what became of the replacement (its status NOW); a fresh request planned it
            status=_known_status(data.get("status")) if replayed else None, run=run, cutoff=cutoff)
    if outcome == "already_replaced":
        newest = data.get("run_id")
        number = data.get("replacement")
        return ReplacementResult(
            outcome, run_id=newest if isinstance(newest, str) and _canonical_uuid(newest) == newest else None,
            replacement=number if type(number) is int and 1 <= number <= RUN_REPLACEMENT_MAX else None,
            status=_known_status(data.get("status")), run=run, cutoff=cutoff)
    if outcome == "not_ready":
        return ReplacementResult(outcome, status=_known_status(data.get("status")), run=run, cutoff=cutoff)
    if outcome == "member_decided":
        statuses = data.get("statuses")
        return ReplacementResult(outcome, detail=statuses[:120] if isinstance(statuses, str) else None, run=run,
                                 cutoff=cutoff)
    if outcome == "cap_reached":
        today = data.get("today")
        return ReplacementResult(outcome, replacements_today=today if type(today) is int and today >= 0 else None,
                                 run=run, cutoff=cutoff)
    return ReplacementResult(outcome, run=run, cutoff=cutoff)


def _parse_restore_answer(data: Any, *, run: Dict[str, Any], cutoff: Optional[datetime]) -> RestoreResult:
    """`marketing_restore_replaced`'s JSON answer as a RestoreResult. ValueError when it does not read back: not an
    object, an outcome outside RESTORE_OUTCOMES, or a `restored` answer without a bool `replayed`."""
    if not isinstance(data, dict):
        raise ValueError(f"the answer is {type(data).__name__}, not an object")
    outcome = data.get("outcome")
    if outcome not in RESTORE_OUTCOMES:
        raise ValueError(f"unknown outcome {str(outcome)[:40]!r}")
    if outcome == "restored":
        replayed = data.get("replayed")
        if type(replayed) is not bool:
            raise ValueError(f"replayed {str(replayed)[:40]!r} is not a bool")
        return RestoreResult(outcome, post_ids=_uuid_list(data.get("post_ids"), what="post_ids"), replayed=replayed,
                             run=run, cutoff=cutoff)
    attempts = data.get("attempts")
    return RestoreResult(outcome, status=_known_status(data.get("status")),
                         attempts=attempts if type(attempts) is int and attempts >= 0 else None, run=run, cutoff=cutoff)


def _is_storage_conflict(exc: BaseException) -> bool:
    """A Storage upload refused because the key already holds an object (`x-upsert: false`): storage3's
    `StorageApiError` with status 409 / error "Duplicate" (the status arrives as an int or a string)."""
    status = str(getattr(exc, "status", "") or getattr(exc, "statusCode", "") or "").strip()
    code = str(getattr(exc, "code", "") or "").lower()
    return status == "409" or code in ("duplicate", "409") or "'statuscode': 409" in str(exc).lower()


async def sb_exec_storage(fn):
    """Storage calls are sync too; run them off the loop like `sb_exec` does for PostgREST."""
    import asyncio

    return await asyncio.to_thread(fn)


#: ONE more try for a Storage call that died on a dropped connection (2026-11-26: the first spotlight run's four logo
#: calls — three uploads and one LIST — all failed in the same millisecond with httpx `RemoteProtocolError: Server
#: disconnected`, and the picture drew five wordmarks). The shared Supabase client keeps a pooled HTTP/2 connection to
#: Storage that the gateway can idle-close; every request that reuses it then fails at once. httpx discards the dead
#: connection on that error, so the retry opens a fresh one. Only fast transport failures (`httpx.TransportError` but
#: never a timeout, anywhere in the exception's cause chain) are retried — never an HTTP answer (a 4xx/5xx, a 409).
STORAGE_TRANSPORT_RETRY_DELAY_SECONDS = 0.25


def _is_storage_transport_error(exc: BaseException) -> bool:
    """True when `exc` — or anything in its __cause__ / __context__ chain — is an httpx transport failure that fails
    FAST (the connection dropped or could not be opened), i.e. the request may never have been answered. A TIMEOUT is
    not retried (review of 2026-11-27): storage3 waits 20 s a call, so a retry would only double a hang the template
    build's budget cannot afford."""
    import httpx

    seen = set()
    e: Optional[BaseException] = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, httpx.TimeoutException):
            return False
        if isinstance(e, httpx.TransportError):
            return True
        e = e.__cause__ or e.__context__
    return False


async def sb_exec_storage_retrying(fn, *, what: str):
    """`sb_exec_storage(fn)`, tried once more after a transport failure (STORAGE_TRANSPORT_RETRY_DELAY_SECONDS apart);
    any other exception, and a second failure of any kind, propagates unchanged. Only for calls that are safe to repeat:
    a LIST, or an `x-upsert: false` upload (a first attempt that landed answers the retry with a 409 conflict, which
    the caller already reads as "stored by a concurrent writer" and re-checks)."""
    import asyncio

    try:
        return await sb_exec_storage(fn)
    except Exception as e:
        if not _is_storage_transport_error(e):
            raise
        logger.warning("marketing storage: %s hit a dropped connection (%s: %s) — one retry on a fresh connection",
                       what, type(e).__name__, str(e)[:160])
    await asyncio.sleep(STORAGE_TRANSPORT_RETRY_DELAY_SECONDS)
    return await sb_exec_storage(fn)


_service: Optional[MarketingRunService] = None


def get_marketing_run_service() -> MarketingRunService:
    global _service
    if _service is None:
        _service = MarketingRunService()
    return _service
