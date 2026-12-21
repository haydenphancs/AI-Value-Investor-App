"""
The weekend review's rules (owner 2026-12-19, migration 222): what one approved story may look like, how its captions are
finished for a day, and when each platform posts. Pure — no database, no network, no clock of its own — so the laptop
page (`scripts/marketing_studio.py`) and the web step that releases a story (`studio_service.py`) judge it the same way.

The owner writes the BODY of each caption. Code adds the rest (`post_copy.compose`, story style): the store line, the
hashtags and the dated "Not investment advice." line — so a caption is finished only when its day is known.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple
from zoneinfo import ZoneInfo

from app.schemas.marketing import POST_IMAGE_MAX_BYTES, STUDIO_LANES, image_post_problem, recordable_formats
from app.services.marketing import outlet_x, post_copy
from app.services.trillion_club.copy_rules import BANNED_COPY, FORECAST_COPY

ET = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class Topic:
    label: str
    content_class: str      # marketing_runs.content_class: A lessons, C filings, F company facts
    category: str           # post_copy's hashtag category


TOPICS: Dict[str, Topic] = {
    "company": Topic("How a company makes money", "F", "news:money_map"),
    "rivals": Topic("Two rivals", "F", "news:money_map"),
    "lesson": Topic("Learn lesson", "A", "foundation"),
    "insiders": Topic("Insiders", "C", "news:insider_buys"),
    "funds": Topic("Big funds", "C", "news:thirteen_f"),
    "congress": Topic("Congress", "C", "news:congress_count"),
    "news": Topic("Company news", "F", "news:earnings"),
}

#: What a web that does not list its topics (before 2026-12-20) can post.
FIRST_TOPICS: Tuple[str, ...] = ("company", "rivals", "lesson", "insiders", "funds", "news")

#: The ONE format each platform gets from a story (a story has a video, a picture, or both).
FORMAT_OF: Dict[str, str] = {
    "tiktok": "video", "instagram": "video", "facebook": "video", "youtube": "video", "linkedin": "video",
    "threads": "image", "x": "image", "bluesky": "image",
}
PLATFORMS: Tuple[str, ...] = tuple(FORMAT_OF)
#: Posting times (ET) from the 2026-12-19 research: evenings for video, midday for work-day readers. The hour is worth a
#: few percent, so these stay fixed while the videos are what changes.
DEFAULT_TIME_ET: Dict[str, str] = {
    "tiktok": "19:00", "instagram": "19:00", "facebook": "19:00", "youtube": "18:00", "linkedin": "13:00",
    "threads": "12:00", "x": "10:00", "bluesky": "18:00",
}
#: Days a platform is ticked by default (Monday 0); every other platform posts every day.
#: LinkedIn: Tue-Thu only (more than ~3 a week lowers each post's reach). Threads: every day (owner 2026-12-20,
#: "Yes, Threads daily").
DEFAULT_WEEKDAYS: Dict[str, Tuple[int, ...]] = {"linkedin": (1, 2, 3)}

#: A post this late (the web was down) is not sent: it is closed and the owner is told.
LATE_LIMIT = timedelta(hours=6)
MAX_DAYS_AHEAD = 21
MIN_LEAD = timedelta(minutes=5)

VIDEO_SIZE = (1080, 1920)
IMAGE_SIZE = (1080, 1350)
VIDEO_MAX_SECONDS = 60.0
VIDEO_MAX_BYTES = 100 * 1024 * 1024
BODY_MIN_CHARS = 20
_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,79}")
_SHA_RE = re.compile(r"[0-9a-f]{64}")
_TIME_RE = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")


def lane_of_slot(slot: int) -> str:
    """Slot 1 or 2 of a day → its ledger lane."""
    if type(slot) is not int or not 1 <= slot <= len(STUDIO_LANES):
        raise ValueError(f"slot must be 1-{len(STUDIO_LANES)}, not {slot!r}")
    return STUDIO_LANES[slot - 1]


def slug_ok(slug: Any) -> bool:
    return isinstance(slug, str) and _SLUG_RE.fullmatch(slug) is not None


def at_utc(day: date, hhmm: str) -> datetime:
    """`hhmm` New York time on `day`, as an instant. ValueError for anything that is not HH:MM."""
    m = _TIME_RE.fullmatch(hhmm) if isinstance(hhmm, str) else None
    if m is None:
        raise ValueError(f"not a time (HH:MM): {str(hhmm)[:20]!r}")
    return datetime.combine(day, time(int(m[1]), int(m[2])), tzinfo=ET).astimezone(timezone.utc)


def run_day_ok(day: date, now: datetime) -> bool:
    today = now.astimezone(ET).date()
    return today <= day <= today + timedelta(days=MAX_DAYS_AHEAD)


def parse_at(raw: Any) -> Optional[datetime]:
    """A stored `at` as an aware instant, or None (never a guess)."""
    try:
        got = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return got if got.tzinfo is not None else None


def default_platforms(day: date, *, video: bool, image: bool) -> List[str]:
    have = {f for f, on in (("video", video), ("image", image)) if on}
    return [p for p in PLATFORMS if FORMAT_OF[p] in have and day.weekday() in DEFAULT_WEEKDAYS.get(p, range(7))]


def body_fields(platform: str) -> Tuple[str, ...]:
    return ("youtube_title", "youtube_description") if platform == "youtube" else (platform,)


_MOVED = (r"(?:up|down|rose|rises?|rising|fell|falls?|falling|jump(?:s|ed)?|drop(?:s|ped)?|soar(?:s|ed)?|surge[sd]?|"
          r"gain(?:s|ed)?|lost|loses?|climb(?:s|ed)?|slid|slides?|tumble[sd]?|plunge[sd]?|rall(?:y|ies|ied)|sank|sinks?|"
          r"doubled|tripled)")
_STOCK = r"\b(?:stocks?|shares?)"
#: Our data licence allows everything on a public post except a market price or a price move. Narrow on purpose: money a
#: company takes in, what it charges ("$65 a year"), earnings per share and a Form 4's own cost "as filed" stay allowed.
_PRICE_RES: Tuple[re.Pattern, ...] = tuple(re.compile(p, re.I) for p in (
    _STOCK + r"(?: price)? (?:(?:is|are|was|were|has|have|just|now) ){0,2}" + _MOVED + r"\b",
    _STOCK + r"(?: price)? (?:(?:is|are|was|were|now) ){0,2}(?:at|trad(?:es|ed|ing) (?:at|for|near)|costs?) (?:about |around |near )?\$\d",
    r"\btrad(?:es|ed|ing) (?:at|for|near|around) (?:about |around )?\$\d", r"\b(?:at|for) (?:about |around )?\$[\d.,]+ (?:a|per) share\b(?!,? \(?as filed)",
    r"\b(?:share|stock) prices?\b", r"\b(?:record|all-time|52-week) (?:high|low)s?\b"))
_ORDER_RE = re.compile(r"\b(?:buy|sell) (?:it |this |them |the stock |shares )?(?:now|today|before)\b"
                       r"|\bguaranteed (?:profit|return|gain|win)s?\b", re.I)


def wording_problems(text: Any) -> List[str]:
    """What our posts never say (advice, hype, a forecast, a stock's price, a member of Congress by name), each named so the
    owner can change it. A net for a slip, not a judge: the owner reads every word."""
    from app.services.marketing.company_news_rules import congress_name_hits
    text = str(text or "")
    found = {m.group(0).strip(" .!?:;\"'“‘(").lower() for rx in (BANNED_COPY, FORECAST_COPY, _ORDER_RE)
             for m in rx.finditer(text)}
    out = [f"don't use “{w}”" for w in sorted(found) if w]
    prices = {m.group(0).lower() for rx in _PRICE_RES for m in rx.finditer(text)}
    out += [f"take out the stock price or price move “{w}”" for w in sorted(prices)]
    return out + [f"don't name a member of Congress (“{n}”)" for n in dict.fromkeys(congress_name_hits(text))]


def reply_problems(platform: str, *texts: Any) -> List[str]:
    """What X and Bluesky would refuse at send time (asked of X's own sender, so the two cannot drift): by then it is too
    late to fix the words."""
    if platform not in ("x", "bluesky"):
        return []
    out = []
    for text in (str(t or "") for t in texts):
        out += [f"take out the link “{w[:60]}”" for w in dict.fromkeys(outlet_x.link_suspects(text))]
        if outlet_x._MENTION_RE.search(text):
            out.append("take out the @name")
        if len({m.group(0).upper() for m in outlet_x._CASHTAG_RE.finditer(text)}) > 1:
            out.append("use at most one $TICKER")
    return out


def compose(platform: str, bodies: Mapping[str, Any], *, topic: str, day: date,
            store_state: str = post_copy.STORE_LIVE) -> Dict[str, Any]:
    """{"title", "caption", "length", "limit", "problems"}: the caption exactly as it would be posted on `day`."""
    texts = {f: str(bodies.get(f) or "").strip() for f in body_fields(platform)}
    main = texts[body_fields(platform)[-1]]
    problems: List[str] = []
    if len(main) < BODY_MIN_CHARS:
        problems.append("the caption is missing or too short")
    if platform == "youtube" and not texts["youtube_title"]:
        problems.append("the YouTube title is missing")
    for t in texts.values():
        problems += [p for p in wording_problems(t) if p not in problems]
    problems += reply_problems(platform, main)
    got = post_copy.compose(platform, texts, category=TOPICS[topic].category, run_date=day, store_state=store_state,
                            authorship=post_copy.AUTHORSHIP_AI, style=post_copy.CAPTION_STYLE_STORY)
    field = body_fields(platform)[-1]
    n, limit = post_copy.measured_length(field, got.caption), post_copy.LIMITS[field]
    for v in post_copy.check_composed(got, day, post_copy.AUTHORSHIP_AI, style=post_copy.CAPTION_STYLE_STORY):
        if v.code == "over_platform_limit" and n > limit:
            problems.append(f"{n - limit} characters too long")
        elif not (v.code == "over_platform_limit" and not texts.get("youtube_title", "x")):
            problems.append(v.detail)
    return {"title": got.title, "caption": got.caption, "length": n, "limit": limit, "problems": problems}


def media_problems(media: Any) -> List[str]:
    """What is wrong with the approved files' records (the files themselves are measured where they are)."""
    if not isinstance(media, Mapping) or not set(media) <= {"video", "image"} or not media:
        return ["no video or picture"]
    out: List[str] = []
    for kind, m in media.items():
        if not isinstance(m, Mapping):
            out.append(f"the {kind} record is unreadable")
            continue
        size, want = m.get("bytes"), (VIDEO_SIZE if kind == "video" else IMAGE_SIZE)
        top = VIDEO_MAX_BYTES if kind == "video" else POST_IMAGE_MAX_BYTES
        if type(size) is not int or not 0 < size <= top:
            out.append(f"the {kind} is empty or over {top // 1000:,} KB")
        if not isinstance(m.get("sha256"), str) or not _SHA_RE.fullmatch(m["sha256"]):
            out.append(f"the {kind} has no fingerprint")
        if (m.get("width"), m.get("height")) != want:
            out.append(f"the {kind} must be {want[0]}×{want[1]}, not {m.get('width')}×{m.get('height')}")
        if kind == "video":
            sec = m.get("seconds")
            if isinstance(sec, bool) or not isinstance(sec, (int, float)) or not 3 <= sec <= VIDEO_MAX_SECONDS:
                out.append(f"the video must be 3-{VIDEO_MAX_SECONDS:.0f} seconds")
        else:
            why = image_post_problem(m.get("alt"))
            if why:
                out.append(f"the picture's description: {why}")
            else:                # it is published with the picture, so its words are checked like a caption's
                out += [f"the picture's description: {w}" for t in (m["alt"]["title"], *m["alt"]["paragraphs"])
                        for w in wording_problems(t)]
    return out


def item_problems(item: Any) -> List[str]:
    """Why a `marketing_studio_items` row may not be posted, or []. The laptop asks before it saves; the web asks again
    before it releases anything, so a hand edit or an older laptop can never put something unchecked on a platform."""
    if not isinstance(item, Mapping):
        return ["not an item"]
    out: List[str] = []
    if not slug_ok(item.get("slug")):
        out.append("bad name")
    if item.get("topic") not in TOPICS:
        out.append("unknown topic")
    if item.get("lane") not in STUDIO_LANES:
        out.append("unknown slot")
    if not str(item.get("title") or "").strip():
        out.append("no title")
    if not isinstance(item.get("sources"), list) or not any(
            isinstance(s, Mapping) and str(s.get("label") or "").strip() for s in item["sources"]):
        out.append("no source")
    try:
        day = date.fromisoformat(str(item.get("run_date"))[:10])
    except ValueError:
        return out + ["no day"]
    media = item.get("media")
    out += media_problems(media)
    posts = item.get("posts")
    if not isinstance(posts, list) or not posts:
        return out + ["no platform chosen"]
    seen = set()
    for p in posts:
        platform = p.get("platform") if isinstance(p, Mapping) else None
        if platform not in FORMAT_OF or platform in seen:
            out.append(f"unknown or repeated platform {str(platform)[:20]!r}")
            continue
        seen.add(platform)
        fmt = p.get("format")
        if fmt != FORMAT_OF[platform] or fmt not in recordable_formats(platform):
            out.append(f"{platform}: cannot post a {str(fmt)[:20]}")
        if not isinstance(media, Mapping) or fmt not in media:
            out.append(f"{platform}: needs a {'video' if fmt == 'video' else 'picture'}")
        at = parse_at(p.get("at"))
        if at is None or at.astimezone(ET).date() != day:
            out.append(f"{platform}: its time is not on {day}")
        composed = post_copy.ComposedPost(platform, p.get("title"), str(p.get("caption") or ""))
        out += [f"{platform}: {v.detail}" for v in post_copy.check_composed(
            composed, day, post_copy.AUTHORSHIP_AI, style=post_copy.CAPTION_STYLE_STORY)]
        for text in (p.get("title"), _without_suffix(composed.caption)):
            out += [f"{platform}: {w}" for w in wording_problems(text) + reply_problems(platform, text)]
    return out


def _without_suffix(caption: str) -> str:
    """The caption before its code-owned store line (which says "Download …" on purpose)."""
    return caption.split(f"\n\n{post_copy.DOWNLOAD_LINE}", 1)[0]
