"""
The `rendered` and `assets_ready` stages (Phase 4, SYSTEM_DESIGN_GUIDELINES §12.8): turn the day's
accepted script and its narration into ONE 9:16 MP4 — and, since drop 1 (2026-10-09), its
`image_post` into ONE 4:5 post image — then record the day's posts.

Why each piece is shaped the way it is:

* **The narration comes back from the server**, never from an earlier stage's memory: the render
  reads the run's VERIFIED voice pointer through `GET /runs/{id}/assets` (a resumed run skipped the
  voice stage), downloads the public object with a byte cap and checks it against the row's
  sha256 before using a single frame of it (rules marketing.md §2).
* **What the video draws is declared and checked**: the stage registers the video with
  `metadata.onscreen_text` — every string its cards drew (`cards.onscreen_strings`) — and the
  narration it burned (`metadata.voice_asset_id`). The server refuses anything that is not the
  accepted script's cards, its disclaimer card or the code-owned end card, and refuses a video
  without the disclaimer card (`run_service._check_onscreen_text`). The pixels themselves are not
  verified; that is why video posts are always born `pending_review`.
* **The disclaimer card is never cut**: it plays AFTER the narration for
  `voice.DISCLAIMER_CARD_SECONDS`, and the audio is padded to cover it (`video.build_argv` —
  never `-shortest`), and the ffprobe gate asserts the full duration.
* **Reuse before rendering**: a `ready` video of this run whose `render_key` matches (same audio
  bytes and word table, same cards, same card/video pipeline versions, same thread count — x264
  output depends on it) IS the render; nothing is encoded again, so a re-claimed attempt never
  mints a second public object.
* **Content that cannot be drawn ends the day, not the attempts**: a glyph the font lacks or a card
  that cannot fit at the floor size fails the same way on every retry, so it is a
  `SkipRun("unrenderable_text")`, not six failed attempts.
* **Formats are the server's, frozen per run** (drop 1): the accepted script carries
  `post_formats` ({platform: "video" | "image" | "text"}), decided once at write time, and the
  worker records each outlet in exactly that format — never its own choice (`create_posts`
  refuses any other). A script accepted before drop 1 carries none (`post_formats` null), and the
  worker falls back to `POST_FORMAT` below: TikTok, YouTube and Instagram get the video; Facebook
  and LinkedIn stay text (their caption disclaimer says "Written with AI assistance" — right for
  text, an under-disclosure on the narrated video); X, Threads and Bluesky are text-only outlets.
  The Instagram carousel is deferred until the caption disclaimer is composed per format.
* **The post image** (an "image" format anywhere in the run): ONE 1080×1350 baseline JPEG of the
  script's `image_post` title + paragraphs and the server's `image_footer` (`cards.render_image`),
  registered as a `card` with `metadata.image_role = "post_image"` and its drawn strings in
  `metadata.onscreen_text` — the server allows only those strings and requires the footer
  (`run_service._check_post_image_text`). Every image post of the run carries it, read back as the
  verified `image_asset_id`. Reused by `render_key` like the video.
* **Template (news) scripts** (drop 2a, `authorship == "template"`): the company logos are
  resolved ONCE per stage (`logos.resolve_logos` — verified files or wordmark plates; a logo never
  ends the day) and shared by both media; the video is the opening card over the hook plus one card
  per narration line (`hook_card=True`); the post image is the closed `image_spec`
  (`news_layouts`), never the `image_post` alt text; both reuse keys carry the logos drawn,
  `image_spec`, `opening_card` and `video_layout`. A `create_posts` refused with
  MARKETING_TEMPLATE_REFUSED skips the day `template_refused` (deterministic, never retried) — and so
  does a picture or video registration refused with it (final review 2026-11-20: a template accepted
  under another template version, resumed after a deploy, can never post).
* **Nothing is uploaded before every refusal is known**: the glyph checks, the image's layout and
  byte cap and the video's cards all run before the first registration, so a day skipped for its
  content leaves no public object behind.
* **The video features** (Batch 2, 2026-10-19, "first seconds"): the server freezes them per run and
  the script read-back carries them (`video_features`, read ONLY through `cards.video_features`) —
  `cards_for_script` draws a lesson's HOOK card or a template's DATA card from them (each checked
  with this stage's font and layout engine, and left out — today's card — when it cannot be drawn),
  the timeline shows card 0 alone over the hook whenever it is a hook or an opening card
  (`cards.opens_on_hook_card`), the hook's burned captions are not drawn under a hook card that
  shows the same words (`captions.without_hook_card_words`), and `push_in` zooms card 0
  (`video.push_in_filters`). The end card draws the CTA the read-back names (`end_card_cta`; an
  older web names none and the card keeps "caydexinvest.com"). Every string a feature card drew is
  declared in `metadata.onscreen_text` like any other, and the reuse key carries the frozen
  features, the card kinds and the data card's slot (`cards.applied_data_card_slot`: the text card
  it replaced — the one the read-back's `data_card_slot` names). A read-back without the features (an
  older web, a run frozen without them) renders exactly today's video, with drop 1's call.
* **The push-in never costs the day** (B2-PUSHIN-NO-FALLBACK, 2026-10-20). It is frozen into the run at
  write time, so switching MARKETING_VIDEO_FEATURES off cannot rescue a run already written. When the
  push-in render fails — ffmpeg exits non-zero (`video.RenderFailed`) or its output fails the gate
  (`video.RenderRejected`), but NOT a timeout or the memory limit (`RenderTimeout` / `RenderOOM`: a
  still card would hit them too) — the stage logs an ERROR naming the fallback and renders ONCE more
  without it: card 0 still, the same cards and strings, its own reuse key (the frozen features minus
  `push_in`), and `metadata.push_in` False with `push_in_fallback` saying why. The two renders share
  ONE ffmpeg budget (the fallback gets RENDER_TIMEOUT_SECONDS minus everything the first attempt took,
  and is not tried with less than PUSH_IN_FALLBACK_MIN_SECONDS), so the stage's worst case
  (`worst_case_seconds`) still holds. The local preview never falls back: it is how a host's ffmpeg is
  checked.
* **Per-post art** (workstream C, owner decisions 2026-11-15: "Picture and video cover"): while the web's
  MARKETING_ART_ENABLED is on, a template's read-back carries `art` ({url, sha256, bytes, width, height} — the
  checked picture the web stored). It is resolved ONCE per stage, in the logos' directory (`art.resolve_art`: only
  `art/<hex32>.jpg` of the run's own bucket origin, sha256-checked, decoded under its own pixel bound) and only
  when a medium of the day can draw it: the `feature` picture's band (`news_layouts.ART_LAYOUTS` — a main-lane
  picture never draws art) and the template video's opening card (`cards.cards_for_script(..., art=)`: one
  company). Each surface that DRAWS it burns `cards.ART_LABEL` and declares the art's sha256
  (`metadata.art_sha256` on the post image, `metadata.opening_art_sha256` on the video — None when not drawn;
  the server refuses a mismatch, a label without the declaration and the reverse). A surface that cannot draw it
  (`metadata.art_skipped` / `opening_art_skipped` say why) draws today's picture or opening card; art never skips,
  fails or delays the day, and a lesson carrying art ignores it (WARNING). Both reuse keys carry the art drawn
  or offered (`image_render_key(art=)`, `render_key(opening_art=)`); `worst_case_seconds` counts the one
  download (`art.ART_WORST_CASE_SECONDS`).

* **The 13F build-up and the short end card** (news-v26, owner decisions 2026-11-28; the frozen `build_up` /
  `short_end`, drawn only by a `video_v3` worker): the render first matches the narration's word table against every
  narration the read-back allows (`cards.narration_variants`: today's hook + lines or the build-up block's, each with or
  without the end card's store line LAST) — none matches: RenderInputError ("the narration is not the read-back's":
  a web rollback or a re-claim mid-run fails loudly, never a picture over another narration). The cards then FOLLOW
  that narration (DESIGN_REVIEW_1 R1-3/R1-4, DESIGN_REVIEW_2 M2): build-up words → one `frame` card per row step
  (`cards.cards_for_script(build_up=True)`), timed one frame per line (`video.build_up_timeline`, R1-7) — or, when
  the cover cannot be drawn here or the frames cannot be timed, the plain opening card under every line
  (`metadata.build_up_fallback`); today's words → today's cards. A spoken store line starts the end card
  (`video.timeline(end_line=)`, `video.end_card_tail`). The video DECLARES both (`metadata.build_up` while build_up is
  frozen, `metadata.end_line` while short_end is) and the server fences each against the narration — never which end
  card was drawn. No push-in on a build-up (WARNING: a zoomed frame 1 would make every row jump).

* **The ANIMATED Money Map** (2026-12-06, owner: "Yes, as recommended"; `mm_animated`, drawn only by a `video_v6`
  worker; DESIGN §3.4): the render animates ONLY when the read-back's `mm_anim` block reads (`cards.mm_anim`) AND the
  voice stage spoke one of its animated narrations (`narration_match` → NARRATION_MM_ANIM_TEACH / NARRATION_MM_ANIM).
  The reason for anything else is worked out from the WORDS (no ctx: it survives a re-claim): a block over today's
  narration is the voice stage's fallback (`mm_anim_fallback` "voice"); no block, no `mm_anim*` key at all. Reuse is
  looked up BEFORE any animation work — the animated key (`+anim`: anim_money_map.ANIM_RENDER_VERSION and the block),
  then the STATIC FALLBACK's key (today's build-up over the same narration), then its effects-minus key. Then the
  attempt marker (RUN_META_MM_ANIM_RENDER_TRY): found → an earlier attempt died inside the animation, never repeated
  ("interrupted"); else PATCHed, and the animation runs inside ANIM_BUDGET_SECONDS of the stage's ONE ffmpeg clock.
  ANY exception there (a guard's AnimRefused, a timeout, the memory limit, a loudness miss, ffmpeg, Pillow, OSError)
  is logged ERROR and renders today's build-up frames over the SAME narration (`video.build_up_timeline` with the
  variant's rows; the plain opening card when they cannot be timed) with what is left of the clock — the static
  render's own effects fallback still measured from the same start — declaring `mm_anim` False + the reason. Never a
  skipped day for the animation. A drawn animation declares `mm_anim` True, `mm_anim_teach`, `mm_anim_stats` and the
  strings it drew (`AnimPlan.onscreen`).

Heavy imports (Pillow via cards.py) live inside the functions. Nothing here imports app.*
(tests/test_marketing_worker.py scans it). `skip`, `uploader` and `hasher` are injected from
main.py for the same reason voice.py takes them.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import math
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

logger = logging.getLogger("marketing.render")

# The clock the push-in fallback's shared budget is read from (tests replace it at this binding).
_monotonic = time.monotonic

#: The format each outlet is recorded in when the accepted script froze none (a script accepted
#: before drop 1). Every pair must be one the server records (`POST_FORMATS_BY_PLATFORM`);
#: tests/test_marketing_worker.py pins that, and that the map covers exactly the outlets the writer
#: composes copy for.
POST_FORMAT: Dict[str, str] = {
    "tiktok": "video",
    "youtube": "video",
    "instagram": "video",
    "facebook": "text",
    "linkedin": "text",
    "x": "text",
    "threads": "text",
    "bluesky": "text",
}
#: The `error_code` the server answers `create_posts` with when the day's script was not judged in
#: `enforce` mode (app.api.error_response.ErrorCode.MARKETING_JUDGE_NOT_ENFORCED; duplicated —
#: the worker never imports app.* — and pinned equal by the worker tests).
JUDGE_NOT_ENFORCED = "MARKETING_JUDGE_NOT_ENFORCED"
#: The `error_code` the server answers `create_posts` with when the day's TEMPLATE (news) script
#: failed its re-check at write time, or MARKETING_CONTENT_CLASSES no longer lists its class
#: (ErrorCode.MARKETING_TEMPLATE_REFUSED, contract D13; duplicated and pinned like the one above).
#: Deterministic for the run: the day is skipped `template_refused`, never retried six times.
TEMPLATE_REFUSED = "MARKETING_TEMPLATE_REFUSED"
#: The narration is ~1-2 MB of AAC; anything near this is not our file.
AUDIO_MAX_BYTES = 50 * 1024 * 1024
#: A rendered clip this large is refused by the ffprobe gate (Reels allows 300 MB; a 75 s clip at
#: crf 20 is ~10-30 MB).
VIDEO_MAX_BYTES = 250 * 1024 * 1024
RENDER_THREADS_MAX = 4
#: Bump when anything this module feeds the render changes (the card set, the caption file, the
#: timeline inputs): part of the reuse keys, so a new render is a new object, never a stale reuse.
#: v2 (drop 1): videos open on the first content card (`video.timeline(..., hook_card=False)`);
#: the post image joined the stage. v3 (drop 2a): template (news) scripts — the opening card over
#: the hook (`hook_card=True`), one card per line, company logos, the template image layouts; the
#: keys carry the logos, `image_spec`, `opening_card` and `video_layout`. v4 (Batch 2): the frozen
#: video features — the hook card (and its hook captions left out), the data card, the push-in —
#: and the end card's CTA; the video key carries the features and the card kinds. v5 (the Batch 2
#: fix round, 2026-10-20): the caption file keeps a figure with its scale word (LIVE-CAP-1), the data
#: card replaces the card the read-back names (the key carries its slot), the push-in falls back to a
#: still card 0. v6 (2026-11-15, the spotlight posts): the `feature` template image (cards/v5) and, in
#: the same release (workstream C), the per-post art on the picture and the opening card — bumped ONCE
#: for both; a render that draws neither changes only its key.
#: v7 (news-v23, 2026-11-19, the approved look — cards/v6): every card and picture is redrawn; a template's keys
#: also carry its `series` (it picks the figures' colours: look.figure_tone), and every key the read-back's `look`
#: (`cards.new_look`: whether the look's own strings are drawn).
#: v8 (news-v26, 2026-11-28): the narration fence, the 13F build-up's frames and their one-frame-per-line timeline,
#: the short end card and the end card starting at the spoken store line.
#: v9 (news-v27, 2026-12-04): the Money Map build-up's frames (cards/v8: the picture's three panels revealed one per
#: narration line, the same `video.build_up_timeline` with rows [1, 2, 3]).
#: v10 (2026-12-05, owner: "do first 2 second fix", "sound effects yes"): card 0's ENTRANCE (`write_entrance`) and the
#: SFX bed (`sfx` frozen), and the fallback dropping either; a video drawing neither changes only its key.
#: v11 (2026-12-05, owner: "series names and badges: yes"): the SERIES BADGE on every card (`series_badge` frozen —
#: cards/v9); a video drawing none changes only its key.
#: v12 (2026-12-08, news-v29): the ROSTER build-up's frames (Congress Count, the Form 4 lists — cards/v10), timed by the
#: same `video.build_up_timeline`; a video drawing none changes only its key.
#: v13 (2026-12-10, news-v30): every 9:16 card clear of the platforms' top icons and button rail (cards/v11, the
#: captions lower and narrower, the push-in about the new column's middle) — every video moves.
RENDER_STAGE_VERSION = "render/v13"
#: The values the server freezes into an accepted script's `post_formats` (mirrors
#: app.schemas.marketing.FROZEN_POST_FORMATS; tests/test_marketing_worker.py pins them equal).
FROZEN_FORMATS: Tuple[str, ...] = ("video", "image", "text")
#: The post image's share of the stage's worst case: laying it out (≤ RAMP_STEPS + 1 tries) and up
#: to len(JPEG_QUALITIES) encodes of a 1080×1350 frame, generously, on a slow vCPU. 40 since 2026-11-16
#: (workstream C, decision 11; 20 before): a picture with per-post art may be laid out and encoded TWICE — with
#: the art, then without it when the art cannot fit or encode — and the opening card's art attempt runs over the
#: full ramp before its plain fallback. STAGE_START_MARGIN_SECONDS (main.py) grew to 14 min with it.
IMAGE_RENDER_SECONDS = 40
#: The push-in fallback (module doc) is not tried with less ffmpeg time than this left of the shared
#: RENDER_TIMEOUT_SECONDS — a ~60 s video encodes in well under it; with less, the first failure stands.
PUSH_IN_FALLBACK_MIN_SECONDS = 60.0
#: The frozen effects a failed render drops in its ONE fallback (`_render_media`): the push-in (Batch 2) and, since
#: 2026-12-05, the entrance and the SFX.
FALLBACK_FEATURES: Tuple[str, ...] = ("push_in", "entrance", "sfx", "walker")
#: 2026-12-06 (the ANIMATED Money Map, `mm_animated`; DESIGN §3.4): the animation's share of the stage's ONE ffmpeg clock
#: (video.RENDER_TIMEOUT_SECONDS, 300 s, measured from before the animation starts): its plan (the stills, drawn by
#: Pillow), the frames, the loudness passes, the encode, the probes and any remux all end inside it — an absolute
#: deadline (`anim_money_map.render`). Today's static build-up video, rendered after ANY animation failure, and that
#: render's own effects fallback share what is left (≥ 150 s), so `worst_case_seconds` is unchanged.
ANIM_BUDGET_SECONDS = 150.0
#: Run-metadata key (mirror of app.schemas.marketing.RUN_META_MM_ANIM_RENDER_TRY, pinned equal): the claim's `attempts`,
#: PATCHed immediately BEFORE the animation starts. A re-claim that finds it (a worker crash, an OOM kill or a hang
#: during the animation — none of which reaches the `except` below) with no reusable video skips the animation and
#: renders today's build-up video (`mm_anim_fallback` "interrupted"): a process death there costs that attempt only.
RUN_META_MM_ANIM_RENDER_TRY = "mm_anim_render_try"
#: Mirror of app.schemas.marketing.RUN_META_MM_ANIM_RENDER_DRAWN (pinned equal): the same `attempts`, PATCHed (best
#: effort) once the animation was DRAWN — a re-claim that finds both of one attempt says "drawn, then lost" (an
#: upload, a registration refusal), never the crash wording; the fallback stays "interrupted". Fix pass 2026-12-06.
RUN_META_MM_ANIM_RENDER_DRAWN = "mm_anim_render_drawn"
#: Mirror of app.schemas.marketing.MM_ANIM_FALLBACK_REASONS (pinned equal): why a video of an `mm_animated` run is
#: today's build-up video — the voice stage fell back ("voice", read from the words), a runtime guard refused a frame
#: ("refused"), ffmpeg / the probe gate / anything else failed ("render_failed"), the animation's deadline ("timeout"),
#: the memory limit ("oom"), the true peak stayed over its limit ("loudness"), an earlier attempt died inside the
#: animation ("interrupted", the attempt marker).
MM_ANIM_FALLBACK_REASONS: Tuple[str, ...] = ("voice", "refused", "render_failed", "timeout", "oom", "loudness",
                                             "interrupted")
#: The animated video's card kinds, as `metadata.card_kinds` declares them (diagnostics: the stills the animation
#: passes through — the cover, the build-up's three frames, the short end card; the server reads only onscreen_text).
ANIM_CARD_KINDS: Tuple[str, ...] = ("opening", "frame", "frame", "frame", "end")


class RenderInputError(RuntimeError):
    """The render's inputs are not what the ledger promised (no verified narration, audio bytes
    that do not match their row, a video outlet with no video). A bug or a race — the run fails
    loudly and the next tick retries; never papered over."""


# ── configuration from the worker's environment ──────────────────────────────


def render_threads() -> int:
    """x264's thread count: MARKETING_RENDER_THREADS, else the container's CPU quota (cgroup v2
    `cpu.max`; x264 would size its pool from the HOST's cores), else 2 — capped at
    RENDER_THREADS_MAX. Part of the reuse key: x264's bytes depend on it."""
    raw = os.environ.get("MARKETING_RENDER_THREADS", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return min(int(raw), RENDER_THREADS_MAX)
    try:
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()[:2]
        if quota != "max":
            return max(1, min(math.ceil(int(quota) / int(period)), RENDER_THREADS_MAX))
    except (OSError, ValueError):
        pass
    return 2


def max_video_seconds() -> float:
    from marketing import voice

    return voice.env_float("MARKETING_MAX_VIDEO_SECONDS", voice.DEFAULT_MAX_VIDEO_SECONDS)


def brand_logo_path(fonts_dir: str) -> str:
    """`assets/brand/caydex-logo.png`, beside the fonts directory (the image copies `marketing/`)."""
    return str(Path(fonts_dir).parent / "brand" / "caydex-logo.png")


def worst_case_seconds(upload_timeout: float) -> float:
    """The longest the rendered stage can run: the video's (video.worst_case_seconds: ffmpeg
    timeout + probes + download + one upload + card rendering) plus the post image's (its render
    and one more upload) plus a template day's logos (drop 2a: logos.LOGOS_WORST_CASE_SECONDS — the
    shared LOGOS_BUDGET_SECONDS = MAX_LOGOS × LOGO_DOWNLOAD_TIMEOUT_SECONDS, which every download ends
    inside (each one at most `logos.worst_case_download_seconds(share)` = 1.75 × a share of at most
    half of what was left), plus a connect cap's worth of headroom for the last logo's sha, decode and
    write). A push-in fallback (`_render_media`) adds nothing: its ffmpeg run gets what is left of the failed
    render's RENDER_TIMEOUT_SECONDS, so both renders together fit one render's share of the video's worst
    case. Workstream C adds the per-post art's ONE download (`art.ART_WORST_CASE_SECONDS`: its share + one read
    + a second for the sha, the decode and the write); the art's draw-then-fallback renders are in
    IMAGE_RENDER_SECONDS (40). tests/test_marketing_worker.py pins it inside STAGE_START_MARGINS["rendered"]."""
    from marketing import art, logos, video

    return (video.worst_case_seconds(upload_timeout) + IMAGE_RENDER_SECONDS + float(upload_timeout)
            + logos.LOGOS_WORST_CASE_SECONDS + art.ART_WORST_CASE_SECONDS)


# ── pure helpers (unit-tested) ────────────────────────────────────────────────


def frozen_formats(script: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """The accepted script's frozen `post_formats` ({platform: "video" | "image" | "text"}), or
    None when it carries none (a script accepted before drop 1 — the worker then uses
    POST_FORMAT). RenderInputError when present but not that shape: the server sends a validated
    map or null, so anything else is contract drift — never guessed around."""
    raw = script.get("post_formats") if isinstance(script, dict) else None
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise RenderInputError(f"the script's post_formats is a {type(raw).__name__}, not an object")
    for platform, fmt in raw.items():
        if not isinstance(platform, str) or not isinstance(fmt, str) or fmt not in FROZEN_FORMATS:
            raise RenderInputError(f"the script's post_formats[{str(platform)[:40]!r}] = {str(fmt)[:40]!r} "
                                   f"is not one of {FROZEN_FORMATS}")
    return dict(raw)


def outlet_formats(script: Dict[str, Any]) -> Dict[str, str]:
    """{platform: format} for each of the script's outlets that gets a post: the frozen
    `post_formats` when the script carries them, else POST_FORMAT. An outlet with no format is left
    out SILENTLY here (this is asked by several stages); `post_specs` is where that is logged."""
    frozen = frozen_formats(script)
    table = POST_FORMAT if frozen is None else frozen
    outlets = script.get("outlets") if isinstance(script, dict) else None
    return {p: table[p] for p in list(outlets or []) if isinstance(p, str) and p in table}


def video_needed(script: Dict[str, Any]) -> bool:
    """Does any outlet get the day's video (and so the narration)?"""
    return "video" in outlet_formats(script).values()


def image_needed(script: Dict[str, Any]) -> bool:
    """Does any outlet get the day's post image?"""
    return "image" in outlet_formats(script).values()


def post_specs(outlets: Sequence[str], video_asset_id: Optional[str], image_asset_id: Optional[str] = None,
               *, formats: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """The day's PostSpecs: one per outlet the accepted script carries copy for, in its FROZEN
    format (`formats` = `frozen_formats(script)`), or POST_FORMAT when the script froze none. The
    server authors every caption; the worker names only platform, format and the media.

    * An outlet with no format is skipped and logged — at ERROR when the script froze formats (the
      server froze one for every outlet with copy, and would refuse any other), else at WARNING.
    * A video outlet with no verified video, or an image outlet with no verified post image, is a
      RenderInputError — the render stage should have produced it.
    * An image post carries exactly the run's post image (the server refuses anything else)."""
    specs: List[Dict[str, Any]] = []
    for platform in outlets:
        if formats is None:
            fmt = POST_FORMAT.get(platform)
            if fmt is None:
                logger.warning("outlet %r has no Phase-4 format — no post recorded for it", platform)
                continue
        else:
            fmt = formats.get(platform)
            if fmt is None:
                logger.error("outlet %r has no frozen format in the accepted script — no post recorded "
                             "for it (the server would refuse a guess)", platform)
                continue
            if fmt not in FROZEN_FORMATS:
                raise RenderInputError(f"outlet {platform!r} has the frozen format {fmt!r}, not one of "
                                       f"{FROZEN_FORMATS}")
        if fmt == "video":
            if not video_asset_id:
                raise RenderInputError(f"outlet {platform!r} needs the day's video, but the run has "
                                       "no verified video asset")
            specs.append({"platform": platform, "format": "video", "asset_ids": [video_asset_id]})
        elif fmt == "image":
            if not image_asset_id:
                raise RenderInputError(f"outlet {platform!r} needs the day's post image, but the run "
                                       "has no verified post image")
            specs.append({"platform": platform, "format": "image", "asset_ids": [image_asset_id]})
        else:
            specs.append({"platform": platform, "format": fmt})
    return specs


def _template_inputs(logos: Optional[Sequence[Sequence[Any]]], image_spec: Any, opening_card: Any,
                     video_layout: Any, series: Any = None, look: Any = None) -> Dict[str, Any]:
    """The drop-2a inputs of both keys: the logos actually drawn as logos ([[key, sha256 | None]]
    — None for a wordmark plate), the closed `image_spec`, the `opening_card` and the
    `video_layout`, all as the script carries them (None / [] for a lesson) — and (news-v23) the
    script's `series`, which picks the figures' colours (look.figure_tone), and `look` (`cards.new_look`: whether
    the read-back's web allows the look's own strings — a template picture draws the brand row's word only then,
    a string its key's texts do not carry)."""
    return {"logos": [[str(k), (str(sha) if sha else None)] for k, sha in (logos or [])],
            "image_spec": image_spec, "opening_card": opening_card, "video_layout": video_layout,
            "series": series if isinstance(series, str) else None, "look": look is True}


def render_key(*, audio_sha256: str, words: Sequence[Dict[str, Any]], card_texts: Sequence[Sequence[str]],
               threads: int, card_version: str, video_version: str, max_seconds: float,
               layout_engine: str, logos: Optional[Sequence[Sequence[Any]]] = None, image_spec: Any = None,
               opening_card: Any = None, video_layout: Any = None, video_features: Sequence[str] = (),
               card_kinds: Optional[Sequence[str]] = None, data_card_slot: Optional[int] = None,
               opening_art: Optional[str] = None, series: Any = None, look: Any = None,
               timeline: Optional[Dict[str, Any]] = None, anim: Optional[str] = None,
               anim_block: Any = None) -> str:
    """Identity of a render: everything that decides its bytes — including Pillow's text layout
    engine (raqm and basic measure, wrap and draw differently; the cards AND the caption phrase
    splits depend on it), (drop 2a) the logos drawn, the opening card and the video layout, and
    (Batch 2) the run's frozen video features (the push-in moves card 0; a hook card hides the
    hook's captions), each card's KIND (a hook card and a text card can draw the same string) and the
    data card's slot (`cards.applied_data_card_slot`: which text card it replaced; None — none drawn).
    A push-in fallback is keyed with the features it really rendered (the frozen ones minus push_in).
    Workstream C: `opening_art` — the sha256 of the per-post art the opening card DRAWS (None: today's
    opening card). news-v26: `timeline` — how the cards follow the narration ({"build_up_rows": [...] | None,
    "end_line": int | None}); None (no build-up drawn, no store line spoken) adds nothing to the payload.
    2026-12-06: `anim` — the ANIMATED Money Map's ANIM_RENDER_VERSION, given ONLY for the animated video (with
    `anim_block`, the read-back's `mm_anim` block it draws: its ring, ghosts and badge); None adds nothing, so every
    static key is byte for byte today's."""
    if isinstance(video_features, (str, bytes)):
        raise ValueError("video_features is a collection of feature names, not one string")
    if anim is not None and (not isinstance(anim, str) or not anim):
        raise ValueError(f"anim must be the animation's render version or None, not {anim!r}")
    if anim is None and anim_block is not None:
        raise ValueError("anim_block is keyed only with anim (the animated video)")
    if data_card_slot is not None and (isinstance(data_card_slot, bool) or not isinstance(data_card_slot, int)):
        raise ValueError(f"data_card_slot must be an int or None, not {data_card_slot!r}")
    if opening_art is not None and not isinstance(opening_art, str):
        raise ValueError(f"opening_art must be a sha256 string or None, not {opening_art!r}")
    payload = {
        "stage": RENDER_STAGE_VERSION, "audio": audio_sha256, "words": list(words),
        "cards": [list(t) for t in card_texts], "threads": int(threads),
        "card_version": card_version, "video_version": video_version, "max_seconds": float(max_seconds),
        "layout_engine": layout_engine,
        **_template_inputs(logos, image_spec, opening_card, video_layout, series, look),
        "video_features": sorted(str(f) for f in video_features),
        "card_kinds": None if card_kinds is None else [str(k) for k in card_kinds],
        "data_card_slot": data_card_slot, "opening_art": opening_art,
    }
    if timeline is not None:
        payload["timeline"] = timeline
    if anim is not None:
        payload["anim"] = anim
        payload["anim_block"] = anim_block
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def mm_anim_fallback_reason(exc: BaseException) -> str:
    """The declared `mm_anim_fallback` (app.schemas.marketing.MM_ANIM_FALLBACK_REASONS) for an exception the animation
    raised: a runtime guard (`anim_money_map.AnimRefused`) → "refused"; the absolute deadline (`video.RenderTimeout`)
    → "timeout"; the memory limit (`video.RenderOOM`) → "oom"; a loudness miss (`video.LoudnessFailed`) → "loudness";
    anything else (ffmpeg exits, the probe gate, OSError, Pillow, a broken contract) → "render_failed". RenderTimeout
    and RenderOOM are RenderFailed subclasses: checked first."""
    from marketing import anim_money_map, video

    if isinstance(exc, anim_money_map.AnimRefused):
        return "refused"
    if isinstance(exc, video.RenderTimeout):
        return "timeout"
    if isinstance(exc, video.RenderOOM):
        return "oom"
    if isinstance(exc, video.LoudnessFailed):
        return "loudness"
    return "render_failed"


def _anim_render_marker(run: Dict[str, Any], listing: Dict[str, Any], key: str = RUN_META_MM_ANIM_RENDER_TRY) -> Any:
    """RUN_META_MM_ANIM_RENDER_TRY (or `key`: its RUN_META_MM_ANIM_RENDER_DRAWN twin) as an earlier attempt left it —
    in the claimed run's metadata or the asset listing (whichever the web sends; both read, as the voice stage's
    marker) — or None."""
    md = run.get("metadata") if isinstance(run, dict) else None
    value = md.get(key) if isinstance(md, dict) else None
    if value is None and isinstance(listing, dict):
        value = listing.get(key)
    return value


def narration_match(script: Dict[str, Any], words: Sequence[Dict[str, Any]],
                    features: Optional[Tuple[str, ...]] = None) -> Optional[Tuple[str, bool, Tuple[str, ...]]]:
    """(variant, speaks the store line, its lines) of the narration whose word table `words` is — every word, on its
    own line, in order: exactly the whitespace words of one of `cards.narration_variants(script)` — or None when it is
    none of them (news-v26: the render's narration fence). Pure but for the readers' logging."""
    from marketing import cards

    got = [(w.get("line"), w.get("w")) if isinstance(w, dict) else (None, None) for w in words]
    for name, spoke_end, lines in cards.narration_variants(script, features):
        want = [(i, word) for i, line in enumerate(lines) for word in line.split()]
        if got == want:
            return name, spoke_end, lines
    return None


def end_line_tail(words: Sequence[Dict[str, Any]], narration_seconds: float, end_line: int) -> float:
    """The end card's tail when the store line (`end_line`) is spoken over it (`video.end_card_tail` from its first
    word). ValueError when the line has no words."""
    from marketing import video, voice

    starts = [float(w["s"]) for w in words if isinstance(w, dict) and w.get("line") == end_line]
    if not starts:
        raise ValueError(f"the store line {end_line} has no words")
    return video.end_card_tail(narration_seconds, min(starts), card_seconds=voice.DISCLAIMER_CARD_SECONDS)


def image_render_key(*, texts: Sequence[str], card_version: str, layout_engine: str, max_bytes: int,
                     logos: Optional[Sequence[Sequence[Any]]] = None, image_spec: Any = None,
                     opening_card: Any = None, video_layout: Any = None, art: Optional[str] = None,
                     series: Any = None, look: Any = None) -> str:
    """Identity of a post image: everything that decides its bytes — the drawn strings in order,
    the card pipeline (layout, palette, JPEG ladder: CARD_RENDER_VERSION), the layout engine and
    the byte cap (it picks the quality step), and (drop 2a) the logos drawn and the template spec.
    Workstream C: `art` — the sha256 of the per-post art OFFERED to the picture (None: none). Whether it is
    drawn or falls back is a deterministic function of these inputs, so the offer is the identity."""
    if art is not None and not isinstance(art, str):
        raise ValueError(f"art must be a sha256 string or None, not {art!r}")
    payload = {
        "stage": RENDER_STAGE_VERSION, "kind": "post_image", "texts": list(texts),
        "card_version": card_version, "layout_engine": layout_engine, "max_bytes": int(max_bytes),
        **_template_inputs(logos, image_spec, opening_card, video_layout, series, look), "art": art,
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _reusable(listing: Dict[str, Any], key: str) -> Optional[str]:
    for a in listing.get("assets") or []:
        md = a.get("metadata") or {}
        if a.get("kind") == "video" and a.get("status") == "ready" and md.get("render_key") == key:
            return a.get("id")
    return None


def _reusable_image(listing: Dict[str, Any], key: str, role: str) -> Optional[str]:
    """A `ready` post image of this run with the same render key — it IS the render."""
    for a in listing.get("assets") or []:
        md = a.get("metadata") or {}
        if (a.get("kind") == "card" and a.get("status") == "ready" and md.get("image_role") == role
                and md.get("render_key") == key):
            return a.get("id")
    return None


def _voice_row(listing: Dict[str, Any]) -> Dict[str, Any]:
    voice_id = listing.get("voice_asset_id")
    row = next((a for a in listing.get("assets") or [] if voice_id and a.get("id") == voice_id), None)
    if row is None:
        raise RenderInputError(f"the run has no verified narration (voice_asset_id={voice_id!r})")
    words = (row.get("metadata") or {}).get("words")
    if not isinstance(words, list) or not words:
        raise RenderInputError(f"narration {voice_id} carries no word timings")
    try:
        duration = float(row.get("duration_seconds") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if not duration > 0:
        raise RenderInputError(f"narration {voice_id} has no duration")
    if not row.get("public_url") or not row.get("sha256"):
        raise RenderInputError(f"narration {voice_id} has no public URL or sha256")
    return row


# ── I/O seams (tests replace these module attributes) ────────────────────────


def download(url: str, *, max_bytes: int, timeout: float, max_seconds: Optional[float] = None,
             read_timeout: Optional[float] = None) -> bytes:
    """GET a PUBLIC object (the media bucket is public by design, §12.3) with a hard byte cap, no
    redirects, and — with `max_seconds` (the logos' share of the stage) — a wall-clock cap checked
    once the response headers have landed (before any body byte is read) and after every chunk.

    httpx bounds each PHASE separately (connect, TLS start, the request write, every socket read),
    never the whole request. `timeout` bounds the pool wait, connect, TLS and the write; `read_timeout`
    (default `timeout`) bounds each read — the response headers and every body read. A logo download
    (review round 2) gives connect / TLS / write a quarter of its share each and every read the other
    three quarters, so a cold CDN that is slow to its FIRST byte still answers inside the share, while
    the check after the headers stops a slow start before the body and a server that drips body
    bytes cannot hold the stage past `max_seconds` + one read (`logos.worst_case_download_seconds`).
    (DNS resolution is not bounded by httpx at all; the logo host is our own Supabase origin.)

    The bytes counted against `max_bytes` are the bytes ON THE WIRE: the request asks for
    `Accept-Encoding: identity`, a response that is content-encoded anyway is refused before its
    body is read (a small gzip body may inflate far past the cap), and the body is read raw."""
    import time

    import httpx

    chunks: List[bytes] = []
    size = 0
    started = time.monotonic()
    limits = httpx.Timeout(timeout, read=timeout if read_timeout is None else read_timeout)
    with httpx.Client(timeout=limits, follow_redirects=False) as client:
        with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as resp:
            if resp.status_code != 200:
                raise RenderInputError(f"download -> HTTP {resp.status_code}")
            encoding = resp.headers.get("content-encoding", "").strip().lower()
            if encoding not in ("", "identity"):
                raise RenderInputError(f"download -> a {encoding[:40]!r}-encoded response, refused unread")
            if max_seconds is not None and time.monotonic() - started > max_seconds:
                raise RenderInputError(f"download exceeded {max_seconds:.1f}s before its body")
            # The wire bytes. A transport that builds its response in memory (httpx.MockTransport in
            # the tests) has already loaded the body, which iter_raw would refuse: those bytes are
            # the identity body checked above, still counted against the cap.
            body = iter((resp.content,)) if resp.is_stream_consumed else resp.iter_raw()
            for chunk in body:
                size += len(chunk)
                if size > max_bytes:
                    raise RenderInputError(f"download exceeded {max_bytes} bytes")
                if max_seconds is not None and time.monotonic() - started > max_seconds:
                    raise RenderInputError(f"download exceeded {max_seconds:.1f}s")
                chunks.append(chunk)
    return b"".join(chunks)


def produce_video(*, workdir: Path, specs: Sequence[Any], words: Sequence[Dict[str, Any]],
                  narration_seconds: float, audio_file: str, fonts_dir: str, logo_path: Optional[str],
                  threads: int, heartbeat: Optional[Callable[[], None]], run_id: str,
                  max_seconds: float, layout_engine: str, hook_card: Optional[bool] = None,
                  push_in: bool = False, ffmpeg_timeout: Optional[float] = None,
                  build_up_rows: Optional[Sequence[int]] = None,
                  end_line: Optional[int] = None, entrance: bool = False, sfx: bool = False,
                  effects: Optional[Dict[str, Any]] = None, walker: bool = False) -> Tuple[bytes, float, List[int]]:
    """Cards → PNGs, words → captions.ass, then ONE ffmpeg call. Returns (mp4 bytes, duration from
    ffprobe, the card indices the timeline actually shows). `audio_file` is relative to workdir.
    `ffmpeg_timeout` (the push-in fallback's share of the stage's ffmpeg budget) bounds the ffmpeg run;
    None is video.RENDER_TIMEOUT_SECONDS.

    The opening follows the cards (`cards.opens_on_hook_card`): card 0 is shown ALONE over the hook
    (`video.timeline(..., hook_card=True)`) when it is a template's opening card (drop 2a) or a
    lesson's hook card (Batch 2); otherwise the first content card opens at frame 0 (drop 1).
    `hook_card` may be passed (drop 2a's callers do), and must then say the same — a ValueError
    otherwise, never a timeline that disagrees with its cards. Under a HOOK card the hook line's
    burned captions are left out while it shows (`captions.without_hook_card_words`: the card says
    the same words); an opening card shows other words, so the hook stays captioned under it.
    `push_in` (Batch 2) zooms card 0 (`video.push_in_filters`).

    news-v26: `build_up_rows` (the 13F build-up's `rows`, given only when `specs` are its frames + the end card) times
    ONE frame per row step (`video.build_up_timeline`); `end_line` (the store line's index in `words`, given only when
    the narration speaks it) starts the end card at that line (`video.timeline(end_line=)` / the build-up's, with
    `end_line_tail`) and has the narration probed against its full length. Neither given: the timeline is today's,
    keyword for keyword.

    2026-12-05 (owner: "do first 2 second fix", "sound effects yes"): `entrance` — card 0 opens on its ENTRANCE
    (`write_entrance`: its body slides in over the first half second; with `push_in` the same frames carry the zoom,
    so ffmpeg's zoompan is not used); a card with nothing that can move keeps the still card (and the zoompan push-in).
    `sfx` — the SFX bed (sfx.py) mixed under the narration, one effect per card start on the render's own frame grid.
    `effects` (a dict, given with either) receives what was really drawn: `entrance_frames` (0: none) and
    `sfx_events`."""
    from marketing import captions, cards, sfx as sfx_mod, video, voice

    opens_alone = cards.opens_on_hook_card(specs)
    if hook_card is None:
        hook_card = opens_alone
    elif not isinstance(hook_card, bool) or hook_card != opens_alone:
        raise ValueError(f"hook_card={hook_card!r} but card 0 is a {getattr(specs[0], 'kind', '?') if specs else '?'} "
                         f"card (cards.opens_on_hook_card says {opens_alone}): the timeline must match the cards")
    for name, flag in (("push_in", push_in), ("entrance", entrance), ("sfx", sfx), ("walker", walker)):
        if not isinstance(flag, bool):
            raise ValueError(f"{name} must be a bool, got {flag!r}")
    font = str(Path(fonts_dir) / "Inter-Bold.ttf")
    # libass is given a RELATIVE fontsdir (no filtergraph escaping): the face is copied beside
    # the job.
    (workdir / "fonts").mkdir(exist_ok=True)
    shutil.copyfile(font, workdir / "fonts" / "Inter-Bold.ttf")
    # A lesson without a hook card (hook_card=False): the first content card opens the video at
    # frame 0 (drop 1) — no brand card. A template's opening card (drop 2a) or a lesson's hook card
    # (Batch 2) is shown alone over the hook (hook_card=True).
    tail = voice.DISCLAIMER_CARD_SECONDS if end_line is None else end_line_tail(words, narration_seconds, end_line)
    if build_up_rows is not None:
        rows = list(build_up_rows)
        if (not rows or len(specs) != max(rows) + 1 or any(getattr(sp, "kind", None) != "frame" for sp in specs[:-1])
                or hook_card):
            raise ValueError(f"build_up_rows {rows} need the build-up's frames + the end card, not "
                             f"{[getattr(sp, 'kind', '?') for sp in specs]}")
        segments = video.build_up_timeline(words, rows, narration_seconds, tail, end_line=end_line)
    else:
        segments = video.timeline(words, len(specs), narration_seconds, tail, hook_card=hook_card,
                                  **({} if end_line is None else {"end_line": end_line}))
    shown = sorted({seg.card for seg in segments})
    names: Dict[int, str] = {}
    for i in shown:
        names[i] = f"card{i:02d}.png"
        (workdir / names[i]).write_bytes(
            cards.render_card(specs[i], font_path=font, logo_path=logo_path, layout_engine=layout_engine))
    caption_words: Sequence[Dict[str, Any]] = words
    if specs[0].kind == "hook":
        caption_words = captions.without_hook_card_words(words, specs[0].title, segments[0].end)
        logger.info("render run_id=%s: the video opens on its hook card (%.2fs) — %d hook word(s) not captioned "
                    "under it", run_id, segments[0].end, len(words) - len(caption_words))
    (workdir / "captions.ass").write_text(captions.build_ass(caption_words, captions.font_measurer(font)),
                                          encoding="utf-8")
    extra: Dict[str, Any] = {}
    entrance_frames = 0
    if entrance:
        # an effect is never a gate (review 2026-12-05): anything the entrance's drawing raises costs only the
        # entrance — the still card opens the video, as before — and leaves no frame behind
        try:
            entrance_frames = write_entrance(workdir, specs[segments[0].card], segments, font_path=font,
                                             logo_path=logo_path, layout_engine=layout_engine, push_in=push_in,
                                             run_id=run_id)
        except Exception as e:  # noqa: BLE001 — logged with its stack; the video renders without the entrance
            logger.warning("render run_id=%s: card 0's entrance could not be drawn (%s: %s) — NO entrance, the still "
                           "card opens the video", run_id, type(e).__name__, e, exc_info=True)
            clear_entrance(workdir)
            entrance_frames = 0
        if entrance_frames:
            extra["entrance_frames"] = entrance_frames
    n_events = 0
    if sfx:
        try:
            starts = [f / video.FPS for f in video.start_frames(segments)[:-1]]
            events = sfx_mod.events(starts, total=segments[-1].end,
                                    ends_on_end_card=specs[segments[-1].card].kind in ("end", "disclaimer"))
            if events:
                sfx_mod.write_bed(str(workdir / "sfx.wav"), events, segments[-1].end)
                extra["sfx_file"] = "sfx.wav"
                n_events = len(events)
            logger.info("render run_id=%s: the SFX bed — %s", run_id,
                        ", ".join(f"{k}@{t:.2f}s" for t, k in events) or "no effect fits (no bed mixed)")
        except Exception as e:  # noqa: BLE001 — logged with its stack; the video renders without the SFX
            logger.warning("render run_id=%s: the SFX bed could not be made (%s: %s) — NO sound effect", run_id,
                           type(e).__name__, e, exc_info=True)
            extra.pop("sfx_file", None)
            n_events = 0
    walker_frames = 0
    walker_top = None
    if walker:
        # 2026-12-10 (owner: "Faceless walker"): an effect, never a gate — a failure costs only the walker
        from marketing import walker as walker_mod

        try:
            walker_mod.clear(workdir)
            n_total = video.start_frames(segments)[-1]
            fade_at = walker_mod.fade_at_for(segments, getattr(specs[segments[-1].card], "kind", None))
            # 2026-12-10 (owner: "fly to near and throw money to the first card, right below the first card" — "make
            # sure the walker doesn't fly to the wrong position"): the big first flight's hover is MEASURED from this
            # video's own first card (`walker.ink_extent`), never a per-series position; no room → an ordinary hop
            from PIL import Image

            with Image.open(workdir / names[segments[0].card]) as first:
                ink = walker_mod.ink_extent(first.convert("RGB"))
            high = walker_mod.high_flight(ink, segments[1].start if len(segments) > 1 else None, fade_at)
            logger.info("render run_id=%s: walker first card ink=%s → %s", run_id, ink,
                        "an ordinary hop" if high is None else
                        f"the big flight to ({high.xt:.0f}, feet {high.feet:.0f}) under ceiling {high.ceiling}, "
                        f"{high.t0:.2f}-{high.end:.2f}s")
            # 2026-12-10 (owner: "like flying to give money for each card showing"): a delivery at every new card
            walker_frames = walker_mod.write_frames(
                workdir, n_total, video.FPS, fade_at,
                walker_mod.delivery_times([seg.start for seg in segments], fade_at, high), high)
            walker_top = walker_mod.frame_top(high)
        except Exception as e:  # noqa: BLE001 — logged with its stack; the video renders without the walker
            logger.warning("render run_id=%s: the walker could not be drawn (%s: %s) — NO walker", run_id,
                           type(e).__name__, e, exc_info=True)
            walker_mod.clear(workdir)
            walker_frames = 0
        if walker_frames:
            extra["walker_frames"] = walker_frames
            if walker_top != walker_mod.STRIP[1]:
                extra["walker_top"] = walker_top
    if effects is not None:
        effects.update({"entrance_frames": entrance_frames, "sfx_events": n_events, "walker_frames": walker_frames})
    data, probe = video.render_video(
        workdir=str(workdir), card_files=[names[seg.card] for seg in segments], segments=segments,
        audio_file=audio_file, ass_file="captions.ass", fonts_dir="fonts", threads=threads,
        heartbeat=heartbeat, run_id=run_id, max_seconds=max_seconds, max_bytes=VIDEO_MAX_BYTES,
        push_in=push_in and not entrance_frames, **({} if ffmpeg_timeout is None else {"timeout": ffmpeg_timeout}),
        **({} if end_line is None else {"narration_seconds": narration_seconds}), **extra,
    )
    return data, float(probe.duration or 0.0), shown


def clear_entrance(workdir: Path) -> int:
    """Remove every entrance frame (`entranceNNN.png`, video.ENTRANCE_PATTERN's names) from `workdir`; returns how
    many."""
    gone = 0
    for path in Path(workdir).glob("entrance*.png"):
        if re.fullmatch(r"entrance\d{3}\.png", path.name):
            path.unlink()
            gone += 1
    return gone


def write_entrance(workdir: Path, spec: Any, segments: Sequence[Any], *, font_path: str, logo_path: Optional[str],
                   layout_engine: str, push_in: bool, run_id: Any) -> int:
    """Card 0's ENTRANCE (motion.py) written into `workdir` as video.ENTRANCE_PATTERN's frames; returns how many (0:
    nothing of this card can move — an art band, a big logo, a page whose body cannot be cut into bands, or a first
    segment too short to show the entrance whole — and the still card opens the video, as before). With `push_in`
    the frames carry the zoom too (eased out, in Pillow)."""
    from marketing import cards, motion, video

    clear_entrance(workdir)      # a frame left by an earlier render into the same directory never joins this one
    if spec.kind not in cards.ENTRANCE_KINDS:
        return 0
    frames = video.start_frames(segments)
    count = frames[1] - frames[0] + (video.XFADE_FRAMES if len(segments) > 1 else 0)
    img, layout, background = cards.draw_card_image(spec, font_path=font_path, logo_path=logo_path,
                                                    layout_engine=layout_engine, with_background=True)
    if background is None:
        logger.info("render run_id=%s: card 0 (%s) draws art or a big logo — no entrance", run_id, spec.kind)
        return 0
    header = frozenset({"brand"}) if spec.kind == "hook" else motion.HEADER_FIELDS
    boxes = motion.bands(layout, img.size, header_fields=header)
    n = motion.frame_count(n_bands=len(boxes), push_in=push_in, push_in_frames=video.PUSH_IN_FRAMES, count=count)
    if not boxes or not n:
        logger.info("render run_id=%s: card 0 (%s) has %d band(s) and a %d-frame stream — no entrance", run_id,
                    spec.kind, len(boxes), count)
        return 0
    t0 = _monotonic()
    for k, frame in enumerate(motion.frames(img, background, boxes, n,
                                            zoom=video.PUSH_IN_ZOOM if push_in else None,
                                            zoom_frames=video.PUSH_IN_FRAMES, anchor=video.PUSH_IN_ANCHOR)):
        frame.save(workdir / video.entrance_name(k), format="PNG", compress_level=1, optimize=False)
    logger.info("render run_id=%s: card 0 (%s) enters in %d band(s) over %d frame(s)%s (%.1fs to draw)", run_id,
                spec.kind, len(boxes), n, " with the push-in" if push_in else "", _monotonic() - t0)
    return n


# ── the video's plan: the cards follow the narration (news-v26) ───────────────


class VideoPlan:
    """What the video draws over the narration it was given (`plan_video`): the `specs`, the FROZEN `features` (the
    read-back's) and the ones it RENDERS (`rendered`: push_in left out on a build-up), `produce_video`'s keywords beyond
    drop 1's (`opening`: hook_card / push_in / build_up_rows / end_line, each only when in play), and what the video
    declares — `build_up` (None while build_up is not frozen; else whether the narration is the build-up's),
    `build_up_fallback` (the plain opening card under every line, why) and `end_line` (None while short_end is not
    frozen; else whether the store line is spoken) — plus the render key's `timeline` (None: today's).

    2026-12-06 (the ANIMATED Money Map): `anim_variant` — the animated narration spoken (NARRATION_MM_ANIM_TEACH /
    NARRATION_MM_ANIM), None when the narration is not one; `mm_anim` — what the video declares about the animation:
    None (no `mm_anim*` key at all: the read-back's block does not read — `mm_animated` not frozen, a holder the web
    stripped, a malformed block), False + `mm_anim_fallback` (today's build-up video: the voice stage's fallback, decided
    here from the words; or a render fallback, decided by `_render_media`), True (drawn: `animated`). The static specs,
    `opening` and `rendered` are ALWAYS today's static video over the narration spoken — the animation's fallback."""

    def __init__(self, *, specs: List[Any], features: Tuple[str, ...], rendered: Tuple[str, ...],
                 opening: Dict[str, Any], push_in: bool, build_up: Optional[bool], build_up_fallback: Optional[str],
                 end_line: Optional[bool], timeline: Optional[Dict[str, Any]], anim_variant: Optional[str] = None,
                 mm_anim: Optional[bool] = None, mm_anim_fallback: Optional[str] = None) -> None:
        self.specs, self.features, self.rendered, self.opening = specs, features, rendered, opening
        self.push_in, self.build_up, self.build_up_fallback = push_in, build_up, build_up_fallback
        self.end_line, self.timeline = end_line, timeline
        #: 2026-12-12: the animated lesson — None (no `lesson_anim` block read back), True (drawn), False + the reason
        self.lesson_anim: Optional[bool] = None
        self.lesson_anim_fallback: Optional[str] = None
        self.anim_variant, self.mm_anim, self.mm_anim_fallback = anim_variant, mm_anim, mm_anim_fallback
        self.mm_anim_teach: Optional[str] = None
        self.mm_anim_stats: Optional[Dict[str, Any]] = None

    def fall_back(self, reason: str) -> None:
        """The animation was not drawn: today's build-up video declares `mm_anim` False with `reason`."""
        if reason not in MM_ANIM_FALLBACK_REASONS:
            raise ValueError(f"{reason!r} is not one of {MM_ANIM_FALLBACK_REASONS}")
        self.mm_anim, self.mm_anim_fallback = False, reason
        self.mm_anim_teach = self.mm_anim_stats = None

    def animated(self, teach: Optional[str], stats: Optional[Dict[str, Any]]) -> None:
        """The animation was drawn: `mm_anim` True, the spoken variant's teaching line and the render's stats."""
        self.mm_anim, self.mm_anim_fallback = True, None
        self.mm_anim_teach, self.mm_anim_stats = teach, stats

    def declarations(self) -> Dict[str, Any]:
        """The video's timeline declarations (app.schemas.marketing ASSET_METADATA_BUILD_UP / _BUILD_UP_FALLBACK /
        _END_LINE): each only while its feature is frozen, so a video of a run that froze neither carries none (the
        server reads absent as False). 2026-12-06: the animation's (ASSET_METADATA_MM_ANIM / _FALLBACK / _TEACH /
        _STATS, CONTRACT item 4) only while `mm_anim` is decided — never on a video whose read-back sent no block; an
        animated video drew frames, so it never declares a `build_up_fallback` (that names the STATIC video's)."""
        out: Dict[str, Any] = {}
        if self.build_up is not None:
            out["build_up"] = self.build_up
            if self.build_up and self.build_up_fallback is not None and self.mm_anim is not True:
                out["build_up_fallback"] = self.build_up_fallback
        if self.end_line is not None:
            out["end_line"] = self.end_line
        if self.mm_anim is True:
            out["mm_anim"] = True
            out["mm_anim_teach"] = self.mm_anim_teach
            if self.mm_anim_stats is not None:
                out["mm_anim_stats"] = dict(self.mm_anim_stats)
        elif self.mm_anim is False:
            out["mm_anim"] = False
            out["mm_anim_fallback"] = self.mm_anim_fallback
        if self.lesson_anim is True:
            out["lesson_anim"] = True
        elif self.lesson_anim is False:
            out["lesson_anim"] = False
            out["lesson_anim_fallback"] = self.lesson_anim_fallback
        if self.mm_anim is not None:
            pass
        elif self.anim_variant is not None:
            # never reached: `_render_media` decides every animated narration (drawn, or a declared fallback) before
            # registering — a video over an animated narration with no `mm_anim` is the server's 422
            raise RuntimeError(f"the animated narration {self.anim_variant} has no mm_anim declaration")
        return out


def plan_video(script: Dict[str, Any], words: Sequence[Dict[str, Any]], *, narration_seconds: float,
               table: Dict[str, Any], font: str, engine: str, art_image: Any = None,
               report: Optional[Dict[str, Any]] = None, run_id: Any = "?") -> VideoPlan:
    """The video's cards and timing for `script` over the narration `words` (news-v26; every earlier video is planned
    exactly as before). The narration FENCE first (`narration_match`): words that are none of the read-back's
    narrations are a RenderInputError — a web rollback or a re-claim mid-run fails loudly, never a picture over
    another narration. The cards then follow the narration: the build-up's words → its frames
    (`cards.cards_for_script(build_up=True)`), unless `video.build_up_timeline` cannot give each frame its line
    (`build_up_fallback` "no_fit": the plain opening card under every line); a spoken store line → the end card starts
    at it (`end_line`). ValueError from the cards (a malformed script) is a RenderInputError too. CardOverflow /
    MissingGlyphs / CardAssetError propagate (the stage's own handling)."""
    from marketing import cards, video, voice

    try:
        features = cards.video_features(script)
        match = narration_match(script, words, features)
        if match is None:
            raise RenderInputError(
                f"run {run_id}: the narration is not the read-back's — its words are none of the script's allowed "
                f"narrations (today's, or the build-up's, each with or without the store line): a web rollback or a "
                f"re-claim mid-run; never drawn over")
        variant, spoke_end, lines = match
        end_line = len(lines) - 1 if spoke_end else None
        # 2026-12-06: an ANIMATED Money Map narration is a build-up narration too (the server's
        # NARRATION_BUILD_UP_VARIANTS): its static fallback is today's build-up frames, timed over ITS lines by the
        # variant's rows ([1, 2, 3, 3, 3] with the teaching line, else [1, 2, 3, 3]).
        spoken_anim = variant in (cards.NARRATION_MM_ANIM_TEACH, cards.NARRATION_MM_ANIM)
        spoken_build_up = variant == cards.NARRATION_BUILD_UP or spoken_anim
        anim_block = cards.mm_anim(script, features) if cards.VIDEO_FEATURE_MM_ANIMATED in features else None
        anim_variant = anim_block.variant(variant) if (anim_block is not None and spoken_anim) else None
        if spoken_anim and anim_variant is None:
            # narration_variants yields an animated narration only while the block reads: never reached
            raise RenderInputError(f"run {run_id}: the narration is the animated {variant}, but the read-back's "
                                   "mm_anim block does not name it")
        rep_: Dict[str, Any] = {} if report is None else report
        kwargs: Dict[str, Any] = {}
        if art_image is not None:
            kwargs.update(art=art_image, report=rep_)
        elif cards.VIDEO_FEATURE_SHORT_END in features or spoken_build_up:
            kwargs["report"] = rep_
        block = None
        rows: Tuple[int, ...] = ()
        if spoken_build_up:
            block = cards.build_up(script, features)
            rows = tuple(anim_variant.rows) if anim_variant is not None else tuple(block.rows)  # type: ignore[union-attr]
            fallback = None
            tail = (voice.DISCLAIMER_CARD_SECONDS if end_line is None
                    else end_line_tail(words, narration_seconds, end_line))
            try:
                video.build_up_timeline(words, rows, narration_seconds, tail, end_line=end_line)
            except ValueError as e:
                fallback = "no_fit"
                logger.error("render run_id=%s: the build-up's frames cannot be timed one row per line (%s) — the "
                             "plain opening card under every line", run_id, str(e)[:200])
            kwargs.update(build_up=True, build_up_fallback=fallback)
        specs = cards.cards_for_script(script, logos=table, font_path=font, layout_engine=engine, **kwargs)
    except ValueError as e:
        # The server always supplies the disclaimer card; a script without one must not render.
        raise RenderInputError(f"run {run_id}: {e}") from e
    # a fallback is never timed as frames — even a Money Map's, whose ONE frame is its whole picture (news-v27)
    frames_drawn = (spoken_build_up and bool(specs) and specs[0].kind == "frame" and specs[0].image is not None
                    and rep_.get("build_up_fallback") is None)
    push_in = cards.VIDEO_FEATURE_PUSH_IN in features
    if push_in and spoken_build_up:
        logger.warning("render run_id=%s: push_in is frozen beside the build-up — not drawn (a zoomed frame 1 would "
                       "make every row jump)", run_id)
        push_in = False
    # the static video never draws the animation: `rendered` (what its key carries) leaves mm_animated out — the
    # animated video's key adds it back (`_render_media`)
    rendered = tuple(f for f in features if (f != cards.VIDEO_FEATURE_PUSH_IN or push_in)
                     and f != cards.VIDEO_FEATURE_MM_ANIMATED)
    opening: Dict[str, Any] = {}
    if cards.opens_on_hook_card(specs):
        opening["hook_card"] = True
    if push_in:
        opening["push_in"] = True
    if frames_drawn:
        opening["build_up_rows"] = list(rows)
    if end_line is not None:
        opening["end_line"] = end_line
    if cards.VIDEO_FEATURE_ENTRANCE in features:
        opening["entrance"] = True
    if cards.VIDEO_FEATURE_SFX in features:
        opening["sfx"] = True
    if cards.VIDEO_FEATURE_WALKER in features:
        opening["walker"] = True
    timeline = ({"build_up_rows": opening.get("build_up_rows"), "end_line": end_line}
                if frames_drawn or end_line is not None else None)
    fallback_reason = rep_.get("build_up_fallback") if spoken_build_up else None
    if spoken_build_up or end_line is not None:
        logger.info("render run_id=%s: the narration is %s%s — %s, ending on the %s card", run_id, variant,
                    " + the store line" if end_line is not None else "",
                    f"{len(specs) - 1} build-up frame(s)" if frames_drawn else
                    ("the plain opening card (build_up_fallback=" + str(fallback_reason) + ")" if spoken_build_up
                     else "today's cards"), specs[-1].kind)
    # 2026-12-06: the animation's declaration follows the WORDS (no ctx: it survives a re-claim) — no block read, no
    # key; a block that reads under a narration that is not an animated one means the voice stage fell back
    mm_anim: Optional[bool] = None
    mm_anim_fallback: Optional[str] = None
    if anim_block is not None and anim_variant is None:
        mm_anim, mm_anim_fallback = False, "voice"
        logger.warning("mm_anim render run_id=%s: mm_animated is frozen but the narration is today's %s (the voice "
                       "stage fell back) — today's build-up video (mm_anim_fallback=voice)", run_id, variant)
    return VideoPlan(specs=specs, features=features, rendered=rendered, opening=opening, push_in=push_in,
                     build_up=spoken_build_up if cards.VIDEO_FEATURE_BUILD_UP in features else None,
                     build_up_fallback=fallback_reason,
                     end_line=(end_line is not None) if cards.VIDEO_FEATURE_SHORT_END in features else None,
                     timeline=timeline, anim_variant=variant if anim_variant is not None else None,
                     mm_anim=mm_anim, mm_anim_fallback=mm_anim_fallback)


# ── the stages ────────────────────────────────────────────────────────────────


def _register(api: Any, run_id: str, ctx: Dict[str, Any], data: bytes, *,
              uploader: Callable[..., None], hasher: Callable[[bytes], str],
              skip: Callable[[str], BaseException], **fields: Any) -> Dict[str, Any]:
    """Register the bytes, PUT them through the signed URL and have the server verify them — or
    nothing more when the server already holds them `ready` (`upload` None). Returns the row.

    A 409 MARKETING_TEMPLATE_REFUSED here (final review 2026-11-20) is the server saying the accepted TEMPLATE was
    composed by another template version (a day accepted before a deploy, resumed after it): it can never post, so the
    day is skipped `template_refused` at once — the same outcome create_posts gives — never retried six times."""
    try:
        reg = api.register_asset(run_id, sha256=hasher(data), bytes=len(data), **fields)
    except Exception as e:
        if getattr(e, "error_code", None) == TEMPLATE_REFUSED:
            logger.error("run_id=%s: the server refused the %s — the accepted template was composed by another "
                         "template version and can never post (read the web log 'TEMPLATE REFUSED' for this "
                         "run): %s", run_id, fields.get("kind"), e)
            raise skip("template_refused") from e
        raise
    asset = reg["asset"]
    if reg.get("upload"):
        uploader(reg["upload"], data, apikey=ctx.get("apikey"))
        api.complete_asset(asset["id"])
    return asset


def _render_post_image(run_id: str, spec: Any, *, font: str, engine: str,
                       skip: Callable[[str], BaseException], template: bool = False) -> Any:
    """The post image's bytes (`cards.RenderedImage`) — the lesson image of an `ImageSpec`, or with
    `template` the news image of a `news_layouts.TemplateImage`. Content that cannot be drawn ends
    the day, the same way on every retry: text that cannot fit whole → `unrenderable_text`; a JPEG
    over the cap at every quality step → `image_too_large`."""
    from marketing import cards

    try:
        if template:
            from marketing import news_layouts

            image = news_layouts.render_template_image(spec, font_path=font, layout_engine=engine,
                                                       max_bytes=cards.POST_IMAGE_MAX_BYTES)
        else:
            image = cards.render_image(spec, font_path=font, layout_engine=engine,
                                       max_bytes=cards.POST_IMAGE_MAX_BYTES)
    except cards.CardOverflow as e:
        logger.warning("render run_id=%s: the post image cannot fit its text (%s) — skipping the day", run_id, e)
        raise skip("unrenderable_text") from e
    except cards.ImageTooLarge as e:
        logger.error("render run_id=%s: the post image is too large (%s) — skipping the day", run_id, e)
        raise skip("image_too_large") from e
    # The byte assert: the server refuses a bigger post image at registration anyway — never send one.
    if len(image.data) > cards.POST_IMAGE_MAX_BYTES:
        raise RenderInputError(f"run {run_id}: the post image is {len(image.data)} bytes, over "
                               f"{cards.POST_IMAGE_MAX_BYTES}")
    return image


def _produce(render_args: Dict[str, Any], opening: Dict[str, Any], *, run_id: Any,
             skip: Callable[[str], BaseException]) -> Tuple[bytes, float, List[int]]:
    """One `produce_video` call (read at call time: the tests replace it). A card that cannot fit at the
    floor size is the day's content, not the attempt's: `unrenderable_text`, never retried."""
    from marketing import cards

    try:
        return produce_video(**render_args, **opening)
    except cards.CardOverflow as e:
        logger.warning("render run_id=%s: a card cannot fit (%s) — skipping the day", run_id, e)
        raise skip("unrenderable_text") from e


def _animate(script: Dict[str, Any], words: Sequence[Dict[str, Any]], *, narration_seconds: float,
             features: Tuple[str, ...], table: Dict[str, Any], font: str, engine: str, workdir: Path, threads: int,
             deadline: float, heartbeat: Optional[Callable[[], None]], run_id: Any) -> Tuple[bytes, float, Any, Any]:
    """The ANIMATED Money Map (2026-12-06) over the narration in `workdir/narration.m4a`, inside the ABSOLUTE
    time.monotonic() `deadline`: `anim_money_map.plan` (the stills, every layout rule; AnimRefused) then
    `anim_money_map.render` (the guarded frames, libass captions, the bed with `sfx`, the two-pass loudness, the probe
    gate). Returns (mp4 bytes, duration, the AnimPlan, the AnimStats). Raises whatever they raise — the caller falls
    back to today's build-up video on ANY exception. Module attributes read at call time (tests replace them)."""
    from marketing import anim_money_map

    # libass is given a RELATIVE fontsdir, as produce_video does (the face copied beside the job)
    (workdir / "fonts").mkdir(exist_ok=True)
    shutil.copyfile(font, workdir / "fonts" / "Inter-Bold.ttf")
    plan = anim_money_map.plan(script, words, narration_seconds, features=features, logos=table, font_path=font,
                               layout_engine=engine, run_id=str(run_id))
    data, probe, stats = anim_money_map.render(plan, workdir=str(workdir), narration_file="narration.m4a",
                                               fonts_dir="fonts", threads=threads, deadline=deadline,
                                               heartbeat=heartbeat, run_id=str(run_id), out_file="anim.mp4")
    return data, float(probe.duration or 0.0), plan, stats


def _try_animation(api: Any, run: Dict[str, Any], listing: Dict[str, Any], plan: VideoPlan, script: Dict[str, Any],
                   words: Sequence[Dict[str, Any]], *, voice_row: Dict[str, Any], table: Dict[str, Any], font: str,
                   engine: str, workdir: Path, threads: int, heartbeat: Optional[Callable[[], None]],
                   started: float) -> Optional[Tuple[bytes, float, Any]]:
    """The animated Money Map, or None — and `plan` decided either way (`animated` / `fall_back`): a video over an
    animated narration ALWAYS declares `mm_anim` (CONTRACT item 4) and the day never skips for the animation (item 8).

    * The attempt marker (RUN_META_MM_ANIM_RENDER_TRY) left by an earlier attempt (the reuse lookup already found no
      video): that attempt died inside the animation (a crash, an OOM kill, a hang) — or, when its
      RUN_META_MM_ANIM_RENDER_DRAWN twin names the same attempt, drew it and lost the video later (an upload, a
      refusal) — never repeated, ERROR (worded for which), "interrupted".
    * Else the marker is PATCHed (the claim's `attempts`) immediately before the animation, then `_animate` runs inside
      the absolute deadline `started` + ANIM_BUDGET_SECONDS (converted to time.monotonic(), the clock the animator
      and ffmpeg's supervisor read). ANY exception — the marker PATCH included — is logged ERROR with its stack and
      becomes the declared reason (`mm_anim_fallback_reason`). Once drawn, RUN_META_MM_ANIM_RENDER_DRAWN is PATCHed
      (best effort: a failure is a WARNING, the video goes on).
    `started` is the stage's ONE ffmpeg clock (`_monotonic`)."""
    run_id = run["id"]
    marker = _anim_render_marker(run, listing)
    if marker is not None:
        drawn = _anim_render_marker(run, listing, RUN_META_MM_ANIM_RENDER_DRAWN)
        if drawn is not None and drawn == marker:
            logger.error("mm_anim render run_id=%s: an earlier attempt (%s) DREW the animation, but its video never "
                         "registered (an upload, a registration refusal or a lost answer) — not animated again: "
                         "today's build-up video (mm_anim_fallback=interrupted)", run_id, marker)
        else:
            logger.error("mm_anim render run_id=%s: an earlier attempt (%s) started the animation and never finished "
                         "it (a crash, an OOM kill or a hang) — not animated again: today's build-up video "
                         "(mm_anim_fallback=interrupted)", run_id, marker)
        plan.fall_back("interrupted")
        return None
    attempt = int(run.get("attempts") or 0)
    try:
        # the attempt marker FIRST: a process death inside the animation costs this attempt only
        api.update_run(run_id, metadata={RUN_META_MM_ANIM_RENDER_TRY: attempt})
        left = ANIM_BUDGET_SECONDS - (_monotonic() - started)
        deadline = time.monotonic() + max(0.0, left)
        logger.info("mm_anim render run_id=%s: animating the %s narration (%.0fs of its %.0fs budget)", run_id,
                    plan.anim_variant, left, ANIM_BUDGET_SECONDS)
        data, duration, anim_plan, stats = _animate(
            script, words, narration_seconds=float(voice_row["duration_seconds"]), features=plan.features,
            table=table, font=font, engine=engine, workdir=workdir, threads=threads, deadline=deadline,
            heartbeat=heartbeat, run_id=run_id)
    except Exception as e:  # noqa: BLE001 — ANY animation failure is today's build-up video, never a lost day
        reason = mm_anim_fallback_reason(e)
        logger.error("mm_anim render run_id=%s: the animation failed (%s: %s) — today's build-up video over the same "
                     "narration (mm_anim_fallback=%s)", run_id, type(e).__name__, str(e)[:300], reason, exc_info=True)
        plan.fall_back(reason)
        return None
    try:
        # best effort (diagnostics): a re-claim then tells "drawn, then lost" from a death inside the animation
        api.update_run(run_id, metadata={RUN_META_MM_ANIM_RENDER_DRAWN: attempt})
    except Exception as e:  # noqa: BLE001 — the drawn animation is kept either way
        logger.warning("mm_anim render run_id=%s: the animation's drawn marker was not written (%s: %s) — the video "
                       "goes on", run_id, type(e).__name__, e)
    vmd = voice_row.get("metadata") or {}
    stats_md: Dict[str, Any] = dict(dataclasses.asdict(stats)) if dataclasses.is_dataclass(stats) else {}
    speed, tries = vmd.get("speed"), vmd.get("narrated_mm_anim_tries")
    stats_md["speed"] = speed if isinstance(speed, (int, float)) and not isinstance(speed, bool) else None
    stats_md["voice_tries"] = tries if isinstance(tries, int) and not isinstance(tries, bool) else None
    plan.animated(anim_plan.teach, stats_md)
    return data, duration, anim_plan


def _logo_table(script: Dict[str, Any], listing: Dict[str, Any], *, template: bool, dest_dir: Path,
                run_id: str) -> Dict[str, Any]:
    """{key: cards.LogoArt} for a template script: its `logos` resolved ONCE for the stage (the
    video's opening card and the post image share them) — each a verified local file or a wordmark
    (logos.resolve_logos never raises for a logo). {} for a lesson (a lesson draws no company logo;
    a logo list on one is contract drift, logged and ignored)."""
    from marketing import cards, logos

    if not template:
        if script.get("logos"):
            logger.warning("render run_id=%s: a lesson script carries logos — ignored (only a template "
                           "draws company logos)", run_id)
        return {}
    resolved = logos.resolve_logos(script, bucket_origin=logos.bucket_origin(listing), download=download,
                                   dest_dir=dest_dir)
    try:
        return cards.logo_table(script, resolved)
    except ValueError as e:
        raise RenderInputError(f"run {run_id}: {e}") from e


def drawn_logos(table: Dict[str, Any]) -> List[List[Optional[str]]]:
    """[[key, sha256 | None]] in the script's order: the stored sha of each logo drawn AS A LOGO,
    None for a wordmark plate — what the drop-2a render keys carry."""
    return [[key, None if art.wordmark else art.sha256] for key, art in table.items()]


def picture_draws_art(script: Dict[str, Any]) -> bool:
    """Can the day's post image draw per-post art — is its `image_spec` an `news_layouts.ART_LAYOUTS` (`feature`)
    picture? (The main lane's pictures never draw art: "Video cover now, pictures later".)"""
    from marketing import news_layouts

    spec = script.get("image_spec") if isinstance(script, dict) else None
    return isinstance(spec, dict) and spec.get("layout") in news_layouts.ART_LAYOUTS


def _art_image(script: Dict[str, Any], listing: Dict[str, Any], *, template: bool, need_video: bool,
               need_image: bool, dest_dir: Path, run_id: str) -> Any:
    """The run's per-post art as a verified local file (`cards.ArtImage`), resolved ONCE for the stage in the
    logos' directory — or None (today's drawing on every surface): the read-back carries no art (the normal case),
    a LESSON carries it (contract drift: WARNING, ignored — only a template draws art), no medium of the day can
    draw it (no video, and no `feature` picture), or `art.resolve_art` refused it (logged there). Never raises."""
    from marketing import art, logos

    if not isinstance(script, dict) or script.get("art") is None:
        return None
    if not template:
        logger.warning("render run_id=%s: a lesson script carries art — ignored (only a template draws per-post art)",
                       run_id)
        return None
    if not (need_video or (need_image and picture_draws_art(script))):
        logger.info("render run_id=%s: the script carries art, but no medium of the day draws it (no video, no "
                    "feature picture) — not fetched", run_id)
        return None
    return art.resolve_art(script, bucket_origin=logos.bucket_origin(listing), download=download, dest_dir=dest_dir)


def stage_render(api: Any, run: Dict[str, Any], ctx: Dict[str, Any], *,
                 skip: Callable[[str], BaseException],
                 uploader: Callable[..., None],
                 hasher: Callable[[bytes], str]) -> Dict[str, Any]:
    """Phase 4 + drop 1 + drop 2a: render the day's media — the 9:16 video when an outlet is
    recorded as video, the 4:5 post image when one is recorded as image — and return the checkpoint
    metadata (`{"image_asset_id": …, "video_asset_id": …}`, only the media the day needs; `{}` on a
    day with neither) that `run_pipeline` writes in the SAME PATCH as `stage=rendered`.

    A TEMPLATE script (`authorship == "template"`, drop 2a) resolves its company logos ONCE
    (`logos.resolve_logos`: verified files, else wordmark plates — a logo never ends the day); its
    video is [opening card] + one card per narration line + [disclaimer], timed with
    `hook_card=True`; its post image is its `image_spec` drawn by `news_layouts` (never the
    `image_post`, which is alt text on a template). A lesson renders exactly as in drop 1.

    Batch 2: the run's frozen video features (`cards.video_features`) add a lesson's hook card
    (timed `hook_card=True`, its hook captions left out), a template's data card and the push-in on
    card 0; without them — an older web, or a run frozen without features — both kinds render as
    before (the end card follows the read-back's `end_card_cta`).

    Order: work out each medium and whether a `ready` asset already IS it (reuse by render key);
    check every glyph; render what is missing (image, then video); only then register and upload
    (image first). So every refusal of the content — a glyph, text that cannot fit, an image over
    its cap — is known before the first public object exists."""
    from marketing import cards

    run_id = run["id"]
    script = ctx["script"]
    formats = outlet_formats(script)
    need_video = "video" in formats.values()
    need_image = "image" in formats.values()
    if not (need_video or need_image):
        logger.info("render SKIPPED run_id=%s: no outlet needs media (%s)", run_id, formats)
        return {}
    try:
        template = cards.is_template(script)
    except ValueError as e:
        raise RenderInputError(f"run {run_id}: {e}") from e
    listing = api.list_assets(run_id)
    with tempfile.TemporaryDirectory(prefix="logos-") as logo_dir:
        table = _logo_table(script, listing, template=template, dest_dir=Path(logo_dir), run_id=str(run_id))
        art_image = _art_image(script, listing, template=template, need_video=need_video, need_image=need_image,
                               dest_dir=Path(logo_dir), run_id=str(run_id))
        return _render_media(api, run, ctx, listing=listing, table=table, template=template,
                             need_video=need_video, need_image=need_image, formats=formats,
                             skip=skip, uploader=uploader, hasher=hasher, art_image=art_image)


class SplitImage(NamedTuple):
    """The lesson's split picture, drawn and encoded (`_split_picture`). A NamedTuple, not a dataclass: the tests load
    this module from a bare file spec, where a dataclass's string annotations cannot be resolved."""

    rendered: Any                   # cards.RenderedImage
    drawn: Tuple[str, ...]
    version: str


def _split_picture(script: Dict[str, Any], *, run_id: Any, font: str, logo: Optional[str]) -> Optional[SplitImage]:
    """2026-12-12: the Myth vs Fact lesson's SPLIT picture (anim_lesson.draw_split_picture) when the read-back carries
    its block, encoded down the JPEG ladder; None — no block, or ANY failure (logged WARNING with the reason): the
    caller draws today's picture."""
    from marketing import anim_lesson, cards

    block = anim_lesson.picture_block(script)
    if block is None:
        return None
    try:
        img, drawn = anim_lesson.draw_split_picture(block, font, logo)
        cards.check_glyphs([], font, extra=list(drawn))
        for quality in cards.JPEG_QUALITIES:
            data = cards.encode_jpeg(img, quality)
            if len(data) <= cards.POST_IMAGE_MAX_BYTES:
                layout = cards.CardLayout(kind="post_image_split", step=0, engine="split")
                logger.info("render run_id=%s: the lesson's SPLIT picture (%d strings, q%d, %d bytes)", run_id,
                            len(drawn), quality, len(data))
                return SplitImage(cards.RenderedImage(data=data, quality=quality, layout=layout), tuple(drawn),
                                  anim_lesson.SPLIT_VERSION)
        raise cards.ImageTooLarge("the split picture is over the byte cap at every JPEG step")
    except Exception as e:  # noqa: BLE001 — logged; today's picture
        logger.warning("render run_id=%s: the lesson's split picture could not be drawn (%s: %s) — today's picture",
                       run_id, type(e).__name__, e, exc_info=not isinstance(e, anim_lesson.SplitNoFit))
        return None


def _try_lesson_animation(api: Any, run: Dict[str, Any], listing: Dict[str, Any], plan: "VideoPlan",
                          script: Dict[str, Any], words: Sequence[Dict[str, Any]], *, voice_row: Dict[str, Any],
                          font: str, workdir: Path, threads: int, heartbeat: Optional[Callable[[], None]],
                          started: float, limit: float) -> Optional[Tuple[bytes, float, List[str]]]:
    """2026-12-12: the Myth vs Fact lesson's two-lane animation (anim_lesson), or None — `plan.lesson_anim` decided
    either way. As the animated Money Map (`_try_animation`): an earlier attempt's marker → "interrupted", never
    animated again; else the marker is PATCHed, the animation runs inside `started` + LESSON_ANIM_BUDGET_SECONDS, and
    ANY exception is logged ERROR and declared (today's video renders over the same narration)."""
    from marketing import anim_lesson, video

    run_id = run["id"]
    marker = _anim_render_marker(run, listing, anim_lesson.RUN_META_LESSON_ANIM_RENDER_TRY)
    if marker is not None:
        logger.error("lesson_anim render run_id=%s: an earlier attempt (%s) started the animation and never registered "
                     "its video — not animated again: today's video (lesson_anim_fallback=interrupted)", run_id, marker)
        plan.lesson_anim, plan.lesson_anim_fallback = False, "interrupted"
        return None
    attempt = int(run.get("attempts") or 0)
    try:
        api.update_run(run_id, metadata={anim_lesson.RUN_META_LESSON_ANIM_RENDER_TRY: attempt})
        left = anim_lesson.LESSON_ANIM_BUDGET_SECONDS - (_monotonic() - started)
        deadline = time.monotonic() + max(0.0, left)
        (workdir / "fonts").mkdir(exist_ok=True)
        shutil.copyfile(font, workdir / "fonts" / "Inter-Bold.ttf")
        end_line = plan.opening.get("end_line")
        lp = anim_lesson.plan(script, words, float(voice_row["duration_seconds"]),
                              end_line=end_line if isinstance(end_line, int) else None, font_path=font,
                              max_seconds=limit, run_id=str(run_id))
        data, probe, stats = anim_lesson.render(lp, workdir=str(workdir), narration_file="narration.m4a",
                                                fonts_dir="fonts", threads=threads, deadline=deadline,
                                                max_seconds=limit, heartbeat=heartbeat)
    except Exception as e:  # noqa: BLE001 — ANY animation failure is today's video, never a lost day
        reason = ("refused" if isinstance(e, anim_lesson.LessonAnimRefused) else
                  "timeout" if isinstance(e, video.RenderTimeout) else
                  "oom" if isinstance(e, video.RenderOOM) else
                  "loudness" if type(e).__name__ == "LoudnessFailed" else "render_failed")
        logger.error("lesson_anim render run_id=%s: the animation failed (%s: %s) — today's video over the same "
                     "narration (lesson_anim_fallback=%s)", run_id, type(e).__name__, str(e)[:300], reason,
                     exc_info=True)
        plan.lesson_anim, plan.lesson_anim_fallback = False, reason
        return None
    try:
        api.update_run(run_id, metadata={anim_lesson.RUN_META_LESSON_ANIM_RENDER_DRAWN: attempt})
    except Exception as e:  # noqa: BLE001 — diagnostics only
        logger.warning("lesson_anim render run_id=%s: the drawn marker was not written (%s: %s)", run_id,
                       type(e).__name__, e)
    plan.lesson_anim, plan.lesson_anim_fallback = True, None
    drawn = anim_lesson.onscreen(lp)
    logger.info("lesson_anim render run_id=%s: drawn %s (%s), %d strings, stats=%s", run_id, lp.block["key"],
                lp.block["shape"], len(drawn), stats)
    return data, float(probe.duration or 0.0), drawn


def _render_media(api: Any, run: Dict[str, Any], ctx: Dict[str, Any], *, listing: Dict[str, Any],
                  table: Dict[str, Any], template: bool, need_video: bool, need_image: bool,
                  formats: Dict[str, str], skip: Callable[[str], BaseException],
                  uploader: Callable[..., None], hasher: Callable[[bytes], str],
                  art_image: Any = None) -> Dict[str, Any]:
    """`stage_render`'s body, inside the stage's logo directory (the files live until it returns). `art_image`
    (workstream C): the run's verified per-post art (`_art_image`), or None."""
    from marketing import cards, video

    SkipRun, sha256_hex = skip, hasher
    run_id = run["id"]
    script = ctx["script"]
    image_spec: Any = None
    # Workstream C: the art is OFFERED to the picture only when it is a `feature` picture (never a main-lane one).
    picture_art = art_image if (template and art_image is not None and picture_draws_art(script)) else None
    if need_image:
        try:
            if template:
                from marketing import news_layouts

                image_spec = news_layouts.template_image_for_script(script, table, art=picture_art)
            else:
                image_spec = cards.image_for_script(script)
        except ValueError as e:
            raise RenderInputError(f"run {run_id}: {e}") from e
        if image_spec is None:
            raise RenderInputError(
                f"run {run_id}: the frozen post formats record {sorted(p for p, f in formats.items() if f == 'image')} "
                "as image posts, but the script carries no image_post")
    fonts_dir = ctx["fonts_dir"]
    font = str(Path(fonts_dir) / "Inter-Bold.ttf")
    # Resolved ONCE and passed explicitly: Pillow would otherwise pick per call, and a card laid
    # out with basic in one attempt and raqm in the next would be a different object.
    engine = cards.resolve_layout_engine(None)
    # What a template's keys carry beside the drawn strings (None / [] for a lesson).
    extra_key: Dict[str, Any] = {"look": cards.new_look(script)}
    if template:
        extra_key = {"logos": drawn_logos(table), "image_spec": script.get("image_spec"),
                     "opening_card": script.get("opening_card"), "video_layout": script.get("video_layout"),
                     "series": script.get("series"), "look": cards.new_look(script)}

    # ── each medium's identity, and whether a ready asset already IS it ──────
    image_texts: List[str] = []
    image_key = image_reuse = None
    # 2026-12-12 (owner: "Split MYTH vs FACT panel"): a lesson whose read-back carries the split picture's block draws
    # it — any failure (its text does not fit, anything raised) draws today's picture instead, never a lost day
    split_image: Any = None
    if image_spec is not None and not template:
        split_image = _split_picture(script, run_id=run_id, font=font, logo=brand_logo_path(fonts_dir))
    if split_image is not None:
        image_texts = list(split_image.drawn)
        image_key = image_render_key(texts=image_texts, card_version=f"{cards.CARD_RENDER_VERSION}+{split_image.version}",
                                     layout_engine=engine, max_bytes=cards.POST_IMAGE_MAX_BYTES, **extra_key)
        image_reuse = _reusable_image(listing, image_key, cards.IMAGE_ROLE_POST)
    elif image_spec is not None:
        image_texts = (list(image_spec.strings) if template else cards.image_onscreen_strings(image_spec))
        offered = image_spec.art.sha256 if template and image_spec.art is not None else None
        image_key = image_render_key(texts=image_texts, card_version=cards.CARD_RENDER_VERSION,
                                     layout_engine=engine, max_bytes=cards.POST_IMAGE_MAX_BYTES, **extra_key,
                                     **({"art": offered} if offered else {}))
        image_reuse = _reusable_image(listing, image_key, cards.IMAGE_ROLE_POST)
    voice_row: Dict[str, Any] = {}
    words: List[Dict[str, Any]] = []
    specs: List[Any] = []
    threads, limit = 0, 0.0
    video_key = video_reuse = fallback_key = None
    anim_key: Optional[str] = None
    lesson_block: Optional[Dict[str, Any]] = None   # 2026-12-12: the animated lesson's scene, when read back
    lesson_key: Optional[str] = None
    lesson_drawn: Optional[List[str]] = None
    per_line = False
    features: Tuple[str, ...] = ()
    hook_card = push_in = False
    data_slot: Optional[int] = None
    opening_art: Optional[str] = None
    art_report: Dict[str, Any] = {}
    if need_video:
        threads, limit = render_threads(), max_video_seconds()
        voice_row = _voice_row(listing)
        words = voice_row["metadata"]["words"]
        cover_art: Dict[str, Any] = {}
        if template and art_image is not None:
            # Workstream C: the opening card draws the art when it can (one company, it fits, it reads); the plain
            # opening card otherwise (`art_report` says why). A day without art calls with today's keywords.
            cover_art = {"art": art_image, "report": art_report}
        # Batch 2: the run's frozen video features, read through cards' ONE reader — the cards below draw from the
        # same reading, so what is drawn, what moves and what is keyed agree. The feature cards (a hook card, a data
        # card, news-v26's end card and build-up frames) are checked with THIS stage's font and layout engine; one
        # that cannot be drawn is left out there (today's card, never a skip). news-v26: the cards FOLLOW the
        # narration the voice stage spoke (`plan_video`: the narration fence, the build-up's frames, the store line).
        plan = plan_video(script, words, narration_seconds=float(voice_row["duration_seconds"]), table=table,
                          font=font, engine=engine, art_image=cover_art.get("art"), report=art_report,
                          run_id=run_id)
        features, specs = plan.features, plan.specs
        per_line = script.get("video_layout") == cards.VIDEO_LAYOUT_PER_LINE
        hook_card = cards.opens_on_hook_card(specs)
        push_in = plan.push_in
        data_slot = cards.applied_data_card_slot(specs)
        if specs and specs[0].kind == "opening" and specs[0].art is not None:
            opening_art = specs[0].art.sha256

        def key_for(rendered_features: Sequence[str], anim: bool = False) -> str:
            extra_anim: Dict[str, Any] = {}
            if anim:
                from marketing import anim_money_map

                extra_anim = {"anim": anim_money_map.ANIM_RENDER_VERSION, "anim_block": script.get("mm_anim")}
            return render_key(
                audio_sha256=str(voice_row["sha256"]), words=words,
                card_texts=[cards.onscreen_strings(s) for s in specs], threads=threads,
                card_version=cards.CARD_RENDER_VERSION,
                video_version=video.ANIM_VIDEO_VERSION if anim else video.VIDEO_RENDER_VERSION,
                max_seconds=limit, layout_engine=engine, video_features=rendered_features,
                card_kinds=[s.kind for s in specs], data_card_slot=data_slot, **extra_key,
                **({"opening_art": opening_art} if opening_art else {}),
                **({"timeline": plan.timeline} if plan.timeline is not None else {}), **extra_anim,
            )

        video_key = key_for(plan.rendered)
        video_reuse = None
        if plan.anim_variant is not None:
            # 2026-12-06: reuse BEFORE any animation work, in order — the animated video's own key (the static
            # rendered features + mm_animated, ANIM_RENDER_VERSION, the block), then the STATIC FALLBACK's (today's
            # build-up over the same narration: the video an earlier attempt's fallback registered), then that
            # render's effects-minus key (below). A hit is reused, never rendered again.
            anim_key = key_for([*plan.rendered, cards.VIDEO_FEATURE_MM_ANIMATED], anim=True)
            video_reuse = _reusable(listing, anim_key)
            if video_reuse:
                logger.info("mm_anim render run_id=%s: reusing the ANIMATED video %s (same inputs)", run_id,
                            video_reuse)
            else:
                video_reuse = _reusable(listing, video_key)
                if video_reuse:
                    logger.warning("mm_anim render run_id=%s: reusing an earlier attempt's STATIC FALLBACK video %s "
                                   "(its animation was not drawn then) — never animated again", run_id, video_reuse)
        else:
            video_reuse = _reusable(listing, video_key)
        if not template and plan.anim_variant is None:
            # 2026-12-12: the animated lesson — its own key (today's key + the scene + the animation's versions),
            # looked up first; then today's (an earlier attempt's fallback), never animated again
            from marketing import anim_lesson

            lesson_block = anim_lesson.scene_block(script)
            if lesson_block is not None:
                lesson_key = hashlib.sha256(json.dumps(
                    {"base": video_key, "lesson": anim_lesson.ANIM_LESSON_VERSION, "block": lesson_block,
                     "video": video.ANIM_VIDEO_VERSION}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
                hit = _reusable(listing, lesson_key)
                if hit:
                    logger.info("lesson_anim render run_id=%s: reusing the ANIMATED video %s", run_id, hit)
                    video_reuse = hit
                elif video_reuse:
                    logger.warning("lesson_anim render run_id=%s: reusing an earlier attempt's STATIC video %s — never "
                                   "animated again", run_id, video_reuse)
        # The effects a failed render may drop (the fallback below): the push-in, and (2026-12-05) the entrance and
        # the SFX — never the cards, the timeline or the end card.
        effects_on = [f for f in FALLBACK_FEATURES if f in plan.rendered]
        if effects_on:
            # The fallback's own key (the features it really renders): an earlier attempt's fallback video IS this
            # render — never a second failing render, never a second object.
            fallback_key = key_for([f for f in plan.rendered if f not in effects_on])
            if not video_reuse:
                video_reuse = _reusable(listing, fallback_key)
                if video_reuse:
                    logger.warning("render run_id=%s: reusing an earlier attempt's FALLBACK video %s (the render with "
                                   "%s failed then)", run_id, video_reuse, ",".join(effects_on))

    # ── every glyph, before anything is drawn or uploaded ─────────────────────
    try:
        if image_spec is not None and not image_reuse:
            if template:
                from marketing import news_layouts

                news_layouts.check_glyphs(image_spec, font)
            else:
                cards.check_image_glyphs(image_spec, font)
        if need_video and not video_reuse:
            cards.check_glyphs(specs, font, extra=[str(w.get("w", "")) for w in words])
    except cards.MissingGlyphs as e:
        logger.warning("render run_id=%s: the font cannot draw %s — skipping the day", run_id, e)
        raise SkipRun("unrenderable_text") from e

    # ── render what is missing: the image (cheap), then the video ─────────────
    image = None
    if image_spec is not None and not image_reuse:
        image = (split_image.rendered if split_image is not None else
                 _render_post_image(run_id, image_spec, font=font, engine=engine, skip=SkipRun, template=template))
    rendered_video: Optional[Tuple[bytes, float, List[int]]] = None
    anim_plan: Any = None                           # 2026-12-06: the animation drawn (anim_money_map.AnimPlan), or None
    push_in_fallback: Optional[str] = None
    effects: Dict[str, Any] = {}
    if need_video and not video_reuse:
        logo: Optional[str] = brand_logo_path(fonts_dir)
        if not os.path.isfile(logo):
            logger.warning("brand logo missing at %s — the brand and disclaimer cards render without it", logo)
            logo = None

        def heartbeat() -> None:
            try:
                api.update_run(run_id)             # bumps the claim's liveness, nothing else
            except Exception as e:  # noqa: BLE001 — a missed beat is logged, the render goes on
                logger.warning("render heartbeat failed run_id=%s: %s: %s", run_id, type(e).__name__, e)

        # Only a video whose card 0 is shown alone over the hook (a template's opening card, a
        # lesson's hook card) passes hook_card, and only a frozen push-in passes push_in (news-v26: only a
        # build-up's frames pass build_up_rows, only a spoken store line end_line): a lesson without features calls
        # with drop 1's keywords, keyword for keyword.
        opening: Dict[str, Any] = dict(plan.opening)
        with tempfile.TemporaryDirectory(prefix="render-") as tmp:
            work = Path(tmp)
            audio = download(str(voice_row["public_url"]), max_bytes=AUDIO_MAX_BYTES,
                             timeout=video.DOWNLOAD_TIMEOUT_SECONDS)
            if sha256_hex(audio) != str(voice_row["sha256"]).lower():
                raise RenderInputError(f"run {run_id}: the downloaded narration does not match its "
                                       f"row's sha256 ({voice_row['id']})")
            (work / "narration.m4a").write_bytes(audio)
            render_args: Dict[str, Any] = dict(
                workdir=work, specs=specs, words=words,
                narration_seconds=float(voice_row["duration_seconds"]), audio_file="narration.m4a",
                fonts_dir=fonts_dir, logo_path=logo, threads=threads, heartbeat=heartbeat,
                run_id=str(run_id), max_seconds=limit, layout_engine=engine,
            )
            # review 2026-12-10: the walker too — without the dict its frame count never reaches the fallback's
            # `tried` list, so a render the walker broke would fail the day instead of rendering once without it
            if opening.get("entrance") or opening.get("sfx") or opening.get("walker"):
                render_args["effects"] = effects
            # ONE ffmpeg clock for the stage (DESIGN §3.4): taken BEFORE the animation, so the animation (≤
            # ANIM_BUDGET_SECONDS), today's static render after it and that render's effects fallback together never
            # outlast one RENDER_TIMEOUT_SECONDS. A day without an animated narration starts it right before today's
            # render, as before.
            started = _monotonic()
            if plan.anim_variant is not None:
                got = _try_animation(api, run, listing, plan, script, words, voice_row=voice_row, table=table,
                                     font=font, engine=engine, workdir=work, threads=threads, heartbeat=heartbeat,
                                     started=started)
                if got is not None:
                    data_a, duration_a, anim_plan = got
                    rendered_video = (data_a, duration_a, list(range(len(ANIM_CARD_KINDS))))
                    video_key = anim_key
                    effects.update({"entrance_frames": int(anim_plan.entrance_frames),
                                    "sfx_events": len(anim_plan.events)})
                elif plan.mm_anim_fallback != "interrupted":
                    # today's build-up video over the SAME narration, with what the animation left of the clock
                    left = video.RENDER_TIMEOUT_SECONDS - (_monotonic() - started)
                    if left <= 0:
                        logger.error("mm_anim render run_id=%s: the animation used the whole ffmpeg budget (%.0fs "
                                     "over) — no static render this attempt; the next one skips the animation (its "
                                     "marker)", run_id, -left)
                        raise video.RenderTimeout(f"run {run_id}: the animation left none of the ffmpeg budget")
                    render_args["ffmpeg_timeout"] = left
                    logger.warning("mm_anim render run_id=%s: today's build-up video over the animated narration "
                                   "(mm_anim_fallback=%s; %.0fs of the ffmpeg budget left)", run_id,
                                   plan.mm_anim_fallback, left)
            if lesson_block is not None:
                got_l = _try_lesson_animation(api, run, listing, plan, script, words, voice_row=voice_row, font=font,
                                              workdir=work, threads=threads, heartbeat=heartbeat, started=started,
                                              limit=limit)
                if got_l is not None:
                    data_l, duration_l, lesson_drawn = got_l
                    rendered_video = (data_l, duration_l, [])
                    video_key = lesson_key
                elif plan.lesson_anim_fallback != "interrupted":
                    left = video.RENDER_TIMEOUT_SECONDS - (_monotonic() - started)
                    if left <= 0:
                        raise video.RenderTimeout(f"run {run_id}: the lesson animation left none of the ffmpeg budget")
                    render_args["ffmpeg_timeout"] = left
            try:
                if rendered_video is None:
                    rendered_video = _produce(render_args, opening, run_id=run_id, skip=SkipRun)
            except (video.RenderFailed, video.RenderRejected) as e:
                # review 2026-12-05: fall back only from an effect the failed render really carried — a frozen
                # entrance that drew no frame, or an SFX day with no effect that fits, put nothing in that argv, so
                # rendering it again would only repeat the failure and blame an effect that was never there
                tried = [f for f in effects_on
                         if (f == "push_in" and opening.get("push_in"))
                         or (f == "entrance" and int(effects.get("entrance_frames") or 0) > 0)
                         or (f == "sfx" and int(effects.get("sfx_events") or 0) > 0)
                         or (f == "walker" and int(effects.get("walker_frames") or 0) > 0)]
                if not tried or isinstance(e, (video.RenderTimeout, video.RenderOOM)):
                    raise
                effects_on = tried
                # B2-PUSHIN-NO-FALLBACK: a frozen effect (the push-in; the entrance and the SFX since 2026-12-05) must
                # not cost the day. ONE more render, card 0 still and no effect, inside what is left of the shared
                # ffmpeg budget (module doc).
                left = video.RENDER_TIMEOUT_SECONDS - (_monotonic() - started)
                if left < PUSH_IN_FALLBACK_MIN_SECONDS:
                    logger.error("render run_id=%s: the render with %s failed (%s: %s) and only %.0fs of the ffmpeg "
                                 "budget is left (the fallback needs %.0fs) — NO fallback: the render fails", run_id,
                                 ",".join(effects_on), type(e).__name__, str(e)[:300], left,
                                 PUSH_IN_FALLBACK_MIN_SECONDS)
                    raise
                push_in_fallback = f"{type(e).__name__}: {str(e)[:200]}"
                logger.error("render run_id=%s: the render with %s failed (%s) — FALLBACK: rendering ONCE more "
                             "WITHOUT them (card 0 still, no sound effect; the run froze them, this video will not "
                             "move; %.0fs of ffmpeg budget left)", run_id, ",".join(effects_on), push_in_fallback,
                             left)
                for key in ("push_in", "entrance", "sfx", "walker"):
                    opening.pop(key, None)
                render_args.pop("effects", None)
                effects.clear()
                push_in = False
                video_key = fallback_key
                rendered_video = _produce(dict(render_args, ffmpeg_timeout=left), opening, run_id=run_id,
                                          skip=SkipRun)

    # ── register + upload (image first) ───────────────────────────────────────
    produced: Dict[str, Any] = {}
    picture_drew: Optional[bool] = None             # workstream C: did THIS render draw the art on the picture?
    if image_spec is not None:
        if image_reuse:
            logger.info("post image REUSED asset=%s run_id=%s (same inputs)", image_reuse, run_id)
            produced["image_asset_id"] = image_reuse
        else:
            if template:
                from marketing import news_layouts

                # The drawn strings: + ART_LABEL when the picture drew the art (`news_layouts.drawn_strings`).
                image_texts = news_layouts.drawn_strings(image_spec, image.layout)
            metadata = {"onscreen_text": image_texts, "image_role": cards.IMAGE_ROLE_POST,
                        "render_key": image_key, "render_version": RENDER_STAGE_VERSION,
                        "card_version": cards.CARD_RENDER_VERSION, "layout_engine": engine,
                        "width": cards.IMAGE_WIDTH, "height": cards.IMAGE_HEIGHT,
                        "jpeg_quality": image.quality, "template_id": ctx.get("template_id")}
            if template:
                metadata.update({"image_layout": image_spec.layout, "logos": drawn_logos(table)})
                # Workstream C: the art this picture DREW (the server checks it is the accepted art, with its label),
                # None when it drew none; why an offered art was not drawn.
                drew = getattr(image.layout, "art", None)
                picture_drew = drew is not None
                metadata["art_sha256"] = drew.sha256 if drew is not None else None
                if image.art_skipped is not None:
                    metadata["art_skipped"] = image.art_skipped
            asset = _register(api, run_id, ctx, image.data, uploader=uploader, hasher=sha256_hex, skip=SkipRun,
                              kind="card", ext=cards.POST_IMAGE_EXT, metadata=metadata)
            logger.info("post image READY run_id=%s asset=%s bytes=%d quality=%d step=%d strings=%d%s",
                        run_id, asset["id"], len(image.data), image.quality, image.layout.step, len(image_texts),
                        f" layout={image_spec.layout} logos={sum(1 for k, s in drawn_logos(table) if s)}/{len(table)}"
                        if template else "")
            produced["image_asset_id"] = asset["id"]
    if need_video:
        if video_reuse:
            logger.info("render REUSED asset=%s run_id=%s (same inputs)", video_reuse, run_id)
            produced["video_asset_id"] = video_reuse
        else:
            data, duration, shown = rendered_video  # type: ignore[misc]
            onscreen: List[str] = []
            drew_anim = plan.mm_anim is True
            if drew_anim:
                # 2026-12-06: the animated video declares every string the animation drew (`AnimPlan.onscreen`: its
                # stills' strings, the app scene's, the cover's year line and big badge — the server's allow-list)
                onscreen = list(anim_plan.onscreen)
                kinds = list(ANIM_CARD_KINDS)
            elif lesson_drawn is not None:
                # 2026-12-12: the animated lesson declares every string its frames drew (the scene's + the disclaimer)
                onscreen = list(lesson_drawn)
                kinds = ["lesson_anim"]
            else:
                for i in shown:
                    for text in cards.onscreen_strings(specs[i]):
                        if text not in onscreen:
                            onscreen.append(text)
                kinds = [specs[i].kind for i in shown]
            metadata = {"onscreen_text": onscreen, "voice_asset_id": voice_row["id"], "render_key": video_key,
                        "render_version": RENDER_STAGE_VERSION, "card_version": cards.CARD_RENDER_VERSION,
                        "video_version": (video.ANIM_VIDEO_VERSION if drew_anim or lesson_drawn is not None
                                          else video.VIDEO_RENDER_VERSION),
                        "threads": threads,
                        "layout_engine": engine,
                        "cards_shown": len(shown), "template_id": ctx.get("template_id"),
                        # Batch 2: what the run froze, and the cards the video really shows (a feature
                        # card that could not be drawn was left out — read the two side by side), the text
                        # card a data card replaced, and whether card 0 really pushes in (a fallback says why
                        # it does not although the run froze it).
                        "video_features": list(features), "card_kinds": kinds,
                        "data_card_slot": data_slot, "push_in": push_in,
                        # news-v26: the timeline the video DECLARES (each only while its feature is frozen) — the
                        # server fences each against the narration (run_service._check_declared_timeline)
                        **plan.declarations()}
            if cards.VIDEO_FEATURE_ENTRANCE in features:
                # 2026-12-05: how many frames card 0's entrance really drew (0: none — nothing could move, or the
                # fallback), and how many sound effects the bed carries
                metadata["entrance_frames"] = int(effects.get("entrance_frames", 0))
            if cards.VIDEO_FEATURE_SFX in features:
                metadata["sfx_events"] = int(effects.get("sfx_events", 0))
            if cards.VIDEO_FEATURE_WALKER in features:
                # 2026-12-10: how many walker frames the video overlaid (0: none — the animated Money Map, a failure
                # or the fallback)
                metadata["walker_frames"] = int(effects.get("walker_frames", 0))
            if push_in_fallback is not None:
                metadata["push_in_fallback"] = push_in_fallback
                metadata["effects_fallback"] = ",".join(effects_on)
            if per_line:
                metadata["video_layout"] = cards.VIDEO_LAYOUT_PER_LINE
            if template:
                # Workstream C: the art the OPENING card drew (its label is among `onscreen`), None when it drew
                # none; why an offered art was not drawn there.
                metadata["opening_art_sha256"] = opening_art if (opening_art and 0 in shown) else None
                if "opening_art_skipped" in art_report:
                    metadata["opening_art_skipped"] = art_report["opening_art_skipped"]
            asset = _register(api, run_id, ctx, data, uploader=uploader, hasher=sha256_hex, skip=SkipRun,
                              kind="video", ext="mp4", duration_seconds=round(duration, 3), metadata=metadata)
            logger.info("video READY run_id=%s asset=%s duration=%.1fs bytes=%d cards=%d threads=%d "
                        "features=%s kinds=%s push_in=%s%s data_slot=%s end_cta=%r%s series_badge=%r", run_id,
                        asset["id"], duration, len(data), len(shown), threads, ",".join(features) or "none",
                        ",".join(metadata["card_kinds"]), push_in, " (FALLBACK)" if push_in_fallback else "", data_slot,
                        specs[-1].end_cta, " layout=per_line" if per_line else "",
                        # 2026-12-05: the badge the video drew, or "" — frozen but "" means its cards could not all
                        # fit it (the cards' WARNING says why); the server credits it from onscreen_text alone
                        next((sp.series_badge for sp in specs if sp.series_badge), ""))
            if plan.mm_anim is not None:
                # 2026-12-06: one line per animated-Money-Map video — drawn or why not, and how it went
                logger.info("mm_anim video run_id=%s asset=%s narration=%s mm_anim=%s fallback=%s teach=%s stats=%s",
                            run_id, asset["id"], plan.anim_variant, plan.mm_anim, plan.mm_anim_fallback,
                            plan.mm_anim_teach, plan.mm_anim_stats)
            produced["video_asset_id"] = asset["id"]
    if art_image is not None:
        # One line per stage that was offered art: where it was drawn, and why not elsewhere (rules: every
        # degradation is logged; the server's review line reads the declarations, this is the worker's side).
        drawn_on = [name for name, ok in (("picture", picture_drew), ("cover", need_video and opening_art is not None))
                    if ok]
        skipped = {name: why for name, why in (("picture", image.art_skipped if image is not None else None),
                                               ("cover", art_report.get("opening_art_skipped"))) if why}
        logger.info("art run_id=%s sha=%s… drawn_on=%s skipped=%s%s", run_id, art_image.sha256[:12],
                    ",".join(drawn_on) or "none", skipped or "none",
                    " (picture reused: as its earlier render drew it)" if image_reuse else "")
    return produced


def stage_posts(api: Any, run: Dict[str, Any], ctx: Dict[str, Any], *,
                skip: Callable[[str], BaseException]) -> Dict[str, Any]:
    """Phase 4: record the day's posts (`POST /runs/{id}/posts`). The server writes every caption
    from the accepted script and births every media post `pending_review`; the worker names only
    the outlet, its frozen format and the SERVER-VERIFIED media — the video and the post image,
    read back, never from `ctx`."""
    SkipRun = skip
    script = ctx["script"]
    outlets = list(script.get("outlets") or [])
    frozen = frozen_formats(script)
    used = set(outlet_formats(script).values())
    video_id = image_id = None
    if used & {"video", "image"}:
        listing = api.list_assets(run["id"])
        video_id, image_id = listing.get("video_asset_id"), listing.get("image_asset_id")
    specs = post_specs(outlets, video_id, image_id, formats=frozen)
    if not specs:
        logger.warning("run_id=%s: the accepted script carries no outlet the worker posts to (%s) — "
                       "no post recorded", run["id"], outlets)
        return {"posts_recorded": 0}
    try:
        body = api.create_posts(run["id"], specs)
    except Exception as e:
        if getattr(e, "error_code", None) == JUDGE_NOT_ENFORCED:
            # Deterministic for the run: the day's script was not judged in `enforce` mode, so it
            # never becomes a post. An operator must set MARKETING_JUDGE_MODE=enforce.
            logger.error("run_id=%s: the server refused the posts — the script was not judged in "
                         "enforce mode (MARKETING_JUDGE_MODE on the web service): %s", run["id"], e)
            raise SkipRun("judge_not_enforced") from e
        if getattr(e, "error_code", None) == TEMPLATE_REFUSED:
            # Deterministic for the run (drop 2a, contract D13): the day's template post failed the
            # server's re-check, or its content class was switched off — never retried six times.
            logger.error("run_id=%s: the server refused the template posts (its re-check failed or "
                         "MARKETING_CONTENT_CLASSES no longer lists the class — read the web log "
                         "'create_posts TEMPLATE REFUSED' for this run): %s", run["id"], e)
            raise SkipRun("template_refused") from e
        raise
    posts = body.get("posts") or []
    logger.info("posts RECORDED run_id=%s n=%d %s", run["id"], len(posts),
                sorted(f"{p.get('platform')}/{p.get('format')}:{p.get('status')}" for p in posts))
    return {"posts_recorded": len(posts)}
