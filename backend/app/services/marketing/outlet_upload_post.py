"""
Upload-Post adapters for the marketing publisher (design doc §12.10, Stage 2; rules/marketing.md §1-§2).

ONE middleman API (`app/integrations/upload_post.py`) publishes to six outlets — TikTok, YouTube and
Instagram get the day's verified MP4 (by its public URL; Upload-Post fetches it), Facebook, LinkedIn
and Threads get text (or the day's picture, or — Batch 3 — the day's video as a second post; both
below). One adapter instance per platform, one Upload-Post request per post row.

What makes this outlet different (docs.upload-post.com, verified 2026-10-01):

* **An accepted request is not a published post.** Uploads are async: the 200 answer only means
  Upload-Post took the job (`SUBMITTED`; the row stays `queued`). Reconcile polls the job by OUR
  `request_id` — `status` for progress, `history` for the platform's verdict, post URL and post id.
  A per-platform `success: true` can mean merely "Queued"; only a post URL or a platform post id
  makes it `published`. TikTok can silently land a post as an INBOX DRAFT (`fallback_to_inbox`);
  we send `disable_inbox_fallback=true`, and a draft that still appears is reported as a failure the
  owner must finish by hand.
* **Idempotency is real but lasts 24 h.** `request_id` doubles as the `Idempotency-Key`, stored in
  the claim's write-ahead and reused on every resend; a resend is only allowed while the job is
  `not_found` and within 20 h of the first send. Outside that window an unclear post goes to the
  owner, never back to Upload-Post.
* **Owner-action failures are refusals with an alert**: an expired key (401), a plan that does not
  include the platform (403 — TikTok on Free), the monthly quota (429 with `usage`), a platform not
  connected to the profile (400 `invalid_platforms`), a social account that needs reconnecting
  (`account_reauth_required` / `account_checkpoint_required`).
* **Delete** exists for Facebook, YouTube and LinkedIn only; for Instagram, TikTok and Threads
  Telegram tells the owner to remove the post by hand.
* **One key per post.** `request_id` (= the Idempotency-Key) is minted once, at the first send,
  and reused by every later attempt while the post can still go out (20 h) — never overwritten by
  the id Upload-Post answers, which is kept apart (`poll_id`) for the status / history polls. A
  job Upload-Post ACKNOWLEDGED is never "absent": a later `not_found` is an unknown outcome for the
  owner, never a resend.
* **AI disclosure** (rules/marketing.md §1): TikTok `is_aigc`, Instagram `is_ai_generated`, YouTube
  `containsSyntheticMedia`; TikTok also carries "Your brand" (`brand_organic_toggle`) — undisclosed
  self-promotion is For-You-ineligible. Facebook / LinkedIn / Threads text has no API-level AI flag;
  until news-v25 the caption's disclaimer was the disclosure — since news-v26 (owner 2026-11-28) it is the one
  sentence and the date, so their text and picture posts, and the LinkedIn and Threads videos, carry no AI line at
  all (a Facebook Reel carries `facebook_is_ai_generated`, Batch 3).
* **The cover is the opening card** (review round 2): every video pins TikTok's `cover_timestamp` and
  Instagram's `thumb_offset` to VIDEO_COVER_MS, inside the first card (the owner's 2026-10-09
  "Role-only video" decision: no video frame names a person, so the pin keeps the designed opening
  card, not a name guard). YouTube Shorts take no reliable pin.

* **The App Store first comment** (owner decision 6, 2026-10-15): a post `create_posts` stamped with
  `metadata.first_comment` (the code-owned store line — `post_copy.store_line`: "Download Caydex on the
  App Store." live since news-v26, "Search Caydex on the App Store." during a pre-order — only on a
  platform in MARKETING_FIRST_COMMENT_PLATFORMS while the run's store state was live or preorder) sends it as
  `<platform>_first_comment` on whichever route it takes (video, photo, text). Upload-Post: the first
  comment "never fails the publish" — what goes wrong comes back as an answer `warnings` entry, and a
  posted one as `first_comment_posted: true`. Both are kept on the post under
  `metadata.publish.upload_post` (`warnings`: scrubbed, at most 5 × 200 characters, logged at WARNING)
  through the publisher's fenced merge. Only the code-owned text is ever sent (`FIRST_COMMENT_TEXTS`).

Free-tier verification: each successful submit records Upload-Post's account usage before and after
(`metadata.publish.upload_post.usage_before/after`), which answers the one undocumented quota
question — whether one upload costs one credit per platform.

IMAGE posts (drop 1, contract C9) on Facebook, LinkedIn and Threads (`PHOTO_PLATFORMS`): the same
caption plus the run's post image, through POST /upload_photos with the picture's PUBLIC URL (Upload-Post
fetches it, as it does a video) and its alt text (`<platform>_alt_text`: the title and whole
paragraphs). Before the request the picture is downloaded from that URL and checked against the asset
row (byte cap, sha256), so Upload-Post can only fetch the picture the owner reviewed; a picture that is
not it is REFUSED, a download that failed is NOT_SENT. Everything else — the Idempotency-Key, the 20 h
resend window, SUBMITTED → poll — is the video/text path's. No AI flag: Upload-Post forwards one only
to Instagram, TikTok, YouTube and X; until news-v25 the caption's disclaimer was the disclosure (since news-v26,
owner 2026-11-28, it is the one sentence and the date, with no AI line). TikTok photo posts are
out of scope (TikTok stays video); YouTube is not a photo platform; Instagram stays Reels.

VIDEO posts on Facebook, LinkedIn and Threads (Batch 3, 2026-10-20; owner decision 2, 2026-10-15): a run may give
those platforms a SECOND post, the day's narrated video beside their picture/text post
(`schemas.EXTRA_POST_FORMATS_BY_PLATFORM`; `create_posts` records it, frozen per run from
MARKETING_VIDEO_EXTRA_PLATFORMS). The route follows the POST's format, not the platform: a `video` post goes to
POST /upload with the verified MP4, like TikTok's. Its caption is never sent as `title` (Upload-Post would make it
a Reel's 255-character title, or LinkedIn's media title cut at 400): Facebook gets a Reel (`facebook_media_type`
REELS, the caption as `facebook_description`, `facebook_is_ai_generated`), LinkedIn the caption as the commentary
above the video (`linkedin_description`, `visibility` PUBLIC), Threads its one text (`threads_title`, at most
THREADS_VIDEO_CAPTION_MAX_BYTES UTF-8 bytes: the video route has no "one post, never a split" field, so a longer
caption is refused before the claim). None takes a cover pin (a Reel's cover cannot be pinned), and LinkedIn and
Threads have no AI field: until news-v25 the caption's narrated-video disclaimer was the disclosure (since
news-v26 the one sentence and the date, with no AI line — owner 2026-11-28). The text and photo routes
are unchanged. A synchronous answer's post id is also read from `video_reel_id` / `video_urn`, so a Reel or a
LinkedIn video answered at once can still be retracted.

Instagram TRIAL REELS (Batch 3): MARKETING_INSTAGRAM_TRIAL_MODE is read at SEND time, in `prepare` (distribution,
not content, like the page ids), and maps to Upload-Post's `share_mode` (`schemas.INSTAGRAM_TRIAL_MODES`). A Trial
Reel drops `share_to_feed` (regular Reels only) and records its mode as `metadata.publish.upload_post.share_mode`;
"off" (the default, and what an unknown value reads as) sends exactly a regular Reel's fields.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Union

from app.config import settings
from app.integrations import upload_post
from app.schemas.marketing import (
    FIRST_COMMENT_PLATFORMS,
    INSTAGRAM_TRIAL_MODES,
    INSTAGRAM_TRIAL_OFF,
    POST_METADATA_FIRST_COMMENT,
    THREADS_VIDEO_CAPTION_MAX_BYTES,
    recordable_formats,
)
from app.services.marketing import outlet_base
from app.services.marketing.post_copy import DOWNLOAD_LINE, FORBIDDEN_CHARS, SEARCH_LINE
from app.services.marketing.outlet_base import (
    ABSENT,
    AMBIGUOUS,
    AUTH_BACKOFF_SECONDS,
    FAILED,
    FOUND,
    GAVE_UP,
    MANUAL,
    NOT_SENT,
    PENDING,
    PUBLISHED,
    REFUSED,
    RETRACTED,
    RETRY,
    SUBMITTED,
    UNKNOWN,
    Adapter,
    MarketingPublishRefused,
    MediaProblem,
    Outcome,
    Prepared,
    ReconcileResult,
    RetractResult,
    image_of,
    scrub,
    text_sha256,
)

logger = logging.getLogger(__name__)

PLATFORMS = ("tiktok", "youtube", "instagram", "facebook", "linkedin", "threads")
VIDEO_PLATFORMS = frozenset({"tiktok", "youtube", "instagram"})
#: The platforms that take an IMAGE post here (POST /upload_photos).
PHOTO_PLATFORMS = frozenset({"facebook", "linkedin", "threads"})
#: The photo alt-text fields' cap (the upload-photo page: `instagram_alt_text` / `x_alt_text` ≤ 1,000;
#: the same is kept for the rest).
PHOTO_ALT_MAX = 1000
#: Upload-Post's unpublish works for these (not Instagram, TikTok or Threads).
DELETE_PLATFORMS = frozenset({"facebook", "youtube", "linkedin"})
#: A resend reuses the Idempotency-Key, which Upload-Post honours for 24 h — stay well inside it.
RESEND_WINDOW = timedelta(hours=20)
#: Hard limits on the caption (post_copy enforces the same; re-checked at publish time).
CAPTION_LIMITS: Dict[str, int] = {"tiktok": 2200, "instagram": 2200, "youtube": 5000,
                                  "facebook": 5000, "linkedin": 3000, "threads": 500}
YOUTUBE_TITLE_MAX = 100
#: YouTube "Education".
YOUTUBE_CATEGORY_ID = "27"
#: The video's COVER frame, pinned to the OPENING card for every video (template and lesson; review
#: round 2). Since the owner's 2026-10-09 "Role-only video" decision no video frame names a person
#: (narration and cards say the role; `news_templates` refuses a name anywhere in the video), and the
#: pin stays for every video so the cover is the designed opening card. The worker's timeline (`marketing/video.timeline`) opens on card 0 at
#: t = 0 and keeps it at least MIN_SEGMENT_SECONDS (1.2 s) — a template's opening card over the
#: name-free hook alone, a lesson's first content card over the hook — and the first crossfade starts
#: only at card 1's boundary, so 500 ms is inside the opening card, past the very first frame
#: (tests/test_marketing_video.py pins the timeline side). TikTok takes `cover_timestamp` (integer ms;
#: Upload-Post's default is 1000), Instagram `thumb_offset` (ms, a string). YouTube has no reliable pin:
#: a custom thumbnail needs a verified channel and Shorts ignore it — the Short picks its own frame.
VIDEO_COVER_MS = 500
_IN_FLIGHT = frozenset({"pending", "queued", "processing", "in_progress"})
#: Per-platform error codes that mean the OWNER must reconnect the social account in Upload-Post.
_REAUTH_CODES = frozenset({"account_reauth_required", "account_checkpoint_required", "tiktok_reconnect_required"})
#: A daily per-account cap without a reset time: try again in an hour (the post expires otherwise).
DAILY_CAP_BACKOFF = timedelta(hours=1)
#: The quota reads around an upload (`_usage`) are measurements taken while the send waits — and the
#: /go early window opens only once the send returns (`publisher_service.record_outcome`), with the
#: post already live — so each read is cut off after this long (one attempt, 30 s read timeout, before).
USAGE_READ_TIMEOUT_SECONDS = 2.0


def _failure_text(platform: str, item: Dict[str, Any]) -> str:
    """A per-platform failure in owner terms — a reconnect request when that is what it is."""
    code = str(item.get("error_code") or "").lower()
    reason = item.get("error_message") or item.get("error") or item.get("message") or "the platform refused it"
    if code in _REAUTH_CODES or item.get("reauth_required") is True:
        return f"{platform}: reconnect the account in Upload-Post ({code or 'reauth required'}) — {reason}"
    if code == "account_restricted":
        return f"{platform}: the account is restricted by the platform for now — {reason}"
    return f"{platform}: {reason}"


def _meta(post: Dict[str, Any]) -> Dict[str, Any]:
    return post["metadata"] if isinstance(post.get("metadata"), dict) else {}


def _up_meta(post: Dict[str, Any]) -> Dict[str, Any]:
    pub = _meta(post).get("publish")
    up = pub.get("upload_post") if isinstance(pub, dict) else None
    return up if isinstance(up, dict) else {}


def _parse(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _first_id(value: Any) -> Optional[str]:
    """`platform_post_id` is a string, an array or null."""
    if isinstance(value, list):
        value = next((v for v in value if v), None)
    return str(value) if value not in (None, "") else None


#: The texts an automatic first comment may say (owner decision 6, 2026-10-15): code-owned and pinned by
#: tests/test_marketing_post_copy.py — nothing scans a comment at runtime, so the outlet sends only these. Every store
#: line `create_posts` can stamp (`post_copy.STORE_LINES`: DOWNLOAD_LINE live — news-v26, owner 2026-12-03 "change the
#: YouTube description and first comment too" — and SEARCH_LINE during a pre-order), and SEARCH_LINE whatever
#: STORE_LINES says: every post created before news-v26 on a live day carries it, and that comment still SENDS after
#: the deploy (it is still true — the app is found by that search — and dropping it would quietly lose the comment).
FIRST_COMMENT_TEXTS = frozenset({DOWNLOAD_LINE, SEARCH_LINE})


def first_comment_of(platform: str, post: Dict[str, Any]) -> Optional[str]:
    """The post's automatic first comment — `metadata.first_comment`, stamped by `create_posts` only on a
    platform listed in MARKETING_FIRST_COMMENT_PLATFORMS while the run's store state was live or
    preorder — or None. A stamp that is not exactly one of FIRST_COMMENT_TEXTS, or on a platform outside
    FIRST_COMMENT_PLATFORMS (a hand-edited row), is logged at ERROR and sends NO comment: the publish
    goes ahead without it — a first comment never decides a post (Upload-Post: it "never fails the
    publish")."""
    text = _meta(post).get(POST_METADATA_FIRST_COMMENT)
    if text is None:
        return None
    if platform not in FIRST_COMMENT_PLATFORMS or not isinstance(text, str) or text not in FIRST_COMMENT_TEXTS:
        logger.error("marketing upload-post: post_id=%s (%s) carries a first comment that is not a code-owned "
                     "store line, or on a platform that takes none — sent WITHOUT a comment",
                     post.get("id"), platform)
        return None
    return text


def parse_instagram_trial_mode(raw: Any) -> Optional[str]:
    """Upload-Post's `share_mode` for a MARKETING_INSTAGRAM_TRIAL_MODE value (Batch 3, D14) — the
    INSTAGRAM_TRIAL_MODES value of a known mode — or None: "off", blank, and anything that is not a known mode
    (a regular Reel, today's fields — the fail-closed side). The config validator already normalised the
    setting; this re-check covers a value put on the live settings object past it, logged at ERROR. Never
    raises; memoised on the raw string, so a bad live value logs once, not on every Instagram post."""
    if not isinstance(raw, str):
        logger.error("marketing upload-post: MARKETING_INSTAGRAM_TRIAL_MODE is not a string (%s) — off (a regular "
                     "Reel)", type(raw).__name__)
        return None
    return _parse_instagram_trial_mode_text(raw)


@functools.lru_cache(maxsize=16)
def _parse_instagram_trial_mode_text(raw: str) -> Optional[str]:
    """`parse_instagram_trial_mode` for a string: cached, so its logging happens once per distinct value."""
    mode = raw.strip().lower()
    if not mode or mode == INSTAGRAM_TRIAL_OFF:
        return None
    if mode in INSTAGRAM_TRIAL_MODES:
        return INSTAGRAM_TRIAL_MODES[mode]
    logger.error("marketing upload-post: MARKETING_INSTAGRAM_TRIAL_MODE %r is not a known mode — off (a regular "
                 "Reel); the modes are %s", mode[:24], ",".join((INSTAGRAM_TRIAL_OFF, *INSTAGRAM_TRIAL_MODES)))
    return None


def instagram_share_mode() -> Optional[str]:
    """The Instagram `share_mode` NOW (None = a regular Reel): MARKETING_INSTAGRAM_TRIAL_MODE read from the
    settings object at CALL time — at send time, in `prepare` — and parsed by `parse_instagram_trial_mode`."""
    return parse_instagram_trial_mode(settings.MARKETING_INSTAGRAM_TRIAL_MODE)


def platform_fields(platform: str, post: Dict[str, Any]) -> Dict[str, Any]:
    """The per-platform form fields of one request (pinned by tests): `_own_fields`, plus — when the post
    carries its automatic first comment (`first_comment_of`) — `<platform>_first_comment` with that text
    (Upload-Post: it overrides a generic `first_comment` for its platform; the video, photo and text
    routes all take it). Every format carries it: a video, a picture or a text post."""
    fields = _own_fields(platform, post)
    comment = first_comment_of(platform, post)
    return {**fields, f"{platform}_first_comment": comment} if comment is not None else fields


def _own_fields(platform: str, post: Dict[str, Any]) -> Dict[str, Any]:
    """The platform's own form fields — the post's FORMAT picks them, not only its platform (Batch 3: a
    Facebook / LinkedIn / Threads post may be a video). A VIDEO post's cover is pinned to its opening card
    where Upload-Post can (VIDEO_COVER_MS: TikTok, Instagram); no other format carries it. No video post on
    Facebook, LinkedIn or Threads is ever given the caption as `title`: it goes in that platform's description
    / commentary / text field. Reads the page ids and the Instagram trial mode from the settings at call time;
    otherwise pure."""
    caption = str(post.get("caption") or "")
    video = post.get("format") == "video"
    if platform == "tiktok":
        fields = {"title": caption, "tiktok_title": caption, "privacy_level": "PUBLIC_TO_EVERYONE",
                  "post_mode": "DIRECT_POST", "disable_inbox_fallback": True, "brand_organic_toggle": True,
                  "is_aigc": True}
        return {**fields, "cover_timestamp": VIDEO_COVER_MS} if video else fields
    if platform == "instagram":
        # Batch 3 (D14): a Trial Reel sends `share_mode` IN PLACE of `share_to_feed` (regular Reels only);
        # off keeps today's dict, key order included.
        share_mode = instagram_share_mode()
        reel = {"share_to_feed": True} if share_mode is None else {"share_mode": share_mode}
        fields = {"title": caption, "instagram_title": caption, "media_type": "REELS", **reel,
                  "is_ai_generated": True}
        return {**fields, "thumb_offset": str(VIDEO_COVER_MS)} if video else fields
    if platform == "youtube":
        # No cover pin (VIDEO_COVER_MS): custom thumbnails need a verified channel; Shorts ignore them.
        title = str(post.get("title") or "")
        return {"title": title, "youtube_title": title, "youtube_description": caption,
                "privacyStatus": "public", "containsSyntheticMedia": True, "categoryId": YOUTUBE_CATEGORY_ID,
                "selfDeclaredMadeForKids": False}
    if platform == "facebook":
        page = {"facebook_page_id": (settings.MARKETING_UPLOAD_POST_FACEBOOK_PAGE_ID or "").strip()}
        if video:
            # A Reel (Batch 3): the caption as its description — `title` / `facebook_title` would become the
            # Reel's title (255 characters) — and Facebook's own AI label (`is_ai_generated` does not reach it).
            return {**page, "facebook_media_type": "REELS", "facebook_description": caption,
                    "facebook_is_ai_generated": True}
        return page
    if platform == "linkedin":
        page = {"target_linkedin_page_id": (settings.MARKETING_UPLOAD_POST_LINKEDIN_PAGE_ID or "").strip()}
        if video:
            # The caption is the commentary shown above the video (Batch 3) — never `title` / `linkedin_title`,
            # the video's media title (cut at 400). `visibility` is sent: the API spec marks it required.
            return {**page, "linkedin_description": caption, "visibility": "PUBLIC"}
        return page
    if platform == "threads":
        if video:
            # Its one text (Batch 3). The video route documents no `threads_long_text_as_post`: `prepare`
            # refuses a caption over THREADS_VIDEO_CAPTION_MAX_BYTES instead, so it is never split.
            return {"threads_title": caption}
        # One post, never an auto-split thread (Upload-Post splits over 500 BYTES by default).
        return {"threads_long_text_as_post": True}
    return {}


def photo_fields(platform: str, post: Dict[str, Any], alt: str) -> Dict[str, Any]:
    """The per-platform form fields of one IMAGE post (pinned by tests): the text post's own
    (the Facebook / LinkedIn page id; Threads' no-split flag, harmless if the photo route ignores it;
    the automatic `<platform>_first_comment` when the post carries one — `platform_fields`) plus the
    picture's alt text as `<platform>_alt_text`."""
    return {**platform_fields(platform, post), f"{platform}_alt_text": alt}


class UploadPostAdapter(Adapter):
    resend_safe = True
    #: Polls of a submitted job (seconds after the send): TikTok shows its post id after ~3 min,
    #: a YouTube Short can take longer to process. After the last one the owner decides.
    reconcile_schedule = (600, 1200, 1800, 3600, 7200, 14400, 28800)

    def __init__(self, platform: str) -> None:
        self.platform = platform
        self.retractable = platform in DELETE_PLATFORMS
        #: A PRIMARY video platform (TikTok, YouTube, Instagram). Whether one post is a video is its format's
        #: call since Batch 3 (`prepare`): Facebook, LinkedIn and Threads may post a video as a second post.
        self.video = platform in VIDEO_PLATFORMS

    def configured(self) -> bool:
        if not upload_post.configured():
            return False
        if self.platform == "facebook":
            return bool((settings.MARKETING_UPLOAD_POST_FACEBOOK_PAGE_ID or "").strip())
        if self.platform == "linkedin":
            # Without the organization page id LinkedIn would post to the member's PERSONAL profile.
            return bool((settings.MARKETING_UPLOAD_POST_LINKEDIN_PAGE_ID or "").strip())
        return True

    def configured_for_retract(self) -> bool:
        return upload_post.configured()

    def prepare(self, post: Dict[str, Any]) -> Prepared:
        platform = self.platform
        # Every format the server records for the platform — its primary ones, then (Batch 3) its EXTRA video
        # — minus a picture where this outlet has no photo route.
        expected = tuple(f for f in recordable_formats(platform)
                         if f != "image" or platform in PHOTO_PLATFORMS)
        fmt = post.get("format")
        if fmt not in expected:
            raise MarketingPublishRefused(f"{platform}: format {fmt!r} is not published here "
                                          f"(expected {'/'.join(expected) or 'none'})")
        video = fmt == "video"
        caption = post.get("caption") if isinstance(post.get("caption"), str) else ""
        if not caption.strip():
            raise MarketingPublishRefused(f"{platform}: the post has no caption")
        if len(caption) > CAPTION_LIMITS[platform]:
            raise MarketingPublishRefused(f"{platform}: {len(caption)} characters > {CAPTION_LIMITS[platform]}")
        # Counted without ever raising (a lone surrogate counts its 3 bytes; the client refuses it later).
        n_bytes = len(caption.encode("utf-8", "surrogatepass")) if video and platform == "threads" else 0
        if n_bytes > THREADS_VIDEO_CAPTION_MAX_BYTES:
            # Belt and braces behind the freeze (which never keeps such a caption): the video route has no
            # "one post" field, so a longer text could be split into a thread.
            raise MarketingPublishRefused(f"threads: the video caption is {n_bytes} UTF-8 bytes > "
                                          f"{THREADS_VIDEO_CAPTION_MAX_BYTES} (the video route cannot keep a longer "
                                          "text in one post)")
        asset_ids = [str(a) for a in (post.get("asset_ids") or []) if a]
        image = None
        if video:
            if len(asset_ids) != 1:
                raise MarketingPublishRefused(f"{platform}: a video post needs exactly one video asset, "
                                              f"it has {len(asset_ids)}")
        elif fmt == "image":
            image = image_of(post)
            if image is None:
                raise MarketingPublishRefused(f"{platform}: the image post's picture was not resolved",
                                              category="media")
            if asset_ids != [image.asset_id]:
                raise MarketingPublishRefused(f"{platform}: an image post carries exactly its one picture",
                                              category="media")
        elif asset_ids:
            raise MarketingPublishRefused(f"{platform}: a text post may not carry media")
        if platform == "youtube":
            title = post.get("title") if isinstance(post.get("title"), str) else ""
            if (not title.strip() or len(title) > YOUTUBE_TITLE_MAX
                    or any(c in title for c in FORBIDDEN_CHARS["youtube_title"])):
                raise MarketingPublishRefused("youtube: the title is missing, over 100 characters or has < > / a line break")
            if any(c in caption for c in FORBIDDEN_CHARS["youtube_description"]):
                # The YouTube API refuses < and > in a description (post_copy blocks them upstream).
                raise MarketingPublishRefused("youtube: the description contains < or >")
        stored = _up_meta(post)
        sha = text_sha256(caption)
        first = _parse(stored.get("first_sent_at"))
        if stored.get("request_id") and first is not None and datetime.now(timezone.utc) - first < RESEND_WINDOW:
            # ONE key for the post's whole life: a resend from reconcile, or a new claim after a
            # not-sent attempt, reuses the request id = the Idempotency-Key the first send carried.
            request_id = str(stored["request_id"])
            first_sent_at = stored.get("first_sent_at")
        else:
            try:
                attempt = int(post.get("attempts") or 0) + 1
            except (TypeError, ValueError):
                raise MarketingPublishRefused(f"{platform}: unreadable attempt count") from None
            request_id = f"{post.get('idempotency_key')}:a{attempt}"
            first_sent_at = datetime.now(timezone.utc).isoformat()
        kind = "video" if video else "photo" if image is not None else "text"
        payload = {"kind": kind, "request_id": request_id,
                   "external_id": str(post.get("id") or ""), "text": caption,
                   "asset_id": asset_ids[0] if video or image is not None else None,
                   "image": image.meta() if image is not None else None,
                   "fields": (photo_fields(platform, post, image.alt(PHOTO_ALT_MAX)) if image is not None
                              else platform_fields(platform, post))}
        up_meta = {**stored, "request_id": request_id, "first_sent_at": first_sent_at}
        if image is not None:
            up_meta["image"] = image.meta()
        # The Trial Reel mode THIS request asks for (Batch 3), recorded only when on — never one carried over
        # from an earlier attempt sent under another setting.
        share_mode = payload["fields"].get("share_mode")
        up_meta.pop("share_mode", None)
        if share_mode is not None:
            up_meta["share_mode"] = share_mode
        return Prepared(
            payload=payload, text_sha256=sha, reserve_micros=0,
            publish_meta={"upload_post": up_meta},
            summary=(f"{platform} via upload-post kind={payload['kind']} request_id={request_id} "
                     + (f"image={image.asset_id} bytes={image.size} " if image is not None else "")
                     + ("first_comment=1 " if f"{platform}_first_comment" in payload["fields"] else "")
                     + (f"share_mode={share_mode} " if share_mode is not None else "")
                     + f"chars={len(caption)} sha256={sha[:12]}"),
        )

    async def _photo_url(self, image: Dict[str, Any]) -> Union[str, Outcome]:
        """The picture's public URL — once a download of it matched the asset row (byte cap, sha256),
        so Upload-Post can only fetch the picture the owner reviewed — or the Outcome that ends this
        attempt (nothing was sent to Upload-Post)."""
        fetched = await outlet_base.fetch_post_image(str(image["url"]), size=image["size"],
                                                     sha256=str(image["sha256"]))
        if isinstance(fetched, MediaProblem):
            error = scrub(f"{self.platform}: {fetched.error}")
            if fetched.definite:
                return Outcome(REFUSED, "media", error=error, alert="failed")
            return Outcome(NOT_SENT, "media", error=error)
        return str(image["url"])

    async def _video_url(self, asset_id: str) -> Optional[str]:
        """The verified MP4's public URL, or None when the asset is not a READY video of the ledger."""
        from app.services.marketing.run_service import get_marketing_run_service
        svc = get_marketing_run_service()
        asset = await svc.get_asset(asset_id)
        if not asset or asset.get("status") != "ready" or asset.get("kind") != "video" or not asset.get("storage_path"):
            return None
        return svc.public_url(str(asset["storage_path"]))

    async def _usage(self) -> Optional[Dict[str, Any]]:
        try:
            return await asyncio.wait_for(upload_post.get_usage(), USAGE_READ_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            logger.info("marketing upload-post: usage not read (no answer within %.1f s)", USAGE_READ_TIMEOUT_SECONDS)
            return None
        except Exception as e:   # best effort — a measurement, never a reason to fail a post
            logger.info("marketing upload-post: usage not read (%s: %s)", type(e).__name__, scrub(e))
            return None

    async def send(self, post: Dict[str, Any], prepared: Prepared) -> Outcome:
        platform, payload = self.platform, prepared.payload
        base_meta = dict(prepared.publish_meta["upload_post"])
        video_url: Optional[str] = None
        photo_url: Optional[str] = None
        if payload["kind"] == "video":
            try:
                video_url = await self._video_url(str(payload["asset_id"]))
            except Exception as e:   # our ledger, before anything was sent
                return Outcome(NOT_SENT, "transport", error=scrub(f"video asset lookup failed: {e}"))
            if not video_url:
                return Outcome(REFUSED, "asset", error=f"{platform}: the video asset is not a ready video",
                               alert="failed")
        elif payload["kind"] == "photo":
            checked = await self._photo_url(payload["image"])
            if isinstance(checked, Outcome):
                return checked
            photo_url = checked
        usage_before = await self._usage()
        try:
            if payload["kind"] == "video":
                res = await upload_post.upload_video(platform=platform, video_url=str(video_url),
                                                     fields=payload["fields"], request_id=payload["request_id"],
                                                     external_id=payload["external_id"])
            elif payload["kind"] == "photo":
                res = await upload_post.upload_photos(platform=platform, photo_urls=[str(photo_url)],
                                                      caption=payload["text"], fields=payload["fields"],
                                                      request_id=payload["request_id"],
                                                      external_id=payload["external_id"])
            else:
                res = await upload_post.upload_text(platform=platform, text=payload["text"],
                                                    fields=payload["fields"], request_id=payload["request_id"],
                                                    external_id=payload["external_id"])
        except upload_post.UploadPostNotSentError as e:
            return Outcome(NOT_SENT, "transport", error=scrub(e))
        except upload_post.UploadPostRateLimitError as e:
            retry_at = getattr(e, "retry_at", None) or datetime.now(timezone.utc) + DAILY_CAP_BACKOFF
            return Outcome(NOT_SENT, "rate_limited", error=scrub(e), retry_at=retry_at)
        except (upload_post.UploadPostAuthError, upload_post.UploadPostNotConfiguredError) as e:
            return Outcome(NOT_SENT, "auth", error=scrub(e),
                           retry_at=datetime.now(timezone.utc) + timedelta(seconds=AUTH_BACKOFF_SECONDS), alert="auth")
        except upload_post.UploadPostReauthError as e:
            return Outcome(REFUSED, "reauth", alert="failed",
                           error=scrub(f"reconnect {platform} in Upload-Post: {e}"))
        except upload_post.UploadPostPlanError as e:
            return Outcome(REFUSED, "plan", alert="failed",
                           error=scrub(f"the Upload-Post plan does not include {platform}: {e}"))
        except upload_post.UploadPostQuotaError as e:
            return Outcome(REFUSED, "quota", alert="failed", error=scrub(f"Upload-Post monthly quota reached: {e}"))
        except upload_post.UploadPostNotConnectedError as e:
            return Outcome(REFUSED, "not_connected", alert="failed",
                           error=scrub(f"{platform} is not connected to the Upload-Post profile: {e}"))
        except upload_post.UploadPostRefusedError as e:
            return Outcome(REFUSED, "invalid", error=scrub(e), alert="failed")
        except upload_post.UploadPostException as e:
            return Outcome(AMBIGUOUS, "server", error=scrub(e), publish_meta={"upload_post": base_meta})
        usage_after = await self._usage()
        meta = {**base_meta, "usage_before": usage_before, "usage_after": usage_after,
                "submitted_at": datetime.now(timezone.utc).isoformat()}
        self._keep_notes(post, payload, res, meta)
        if res.get("request_id") and str(res["request_id"]) != payload["request_id"]:
            # Upload-Post's own id for the job, used ONLY to poll it; `request_id` (our
            # Idempotency-Key) is never overwritten.
            meta["poll_id"] = str(res["request_id"])
        mode = res.get("mode")
        if mode in ("async", "scheduled"):
            if mode == "scheduled":
                meta["job_id"] = res.get("job_id")
            return Outcome(SUBMITTED, publish_meta={"upload_post": meta})
        result = (res.get("results") or {}).get(platform) if isinstance(res.get("results"), dict) else None
        if not isinstance(result, dict):
            return Outcome(SUBMITTED, publish_meta={"upload_post": meta})
        url = result.get("url") or result.get("post_url")
        # Batch 3 (D13): a Facebook Reel / LinkedIn video answered at once may name its id only as
        # `video_reel_id` / `video_urn` — read after the usual keys, so it can still be retracted.
        pid = _first_id(result.get("post_id") or result.get("platform_post_id") or result.get("video_id")
                        or result.get("video_reel_id") or result.get("video_urn"))
        if result.get("skipped"):
            return Outcome(REFUSED, "not_connected", alert="failed", publish_meta={"upload_post": meta},
                           error=f"{platform} is not connected to the Upload-Post profile (skipped)")
        if result.get("success") is True and (url or pid):
            return Outcome(PUBLISHED, external_id=pid or str(url), external_url=str(url) if url else None,
                           published_at=datetime.now(timezone.utc).isoformat(), publish_meta={"upload_post": meta})
        if result.get("success") is False:
            return Outcome(REFUSED, "platform", alert="failed", publish_meta={"upload_post": meta},
                           error=scrub(_failure_text(platform, result)))
        return Outcome(SUBMITTED, publish_meta={"upload_post": meta})

    def _keep_notes(self, post: Dict[str, Any], payload: Dict[str, Any], res: Dict[str, Any],
                    meta: Dict[str, Any]) -> None:
        """What the upload answer said beside its outcome (2026-10-15), into `meta` — the post's
        `metadata.publish.upload_post`, written through the publisher's fenced merge with the outcome:
        Upload-Post's `warnings` (an ignored field; a first comment it skipped or could not post — "the
        first comment never fails the publish"), already scrubbed and capped by the client, logged at
        WARNING; and `first_comment_posted`, when the answer says. A note from an earlier attempt is
        never carried over. Neither changes the outcome — not even by failing here: the upload already
        went out, so a raise would read as an unknown outcome (logged instead)."""
        platform = self.platform
        meta.pop("warnings", None)
        meta.pop("first_comment_posted", None)
        try:
            raw = res.get("warnings")
            warnings = ([w for w in raw if isinstance(w, str)][:upload_post.MAX_WARNINGS]
                        if isinstance(raw, list) else [])
            if warnings:
                meta["warnings"] = warnings
                logger.warning("marketing upload-post: %s answered with %d warning(s) post_id=%s request_id=%s — %s",
                               platform, len(warnings), post.get("id"), payload.get("request_id"),
                               " | ".join(warnings))
            posted = res.get("first_comment_posted")
            if isinstance(posted, bool):
                meta["first_comment_posted"] = posted
            fields = payload.get("fields")
            if isinstance(fields, dict) and f"{platform}_first_comment" in fields:
                (logger.warning if posted is False else logger.info)(
                    "marketing upload-post: %s first comment requested post_id=%s request_id=%s posted=%s",
                    platform, post.get("id"), payload.get("request_id"),
                    posted if isinstance(posted, bool) else "not reported")
        except Exception as e:  # noqa: BLE001 — a note never costs the outcome of a sent upload
            logger.warning("marketing upload-post: could not keep the answer's notes post_id=%s (%s: %s)",
                           post.get("id") if isinstance(post, dict) else None, type(e).__name__, scrub(e))

    async def reconcile(self, post: Dict[str, Any]) -> ReconcileResult:
        platform = self.platform
        stored = _up_meta(post)
        request_id = stored.get("poll_id") or stored.get("request_id")
        if not request_id:
            return ReconcileResult(UNKNOWN, error=f"{platform}: no Upload-Post request id recorded")
        try:
            status = await upload_post.get_status(str(request_id))
        except upload_post.UploadPostException as e:
            return ReconcileResult(UNKNOWN, error=scrub(e))
        top = str(status.get("status") or "")
        if top == "not_found":
            if stored.get("submitted_at") or stored.get("job_id"):
                # Upload-Post ACKNOWLEDGED this job: "not found" now is not proof nothing was posted.
                return ReconcileResult(UNKNOWN, error=f"{platform}: Upload-Post acknowledged job {request_id} "
                                                      "but now reports it not found — it will not be resent")
            first = _parse(stored.get("first_sent_at"))
            inside = first is not None and datetime.now(timezone.utc) - first < RESEND_WINDOW
            if inside:
                return ReconcileResult(ABSENT, resend_safe=True)
            return ReconcileResult(UNKNOWN, error=f"{platform}: Upload-Post has no job {request_id}, and the "
                                                  "idempotency window has passed — it will not be resent")
        try:
            history = await upload_post.get_history(str(request_id))
        except upload_post.UploadPostException as e:
            if top in _IN_FLIGHT:
                return ReconcileResult(PENDING, error=scrub(e))
            return ReconcileResult(UNKNOWN, error=scrub(e))
        # The client keeps only rows that NAME our request id; re-checked here (defence in depth: a
        # row of another post on this platform would carry an id a retract could unpublish).
        def ours(rows: Any) -> List[Dict[str, Any]]:
            return [h for h in rows or [] if isinstance(h, dict)
                    and str(h.get("platform") or "").lower() == platform and h.get("request_id") == request_id]

        mine = ours(history.get("history"))
        for item in mine:
            url = item.get("post_url")
            pid = _first_id(item.get("platform_post_id"))
            if item.get("fallback_to_inbox"):
                return ReconcileResult(FAILED, error=f"{platform}: it landed as an INBOX DRAFT, not a public post "
                                                     "— publish it by hand in the TikTok app")
            if item.get("success") is True and (url or pid):
                when = _parse(item.get("upload_timestamp"))
                return ReconcileResult(FOUND, external_id=pid or str(url), external_url=str(url) if url else None,
                                       published_at=when.isoformat() if when else None,
                                       publish_meta={"upload_post": {**stored, "platform_post_id": pid}})
        statuses = [r for r in status.get("results") or []
                    if isinstance(r, dict) and str(r.get("platform") or "").lower() == platform]
        if any(str(r.get("status") or "").lower() in ("retryable", "queued", "processing") for r in statuses):
            return ReconcileResult(PENDING, error=f"{platform}: still processing at Upload-Post")
        definitive = [r for r in statuses if str(r.get("status") or "").lower() == "failed"]
        in_progress = ours(history.get("in_progress"))
        if in_progress or top in _IN_FLIGHT:
            return ReconcileResult(PENDING, error=f"{platform}: still processing at Upload-Post")
        failed = [i for i in mine if i.get("success") is False]
        if failed:
            return ReconcileResult(FAILED, error=scrub(_failure_text(platform, failed[-1])))
        if definitive:
            # A per-platform "failed" in the status answer (never "retryable") with no success row:
            # Upload-Post has said it outright — e.g. it could not fetch the video.
            return ReconcileResult(FAILED, error=scrub(_failure_text(platform, definitive[-1])))
        if any(r.get("skipped") or str(r.get("status") or "").lower() == "skipped" for r in statuses):
            return ReconcileResult(FAILED, error=f"{platform} is not connected to the Upload-Post profile")
        # "completed" with no history row yet (history lags), or a heuristic top-level "failed" with
        # no per-platform verdict: not proof either way.
        return ReconcileResult(UNKNOWN, error=f"{platform}: job status {top or '?'} with no platform result yet")

    async def retract(self, post: Dict[str, Any]) -> RetractResult:
        platform = self.platform
        if platform not in DELETE_PLATFORMS:
            return RetractResult(MANUAL, error=f"{platform}: Upload-Post cannot delete here — remove it by hand")
        post_id = post.get("external_id") or _up_meta(post).get("platform_post_id")
        if not post_id or str(post_id).startswith("http"):
            return RetractResult(GAVE_UP, error=f"{platform}: the platform post id is unknown — remove it by hand")
        try:
            await upload_post.unpublish(platform=platform, post_id=str(post_id))
        except (upload_post.UploadPostNotSentError, upload_post.UploadPostAmbiguousError,
                upload_post.UploadPostRateLimitError, upload_post.UploadPostAuthError,
                upload_post.UploadPostNotConfiguredError) as e:
            return RetractResult(RETRY, error=scrub(e))
        except upload_post.UploadPostRefusedError as e:
            return RetractResult(GAVE_UP, error=scrub(e))
        except upload_post.UploadPostException as e:
            return RetractResult(RETRY, error=scrub(e))
        return RetractResult(RETRACTED)

    def post_url(self, post: Dict[str, Any]) -> Optional[str]:
        url = post.get("external_url")
        return str(url) if url else None


ADAPTERS: Dict[str, UploadPostAdapter] = {p: UploadPostAdapter(p) for p in PLATFORMS}
