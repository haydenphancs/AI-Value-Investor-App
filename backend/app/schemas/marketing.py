"""
Marketing engine schemas — the internal worker API contract (SYSTEM_DESIGN_GUIDELINES §12).

These are consumed by ONE client: `marketing/main.py`, the media worker. iOS never
sees them, so there is no Swift parity test to keep — but the worker is a separate deploy
(its own Railway service and image), so a renamed field here IS a wire break just the same.
Keep field names stable; add, don't rename.

Dates travel as ISO strings (`YYYY-MM-DD`), timestamps as ISO-8601 strings, ids as UUID
strings — the same conventions as every other schema in this folder.
"""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import date
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

logger = logging.getLogger(__name__)

# Kept in lockstep with the CHECK constraints in migration 170. The service validates against
# these before touching the database so a typo fails with a 422 that names the field rather
# than a 23514 that names nothing.
RUN_STATUSES = ("planned", "in_progress", "media_ready", "published", "failed", "skipped")
RUN_STAGES = ("planned", "selected", "scripted", "voiced", "rendered", "assets_ready")
#: `marketing_runs.content_class` — the LATEST migration that ADDs
#: `marketing_runs_content_class_check` (190; 170 created it inline with A and C). A = the Learn
#: lesson (writer + judge); C = reportorial-filings templates; F = company-fundamentals templates
#: (drop 2, "Company Weekly"). The column is an informational MIRROR: the class that gates a post is
#: `selection.content_class_of(marketing_scripts.template_id)`.
CONTENT_CLASSES = ("A", "C", "F")
#: The template ("news") classes: composed by code from an as-filed record, never by the writer.
NEWS_CLASSES = ("C", "F")
#: `marketing_runs.lane` / `marketing_scripts.lane` (migration 210, owner decision 2026-11-15: "Add a second
#: daily post"). A day holds at most one run per lane — the claim is UNIQUE (run_date, lane). MAIN is the
#: afternoon run every day has had since migration 170 (its claiming INSERT never sends the column, which
#: defaults to it); SPOTLIGHT is the second, morning run on MARKETING_SPOTLIGHT_WEEKDAYS, claimed through its
#: own route. Pinned == both lane CHECKs of migration 210 (tests/test_marketing_run_service.py).
RUN_LANE_MAIN = "main"
RUN_LANE_SPOTLIGHT = "spotlight"
RUN_LANES = (RUN_LANE_MAIN, RUN_LANE_SPOTLIGHT)
#: The weekend-review lanes (migration 222, owner decision 2026-12-19): up to two stories a day the owner approved on the
#: laptop page. The WEB writes these runs when a story's time comes (`studio_service`); no worker can claim one, and
#: they have no script row — so RUN_LANES, which sizes the claims and the script reads, stays the two worker lanes.
STUDIO_LANES = ("studio_a", "studio_b")
#: Every lane a `marketing_runs` row or a post key may name (== migration 222's CHECK).
LEDGER_LANES = RUN_LANES + STUDIO_LANES

# ── Replacement runs (migration 215, owner decision 2026-11-27: "Full replacement … Max 2 replacements a day. Money
# Map posts only."). The review bot's "🔄 Next company" asks for a NEW run of the same (day, lane) — replacement 1 or
# 2 — through ONE Postgres function that rejects the original's pending posts and inserts the planned row in one
# transaction; "↩ Post {SYM} after all" undoes it through a second one while the replacement made no post. Every value
# below is pinned equal to the SQL by tests/test_marketing_replacement_sql.py.
#: `marketing_runs.replacement` CHECK (replacement BETWEEN 0 AND 2), per (day, lane); also the request's `c_max`.
RUN_REPLACEMENT_MAX = 2
#: The request's `c_per_day`: replacement rows per ET day over BOTH lanes. A replacement that found nothing still used
#: its slot, so the cap cannot loop.
REPLACEMENTS_PER_DAY = 2
#: The most runs (so scripts: one per run) one ET day can hold — every per-day read bound derives from it.
RUNS_PER_DAY_MAX = len(RUN_LANES) + REPLACEMENTS_PER_DAY
#: The request's `c_series`: only a Money Map run may be replaced, and a replacement only ever posts Money Map.
REPLACEABLE_SERIES: Tuple[str, ...] = ("money_map",)
#: A replacement's own attempts cap (the claim takes min(this, MARKETING_MAX_RUN_ATTEMPTS)); the restore's
#: `c_max_attempts` (a `failed` replacement below it may still be re-claimed and post, so it cannot be restored).
REPLACEMENT_MAX_ATTEMPTS = 2
#: `public.marketing_request_replacement(p_run_id, p_by, p_not_after)` — every `outcome` it can return.
REPLACEMENT_REQUEST_RPC = "marketing_request_replacement"
REPLACEMENT_OUTCOMES: Tuple[str, ...] = ("requested", "not_found", "too_late", "already_replaced", "not_ready",
                                         "not_money_map", "member_decided", "nothing_pending", "cap_reached")
#: Refusals the web answers BEFORE calling the function (never an SQL outcome): the replace switch is off; the
#: spotlight lane is closed for the run's date (no claim would ever read the row); Money Map is switched off
#: (MARKETING_NEWS_SERIES / MARKETING_CONTENT_CLASSES), so the replacement could never post. "too_late" is checked
#: on both sides and is an SQL outcome. A run whose request already LANDED (`run_service.replacement_request_landed`)
#: is asked of the function anyway — with a cutoff that has passed, so it can only read the replay back — and the
#: local refusal answers only when that is not a replay (review 2026-11-27: a lost response retried late).
REPLACEMENT_REFUSALS_LOCAL: Tuple[str, ...] = ("switched_off", "lane_closed", "money_map_off")
#: The request's blocking set: a run with a post in ANY of these is final for today (every status from which a post
#: can reach, or has reached, a platform). pending_review, rejected and skipped never post.
REPLACEMENT_BLOCKING_POST_STATUSES: Tuple[str, ...] = ("approved", "queued", "published", "failed", "retracted")
#: `public.marketing_restore_replaced(p_run_id, p_by, p_now)` — every `outcome` it can return. A second restore of
#: the same run answers `restored` with `replayed: true` (read back, never a second write).
REPLACEMENT_RESTORE_RPC = "marketing_restore_replaced"
RESTORE_OUTCOMES: Tuple[str, ...] = ("restored", "not_found", "not_restorable", "replacement_running",
                                     "replacement_has_posts", "too_late")
#: A replacement in one of these statuses can never post again (no claim takes it), so its original may be restored
#: when it made no post; a `failed` one counts only at REPLACEMENT_MAX_ATTEMPTS.
RESTORE_FINAL_RUN_STATUSES: Tuple[str, ...] = ("skipped", "published", "media_ready")
#: `marketing_runs.metadata.skip_reason` of a replacement closed unrun (server-written), and why it was.
REPLACEMENT_SKIP_REASON = "replacement_expired"
REPLACEMENT_EXPIRED_WHY: Tuple[str, ...] = ("start_window_closed", "day_over", "switched_off", "lane_closed")
#: Server-owned run metadata keys of the feature (all in SERVER_OWNED_RUN_METADATA): on the REPLACED run, who asked
#: and what it became (`replaced_by`) and, after a restore, `restored_from`; on the REPLACEMENT, what it replaces
#: (`replacement_request`, never the owner's id — the worker reads this row), that the owner was told how it ended
#: (`replacement_reported`) and why it was closed unrun (`replacement_expired`).
RUN_META_REPLACED_BY = "replaced_by"
RUN_META_REPLACEMENT_REQUEST = "replacement_request"
RUN_META_REPLACEMENT_REPORTED = "replacement_reported"
RUN_META_REPLACEMENT_EXPIRED = "replacement_expired"
RUN_META_RESTORED_FROM = "restored_from"

#: `output.authorship` of a template package (the writer's packages are "ai", or carry none).
TEMPLATE_AUTHORSHIP = "template"
#: The one `output.video_layout` value: one text card per narration line, after an opening card.
VIDEO_LAYOUT_PER_LINE = "per_line"


def parse_content_classes(raw: Any) -> FrozenSet[str]:
    """The enabled content classes from a `MARKETING_CONTENT_CLASSES` value. Pure, never raises.

    Comma-separated, each token stripped and upper-cased; an unknown token is DROPPED (logged
    ERROR) and "A" is ALWAYS included — the lesson is every chain's tail and Saturday's series, so
    a typo can only narrow the week to lessons, never open a class or fail the request. A non-string
    (or None) reads as {"A"}."""
    if not isinstance(raw, str):
        if raw is not None:
            logger.error("MARKETING_CONTENT_CLASSES: not a string (%s) — using A only", type(raw).__name__)
        return frozenset({"A"})
    tokens = {t.strip().upper() for t in raw.split(",") if t.strip()}
    unknown = sorted(tokens - set(CONTENT_CLASSES))
    if unknown:
        logger.error("MARKETING_CONTENT_CLASSES: ignored unknown class(es) %s",
                     ",".join(t[:16] for t in unknown[:10]))
    return frozenset((tokens & set(CONTENT_CLASSES)) | {"A"})
ASSET_KINDS = (
    "manifest", "script", "audio", "podcast_audio", "video", "card", "carousel", "caption", "blog",
)
ASSET_STATUSES = ("pending_upload", "ready", "failed")
POST_PLATFORMS = (
    "tiktok", "youtube", "instagram", "facebook", "linkedin", "threads", "bluesky", "x",
    "pinterest", "mastodon", "podcast", "blog", "hashnode", "devto",
)
POST_FORMATS = ("video", "carousel", "image", "text", "podcast", "article")
POST_STATUSES = (
    "pending_review", "approved", "rejected", "queued", "published", "failed", "skipped",
    "retracted",
)

# Extensions the worker may register, with the content type each one is served as. The
# bucket's `allowed_mime_types` is the same list; keep them together (the LATEST migration that
# sets it — 173 — is what `test_marketing_run_service` compares against).
#
# 173 dropped html/txt/md: the worker is the least-trusted process in the engine, and a PUBLIC
# bucket that accepts text/html lets a compromised worker host a phishing page under the brand.
# Drafts (script, captions) live in `marketing_scripts`, never in the bucket.
ASSET_EXTENSIONS: Dict[str, str] = {
    "mp4": "video/mp4",
    "png": "image/png",
    "jpg": "image/jpeg",
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "json": "application/json",
}

#: Asset kinds the WORKER may register. `script` / `caption` / `blog` stay in the CHECK list
#: (migration 170) but are server-authored: the worker renders media, it never supplies copy.
WORKER_ASSET_KINDS = ("manifest", "audio", "podcast_audio", "video", "card", "carousel")

#: Which extensions each asset kind may carry. Checked at registration, so a `video` row can
#: never point at a `.json` object (or the run's manifest pass itself off as a video). Every
#: kind in ASSET_KINDS has an entry; every extension is in ASSET_EXTENSIONS.
ASSET_KIND_EXTENSIONS: Dict[str, Tuple[str, ...]] = {
    "manifest": ("json",),
    "audio": ("mp3", "m4a"),
    "podcast_audio": ("mp3", "m4a"),
    "video": ("mp4",),
    "card": ("png", "jpg"),
    "carousel": ("png", "jpg"),
    # server-authored kinds (never registered by the worker)
    "script": ("json",),
    "caption": ("json",),
    "blog": ("json",),
}

#: Statuses the WORKER may write on its own run (PATCH /runs/{id}). `in_progress` / `planned`
#: belong to the claim, `published` to the web-side publisher.
WORKER_RUN_STATUSES = ("failed", "skipped", "media_ready")

#: Metadata keys the server owns on `marketing_runs.metadata`; a worker PATCH may not write
#: them (`run_service.update_run` drops them, logged WARNING). `claim_nonce` is trusted by
#: `decide_claim` AHEAD of the attempts cap; `closed` is `close_finished_runs`' record of why it
#: closed a run (`close_summary`), which the weekly digest prints — a worker-written one would
#: let the least-trusted process explain a day it did not close. `worker_capabilities` is what the
#: worker HOLDING the run declared it can render, recorded by the claim (below) — a PATCH that could
#: rewrite it would let any worker talk the server into freezing formats it cannot produce.
#: `series` / `series_trail` (drop 2) are the day's news series and the fallback chain that reached
#: it, mirrored from the script's fact sheet by `script_service._heal_mirror` — the digest and the
#: review bundle print them, so the worker must not be able to rewrite why the day says what it says.
#: Migration 215 (appended LAST): the replacement keys (RUN_META_*, above) — written by the two SQL functions and the
#: web's expiry / notice steps, never by the worker, which holds a replacement row and would otherwise be able to
#: rewrite what it replaces or silence the owner's notice.
SERVER_OWNED_RUN_METADATA = ("claim_nonce", "closed", "worker_capabilities", "series", "series_trail",
                             RUN_META_REPLACED_BY, RUN_META_REPLACEMENT_REQUEST, RUN_META_REPLACEMENT_REPORTED,
                             RUN_META_REPLACEMENT_EXPIRED, RUN_META_RESTORED_FROM)

#: What a worker may declare it can render (`RunClaimRequest.capabilities`; drop 1, 2026-10-09). The
#: claim records the declaration on the run (`metadata.worker_capabilities`, server-owned), REPLACING
#: the previous holder's on a re-claim, and `script_service` freezes `image` formats only for a run
#: whose holder declared WORKER_CAPABILITY_POST_IMAGE when the accepted output is written — an older
#: worker image (no declaration) keeps the text posts it can make instead of losing the day to a 422.
#: WORKER_CAPABILITY_NEWS_TEMPLATES (drop 2a): the worker draws a TEMPLATE script — the per-line video
#: with its opening card, the `image_spec` post image, the logos. `script_service._select` starts a
#: news chain only for a run whose holder declared it; any other holder (a drop-1 image: a rollback, or
#: the web deployed first) gets the day's LESSON, never a template it would draw as a lesson (the
#: person's name on the first frame, alt text on the image).
#: WORKER_CAPABILITY_LAYOUTS_2B (drop 2b, 2026-10-10): the worker also draws the template image layouts
#: WORKER_LAYOUTS_2B (`pair` — company_stakes, `grid` — theme_explainer). A drop-2a image declares
#: `news_templates` but not this, and refuses a pair / grid image loudly (a failed day): so
#: `script_service._select` drops every series whose image is a 2b layout from the day's chain when the
#: holder did not declare it (WARNING; the chain falls through to its next series, as a refused series
#: does), and `_frozen_output` freezes a 2b-layout template's posts as TEXT under such a holder (a
#: re-claim by an older image during the build). The deploy order of the web and the worker then never
#: matters: a missing capability costs the series, never the day.
#: WORKER_CAPABILITY_VIDEO_V2 (Batch 2, 2026-10-19, "first seconds"): the worker draws the VIDEO_FEATURES
#: the server froze into the run's accepted output (`output.video_features`, sent in the script read-back)
#: — a lesson's HOOK card, a template's DATA card, the push-in on card 0 — and the end card the read-back
#: names (`end_card_cta`). `script_service` freezes a non-empty `video_features` only for a run whose holder
#: declared it at write time: an older worker gets [] and renders today's video. A feature only ALLOWS
#: more on-screen strings (`run_service._check_onscreen_text`), it never requires one, so a holder change
#: after the freeze (either way) costs the feature at most, never the day.
#: WORKER_CAPABILITY_LAYOUT_FEATURE (2026-11-15, the spotlight series): the worker draws the `feature`
#: template image (WORKER_LAYOUTS_FEATURE: the art band with the kicker and the logo plate, the figure, its
#: label, the headline and up to four fact rows). Exactly the LAYOUTS_2B rule: `script_service` drops every
#: series whose image is a feature layout from the chain of a holder that did not declare it (WARNING; the
#: chain falls through), `_frozen_output` freezes such a template's posts as TEXT under one (a re-claim by
#: an older image during the build), and `run_service` refuses a feature picture registered by one (422).
#: Appended LAST: an older web drops it with a WARNING, and the worker keeps its claims.
#: WORKER_CAPABILITY_POST_ART (2026-11-16, workstream C — per-post art, owner decisions 2026-11-15): the worker
#: downloads, verifies and draws the accepted output's `art` (the read-back's `WorkerScript.art`) on the `feature`
#: picture's band and on a template video's opening card, burning the code-owned ART_LABEL and DECLARING what it
#: drew (`metadata.art_sha256` on the post image, `metadata.opening_art_sha256` on the video). The server makes
#: art (`script_service._attach_art`: money spent) only for a run whose holder declared it at write time. NEVER a
#: required capability anywhere: art is optional — a holder without it simply gets no art (`no_capability`), and
#: the day is otherwise untouched. Appended LAST (an older web drops it with a WARNING).
#: WORKER_CAPABILITY_LOOK_V23 (2026-11-19, the restyle news-v23): the worker draws the approved look's new picture
#: parts — a `rows` row's ticker chip (`rows[].chip`) and the Money Map plate's ticker chip (`bars` `header.chip`) —
#: and draws the look's own strings only for a read-back carrying READBACK_LOOK. A holder WITHOUT it (an older
#: worker, a worker rollback) is sent the picture spec WITHOUT those chips (`script_service.worker_script`): its
#: closed walker refuses an unknown key and would fail the render. The stored output keeps them (the allow-list is a
#: superset, so a picture drawn without them still registers). Appended LAST (an older web drops it with a WARNING).
#: WORKER_CAPABILITY_THEME_ANGLES (2026-11-20, news-v23 phase 3 — the weekly theme post): the worker draws the theme
#: angles' pictures and covers — the `ranked` layout (angle 2, "who's biggest" by market value: WORKER_LAYOUTS_THEME),
#: the theme grid's ticker chips, decoration (`icon`) and hand-set sub-line break (`sub_break`), and the theme's LIST
#: cover. A holder WITHOUT it gets only angle 1 ("how they make money", on the `grid` it already draws): the adapter is
#: told which angles the holder can draw (`script_service`), `worker_script` sends it the grid without the new keys and
#: the opening card without its list (both a subset of the stored strings), `_frozen_output` freezes a `ranked` picture
#: as TEXT under it (at WRITE time) and `run_service` refuses one registered by it; a run a newer worker built and froze
#: that such a holder then re-claims is sent its angle picture unchanged, and its walker fails the render loudly. The last three angles ("growth_profit",
#: "insiders", "congress": the `figures`, `ledger` and `tally` layouts, 2026-11-20) draw under the SAME capability:
#: they ship in the same release as it, so no worker can hold one without the others. Appended LAST (an older web
#: drops it with a WARNING).
#: WORKER_CAPABILITY_VIDEO_V3 (2026-11-28, news-v26 — owner decisions 2026-11-28 on Alphabet's 13F spotlight video:
#: "first, it show the title and the first row … then add one more row" and "for the final screen, keep it simple"):
#: the worker draws the 13F BUILD-UP (VIDEO_FEATURE_BUILD_UP: the cover's list revealed one row per narration line,
#: from the read-back's `build_up` block) and the SHORT END CARD (VIDEO_FEATURE_SHORT_END: the store CTA with a DRAWN
#: download icon, then the one disclaimer sentence and the date, from the read-back's `end_card`), narrates the
#: frozen store line over it, and DECLARES its timeline on the video (ASSET_METADATA_BUILD_UP /
#: ASSET_METADATA_END_LINE). The ninth capability: the claim's 16-bound web is live, so it may be declared; an older
#: web drops it with a WARNING. NEVER required: a holder without it gets today's video (`script_service` freezes
#: neither feature for it, and strips both from the read-back of a run it re-claims, `_without_video_v3`). It also
#: knows VIDEO_DOWNLOAD_CTA (owner 2026-12-03, "change "Search" to "Download""): the web names that CTA in the
#: read-back's `end_card_cta` only to a holder declaring it — on a live day, whether or not short_end is frozen.
#: WORKER_CAPABILITY_BUILD_UP_BARS (2026-12-04, news-v27 — owner: "can you do how a company make money video just like
#: the way we did for insider bough or portfolio which is show step by step, top down", and "make sure that the first
#: card the revenue breakdown card; are still shown out, then the next card show, then third card. so, at the third
#: card, users can see the whole thing. don't separate them."): the worker draws the MONEY MAP build-up
#: (BUILD_UP_BARS_SERIES) — the Money Map picture's three panels (the revenue breakdown, the flow, the "per $100"
#: callout; a loss year's breakdown, costs card and costs callout — owner 2026-12-04, "make the loss years as the new
#: idea for profit year too") laid out ONCE on the video canvas, frame k showing the header and panels 1..k, from the read-back's
#: `build_up` block. It rides the EXISTING `build_up` video feature; a Money Map build-up is frozen only for a holder
#: declaring this AND video_v3 + news_templates + look_v23 (`script_service._holder_video_features`), and the
#: read-back strips it from any other holder (`script_service.worker_video_fields`: today's video). The tenth
#: capability, appended LAST (the claim takes 16); an older web drops it with a WARNING. NEVER required.
#: Mirrored by `marketing/main.py` WORKER_CAPABILITIES (pinned equal by tests/test_marketing_worker.py).
#: Known values only: `RunClaimRequest` DROPS an unknown value with a WARNING (a newer worker against
#: an older web keeps its claims and is simply not credited with it) — never recorded on the run.
WORKER_CAPABILITY_POST_IMAGE = "post_image"
WORKER_CAPABILITY_NEWS_TEMPLATES = "news_templates"
WORKER_CAPABILITY_LAYOUTS_2B = "layouts_2b"
WORKER_CAPABILITY_VIDEO_V2 = "video_v2"
WORKER_CAPABILITY_LAYOUT_FEATURE = "layout_feature"
WORKER_CAPABILITY_POST_ART = "post_art"
WORKER_CAPABILITY_LOOK_V23 = "look_v23"
WORKER_CAPABILITY_THEME_ANGLES = "theme_angles"
WORKER_CAPABILITY_VIDEO_V3 = "video_v3"
WORKER_CAPABILITY_BUILD_UP_BARS = "build_up_bars"
#: "video_v4" (2026-12-05 — owner: "do first 2 second fix", "sound effects yes"): this worker draws VIDEO_V4_FEATURES
#: (`entrance`, `sfx`). The eleventh, appended LAST; a web names either feature only to a holder declaring it
#: (`script_service._holder_video_features`, `worker_video_fields` strips them otherwise — an older worker reads an
#: unknown feature as NONE and would lose every other feature with it). NEVER required.
WORKER_CAPABILITY_VIDEO_V4 = "video_v4"
#: "video_v5" (2026-12-05 — owner: "series names and badges: yes, do what you need to do"): this worker draws
#: VIDEO_V5_FEATURES — the SERIES BADGE (the read-back's `series_badge` block: a code-owned series name, SERIES_BADGES,
#: in a pill beside the brand word on every video card, still from frame 0). The TWELFTH, appended LAST; never required.
WORKER_CAPABILITY_VIDEO_V5 = "video_v5"
#: "video_v6" (2026-12-06 — owner: "Yes, as recommended", the animated Money Map "Series A"): this worker draws
#: VIDEO_V6_FEATURES — the ANIMATED Money Map (the read-back's `mm_anim` block: the build-up's panels animated in, the
#: faceless Clerk + bills, the app scene with SAMPLE data only), falling back to today's static build-up video with a
#: declared reason (MM_ANIM_FALLBACK_REASONS) on any failure. The THIRTEENTH, appended LAST (the claim takes 16); a web
#: names `mm_animated` only to a holder declaring it (`script_service._holder_video_features` / `worker_video_fields`
#: strip it otherwise). NEVER required.
WORKER_CAPABILITY_VIDEO_V6 = "video_v6"
#: "build_up_lists" (2026-12-08, news-v29 — owner: "it should show each card step by step", approved "Yes, start
#: those"): this worker draws the ROSTER build-up (BUILD_UP_ROSTER_SERIES — Congress Count and the Form 4 lists): the
#: opening card's list revealed one row per narration line, exactly as the 13F's, with a per-series row cap
#: (template_onscreen.BUILD_UP_MAX_ROWS_BY_SERIES: a Form 4 cover's five). A roster build-up is frozen only for a holder
#: declaring this AND video_v3 + news_templates + look_v23 (`script_service._holder_video_features`), and the
#: read-back strips it from any other holder (`script_service.worker_video_fields`: today's video). The FOURTEENTH,
#: appended LAST (the claim takes 16); an older web drops it with a WARNING. NEVER required.
WORKER_CAPABILITY_BUILD_UP_LISTS = "build_up_lists"
#: "safe_zone_v1" (2026-12-10, news-v30 — owner: the platforms' buttons cover the video, "we should avoid these area";
#: "Clear what covers it (Recommended)"): this worker draws every 9:16 card clear of the platforms' top icons and
#: right-hand button rail (the brand row at y 280, the content column x 80-880, the captions and footer lower) and
#: draws the news-v30 covers' rows (the theme's 6, a 13F's 5, every stake, a Congress Count's 5 companies). The web
#: composes those covers (`news_templates.compose(cover_rows_v30=True)`) and a Congress Count of more than three
#: companies only for a holder declaring this; any other holder gets today's covers. The FIFTEENTH, appended LAST
#: (the claim takes 16); an older web drops it with a WARNING. NEVER required.
WORKER_CAPABILITY_SAFE_ZONE = "safe_zone_v1"
#: "lesson_v2" (2026-12-12 — owner: "Two-lane animated", "Split MYTH vs FACT panel", "Approve, build it"): this worker
#: draws the Myth vs Fact lesson's SPLIT picture (the read-back's `lesson_picture` block) and its two-lane ANIMATED
#: video (the read-back's `lesson_anim` block, a reviewed scene of `lesson_visuals.SCENES`), falling back to today's
#: picture / video on any failure (the video declaring `lesson_anim` False + LESSON_ANIM_FALLBACK_REASONS). The web
#: freezes either block only for a holder declaring this (`script_service._frozen_output`) and strips both from any
#: other holder's read-back. The SIXTEENTH and LAST slot the claim takes (16): a later capability needs the claim's cap
#: raised first. NEVER required.
WORKER_CAPABILITY_LESSON_V2 = "lesson_v2"
WORKER_CAPABILITIES: Tuple[str, ...] = (WORKER_CAPABILITY_POST_IMAGE, WORKER_CAPABILITY_NEWS_TEMPLATES,
                                        WORKER_CAPABILITY_LAYOUTS_2B, WORKER_CAPABILITY_VIDEO_V2,
                                        WORKER_CAPABILITY_LAYOUT_FEATURE, WORKER_CAPABILITY_POST_ART,
                                        WORKER_CAPABILITY_LOOK_V23, WORKER_CAPABILITY_THEME_ANGLES,
                                        WORKER_CAPABILITY_VIDEO_V3, WORKER_CAPABILITY_BUILD_UP_BARS,
                                        WORKER_CAPABILITY_VIDEO_V4, WORKER_CAPABILITY_VIDEO_V5,
                                        WORKER_CAPABILITY_VIDEO_V6, WORKER_CAPABILITY_BUILD_UP_LISTS,
                                        WORKER_CAPABILITY_SAFE_ZONE, WORKER_CAPABILITY_LESSON_V2)
#: The template image layouts only a WORKER_CAPABILITY_LAYOUTS_2B worker draws (template_onscreen.LAYOUTS
#: members; pinned ⊆ template_onscreen.SHIPPED_LAYOUTS and the worker's cards.SHIPPED_LAYOUTS by the tests).
WORKER_LAYOUTS_2B: Tuple[str, ...] = ("pair", "grid")
#: The template image layouts only a WORKER_CAPABILITY_LAYOUT_FEATURE worker draws (same pins as above).
WORKER_LAYOUTS_FEATURE: Tuple[str, ...] = ("feature",)
#: The template image layouts only a WORKER_CAPABILITY_THEME_ANGLES worker draws (news-v23 phase 3; same pins).
WORKER_LAYOUTS_THEME: Tuple[str, ...] = ("ranked", "figures", "ledger", "tally")


def layout_capabilities(image_layout: Any) -> Tuple[str, ...]:
    """The capabilities a worker needs, BEYOND news_templates, to draw a template image of `image_layout`:
    (WORKER_CAPABILITY_LAYOUTS_2B,) for a drop-2b layout, (WORKER_CAPABILITY_LAYOUT_FEATURE,) for `feature`,
    (WORKER_CAPABILITY_THEME_ANGLES,) for `ranked`, `figures`, `ledger` and `tally` (news-v23 phase 3),
    () for any other value (a drop-2a layout, None, junk — whose spec the validators refuse on their own).
    The one table `script_service` (the chain gate and the write-time freeze) and `run_service` (the
    registration check) read. Pure."""
    if image_layout in WORKER_LAYOUTS_2B:
        return (WORKER_CAPABILITY_LAYOUTS_2B,)
    if image_layout in WORKER_LAYOUTS_FEATURE:
        return (WORKER_CAPABILITY_LAYOUT_FEATURE,)
    if image_layout in WORKER_LAYOUTS_THEME:
        return (WORKER_CAPABILITY_THEME_ANGLES,)
    return ()
RUN_WORKER_CAPABILITIES_KEY = "worker_capabilities"

#: The formats the server will record a post in, per platform. The accepted package composes
#: ONE caption per platform (`post_copy.PLATFORMS`) and carries no format, so this map is what
#: bounds how many posts that caption can become — and the Phase-5 adapters read the same map.
#: A platform missing here has no Phase-2 copy and is refused anyway.
#:
#: Until news-v25 the caption's AI disclaimer was composed per PLATFORM, not per format
#: (`post_copy.disclaimer_for`): TikTok, YouTube and Instagram said "Script and narration generated with AI",
#: Facebook and LinkedIn "Written with AI assistance", X/Threads/Bluesky "AI-assisted" — so the server allowed
#: only the pairs whose disclaimer fit (review 2026-09-29). Since news-v26 (owner 2026-11-28: "i just want
#: "Educational, impersonal information — not investment advice." And Date. that's all.") every caption ends
#: with that one sentence and the date, and the platforms' AI flags carry the disclosure where a platform has
#: one ("Keep them on (Recommended)"); the map below is unchanged (tests/test_marketing_run_service.py pins it).
#:
#: `image` (drop 1, 2026-10-09) on the five text platforms: the post is that platform's EXISTING
#: caption plus the day's image card (title + 2-4 paragraphs from the accepted output, rendered by
#: the worker). Nothing in an image post is narrated. Which of `text` / `image` a run's post takes is not
#: the worker's choice: it is frozen per run into the accepted output's `post_formats` at write time
#: (`script_service`), and `create_posts` refuses any other — an `image` post without frozen formats
#: (a script accepted before this change) is refused too. Video platforms are unchanged.
#:
#: This is the PRIMARY map (Batch 3, 2026-10-20): ONE post per (run, platform), in the format frozen for
#: it — what `script_service.freeze_post_formats`, `run_service.frozen_post_formats`, the outlets' expected
#: formats and the worker's `render.POST_FORMAT` mirror all read, unchanged. Facebook/LinkedIn video IS
#: re-opened, with the per-FORMAT disclaimer asked for above, but never in this map (widening it would
#: silently turn Facebook's primary post into a video): EXTRA_POST_FORMATS_BY_PLATFORM below gives a
#: platform a SECOND post of the run, captioned with its own accepted caption under the narrated-video
#: disclaimer (`post_copy.extra_video_caption`).
POST_FORMATS_BY_PLATFORM: Dict[str, Tuple[str, ...]] = {
    "tiktok": ("video",),
    "youtube": ("video",),
    "instagram": ("video",),
    "facebook": ("text", "image"),
    "linkedin": ("text", "image"),
    "x": ("text", "image"),
    "threads": ("text", "image"),
    "bluesky": ("text", "image"),
}

#: The values an accepted output's frozen `post_formats` may hold, one per platform it has copy for.
FROZEN_POST_FORMATS: Tuple[str, ...] = ("video", "image", "text")

#: The platforms that may post the day's picture (2026-10-15). The web setting MARKETING_IMAGE_PLATFORMS
#: picks a subset at write time; X is not here — it keeps its own switch, MARKETING_X_IMAGES.
IMAGE_PLATFORMS: Tuple[str, ...] = ("bluesky", "facebook", "linkedin", "threads")
#: Why a platform that should have posted the day's picture was frozen as TEXT instead — a closed set.
#: `script_service.freeze_post_formats` records the code in the accepted output (`image_fallback`),
#: `create_posts` stamps it on each affected post as `metadata[POST_METADATA_IMAGE_FALLBACK]`, and the POSTS
#: decision message and the weekly digest name it in these owner words. A platform left off
#: MARKETING_IMAGE_PLATFORMS on purpose, or X while MARKETING_X_IMAGES is off, is NOT a fallback.
#: "worker_capability" says THIS picture (review CTA-3, 2026-10-16): `_holder_image_block` stamps it when the
#: holder lacks ANY capability the day's picture needs — post_image, or news_templates / layouts_2b /
#: layout_feature for a template's layout (`layout_capabilities`) — and a worker lacking only those draws a
#: lesson picture every day.
IMAGE_FALLBACK_REASONS: Dict[str, str] = {
    "image_dropped": "the picture text did not pass the checks",
    "worker_capability": "the worker that ran the day cannot draw this picture",
    "image_spec_invalid": "the picture layout did not validate",
    "threads_caption_long": "the Threads caption is too long for a picture post",
    # review 2026-11-20: a list post's X / Bluesky caption could not also list the rows its picture leaves out
    "caption_list_long": "the caption is too short to list the rows the picture leaves out",
    "freeze_failed": "the picture could not be prepared",
}
POST_METADATA_IMAGE_FALLBACK = "image_fallback"
#: The platforms Upload-Post can give an automatic first comment (2026-10-15). The web setting
#: MARKETING_FIRST_COMMENT_PLATFORMS picks a subset; `create_posts` stamps the exact comment text on each
#: post that will carry one as `metadata[POST_METADATA_FIRST_COMMENT]` (the outlet sends it, the POSTS/VIDEO
#: decision message names those platforms). X (a comment is another billed post) and Bluesky (direct, and
#: its caption already carries a tappable link) never get one.
FIRST_COMMENT_PLATFORMS: Tuple[str, ...] = ("youtube", "instagram", "facebook", "threads", "linkedin", "tiktok")
POST_METADATA_FIRST_COMMENT = "first_comment"
#: Batch 2 (B2-METRICS-ATTRIBUTION, 2026-10-20): `create_posts` stamps the run's frozen VIDEO_FEATURES (the
#: sorted list `output.video_features`, `run_service.frozen_video_features`) on each VIDEO post as
#: `metadata[POST_METADATA_VIDEO_FEATURES]` — only when non-empty, so a run without features writes
#: byte-identical rows — so the measure step and the digest can tell a first-seconds video from an older one.
#: A note: it gates nothing, and it says what the run ASKED the worker for — the video asset's own metadata
#: says what it drew (a card that could not fit falls back to today's).
POST_METADATA_VIDEO_FEATURES = "video_features"
#: 2026-12-19 (follower growth): which arm of the running test a VIDEO post belongs to — {"id", "arm"}, from
#: `post_tests.arm_note` — only while MARKETING_POST_TEST names one (off: byte-identical rows). It gates nothing.
POST_METADATA_TEST = "test"
#: 2026-10-30 (Claude as a second provider, `app/services/llm_provider.py`): which models wrote and judged the
#: accepted script — `{"writer": "claude:claude-sonnet-5-5", "judge": "gemini (Claude fallback: …)"}` — copied
#: by `create_posts` from the accepted output's `served_by` / `judge.served_by`, ONLY when a role was routed to
#: Claude (a default Gemini day writes byte-identical rows). A note for the review message: it gates nothing.
POST_METADATA_WRITTEN_BY = "written_by"
#: Per-post art (workstream C, owner decisions 2026-11-15): `create_posts` stamps the run's art NOTE on EVERY post
#: of the run as `metadata[POST_METADATA_ART]` — only when the accepted output carries an `art` record (switch off:
#: byte-identical rows) — `run_service.art_note`: {status, reason, subject, treatment, redrawn, flags, surfaces,
#: drawn {picture, cover}}. A note for the review message and the digest: it gates nothing. Never a model name.
POST_METADATA_ART = "art"
#: What a drawn surface DECLARES about the art it drew (the worker's asset metadata): the post image's sha256 of
#: the accepted art (`art_sha256`) and the video opening card's (`opening_art_sha256`). Each is None or 64
#: lower-case hex, and only on its own asset kind (`AssetRegisterRequest`); `run_service` refuses one that is not
#: the accepted output's art, a declaration without the burned ART_LABEL, the label without a declaration, or any
#: art on a lesson (422). Art is never required: no declaration is always accepted.
ASSET_METADATA_ART_SHA = "art_sha256"
ASSET_METADATA_OPENING_ART_SHA = "opening_art_sha256"

#: Batch 3 (2026-10-20; owner decision 2, 2026-10-15): the EXTRA formats — a platform's SECOND post of a run,
#: beside its PRIMARY one (POST_FORMATS_BY_PLATFORM above, unchanged). Facebook and LinkedIn may post the day's
#: narrated video as well as their picture/text post, and Threads too — each only while the web setting
#: MARKETING_VIDEO_EXTRA_PLATFORMS lists it (empty by default: no extra anywhere). Each extra is captioned with
#: that platform's OWN accepted caption, only its code-owned disclaimer swapped for the narrated-video one
#: (`post_copy.extra_video_caption`), so no new model text and no judge call. Never x (X never posts two
#: formats: MARKETING_VIDEO_EXTRA_PLATFORMS refuses it) and never bluesky (its video is deferred to the
#: week-4 review). Which extras a run gets is FROZEN per run into the accepted output at write
#: time (EXTRA_FORMATS_KEY / VIDEO_POSTS_KEY below; `script_service._frozen_output` reads the switch once), and
#: only on a day whose frozen primary formats already hold a video — the unchanged worker renders it anyway.
#: `create_posts` appends the extra posts ITSELF (always `pending_review`, on the run's one verified video): the
#: worker never names one, and a spec naming an extra pair is refused like any pair outside the frozen primary
#: formats.
EXTRA_POST_FORMATS_BY_PLATFORM: Dict[str, Tuple[str, ...]] = {
    "facebook": ("video",),
    "linkedin": ("video",),
    "threads": ("video",),
}
#: The platforms that may take an extra video, in the order `create_posts` appends their posts. Mirrored by
#: config's MARKETING_VIDEO_EXTRA_PLATFORMS validator (pinned equal by tests/test_marketing_run_service.py).
EXTRA_VIDEO_PLATFORMS: Tuple[str, ...] = ("facebook", "linkedin", "threads")
#: The accepted output's frozen extras: EXTRA_FORMATS_KEY → {platform: "video"}; VIDEO_POSTS_KEY →
#: {platform: {"title": None, "caption": str}} (each extra's caption, re-derived and verified by `create_posts`
#: before it records it). The two are written together and ONLY when non-empty: absent means no extras — every
#: output written before Batch 3, or with the switch empty, records exactly the posts it did. Never sent to the
#: worker, and never in `news_templates.COMPARED_FIELDS`.
EXTRA_FORMATS_KEY = "extra_post_formats"
VIDEO_POSTS_KEY = "video_posts"
#: A Threads VIDEO caption's limit, in UTF-8 bytes: the /upload route documents no long-text field, so Batch 1's
#: 500-byte rule holds — checked when the extra is frozen and again by the outlet before it sends. A longer
#: Threads caption freezes no extra video that day.
THREADS_VIDEO_CAPTION_MAX_BYTES = 500


def recordable_formats(platform: Any) -> Tuple[str, ...]:
    """Every format the server may record a post of `platform` in: its PRIMARY formats, then its EXTRA ones
    (`("text", "image", "video")` for Facebook). () for a platform with neither, or a non-string. Pure."""
    if not isinstance(platform, str):
        return ()
    return POST_FORMATS_BY_PLATFORM.get(platform, ()) + EXTRA_POST_FORMATS_BY_PLATFORM.get(platform, ())


def is_extra_format(platform: Any, fmt: Any) -> bool:
    """True iff a (`platform`, `fmt`) post is an EXTRA post: a format only EXTRA_POST_FORMATS_BY_PLATFORM gives
    that platform, never one of its primary formats. The pair alone says so — no metadata stamp marks an extra,
    so neither the publisher's primary-first hold nor the review can be talked out of it by a missing stamp.
    False for anything else (an unknown platform, another case, a non-string). Pure."""
    if not isinstance(platform, str) or not isinstance(fmt, str):
        return False
    return fmt in EXTRA_POST_FORMATS_BY_PLATFORM.get(platform, ()) \
        and fmt not in POST_FORMATS_BY_PLATFORM.get(platform, ())


#: Batch 3 (2026-10-20): Instagram TRIAL REELS. The web setting MARKETING_INSTAGRAM_TRIAL_MODE is read at SEND time
#: by the Upload-Post outlet (distribution, not content — like the page ids) and maps to Upload-Post's
#: `share_mode` — its documented values (docs.upload-post.com, upload-video, read 2026-10-20; `CUSTOM`, a regular
#: Reel, is what no field means). INSTAGRAM_TRIAL_OFF sends exactly today's fields; a trial mode drops
#: `share_to_feed` (it applies to regular Reels only). Mirrored by config's validator (pinned equal by
#: tests/test_marketing_outlet_upload_post.py).
INSTAGRAM_TRIAL_OFF = "off"
INSTAGRAM_TRIAL_MODES: Dict[str, str] = {
    "share_if_liked": "TRIAL_REELS_SHARE_TO_FOLLOWERS_IF_LIKED",
    "dont_share": "TRIAL_REELS_DONT_SHARE_TO_FOLLOWERS",
}

#: `metadata.image_role` of the one `card` asset a run's image posts carry (the 4:5 JPEG the worker
#: renders from the accepted output's `image_post`). The only role a card may declare today.
IMAGE_ROLE_POST = "post_image"
IMAGE_ROLES: Tuple[str, ...] = (IMAGE_ROLE_POST,)
#: The post image is a baseline JPEG of at most this many bytes (the worker steps its quality down to
#: fit): it is under every outlet's photo limit (Bluesky's ~1 MB blob, Instagram's API) — so the
#: server refuses a larger one at registration rather than letting a publish fail on it.
POST_IMAGE_EXT = "jpg"
POST_IMAGE_MAX_BYTES = 950_000
#: `image_post.paragraphs` bounds (the writer's own limits are tighter; these are what the server and
#: the worker can rely on).
IMAGE_POST_PARAGRAPHS_MIN = 2
IMAGE_POST_PARAGRAPHS_MAX = 4

#: Asset kinds a post of each format may carry. `manifest`, `audio`, `script`, `caption` and
#: `blog` are never post media.
POST_MEDIA_KINDS: Dict[str, Tuple[str, ...]] = {
    "video": ("video",),
    "carousel": ("carousel", "card"),
    "image": ("card",),
    "podcast": ("podcast_audio",),
    "text": ("card",),
    "article": ("card",),
}

#: Formats that are nothing without their media: refused unless at least one READY asset of a
#: matching kind rides along (a media-less "video" post is born broken).
MEDIA_REQUIRED_FORMATS: FrozenSet[str] = frozenset({"video", "carousel", "image", "podcast"})

#: `marketing_scripts.status` (migration 173). One row per run, written ONLY by the web side.
SCRIPT_STATUSES = ("rest_day", "selected", "generating", "accepted", "rejected")

#: `marketing_scripts.reject_reason` (the LATEST migration that ADDs `marketing_scripts_reject_reason_valid`:
#: 176 created it, 210 added `nothing_qualified`) and the `reason` of a `rejected` kick body. The worker maps
#: it to the run's skip_reason (marketing/main.py REJECTION_SKIP_REASONS, pinned equal) — only `content` is a
#: compliance verdict:
#:   content            — MAX_GENERATIONS generations were rejected by the validators
#:   writer_unavailable — MAX_WRITER_FAILURES generations ended without a verdict (Gemini
#:                        failures, a ledger blip, a crashed or cancelled owner)
#:   empty_pool         — selection found nothing eligible
#:   source_ineligible  — the selected item left the eligible pool before it was written
#:   nothing_qualified  — a SPOTLIGHT day whose series chain found no record (`selection.spotlight_plan_for`
#:                        ends in SKIP, never in the lesson): the run closes `skipped` and the day stays
#:                        visible — never a `rest_day` (2026-11-15). The weekly digest lists it; the run-health
#:                        texts stay quiet on a plain quiet day and alert when its trail shows a failed data
#:                        source (digest_service `_quiet_nothing_qualified`)
SCRIPT_REJECT_REASONS = ("content", "writer_unavailable", "empty_pool", "source_ineligible", "nothing_qualified")

_SHA256_HEX_LEN = 64

#: The most a worker may put in one metadata object (a run PATCH or an asset registration).
#: The least-trusted process in the engine writes these JSONB columns; unbounded, it could fill
#: the database. 64 KiB carries a 400-word timing table with room to spare.
METADATA_MAX_BYTES = 64 * 1024
#: Word-timing table carried by an `audio` asset (Phase 3, `metadata.words`).
AUDIO_WORDS_MAX = 400
AUDIO_WORD_MAX_CHARS = 48
#: Slack between the last word's end and the audio's measured duration (encoder padding).
AUDIO_TAIL_SLACK_SECONDS = 0.5

#: The end card's call to action. VIDEO_LEGACY_CTA is what every worker before Batch 2 draws (and a
#: Batch 2 worker against an older web, whose read-back carries no `end_card_cta`); VIDEO_END_CARD_CTA is
#: owner decision 6's "Search Caydex on the App Store" (post_copy.SEARCH_LINE without its full stop —
#: pinned equal by tests/test_marketing_run_service.py), drawn only while the run's accepted output says
#: the app is on the store (store state live or preorder: `script_service.end_card_cta`).
#: VIDEO_DOWNLOAD_CTA (news-v26, owner decision 2026-12-03, on the short end card: "for the last screen. change
#: "Search" to "Download". change for all") is what EVERY video's last screen draws in its place while the store
#: state is LIVE — the short end card and the plain disclaimer card alike; the END_CARD_VOICE line of that state
#: without its full stop (post_copy.DOWNLOAD_LINE, since "change the YouTube description and first comment too" also
#: the live YouTube description's and first comment's store line — pinned equal). Sent in the read-back's
#: `end_card_cta` ONLY to a holder that declared
#: WORKER_CAPABILITY_VIDEO_V3 (`script_service.end_card_cta`): an older worker does not know the string and would
#: draw VIDEO_LEGACY_CTA instead, so it keeps getting VIDEO_END_CARD_CTA. A pre-order cannot be downloaded: that
#: state keeps VIDEO_END_CARD_CTA ("Search …"); prelaunch keeps VIDEO_LEGACY_CTA.
VIDEO_LEGACY_CTA = "caydexinvest.com"
VIDEO_END_CARD_CTA = "Search Caydex on the App Store"
VIDEO_DOWNLOAD_CTA = "Download Caydex on the App Store"
#: The two App Store CTAs (the ones a store line or the download icon may stand beside).
VIDEO_STORE_CTAS: Tuple[str, ...] = (VIDEO_END_CARD_CTA, VIDEO_DOWNLOAD_CTA)
#: Phase 4 (§12.8): the ONLY text a rendered video may draw besides the accepted script's own
#: card titles/bodies and its disclaimer card — the code-owned end card. The worker declares every
#: string it drew (`metadata.onscreen_text` of the `video` asset) and the server refuses anything
#: else; `marketing/cards.py` mirrors this tuple (tests/test_marketing_cards.py pins them equal).
#: Burned captions are not listed: they are the audio asset's timed words, already checked against
#: the script (`_check_timed_words`), and the video names that asset (`metadata.voice_asset_id`).
#: Batch 2 (2026-10-19) made it a SUPERSET — the wordmark, the legacy CTA (an older worker, a rollback)
#: and the new one — so neither deploy order can turn the end card into a 422. news-v26 (2026-12-03) APPENDS
#: VIDEO_DOWNLOAD_CTA and keeps every earlier CTA (a worker against an older web, a holder without video_v3).
VIDEO_BRAND_TEXT: Tuple[str, ...] = ("Caydex", VIDEO_LEGACY_CTA, VIDEO_END_CARD_CTA, VIDEO_DOWNLOAD_CTA)
#: The BRAND ROW (restyle news-v23, owner-approved 2026-11-19 — owner: "add our LOGO and 'Caydex' some where on top
#: of the image (or video)"): the word the worker draws beside the Caydex logo tile, top-left of every post picture
#: and of every video card. A small top mark, never a brand card — a video still OPENS on its content (owner
#: 2026-10-09: never open on our logo). It is VIDEO_BRAND_TEXT's own wordmark, so a video already allowed it.
BRAND_ROW_WORD = "Caydex"
#: The kicker pill a LESSON draws right-aligned on its brand row — on its picture and on every card of its video. A
#: class-A lesson has no template kicker; a TEMPLATE draws its own (`image_spec.kicker` on the picture,
#: `opening_card.kicker` on every video card — the same string for every series, pinned in the templates' tests).
LESSON_KICKER = "INVESTING LESSON"
#: What EVERY post picture may draw beyond its own allow-list (a lesson's image_post + footer, a template's
#: image_spec strings + footer): the brand row's word. Allowed, never required — a worker without the brand row
#: still registers its picture (either deploy order is safe).
PICTURE_BRAND_TEXT: Tuple[str, ...] = (BRAND_ROW_WORD,)
#: What a LESSON's picture and its video may draw besides: the brand row's word and the lesson kicker — EXACT
#: strings only (a template's surfaces never take the lesson kicker). The worker mirrors BRAND_ROW_WORD and
#: LESSON_KICKER (`marketing/cards.py`, pinned equal by tests).
LESSON_BRAND_TEXT: Tuple[str, ...] = (BRAND_ROW_WORD, LESSON_KICKER)
#: The read-back's `look` (WorkerScript.look, sent on EVERY read-back by this web): tells a news-v23 worker this web
#: allows the look's own strings — the brand row's word on a picture, LESSON_KICKER, and the short footer on every
#: video card. A news-v23 worker draws NONE of them for a read-back without it (an older web, a web rollback), whose
#: allow-list refuses each one with a 422 that would fail the render and lose the day (`marketing/cards.LOOK`,
#: pinned equal). Not TEMPLATE_VERSION: it changes only when the look's strings do.
READBACK_LOOK = "news-v23"
ONSCREEN_TEXT_MAX = 64
ONSCREEN_TEXT_MAX_CHARS = 600

#: Batch 2 ("first seconds", 2026-10-19; owner decision 7 amended rules marketing.md §5: a lesson video
#: may open on a hook card). What the worker may add to a day's video, chosen by the web switch
#: MARKETING_VIDEO_FEATURES and FROZEN per run into the accepted output at write time (`video_features`,
#: `script_service.freeze_video_features`) — only for a holder that declared WORKER_CAPABILITY_VIDEO_V2:
#:   hook_card — a LESSON video opens on a card drawing the accepted hook verbatim (the hook's burned
#:               captions are suppressed while it shows: the card says the same words) — frozen only for a
#:               hook that can stand ALONE (`run_service.hook_card_problem`: one drawable string, and not
#:               compliant only beside its first narration line);
#:   data_card — a TEMPLATE video draws the day's post image (its closed `image_spec`, footer included) laid
#:               out natively in the card's text zone — never a bitmap scale of the JPEG (the worker's
#:               news_layouts.DATA_CARD_FRAME, legibility floor news_layouts.DATA_CARD_MIN_PX = 22 px) — in
#:               place of the ONE content card the read-back names (`data_card_slot`: a fact card the picture
#:               already shows, never a hedge card — `template_onscreen.data_card_slot`); the worker keeps
#:               that text card when the picture cannot fit legibly;
#:   push_in   — card 0 zooms in slowly (draws no string).
#: The server ALLOWS the strings a frozen feature draws (`run_service._check_onscreen_text`), never
#: requires them: a worker that cannot fit a hook card or a data card falls back to today's card.
#:
#: news-v26 (2026-11-28, owner decisions on Alphabet's 13F spotlight video — "13F posts first (Recommended)", "One
#: line per row (Recommended)", "Every video (Recommended)"), two more, both only for a holder that ALSO declared
#: WORKER_CAPABILITY_VIDEO_V3:
#:   build_up  — a 13F video (BUILD_UP_SERIES) opens on its cover's title and FIRST row, then adds one row per
#:               narration line (the composed `video_build_up` block: the cover's spoken title, one line per row —
#:               "Qualcomm: a new holding of 3 million shares." — and `rows`, the rows each line's frame shows); its
#:               frames draw a SUBSET of the opening card's strings, so the allow-list needs nothing new. Frozen only
#:               beside a block `template_onscreen.build_up_problem` accepts; push_in is never frozen beside it;
#:               news-v27 (2026-12-04, owner: "revenue break down car, then show the revenue/gross profit/..., and
#:               then every $100 of revenue... so, 3 steps here"; "make the loss years as the new idea for profit
#:               year too"): a MONEY MAP video — a profit year AND a loss year — builds up too
#:               (BUILD_UP_BARS_SERIES) — its frames are the picture's own three panels (a loss year's: the breakdown,
#:               the costs card, its callout), revealed one per narration line and kept ("don't separate them"; frame
#:               3 = the whole picture), the hook "Do you know how {company} makes money?"; frozen only beside a block
#:               `template_onscreen.build_up_problem_for`
#:               accepts against the bars `image_spec`, and only for a WORKER_CAPABILITY_BUILD_UP_BARS holder; the
#:               server allows the panels' strings (`template_onscreen.build_up_frame_strings`) on such a video
#:               only; every frame also draws the short footer every template video card draws (allowed for all);
#:   short_end — EVERY video (both kinds) ends on the short end card: the store CTA with a DRAWN download icon, the one
#:               sentence END_CARD_NOTE and the date (the frozen `end_card` block, `post_copy.end_card`), its voice
#:               line ("Download Caydex on the App Store." — live only; "Pre-order …" in pre-order; none in
#:               prelaunch) narrated over it. The note and the date stand in for the disclaimer card on screen; every
#:               caption ends with the same sentence and the date (owner 2026-11-28, `post_copy.disclaimer_text`).
VIDEO_FEATURE_HOOK_CARD = "hook_card"
VIDEO_FEATURE_DATA_CARD = "data_card"
VIDEO_FEATURE_PUSH_IN = "push_in"
VIDEO_FEATURE_BUILD_UP = "build_up"
VIDEO_FEATURE_SHORT_END = "short_end"
#:   entrance  — (2026-12-05, owner: "do first 2 second fix") EVERY video (both kinds): card 0's body slides in from
#:               the right over the first half second (its header — the brand row, the kicker, the title with the
#:               company's name — and its footer on screen, still, from frame 0), the push-in carried by the same
#:               frames, and the narration's leading silence cut so the first word is heard at once. Draws no new
#:               string (a band is a crop of the finished card, moved sideways); every band is home before the pinned
#:               cover frame (500 ms).
#:   sfx       — (2026-12-05, owner: "sound effects yes/no: yes") EVERY video: code-generated, unpitched sound effects
#:               (a whoosh as it opens, a swish per card change, a thud on the end card — no sample, no music) mixed
#:               ~18 dB under the narration, which is raised to a fixed peak.
VIDEO_FEATURE_ENTRANCE = "entrance"
VIDEO_FEATURE_SFX = "sfx"
#:   series_badge — (2026-12-05, owner: "series names and badges: yes, do what you need to do") EVERY video of a series
#:               or lesson template SERIES_BADGES names: its code-owned name in a pill in the brand row (left, beside
#:               "Caydex"), the series' accent colour, on every card but a brand card, still from frame 0 — no episode
#:               number. Allowed on screen, never required: a video whose cards cannot all fit it draws none.
VIDEO_FEATURE_SERIES_BADGE = "series_badge"
#:   mm_animated — (2026-12-06, owner: "Yes, as recommended") a MONEY MAP video only (never a lesson, never another
#:               series): the build-up animated — its panels drawn in line by line over the `mm_anim` block's
#:               narration (tight 0.25 s gaps, an optional teaching line, the app line on a LIVE day only), the
#:               faceless Clerk + bills, the app scene (SAMPLE data, "Not investment advice"); its three checkpoint
#:               frames equal the static build-up's frames 1-3. Frozen only beside `build_up` + `short_end` with a
#:               valid `video_mm_anim` block and a holder declaring video_v6; a worker that cannot animate renders
#:               today's build-up video and declares why (ASSET_METADATA_MM_ANIM_FALLBACK).
VIDEO_FEATURE_MM_ANIMATED = "mm_animated"
#:   walker    — (2026-12-10, owner: "for all video, can you add an "animated person" to go around do something?" —
#:               "Faceless walker (Recommended)") EVERY video but the animated Money Map: the Money Map's faceless
#:               Clerk (shapes only, no face, never a person's likeness) at half size, walking and pausing in the strip
#:               under the burned captions and above the footer (x 80-880, never on the button rail); it fades out on
#:               the last card. Draws no string. Only a WORKER_CAPABILITY_SAFE_ZONE holder draws it (the news-v30
#:               worker: its strip exists only on the news-v30 geometry).
VIDEO_FEATURE_WALKER = "walker"
VIDEO_FEATURES: Tuple[str, ...] = (VIDEO_FEATURE_HOOK_CARD, VIDEO_FEATURE_DATA_CARD, VIDEO_FEATURE_PUSH_IN,
                                   VIDEO_FEATURE_BUILD_UP, VIDEO_FEATURE_SHORT_END, VIDEO_FEATURE_ENTRANCE,
                                   VIDEO_FEATURE_SFX, VIDEO_FEATURE_SERIES_BADGE, VIDEO_FEATURE_MM_ANIMATED,
                                   VIDEO_FEATURE_WALKER)
#: Which features a script of each kind may carry: a template already opens on its code-owned opening
#: card (so no hook card), and only a template has an `image_spec` to draw as a data card, or a list cover to build up.
LESSON_VIDEO_FEATURES: Tuple[str, ...] = (VIDEO_FEATURE_HOOK_CARD, VIDEO_FEATURE_PUSH_IN, VIDEO_FEATURE_SHORT_END,
                                          VIDEO_FEATURE_ENTRANCE, VIDEO_FEATURE_SFX, VIDEO_FEATURE_SERIES_BADGE,
                                          VIDEO_FEATURE_WALKER)
TEMPLATE_VIDEO_FEATURES: Tuple[str, ...] = (VIDEO_FEATURE_DATA_CARD, VIDEO_FEATURE_PUSH_IN, VIDEO_FEATURE_BUILD_UP,
                                            VIDEO_FEATURE_SHORT_END, VIDEO_FEATURE_ENTRANCE, VIDEO_FEATURE_SFX,
                                            VIDEO_FEATURE_SERIES_BADGE, VIDEO_FEATURE_MM_ANIMATED,
                                            VIDEO_FEATURE_WALKER)
#: The features only a WORKER_CAPABILITY_VIDEO_V3 holder draws (news-v26).
VIDEO_V3_FEATURES: Tuple[str, ...] = (VIDEO_FEATURE_BUILD_UP, VIDEO_FEATURE_SHORT_END)
#: The features only a WORKER_CAPABILITY_VIDEO_V4 holder draws (2026-12-05).
VIDEO_V4_FEATURES: Tuple[str, ...] = (VIDEO_FEATURE_ENTRANCE, VIDEO_FEATURE_SFX)
#: The features only a WORKER_CAPABILITY_VIDEO_V5 holder draws (2026-12-05: the series badge).
VIDEO_V5_FEATURES: Tuple[str, ...] = (VIDEO_FEATURE_SERIES_BADGE,)
#: The features only a WORKER_CAPABILITY_VIDEO_V6 holder draws (2026-12-06: the animated Money Map).
VIDEO_V6_FEATURES: Tuple[str, ...] = (VIDEO_FEATURE_MM_ANIMATED,)
#: The features only a WORKER_CAPABILITY_SAFE_ZONE holder draws (2026-12-10: the walker).
VIDEO_SAFE_ZONE_FEATURES: Tuple[str, ...] = (VIDEO_FEATURE_WALKER,)
#: The SERIES BADGE's names (owner 2026-12-05, "series names and badges: yes, do what you need to do"; the plan's
#: names, three corrected so they never mislead — §12.29): keyed by the news series id of a template or the lesson
#: template id, each a tuple whose LAST entry is the one drawn now. APPEND-ONLY per id: a rename appends, so a run
#: read back before a deploy still registers (the server allows every entry of the video's own id, never another id's).
#: An id that is not here draws no badge. Mirrored byte for byte by marketing/cards.py SERIES_BADGES (pinned equal).
#:   money_map            "Out of Every $100" — the series' own framing: its opening card and its callout say what
#:                        each $100 of revenue becomes (its other panels are dollar totals; the badge names the SERIES,
#:                        never a figure's unit)
#:   company_stakes       "Public Stakes" (not the plan's "Who Owns a Piece?": the post lists what ONE company holds,
#:                        and "owns" is refused by the series' own wording rule) — public companies only
#:   ceo_buys/insider_buys "Insider Week" — the Monday roundup of the past week's Form 4 purchases
#:   insider_spotlight    "Insider Filings" (not "Insider Week": a spotlight window is the kept rows' filing dates,
#:                        never a week — the rules forbid "this week" there)
#:   thirteen_f(_spotlight) "Quarter Shuffle" — one quarter's 13F holdings against the adjacent quarter's
#:   myth_vs_fact         "Myth vs Fact" (not "Myth vs Filing": a lesson's facts come from the Learn articles, not
#:                        filings)
SERIES_BADGES: Dict[str, Tuple[str, ...]] = {
    "money_map": ("Out of Every $100",),
    "company_stakes": ("Public Stakes",),
    "ceo_buys": ("Insider Week",),
    "insider_buys": ("Insider Week",),
    "insider_spotlight": ("Insider Filings",),
    "thirteen_f": ("Quarter Shuffle",),
    "thirteen_f_spotlight": ("Quarter Shuffle",),
    "myth_vs_fact": ("Myth vs Fact",),
}
#: The read-back's `series_badge` block's keys: {"id": a SERIES_BADGES key, "text": its LAST entry}.
SERIES_BADGE_KEYS: Tuple[str, ...] = ("id", "text")
#: The SERIES_BADGES ids that are LESSON template ids (the rest are news series): a lesson's badge must be one of these
#: and a template's never is — the worker's only tie for a lesson, whose read-back carries no template id. Mirrored by
#: marketing/cards.py (pinned equal).
SERIES_BADGE_LESSON_IDS: Tuple[str, ...] = ("myth_vs_fact",)
#: The template series whose video may build up (owner: "13F posts first (Recommended)" — other list posts later): the
#: 13F LIST build-up (news-v26: the cover's rows, one per line, checked against the opening card) and, news-v27
#: (owner 2026-12-04), the Money Map BARS build-up (the picture's three panels, one per line, checked against the
#: `image_spec`; drawn only by a WORKER_CAPABILITY_BUILD_UP_BARS holder).
#: news-v29 (owner 2026-12-08, "it should show each card step by step", "Yes, start those"): the ROSTER build-up —
#: Congress Count and the Form 4 lists, the opening card's list revealed one row per narration line like the 13F's,
#: checked by the same list rules with a per-series row cap (template_onscreen.BUILD_UP_MAX_ROWS_BY_SERIES); drawn only
#: by a WORKER_CAPABILITY_BUILD_UP_LISTS holder, and frozen only while MARKETING_BUILD_UP_ROSTER_ENABLED is on.
BUILD_UP_LIST_SERIES: Tuple[str, ...] = ("thirteen_f", "thirteen_f_spotlight")
BUILD_UP_BARS_SERIES: Tuple[str, ...] = ("money_map",)
BUILD_UP_ROSTER_SERIES: Tuple[str, ...] = ("congress_count", "ceo_buys", "insider_buys", "insider_spotlight")
#: news-v30 (owner 2026-12-10, "i told you to show each card step by step. and the voice read each card ... keep the
#: same screen, just adding card"): the THEME build-up — the weekly theme video's cover list (its grid or ranked
#: angle) revealed one row per spoken line, each line saying exactly what its row draws; drawn only by a
#: WORKER_CAPABILITY_SAFE_ZONE holder (the news-v30 worker) and frozen only while MARKETING_BUILD_UP_THEME_ENABLED is on.
BUILD_UP_THEME_SERIES: Tuple[str, ...] = ("theme_explainer",)
BUILD_UP_SERIES: Tuple[str, ...] = (BUILD_UP_LIST_SERIES + BUILD_UP_BARS_SERIES + BUILD_UP_ROSTER_SERIES
                                    + BUILD_UP_THEME_SERIES)
#: `output.video_features` — the frozen list (sorted; absent = [] = today's video).
VIDEO_FEATURES_KEY = "video_features"
#: `output.video_build_up` — composed by `news_templates` for a 13F list and (news-v27) a Money Map, profit or loss year
#: (and compared by `revalidate`):
#: {"hook": str, "video_script": [str, …], "rows": [int, …]}. Sent as the read-back's `build_up` only while the
#: feature is frozen and the holder declares video_v3.
BUILD_UP_KEY = "video_build_up"
#: `output.end_card` — frozen at write time beside `short_end` (`post_copy.end_card`): {"note", "date", "voice",
#: "icon"}. Sent as the read-back's `end_card` only while the feature is frozen and the holder declares video_v3.
END_CARD_KEY = "end_card"
#: What a VIDEO asset declares about its timeline (news-v26; the worker's metadata, each optional, absent = False /
#: None — every video before news-v26): `build_up` (a bool) — its narration is the build-up's and its frames build
#: the list up; `build_up_fallback` (None or one of BUILD_UP_FALLBACK_REASONS) — a build-up narration whose frames
#: could not draw the list (the plain opening card under every line, aligned by construction); `end_line` (a bool) —
#: its narration ends with the frozen store line, spoken over the end card's own segment (DESIGN_REVIEW_1 R1-3: the
#: server fences on this declaration, never on which end card was drawn). `run_service._check_onscreen_text` fences
#: each against the narration the video names.
ASSET_METADATA_BUILD_UP = "build_up"
ASSET_METADATA_BUILD_UP_FALLBACK = "build_up_fallback"
ASSET_METADATA_END_LINE = "end_line"
BUILD_UP_FALLBACK_REASONS: Tuple[str, ...] = ("missing_glyphs", "no_fit")
#: 2026-12-06 (the animated Money Map, VIDEO_FEATURE_MM_ANIMATED): what a VIDEO asset declares about the animation,
#: each optional (absent = not drawn — every video before it, and every video of a holder without video_v6):
#: `mm_anim` (a bool) — True: the animation was drawn; False: its narration or render fell back to today's video, and
#: `mm_anim_fallback` (one of MM_ANIM_FALLBACK_REASONS, present exactly when `mm_anim` is False) says why — `voice`
#: (the voice stage gave today's narration: too long, a failed ladder or a re-claim; its own log line says which),
#: `refused` (the animator refused its input), `render_failed`, `timeout`, `oom`, `loudness`, `interrupted` (a
#: re-claim found the render's attempt marker); `mm_anim_teach` (only with True: the teaching line's lexicon id the
#: narration spoke, or null); `mm_anim_stats` (only with True: ≤ MM_ANIM_STATS_MAX scalar values, e.g. render
#: seconds). Shape only here; WHEN each is required is decided against the narration (`run_service`, 422).
ASSET_METADATA_MM_ANIM = "mm_anim"
ASSET_METADATA_MM_ANIM_FALLBACK = "mm_anim_fallback"
ASSET_METADATA_MM_ANIM_TEACH = "mm_anim_teach"
ASSET_METADATA_MM_ANIM_STATS = "mm_anim_stats"
MM_ANIM_FALLBACK_REASONS: Tuple[str, ...] = ("voice", "refused", "render_failed", "timeout", "oom", "loudness",
                                             "interrupted")
MM_ANIM_TEACH_MAX_CHARS = 40
#: A teaching line's id: one of `money_map_anim.TEACH_ORDER` (the `mm.teach.*` lines and the two reused lexicon ids).
MM_ANIM_TEACH_RE = re.compile(r"^mm\.(teach\.[a-z0-9]+|l3\.none|p\.gross)$")
MM_ANIM_STATS_MAX = 12
#: `output.video_mm_anim` — the animated Money Map's frozen block, composed by `news_templates` (and compared by
#: `revalidate`): {"variants": [{"teach", "hook", "video_script", "rows", "ring"} ×1-2], "ghost": [bool]}. Sent as the
#: read-back's `mm_anim` (with the badge) only while `mm_animated` is frozen and the holder declares video_v6.
MM_ANIM_KEY = "video_mm_anim"
#: `output.mm_anim_input` — the INPUT `compose` was given ({"teach": bool, "avoid": [teach ids]}), stored so
#: `revalidate` recomposes the same block; never compared (an input, like `first_line_prefix_on`).
MM_ANIM_INPUT_KEY = "mm_anim_input"
#: Run-metadata keys the WORKER writes (never SERVER_OWNED_RUN_METADATA): the claim's `attempts` PATCHed BEFORE the
#: animated narration's Kokoro ladder / the animation's render; a re-claim that finds one goes straight to today's path
#: (a process death during either costs that attempt only).
RUN_META_MM_ANIM_VOICE_TRY = "mm_anim_voice_try"
RUN_META_MM_ANIM_RENDER_TRY = "mm_anim_render_try"
#: … and the same `attempts` PATCHed AFTER the ladder accepted a narration / the animation was drawn (fix pass
#: 2026-12-06, diagnostics only): a re-claim that finds the marker WITH its "done" twin of the same attempt knows that
#: attempt finished the work and lost it later (an upload, a registration refusal) — not a crash inside it.
RUN_META_MM_ANIM_VOICE_DONE = "mm_anim_voice_done"
RUN_META_MM_ANIM_RENDER_DRAWN = "mm_anim_render_drawn"
#: 2026-12-12 (the animated lesson, WORKER_CAPABILITY_LESSON_V2): what a lesson VIDEO declares — `lesson_anim` (a bool:
#: True the two-lane animation was drawn, False today's video was) and `lesson_anim_fallback` (present exactly when
#: False: why). Absent on every video whose read-back carried no `lesson_anim` block. The worker's render markers
#: (RUN_META_LESSON_ANIM_RENDER_TRY / _DRAWN) work as the Money Map's: a re-claim that finds one never animates again.
ASSET_METADATA_LESSON_ANIM = "lesson_anim"
ASSET_METADATA_LESSON_ANIM_FALLBACK = "lesson_anim_fallback"
LESSON_ANIM_FALLBACK_REASONS: Tuple[str, ...] = ("refused", "render_failed", "timeout", "oom", "loudness",
                                                 "interrupted")
RUN_META_LESSON_ANIM_RENDER_TRY = "lesson_anim_render_try"
RUN_META_LESSON_ANIM_RENDER_DRAWN = "lesson_anim_render_drawn"


def validate_onscreen_text(entries: Any) -> None:
    """`metadata.onscreen_text` of a video asset: a non-empty list of distinct non-empty strings.
    Shape only — WHICH strings are allowed needs the accepted script (run_service)."""
    if not isinstance(entries, list) or not entries:
        raise ValueError("metadata.onscreen_text must be a non-empty list")
    if len(entries) > ONSCREEN_TEXT_MAX:
        raise ValueError(f"metadata.onscreen_text has {len(entries)} entries (max {ONSCREEN_TEXT_MAX})")
    for i, t in enumerate(entries):
        if not isinstance(t, str) or not t.strip() or len(t) > ONSCREEN_TEXT_MAX_CHARS:
            raise ValueError(f"metadata.onscreen_text[{i}] must be 1-{ONSCREEN_TEXT_MAX_CHARS} characters")


def _drawable(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= ONSCREEN_TEXT_MAX_CHARS


def image_post_problem(value: Any) -> Optional[str]:
    """Why `value` is not a usable `image_post` — `{"title": str, "paragraphs": [2-4 str]}`, every
    string non-blank and short enough to be declared as on-screen text — or None when it is. Pure.
    Shape only: WHAT it says was validated and judged by the writer (and is read back by the
    server's on-screen check against the stored copy, string for string)."""
    if not isinstance(value, dict):
        return f"not an object ({type(value).__name__})"
    if not _drawable(value.get("title")):
        return f"title must be 1-{ONSCREEN_TEXT_MAX_CHARS} non-blank characters"
    paragraphs = value.get("paragraphs")
    if not isinstance(paragraphs, list):
        return "paragraphs must be a list"
    if not IMAGE_POST_PARAGRAPHS_MIN <= len(paragraphs) <= IMAGE_POST_PARAGRAPHS_MAX:
        return (f"paragraphs has {len(paragraphs)} entries "
                f"({IMAGE_POST_PARAGRAPHS_MIN}-{IMAGE_POST_PARAGRAPHS_MAX} required)")
    for i, p in enumerate(paragraphs):
        if not _drawable(p):
            return f"paragraphs[{i}] must be 1-{ONSCREEN_TEXT_MAX_CHARS} non-blank characters"
    return None


def normalize_image_post(value: Any) -> Optional[Dict[str, Any]]:
    """A usable `image_post` reduced to exactly `{"title", "paragraphs"}` (strings untouched — the
    worker must draw them verbatim), or None when `value` is absent or unusable (the caller logs)."""
    if value is None or image_post_problem(value) is not None:
        return None
    return {"title": value["title"], "paragraphs": list(value["paragraphs"])}


def capped_metadata(v: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if v is None:
        return v
    try:
        size = len(json.dumps(v, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError) as e:
        raise ValueError(f"metadata is not plain JSON ({type(e).__name__})") from None
    if size > METADATA_MAX_BYTES:
        raise ValueError(f"metadata is {size} bytes (max {METADATA_MAX_BYTES})")
    return v


def validate_audio_words(words: Any, duration_seconds: Optional[float]) -> None:
    """`metadata.words` of an audio asset: [{"w": text, "s": start, "e": end}, …] in seconds,
    each word non-empty, 0 ≤ s < e, starts non-decreasing and never before the previous end,
    and the last end within the audio's duration (+ slack). ValueError names the first fault."""
    if not isinstance(words, list) or not words:
        raise ValueError("metadata.words must be a non-empty list")
    if len(words) > AUDIO_WORDS_MAX:
        raise ValueError(f"metadata.words has {len(words)} entries (max {AUDIO_WORDS_MAX})")
    prev_end = 0.0
    for i, w in enumerate(words):
        if not isinstance(w, dict) or set(w) - {"w", "s", "e", "line"}:
            raise ValueError(f"metadata.words[{i}] must be {{w, s, e[, line]}}")
        text, start, end = w.get("w"), w.get("s"), w.get("e")
        if not isinstance(text, str) or not text.strip() or len(text) > AUDIO_WORD_MAX_CHARS:
            raise ValueError(f"metadata.words[{i}].w must be 1-{AUDIO_WORD_MAX_CHARS} characters")
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
                   for x in (start, end)):
            raise ValueError(f"metadata.words[{i}] needs finite numeric s and e")
        if not 0 <= start < end:
            raise ValueError(f"metadata.words[{i}]: need 0 <= s < e, got s={start} e={end}")
        if start < prev_end - 1e-6:
            raise ValueError(f"metadata.words[{i}] starts at {start} before the previous end {prev_end}")
        line = w.get("line")
        if line is not None and (not isinstance(line, int) or isinstance(line, bool) or line < 0):
            raise ValueError(f"metadata.words[{i}].line must be a non-negative int")
        prev_end = end
    if duration_seconds is not None and prev_end > duration_seconds + AUDIO_TAIL_SLACK_SECONDS:
        raise ValueError(f"the last word ends at {prev_end}s, after the audio ({duration_seconds}s)")


class _Row(BaseModel):
    """A row echoed back to the worker. Unknown columns are ignored so a later migration
    can add one without breaking the pinned worker image."""

    model_config = ConfigDict(extra="ignore")


class MarketingRun(_Row):
    id: str
    run_date: str
    status: str
    stage: str
    content_class: str
    template_id: Optional[str] = None
    source_ref: Optional[str] = None
    worker_version: Optional[str] = None
    dry_run: bool = True
    attempts: int = 0
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    timings: Dict[str, Any] = Field(default_factory=dict)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    last_error: Optional[str] = None
    # Additive echo (migration 210): which lane this run is (RUN_LANES). A row read before 210 is applied
    # has no column and is the main lane, which is also the column's default. A worker image older than the
    # spotlight lane ignores the key (it reads the run as a plain dict).
    lane: str = RUN_LANE_MAIN


class MarketingAsset(_Row):
    id: str
    run_id: str
    kind: str
    storage_path: str
    content_type: str
    bytes: Optional[int] = None
    sha256: str
    duration_seconds: Optional[float] = None
    status: str
    metadata: Dict[str, Any] = Field(default_factory=dict)


class MarketingPost(_Row):
    id: str
    run_id: str
    platform: str
    format: str
    status: str
    title: Optional[str] = None
    caption: str = ""
    asset_ids: List[str] = Field(default_factory=list)
    idempotency_key: str
    external_id: Optional[str] = None
    external_url: Optional[str] = None
    attempts: int = 0
    last_error: Optional[str] = None
    cost_micros: int = 0
    metadata: Dict[str, Any] = Field(default_factory=dict)


# ── requests ─────────────────────────────────────────────────────────────────


class RunClaimRequest(BaseModel):
    run_date: str = Field(..., description="ET calendar day, YYYY-MM-DD")
    worker_version: str = Field(..., min_length=1, max_length=64)
    dry_run: bool = True
    # The nonce of THIS claim. A worker image older than the spotlight lane (2026-11-15) minted one per
    # process; since then the worker mints a fresh one per candidate claim (one per lane it tries in a
    # tick), so two runs held by one process never share a claim pair — `/assets/{id}/complete` carries
    # no run id, so a shared nonce would weaken its fence. If the response to its own successful claim
    # is lost (timeout after the INSERT committed), the in-request retry resends the same body — the
    # same nonce — finds a fresh `in_progress` row carrying it, and is told CLAIMED again instead of
    # "someone else has it".
    # REQUIRED since the caller-claim fence (2026-09-26): every later worker call presents
    # `X-Marketing-Claim: <attempts>.<claim_nonce>`, and a claim with no nonce could never be
    # presented. Lower-case hex, the shape `uuid.uuid4().hex` mints.
    claim_nonce: str = Field(..., pattern=r"^[0-9a-f]{16,64}$")
    # True = resume an existing resumable run only; never create one. Used by ticks outside
    # the ET window to finish a run killed after the last in-window tick.
    resume_only: bool = False
    # What this worker image can render (WORKER_CAPABILITIES; drop 1). Optional: an older worker
    # sends none and keeps today's text posts. Bounded and typed — a non-list or a non-string
    # value is a 422 — but an UNKNOWN string is dropped with a WARNING, never a 422: a newer worker
    # (one that declares a capability this web does not know yet) must not lose every claim to a web
    # rollback; it is simply not credited with what this web cannot use. news-v23 phase 3 (2026-11-20): the
    # worker declared EIGHT (theme_angles) — exactly the bound of every web before that one (8); the bound here is
    # 16. news-v26 (2026-11-28): the worker declares NINE (video_v3), which only a 16-bound web (live since news-v23
    # phase 3) accepts — never roll the web back past that build while a nine-capability worker runs.
    # news-v27 (2026-12-04): TEN (build_up_bars), still inside the same 16 bound.
    capabilities: List[str] = Field(default_factory=list, max_length=16)

    @field_validator("capabilities")
    @classmethod
    def _capabilities(cls, v: List[str]) -> List[str]:
        unknown = sorted({c for c in v if c not in WORKER_CAPABILITIES})
        if unknown:
            logger.warning("marketing claim: the worker declared %d capabilit%s this web does not know (%s) — "
                           "dropped, the claim proceeds with %s", len(unknown), "y" if len(unknown) == 1 else "ies",
                           ", ".join(repr(c[:40]) for c in unknown[:8]),
                           sorted({c for c in v if c in WORKER_CAPABILITIES}) or "none")
        return sorted({c for c in v if c in WORKER_CAPABILITIES})

    @field_validator("run_date")
    @classmethod
    def _iso_date(cls, v: str) -> str:
        # `date.fromisoformat` accepts only YYYY-MM-DD on 3.11 — exactly the contract.
        return date.fromisoformat(v).isoformat()


class RunClaimResponse(BaseModel):
    claimed: bool
    # Why the claim was or was not granted: claimed | already_done | in_progress |
    # media_ready | attempts_exhausted | no_run | not_scheduled. The worker branches on this and
    # exits 0 on every non-claimed reason. `not_scheduled` (the spotlight lane's claim route only,
    # 2026-11-15) is answered before any read or write when the lane is closed for that run date:
    # MARKETING_SPOTLIGHT_ENABLED off, not one of MARKETING_SPOTLIGHT_WEEKDAYS, the lane's hours
    # failing their rule (selection.spotlight_lane_open), or no news class (C or F) in
    # MARKETING_CONTENT_CLASSES.
    reason: str
    # None only for reason == no_run (a resume_only request found nothing to resume) and for
    # not_scheduled (the spotlight lane read and wrote nothing).
    run: Optional[MarketingRun] = None


class RunUpdateRequest(BaseModel):
    """Every field optional; only the ones sent are written."""

    stage: Optional[str] = None
    status: Optional[str] = None
    content_class: Optional[str] = None
    template_id: Optional[str] = None
    source_ref: Optional[str] = None
    last_error: Optional[str] = Field(default=None, max_length=2000)
    # Merged into the existing JSONB, key by key — a stage reports only its own timing.
    timings: Optional[Dict[str, float]] = None
    metadata: Optional[Dict[str, Any]] = None
    finished: bool = False

    @field_validator("metadata")
    @classmethod
    def _metadata(cls, v: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        return capped_metadata(v)

    @field_validator("stage")
    @classmethod
    def _stage(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in RUN_STAGES:
            raise ValueError(f"stage must be one of {RUN_STAGES}")
        return v

    @field_validator("status")
    @classmethod
    def _status(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in RUN_STATUSES:
            raise ValueError(f"status must be one of {RUN_STATUSES}")
        return v

    @field_validator("content_class")
    @classmethod
    def _cls(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in CONTENT_CLASSES:
            raise ValueError(f"content_class must be one of {CONTENT_CLASSES}")
        return v


class AssetRegisterRequest(BaseModel):
    kind: str
    ext: str
    sha256: str
    bytes: int = Field(..., ge=0)
    duration_seconds: Optional[float] = Field(default=None, ge=0)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        # The worker renders media; copy (script/caption/blog) is server-authored and never
        # uploaded by it. ASSET_KINDS (the CHECK list) is wider on purpose.
        if v not in WORKER_ASSET_KINDS:
            raise ValueError(f"kind must be one of {WORKER_ASSET_KINDS}")
        return v

    @field_validator("ext")
    @classmethod
    def _ext(cls, v: str) -> str:
        v = v.lower().lstrip(".")
        if v not in ASSET_EXTENSIONS:
            raise ValueError(f"ext must be one of {tuple(ASSET_EXTENSIONS)}")
        return v

    @field_validator("sha256")
    @classmethod
    def _sha(cls, v: str) -> str:
        v = v.lower()
        if len(v) != _SHA256_HEX_LEN or any(c not in "0123456789abcdef" for c in v):
            raise ValueError("sha256 must be 64 lowercase hex characters")
        return v

    @field_validator("metadata")
    @classmethod
    def _metadata(cls, v: Dict[str, Any]) -> Dict[str, Any]:
        return capped_metadata(v) or {}

    @model_validator(mode="after")
    def _kind_matches_ext(self) -> "AssetRegisterRequest":
        allowed = ASSET_KIND_EXTENSIONS.get(self.kind, ())
        if self.ext not in allowed:
            raise ValueError(f"a {self.kind!r} asset must be one of {allowed}, not {self.ext!r}")
        if "words" in self.metadata:
            if self.kind != "audio":
                raise ValueError("only an audio asset carries metadata.words")
            validate_audio_words(self.metadata["words"], self.duration_seconds)
        role = self.metadata.get("image_role")
        if "image_role" in self.metadata:
            if self.kind != "card":
                raise ValueError("only a card asset carries metadata.image_role")
            if role not in IMAGE_ROLES:
                raise ValueError(f"metadata.image_role must be one of {IMAGE_ROLES}")
        post_image = self.kind == "card" and role == IMAGE_ROLE_POST
        if post_image:
            # The image every image post of the run carries: a JPEG under every outlet's photo limit.
            if self.ext != POST_IMAGE_EXT:
                raise ValueError(f"a post image must be a .{POST_IMAGE_EXT}, not .{self.ext}")
            if self.bytes > POST_IMAGE_MAX_BYTES:
                raise ValueError(f"a post image is {self.bytes} bytes (max {POST_IMAGE_MAX_BYTES})")
        if "onscreen_text" in self.metadata:
            # A video, or the post image: the two assets whose drawn text the server checks against
            # the accepted output (`run_service`). Any other asset declaring text would be text
            # nothing checks.
            if self.kind != "video" and not post_image:
                raise ValueError("only a video or a post image (a card with image_role "
                                 f"{IMAGE_ROLE_POST!r}) carries metadata.onscreen_text")
            validate_onscreen_text(self.metadata["onscreen_text"])
        elif self.kind == "video":
            # Mandatory: without it the server cannot say what a video draws, and video could
            # never become auto-publishable (§12.8).
            raise ValueError("a video asset must declare metadata.onscreen_text")
        elif post_image:
            # Mandatory for the same reason: an image post's picture IS its words.
            raise ValueError("a post image must declare metadata.onscreen_text")
        # Per-post art (workstream C): each surface declares the art it drew on its OWN asset kind only — the post
        # image `art_sha256`, the video `opening_art_sha256` — as None or 64 lower-case hex. Whether it is the
        # accepted art (and the label is drawn) is the service's check (`run_service`, 422).
        for key, allowed_here, what in ((ASSET_METADATA_ART_SHA, post_image, "a post image"),
                                        (ASSET_METADATA_OPENING_ART_SHA, self.kind == "video", "a video")):
            if key not in self.metadata:
                continue
            if not allowed_here:
                raise ValueError(f"only {what} carries metadata.{key}")
            value = self.metadata[key]
            if value is not None and not (isinstance(value, str) and len(value) == _SHA256_HEX_LEN
                                          and all(c in "0123456789abcdef" for c in value)):
                raise ValueError(f"metadata.{key} must be null or 64 lower-case hex characters")
        # news-v26: a video's timeline declarations — on a video only, typed; whether each matches the narration the
        # video names is the service's check (`run_service._check_onscreen_text`, 422)
        for key in (ASSET_METADATA_BUILD_UP, ASSET_METADATA_END_LINE):
            if key in self.metadata:
                if self.kind != "video":
                    raise ValueError(f"only a video carries metadata.{key}")
                if not isinstance(self.metadata[key], bool):
                    raise ValueError(f"metadata.{key} must be a bool")
        if ASSET_METADATA_BUILD_UP_FALLBACK in self.metadata:
            if self.kind != "video":
                raise ValueError(f"only a video carries metadata.{ASSET_METADATA_BUILD_UP_FALLBACK}")
            reason = self.metadata[ASSET_METADATA_BUILD_UP_FALLBACK]
            if reason is not None and not (isinstance(reason, str) and reason in BUILD_UP_FALLBACK_REASONS):
                raise ValueError(f"metadata.{ASSET_METADATA_BUILD_UP_FALLBACK} must be null or one of "
                                 f"{BUILD_UP_FALLBACK_REASONS}")
            if reason is not None and self.metadata.get(ASSET_METADATA_BUILD_UP) is not True:
                raise ValueError(f"metadata.{ASSET_METADATA_BUILD_UP_FALLBACK} explains a build-up video only")
        _validate_mm_anim_metadata(self.kind, self.metadata)
        _validate_lesson_anim_metadata(self.kind, self.metadata)
        return self


def _validate_lesson_anim_metadata(kind: str, metadata: Dict[str, Any]) -> None:
    """2026-12-12: the animated lesson's declarations (ASSET_METADATA_LESSON_ANIM*) — SHAPE only: a video only;
    `lesson_anim` a bool; `lesson_anim_fallback` one of LESSON_ANIM_FALLBACK_REASONS, present exactly when False."""
    present = [k for k in (ASSET_METADATA_LESSON_ANIM, ASSET_METADATA_LESSON_ANIM_FALLBACK) if k in metadata]
    if not present:
        return
    if kind != "video":
        raise ValueError(f"only a video carries metadata.{present[0]}")
    if ASSET_METADATA_LESSON_ANIM not in metadata:
        raise ValueError(f"metadata.{present[0]} needs metadata.{ASSET_METADATA_LESSON_ANIM}")
    drawn = metadata[ASSET_METADATA_LESSON_ANIM]
    if not isinstance(drawn, bool):
        raise ValueError(f"metadata.{ASSET_METADATA_LESSON_ANIM} must be a bool")
    reason = metadata.get(ASSET_METADATA_LESSON_ANIM_FALLBACK)
    if drawn and ASSET_METADATA_LESSON_ANIM_FALLBACK in metadata:
        raise ValueError(f"metadata.{ASSET_METADATA_LESSON_ANIM_FALLBACK} explains an animation that was NOT drawn")
    if not drawn and not (isinstance(reason, str) and reason in LESSON_ANIM_FALLBACK_REASONS):
        raise ValueError(f"metadata.{ASSET_METADATA_LESSON_ANIM} false needs metadata."
                         f"{ASSET_METADATA_LESSON_ANIM_FALLBACK}, one of {LESSON_ANIM_FALLBACK_REASONS}")


def _validate_mm_anim_metadata(kind: str, metadata: Dict[str, Any]) -> None:
    """2026-12-06: the animated Money Map's declarations on an asset (ASSET_METADATA_MM_ANIM*) — SHAPE only: on a
    video only; `mm_anim` a bool; `mm_anim_fallback` one of MM_ANIM_FALLBACK_REASONS, present exactly when `mm_anim` is
    False; `mm_anim_teach` (null or a teaching-line id) and `mm_anim_stats` (≤ MM_ANIM_STATS_MAX scalar values) only
    with `mm_anim` True. Whether they match the narration and the frozen features is `run_service`'s 422."""
    keys = (ASSET_METADATA_MM_ANIM, ASSET_METADATA_MM_ANIM_FALLBACK, ASSET_METADATA_MM_ANIM_TEACH,
            ASSET_METADATA_MM_ANIM_STATS)
    present = [k for k in keys if k in metadata]
    if not present:
        return
    if kind != "video":
        raise ValueError(f"only a video carries metadata.{present[0]}")
    if ASSET_METADATA_MM_ANIM not in metadata:
        raise ValueError(f"metadata.{present[0]} needs metadata.{ASSET_METADATA_MM_ANIM}")
    drawn = metadata[ASSET_METADATA_MM_ANIM]
    if not isinstance(drawn, bool):
        raise ValueError(f"metadata.{ASSET_METADATA_MM_ANIM} must be a bool")
    if drawn:
        if ASSET_METADATA_MM_ANIM_FALLBACK in metadata:
            raise ValueError(f"metadata.{ASSET_METADATA_MM_ANIM_FALLBACK} explains an animation that was NOT drawn")
    else:
        reason = metadata.get(ASSET_METADATA_MM_ANIM_FALLBACK)
        if not (isinstance(reason, str) and reason in MM_ANIM_FALLBACK_REASONS):
            raise ValueError(f"metadata.{ASSET_METADATA_MM_ANIM} false needs metadata."
                             f"{ASSET_METADATA_MM_ANIM_FALLBACK}, one of {MM_ANIM_FALLBACK_REASONS}")
        for key in (ASSET_METADATA_MM_ANIM_TEACH, ASSET_METADATA_MM_ANIM_STATS):
            if key in metadata:
                raise ValueError(f"metadata.{key} describes a drawn animation only")
    if ASSET_METADATA_MM_ANIM_TEACH in metadata:
        teach = metadata[ASSET_METADATA_MM_ANIM_TEACH]
        if teach is not None and not (isinstance(teach, str) and len(teach) <= MM_ANIM_TEACH_MAX_CHARS
                                      and MM_ANIM_TEACH_RE.fullmatch(teach)):
            raise ValueError(f"metadata.{ASSET_METADATA_MM_ANIM_TEACH} must be null or a teaching-line id")
    if ASSET_METADATA_MM_ANIM_STATS in metadata:
        stats = metadata[ASSET_METADATA_MM_ANIM_STATS]
        if not (isinstance(stats, dict) and len(stats) <= MM_ANIM_STATS_MAX
                and all(isinstance(k, str) and len(k) <= 40 for k in stats)
                and all(v is None or isinstance(v, (bool, int, float, str)) for v in stats.values())
                and all(len(v) <= 80 for v in stats.values() if isinstance(v, str))):
            raise ValueError(f"metadata.{ASSET_METADATA_MM_ANIM_STATS} must be a dict of at most "
                             f"{MM_ANIM_STATS_MAX} scalar values")


class SignedUpload(BaseModel):
    method: str = "PUT"
    url: str
    token: str
    bucket: str
    path: str
    content_type: str


class AssetRegisterResponse(BaseModel):
    asset: MarketingAsset
    # None when the asset was already `ready` (a resumed run re-registering the same bytes).
    upload: Optional[SignedUpload] = None


class MarketingAssetView(MarketingAsset):
    """A `ready` asset as the worker reads it back (`GET /runs/{id}/assets`): the row plus its
    public URL, so a later stage re-derives media from ready rows (rules marketing.md §2)
    instead of trusting its own memory of an earlier stage."""
    public_url: Optional[str] = None


class RunAssetsResponse(BaseModel):
    #: The canonical narration of the run (`metadata.voice_asset_id`, written in the SAME
    #: PATCH as `stage=voiced`), verified by the server: kind `audio`, `ready`, this run.
    #: None when the run has none (or the pointer does not verify — logged).
    voice_asset_id: Optional[str] = None
    #: The run's rendered video (`metadata.video_asset_id`, written in the SAME PATCH as
    #: `stage=rendered`), verified the same way: kind `video`, `ready`, this run. Added in
    #: Phase 4 (add-only: an older worker ignores it).
    video_asset_id: Optional[str] = None
    #: The run's post image (`metadata.image_asset_id`, written in the `rendered` checkpoint PATCH),
    #: verified the same way: kind `card` with `metadata.image_role` IMAGE_ROLE_POST, `ready`, this
    #: run. What every image post of the run carries. Drop 1 (add-only).
    image_asset_id: Optional[str] = None
    assets: List[MarketingAssetView] = Field(default_factory=list)
    #: The run's lane (RUN_LANES, migration 210): an additive echo a resumed stage may check its own lane
    #: against. An older worker ignores it.
    lane: str = RUN_LANE_MAIN


class AssetCompleteResponse(BaseModel):
    asset: MarketingAsset


class PostSpec(BaseModel):
    platform: str
    format: str
    title: Optional[str] = Field(default=None, max_length=500)
    caption: str = Field(default="", max_length=10000)
    asset_ids: List[str] = Field(default_factory=list, max_length=20)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("asset_ids")
    @classmethod
    def _uuids(cls, v: List[str]) -> List[str]:
        # The column is UUID[]; a non-UUID would surface as a 22P02 from PostgREST after the
        # ledger call, not as a 422 that names the field.
        from uuid import UUID

        out = []
        for item in v:
            try:
                out.append(str(UUID(str(item))))
            except (ValueError, AttributeError, TypeError):
                raise ValueError(f"asset_ids must be UUIDs, got {item!r}")
        return out

    @field_validator("platform")
    @classmethod
    def _platform(cls, v: str) -> str:
        if v not in POST_PLATFORMS:
            raise ValueError(f"platform must be one of {POST_PLATFORMS}")
        return v

    @field_validator("format")
    @classmethod
    def _format(cls, v: str) -> str:
        if v not in POST_FORMATS:
            raise ValueError(f"format must be one of {POST_FORMATS}")
        return v


class PostsCreateRequest(BaseModel):
    posts: List[PostSpec] = Field(..., min_length=1, max_length=40)


class PostsCreateResponse(BaseModel):
    posts: List[MarketingPost]


# ── the day's script (Phase 2, migration 173) ────────────────────────────────


class WorkerScript(BaseModel):
    """What the worker needs to voice and render. Captions are NOT here — they are
    server-authored and reach the ledger only through `create_posts`."""

    hook: str
    video_script: List[str]
    cards: List[Dict[str, str]]
    carousel_slides: List[Dict[str, str]]
    disclaimer_card: str
    outlets: List[str] = Field(default_factory=list)
    # Drop 1 (add-only). All three are None for a script accepted before image posts existed: the
    # worker then falls back to its own render.POST_FORMAT and the server validates as before.
    #: {platform: "video" | "image" | "text"} for every outlet the script carries copy for — frozen
    #: at write time; `create_posts` records each platform only in this format.
    post_formats: Optional[Dict[str, str]] = None
    #: {"title": str, "paragraphs": [2-4 str]} — what the post image draws (with `image_footer`).
    image_post: Optional[Dict[str, Any]] = None
    #: The code-owned footer burned into the post image (`post_copy.image_footer`); set only when
    #: some format is "image".
    image_footer: Optional[str] = None
    # Drop 2 (add-only; "Company Weekly" templates). Pydantic DROPS undeclared keys from this
    # response model, so every field the worker reads is declared here. All default to "absent": a
    # lesson script (or one accepted before drop 2) renders exactly as before.
    #: CONTENT_CLASSES value of the day's script ("A" for a lesson; "C"/"F" for a template).
    content_class: Optional[str] = None
    #: "ai" (the writer) or TEMPLATE_AUTHORSHIP; decides the disclaimer wording the worker burns in.
    authorship: Optional[str] = None
    #: The news series id of a template script (`selection.SERIES`), else None.
    series: Optional[str] = None
    #: VIDEO_LAYOUT_PER_LINE or None (the lesson layout).
    video_layout: Optional[str] = None
    #: A template video's opening card ({kicker, logos, chip?, figure?, headline}), validated by the
    #: server before it is sent (`template_onscreen.validate_opening_card`).
    opening_card: Optional[Dict[str, Any]] = None
    #: A template post image's closed layout spec (`template_onscreen.validate_image_spec`).
    image_spec: Optional[Dict[str, Any]] = None
    #: Stored company logos: [{key, name, url|None, sha256|None, bytes|None, width|None, height|None}].
    logos: List[Dict[str, Any]] = Field(default_factory=list)
    # Batch 2 (add-only, 2026-10-19). Declared, so this web ALWAYS serialises both keys — their presence
    # is how a Batch 2 worker knows the web knows the new end card (an older web's read-back has neither,
    # and the worker then keeps VIDEO_LEGACY_CTA).
    #: The VIDEO_FEATURES frozen for the run (sorted; `script_service.worker_video_fields`), only those the
    #: read-back can carry: [] for every run frozen without them, and for any script accepted before.
    video_features: List[str] = Field(default_factory=list)
    #: The end card's CTA — one of VIDEO_BRAND_TEXT: VIDEO_END_CARD_CTA while the accepted output's store
    #: state is live or preorder, else VIDEO_LEGACY_CTA (owner decision 6) — and, news-v26 (owner 2026-12-03),
    #: VIDEO_DOWNLOAD_CTA in its place while the state is LIVE and the holder declared video_v3
    #: (`script_service.end_card_cta`). None only from an older web.
    end_card_cta: Optional[str] = None
    #: The DATA CARD's slot (Batch 2 fix CARDS-B2-1, 2026-10-20; add-only): the 0-based index into `cards` —
    #: the script's own content cards, never the code-owned opening card or the disclaimer card — of the ONE
    #: card the data card REPLACES (`template_onscreen.data_card_slot`: a fact card the post picture already
    #: shows, never one of the series' hedge, caveat, explainer or source cards). Set exactly when
    #: `video_features` carries data_card; None otherwise, and absent from an older web's read-back. The worker
    #: draws a data card only with data_card AND a valid slot (an int, not a bool, inside `cards`, a text
    #: card); else no data card — today's text cards.
    data_card_slot: Optional[int] = None
    #: Per-post ART (workstream C, 2026-11-16; add-only): {url, sha256, bytes, width, height} of the accepted output's
    #: checked, stored picture (`post_art.worker_art`) — sent ONLY while MARKETING_ART_ENABLED is on, read at call
    #: time (the kill switch: off, the next render draws none), and never the models, the subject, the checks or the
    #: usage. None otherwise (a lesson, no art, a failed record, an older web). The worker draws it on the `feature`
    #: picture's band and the template video's opening card, and declares what it drew; art is never required.
    art: Optional[Dict[str, Any]] = None
    #: news-v23 (2026-11-19; add-only): READBACK_LOOK on every read-back of this web — the look's own strings are
    #: allowed (see READBACK_LOOK). None only from an older web: the worker then draws without them.
    look: Optional[str] = None
    #: news-v26 (2026-11-28; add-only): the 13F BUILD-UP block — {"hook": str, "video_script": [str, …], "rows":
    #: [int, …]} (BUILD_UP_KEY, `template_onscreen.build_up_problem` against THIS read-back's `opening_card`) — set
    #: exactly when `video_features` carries build_up (frozen, a BUILD_UP_SERIES template, a holder declaring video_v3);
    #: None otherwise and absent from an older web's read-back. The worker narrates the block's hook and lines in place
    #: of `hook` / `video_script` (which stay today's) and draws one frame per line: the cover's list up to `rows[i]`.
    #: news-v27: a Money Map block (BUILD_UP_BARS_SERIES, rows [1, 2, 3], `template_onscreen.build_up_problem_for`
    #: against THIS read-back's `image_spec`) is sent only to a holder that also declared build_up_bars; its frames
    #: are the picture's panels up to `rows[i]` (header + revenue breakdown; + the flow, or a loss year's costs card;
    #: + the callout, or the costs card's callout).
    build_up: Optional[Dict[str, Any]] = None
    #: news-v26: the SHORT END CARD — {"note": END_CARD_NOTE, "date": "Nov 28, 2026", "voice": str | None, "icon":
    #: bool} (END_CARD_KEY, `post_copy.end_card`, frozen with the run's store state) — set exactly when `video_features`
    #: carries short_end; None otherwise. The worker draws `end_card_cta` (with the download icon only when `icon`),
    #: then the note and the date, and narrates `voice` (when not None) LAST, over the end card; `disclaimer_card`
    #: stays in every read-back (the fallback end card).
    end_card: Optional[Dict[str, Any]] = None
    #: 2026-12-05 (add-only): the SERIES BADGE — {"id", "text"} (SERIES_BADGE_KEYS: the output's series, or a
    #: lesson's template id, and that id's current SERIES_BADGES name) — set exactly when `video_features` carries
    #: series_badge (frozen, a SERIES_BADGES id, a holder declaring video_v5); None otherwise.
    series_badge: Optional[Dict[str, str]] = None
    #: 2026-12-06 (add-only): the ANIMATED Money Map block — {"variants": [{"teach", "hook", "video_script", "rows",
    #: "ring"} ×1-2, with-teach first], "ghost": [bool], "badge": "Out of Every $100"} (MM_ANIM_KEY plus the money_map
    #: badge) — set exactly when `video_features` carries mm_animated (frozen, a holder declaring video_v6, with
    #: `build_up` and `end_card` also sent); None otherwise.
    mm_anim: Optional[Dict[str, Any]] = None
    #: 2026-12-12 (add-only): the Myth vs Fact lesson's SPLIT picture block (`lesson_visuals.split_picture_block`) and
    #: its two-lane ANIMATED video block (`lesson_visuals.scene_block`) — each set only when frozen into the accepted
    #: output AND the holder declared lesson_v2; None otherwise and absent from an older web's read-back.
    lesson_picture: Optional[Dict[str, Any]] = None
    lesson_anim: Optional[Dict[str, Any]] = None


class ScriptKickResponse(BaseModel):
    """`POST /runs/{run_id}/script` always answers 200 with one of these states; content
    outcomes are never HTTP errors (a 4xx/5xx is reserved for the ledger itself):

    * `rest_day`   — not a posting day. Final: close the run `skipped`.
    * `generating` — the writer is working; poll again in ~15 s.
    * `deferred`   — the writer failed transiently; stop this tick (retry_after_seconds).
    * `accepted`   — `script` is set. Final.
    * `rejected`   — the day is skipped. Final. `reason` (SCRIPT_REJECT_REASONS) says why, and
      only `content` means the drafts failed the compliance checks — `violations` is filled
      for that reason alone. `writer_unavailable` is an outage, not a content verdict;
      `nothing_qualified` is a spotlight day whose series chain found no record (never the
      lesson).
    """

    status: str
    source_ref: Optional[str] = None
    template_id: Optional[str] = None
    retry_after_seconds: Optional[int] = None
    violations: List[str] = Field(default_factory=list)
    script: Optional[WorkerScript] = None
    # Set only when status == "rejected"; one of SCRIPT_REJECT_REASONS.
    reason: Optional[str] = None
