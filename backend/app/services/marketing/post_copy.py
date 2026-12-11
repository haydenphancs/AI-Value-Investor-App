"""
Code-owned parts of every public post: hashtags, call to action, disclaimer (§12.5, rules §7).

The writer produces only the BODY of each caption. Everything that carries legal or commercial
weight is appended here, by code, from constants a test can pin — never trusted to a model:

* **Disclaimer** on every caption and on the card burned into the end of every video: since news-v26
  (owner 2026-11-28, "i just want "Educational, impersonal information — not investment advice." And
  Date. that's all.") ONE sentence and the run's date, the same on every platform, format and
  authorship (`disclaimer_text`). The short END CARD of a `short_end` video (`end_card`) draws that
  sentence and the date apart, under the store CTA, and its voice says the store line. Publisher is
  `Caydex` (the value line, the brand row) — the developer is an Apple Individual account and
  `app/templates/legal/terms.html` says "operated by Caydex"; there is no "Caydex Inc.", so writing
  one would be a false statement of identity.
* **Call to action** per platform, opened by ONE code-owned VALUE LINE saying what Caydex is
  ("Caydex: AI research on public companies — on the App Store.", "… — pre-order on the App
  Store." during a pre-order, and the claim-free "Caydex: AI research on public companies." while
  the store URL is unset or invalid — by the store state threaded in from `smart_link`): TikTok/
  Instagram captions are not clickable ("Link in bio"); X is link-free unless `allow_x_url` (a URL
  makes an X post cost $0.20 instead of $0.015); the YouTube description carries no link since
  2026-10-15 (a Shorts description link cannot be tapped) — while the app is on the store (live or
  pre-order), the claim-free PRODUCT LINE ("Caydex: AI research on public companies.") then the
  code-owned STORE LINE (`store_line`), which says where on its own, so "on the App Store" is said
  once (review F7, 2026-10-16): "Download Caydex on the App Store." while the app is live (news-v26,
  owner 2026-12-03: "change the YouTube description and first comment too" — the end card's live
  line, one constant) and "Search Caydex on the App Store." (owner decision 6) during a pre-order,
  which cannot be downloaded; in prelaunch the value line alone; everything else carries its own
  `/go/<platform>` smart link so arrivals are attributable. The same store line is the automatic
  FIRST COMMENT `create_posts` stamps for the Upload-Post platforms the owner lists. Nothing scans
  this copy at runtime, so tests pin it.
* **Hashtags** from a curated list (a model-written hashtag is how tickers and names get in).

Order is fixed per caption style: "v1" body → hashtags → CTA → disclaimer; "story" (news-v31, owner 2026-12-11)
body → CTA → hashtags → disclaimer. Either way `check_composed` asserts the result ENDS
with the disclaimer, fits the platform and carries no character the platform refuses — nothing
is ever sliced to fit, and nothing is stripped at publish time.

**Authorship** (drop 2, owner decision 4 of 2026-10-09): every disclaimer function, the budget and
the composer take `authorship` — "ai" (the default: the class-A lesson writer) or "template" (the
code-owned news templates of classes C/F, whose words come from a fixed template filled with public
data). Until news-v25 it chose the disclaimer's AI / template line and NON_AFFILIATION; since news-v26
it changes no caption word, decides the platform AI flag (`made_with_ai`) and the picture footer, and a
template caption that SAYS an AI line is still refused (`authorship_mismatch`). An unknown authorship
raises ValueError.

**Per-FORMAT disclaimer** (Batch 3, 2026-10-20; owner decision 2 of 2026-10-15): Facebook, LinkedIn and
Threads — whose PRIMARY post is a picture or text — may also post the day's narrated video, as an EXTRA
post whose caption `extra_video_caption` makes from the platform's OWN accepted caption by swapping ONLY
the code-owned disclaimer (`disclaimer_for(..., video=True)`). Until news-v25 that swap put in the
narrated-video wording; since news-v26 both disclaimers are the one sentence and date, so the extra
caption is the accepted caption, character for character — no new model text and no judge call, and the
names-placement rules hold by construction.

Pure; stdlib only (plus the Violation type).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

from app.services.marketing.compliance import Violation
# Every domain shape the link validator reads — a lower-case bare domain, the cased-gTLD form
# ("Learn.Money") and a cased glued abbreviation ("U.S.Markets"): X autolinks TLDs
# case-insensitively, and the counter must agree with the validator on what a link is.
from app.services.marketing.compliance import DOMAIN_SHAPE_RES, _is_abbreviation_run

PUBLISHER = "Caydex"
LINK_BASE_URL = "https://caydexinvest.com/go"

#: Outlets a Phase-2 package carries copy for (a subset of `schemas.marketing.POST_PLATFORMS`).
PLATFORMS: Tuple[str, ...] = (
    "tiktok", "youtube", "instagram", "facebook", "x", "threads", "bluesky", "linkedin",
)

#: Caption fields the writer fills (YouTube has two).
CAPTION_FIELDS: Tuple[str, ...] = (
    "tiktok", "youtube_title", "youtube_description", "instagram", "facebook", "x", "threads",
    "bluesky", "linkedin",
)

#: Hard platform limits on the COMPOSED text.
LIMITS: Dict[str, int] = {
    "tiktok": 2200, "youtube_title": 100, "youtube_description": 5000, "instagram": 2200,
    "facebook": 5000, "x": 280, "threads": 500, "bluesky": 300, "linkedin": 3000,
}

#: Editorial ceilings on the model-written BODY for platforms with room (short-form readers
#: stop early). X/Threads/Bluesky budgets are computed from the suffix instead.
_BODY_CAPS: Dict[str, int] = {
    "tiktok": 600, "youtube_title": 90, "youtube_description": 900, "instagram": 900,
    "facebook": 900, "linkedin": 1200,
}
_COMPUTED_BUDGET = frozenset({"x", "threads", "bluesky"})
#: Public name for the prompt side (`writer_prompts.caption_target`).
COMPUTED_BUDGET_FIELDS = _COMPUTED_BUDGET

#: Characters an outlet's API REFUSES in a field (a deterministic 400 no retry can fix), checked
#: on the composed text — which is built from `clean()`ed bodies, so NFKC has already turned a
#: full-width '＞' into '>'. The YouTube Data API accepts any UTF-8 in snippet.title /
#: snippet.description "except < and >" (invalidTitle / invalidDescription), and a title is one
#: line. '→' and '‹ ›' are allowed and are the natural replacements. Refused here — in
#: `check_composed`, so only that outlet is dropped — and never stripped at publish time: the
#: text published is exactly the text validated. (LinkedIn's reserved characters are escaped by
#: its adapter, not refused.)
_LINE_BREAKS = "\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"   # everything str.splitlines() splits on
FORBIDDEN_CHARS: Dict[str, str] = {
    "youtube_title": "<>" + _LINE_BREAKS,
    "youtube_description": "<>",
}
#: Room left for the model even after the suffix; below this the platform's copy is impossible.
_MIN_BODY = 80

_CATEGORY_TAG: Dict[str, str] = {
    # Money Moves categories
    "blueprints": "#businessstrategy", "battles": "#businesslessons",
    "valueTraps": "#investinglessons",
    # Journey levels
    "foundation": "#moneybasics", "analysis": "#investingbasics",
    "strategies": "#longterminvesting", "mastery": "#investorpsychology",
    # Company Weekly news series (drop 2): category "news:<series id>" (`news_templates.SeriesSpec`).
    # Never a person, ticker or cashtag; a series with no row here falls back to "#investing".
    "news:ceo_buys": "#secfilings", "news:insider_buys": "#secfilings",
    "news:thirteen_f": "#secfilings", "news:congress_count": "#congress",
    "news:company_stakes": "#businessnews", "news:earnings": "#earnings",
    "news:money_map": "#businessmodel", "news:theme_explainer": "#industrytrends",
    # the spotlight lane's single-company series (news-v22, 2026-11-15): filings, like the Form 4 / 13F roundups
    "news:insider_spotlight": "#secfilings", "news:thirteen_f_spotlight": "#secfilings",
}
_BASE_TAGS = ("#investing", "#financialliteracy")
_TAGS_PER_PLATFORM: Dict[str, int] = {
    "tiktok": 3, "instagram": 3, "youtube_description": 3, "linkedin": 3, "x": 1, "threads": 1,
}


#: Caption STYLES (owner 2026-12-11, news-v31): "v1" — every caption exactly as before; "story" — the template
#: series' story captions (`news_templates`, frozen per build as `story_captions`, switch MARKETING_STORY_CAPTIONS):
#: the shorter caption disclaimer (`CAPTION_DISCLAIMER_SENTENCE`), the per-series hashtag sets (`_SERIES_TAGS`, more
#: per platform), the live store line as the call to action, and the suffix order CTA → hashtags → disclaimer.
#: Owner decisions 2026-12-11: disclaimer "Not investment advice + date (Recommended)"; hashtags "Yes, allow #13f/#form4
#: (Recommended)". Captions only — the video end card (`END_CARD_NOTE`), the disclaimer card and the picture footer
#: keep DISCLAIMER_SENTENCE. Lessons (class A) stay "v1".
CAPTION_STYLE_V1 = "v1"
CAPTION_STYLE_STORY = "story"
CAPTION_STYLES: Tuple[str, ...] = (CAPTION_STYLE_V1, CAPTION_STYLE_STORY)
#: The story captions' disclaimer sentence (then the run's date): the shortest in-post form that still names the
#: one thing a reader must know, dated (owner 2026-12-11).
CAPTION_DISCLAIMER_SENTENCE = "Not investment advice."
#: A code-owned hashtag's shape: "#", then 2-30 lower-case letters or digits (owner 2026-12-11: "#13f", "#form4").
HASHTAG_RE = re.compile(r"#[a-z0-9]{2,30}")
#: Tags that read as a call to trade, hype, a person or a narrowing of a Congress count — never written, whatever a
#: future edit to `_SERIES_TAGS` says (checked at import; tests/test_marketing_post_copy.py pins a must-reject each).
HASHTAG_DENYLIST: frozenset = frozenset({
    "#stockstobuy", "#buythedip", "#stocktips", "#pennystocks", "#tothemoon", "#getrichquick", "#financialfreedom",
    "#undervalued", "#overvalued", "#insidertrading", "#whales", "#smartmoney", "#buffett", "#warrenbuffett",
    "#pelosi", "#senate", "#house", "#politics", "#democrat", "#republican", "#copytrade", "#buynow", "#moon",
    "#multibagger", "#100x", "#passiveincome", "#breakingnews",
})
#: The story style's tags per template series, most specific first (each platform takes its first
#: `_STORY_TAGS_PER_PLATFORM` tags). Never a person, ticker, cashtag, member of Congress or a call to trade.
_SERIES_TAGS: Dict[str, Tuple[str, ...]] = {
    "news:ceo_buys": ("#insiderbuying", "#form4", "#secfilings", "#stocks", "#investing"),
    "news:insider_buys": ("#insiderbuying", "#form4", "#secfilings", "#stocks", "#investing"),
    "news:insider_spotlight": ("#insiderbuying", "#form4", "#secfilings", "#stocks", "#investing"),
    "news:thirteen_f": ("#13f", "#secfilings", "#portfolio", "#stocks", "#investing"),
    "news:thirteen_f_spotlight": ("#13f", "#secfilings", "#portfolio", "#stocks", "#investing"),
    "news:congress_count": ("#congress", "#stockact", "#publicdisclosure", "#stocks", "#investing"),
    "news:earnings": ("#earnings", "#earningsseason", "#stocks", "#investing", "#financialliteracy"),
    "news:money_map": ("#businessmodel", "#revenue", "#stocks", "#investing", "#financialliteracy"),
    "news:theme_explainer": ("#industrytrends", "#thematicinvesting", "#stocks", "#investing",
                             "#financialliteracy"),
    "news:company_stakes": ("#businessnews", "#secfilings", "#stocks", "#investing", "#financialliteracy"),
}
#: The story style's tags per caption field (research 2026-12-11: Instagram's cap of 5 since December 2025; TikTok
#: 3-5; three show above a YouTube title; Threads takes one topic tag; X and Bluesky are tight).
_STORY_TAGS_PER_PLATFORM: Dict[str, int] = {
    "tiktok": 5, "instagram": 5, "youtube_description": 3, "linkedin": 3, "facebook": 2, "x": 1, "threads": 1,
    "bluesky": 1,
}


def hashtag_problem(tag: Any) -> Optional[str]:
    """Why `tag` may not be a code-owned story hashtag ("shape" / "denylisted"), or None. Pure."""
    if not isinstance(tag, str) or not HASHTAG_RE.fullmatch(tag):
        return "shape"
    if tag in HASHTAG_DENYLIST:
        return "denylisted"
    return None


for _cat, _tags in _SERIES_TAGS.items():
    if len(set(_tags)) != len(_tags) or len(_tags) < max(_STORY_TAGS_PER_PLATFORM.values()):
        raise RuntimeError(f"post_copy: the {_cat} tags repeat or are fewer than a platform takes")
    for _t in _tags:
        if hashtag_problem(_t) is not None:
            raise RuntimeError(f"post_copy: the {_cat} tag {_t!r} is not a code-owned hashtag")
del _cat, _tags, _t


def _style(value: Any, where: str) -> str:
    if not isinstance(value, str) or value not in CAPTION_STYLES:
        raise ValueError(f"{where}: caption style must be one of {CAPTION_STYLES}, not {str(value)[:20]!r}")
    return value


def _date_label(run_date: date) -> str:
    return f"{run_date:%b} {run_date.day}, {run_date.year}"


#: Who wrote a post's words (drop 2, owner decision 4 of 2026-10-09). "ai": the class-A writer's
#: lesson. "template": the code-owned news templates (classes C/F) — the words come from a fixed template
#: filled with public data. Until news-v25 the disclaimer was worded per authorship; since news-v26 (owner
#: 2026-11-28) every caption ends with the same one sentence and date, and the authorship decides the
#: platform AI flag (`made_with_ai`), the picture footer and the `authorship_mismatch` check. Mirrors
#: `schemas.marketing.TEMPLATE_AUTHORSHIP`; the default is "ai" everywhere.
AUTHORSHIP_AI = "ai"
AUTHORSHIP_TEMPLATE = "template"
AUTHORSHIPS: Tuple[str, ...] = (AUTHORSHIP_AI, AUTHORSHIP_TEMPLATE)
#: The AI lines of "ai" copy before news-v26. A template caption carrying one is an authorship mismatch
#: (`check_composed`): it would claim an AI wrote words a template wrote. No caption composed since news-v26 carries
#: one (the owner's one-sentence disclaimer, below); the check stays, so a template caption that SAYS one is refused.
AI_DISCLOSURES: Tuple[str, ...] = (
    "Written with AI assistance", "AI-assisted", "Script and narration generated with AI",
)


def _authorship(value: Any, where: str) -> str:
    """`value` when it is one of AUTHORSHIPS, exactly; ValueError otherwise (a typo, wrong case,
    padding, None or a non-string) — never a disclaimer worded for a guess."""
    if isinstance(value, str) and value in AUTHORSHIPS:
        return value
    raise ValueError(f"{where}: unknown authorship {str(value)[:40]!r} (one of {AUTHORSHIPS})")


# ── the ONE disclaimer (news-v26, owner decisions 2026-11-28) ──────────────────────────────────────
#
# Owner, 2026-11-28, asked what the end of every caption should keep (until news-v25: "Caydex · Educational,
# impersonal information — not investment advice, not a recommendation, not an offer. Investing involves risk,
# including loss of principal." + the AI / template line + "Not affiliated with anyone named." + the date, and the
# short variants on X / Threads / Bluesky): "i just want "Educational, impersonal information — not investment
# advice." And Date. that's all." — and, of the platforms' AI labels, "Keep them on (Recommended)". So EVERY caption
# (every platform and format, every template series and the lesson, the narrated and extra-video variants, the
# YouTube description) ends with exactly DISCLAIMER_SENTENCE and the run's date, and the video's last card draws the
# same (`disclaimer_card`; the short end card, `end_card`, draws the sentence and the date apart). The platform AI
# flags (`made_with_ai` and the outlets' own), the picture footer, the value line, the hashtags, the YouTube search
# line and the first comment are unchanged. `authorship` and `video` are still validated wherever they are taken
# (a caller bug stays a ValueError), but they no longer change a word.

#: The one disclaimer sentence (pinned verbatim by tests/test_marketing_post_copy.py with its public-copy-scan
#: findings): the first sentence of every disclaimer this module ever wrote, word for word.
DISCLAIMER_SENTENCE = "Educational, impersonal information — not investment advice."


def disclaimer_text(run_date: date) -> str:
    """The disclaimer every caption ends with and the video's last card draws (news-v26): DISCLAIMER_SENTENCE, a space
    and the run's date — "Educational, impersonal information — not investment advice. Nov 28, 2026". ValueError for a
    `run_date` that is not a date (a datetime included) — never a disclaimer dated by a guess."""
    if not isinstance(run_date, date) or isinstance(run_date, datetime):
        raise ValueError(f"disclaimer_text: run_date must be a date, not {type(run_date).__name__}")
    return f"{DISCLAIMER_SENTENCE} {_date_label(run_date)}"


def caption_disclaimer_text(run_date: date, style: str = CAPTION_STYLE_V1) -> str:
    """The disclaimer a CAPTION of `style` ends with: "v1" `disclaimer_text`; "story" (owner 2026-12-11)
    CAPTION_DISCLAIMER_SENTENCE and the run's date — "Not investment advice. Dec 11, 2026". ValueError for an unknown
    style or a `run_date` that is not a date."""
    if _style(style, "caption_disclaimer_text") == CAPTION_STYLE_V1:
        return disclaimer_text(run_date)
    if not isinstance(run_date, date) or isinstance(run_date, datetime):
        raise ValueError(f"caption_disclaimer_text: run_date must be a date, not {type(run_date).__name__}")
    return f"{CAPTION_DISCLAIMER_SENTENCE} {_date_label(run_date)}"


def disclaimer_card(run_date: date, authorship: str = AUTHORSHIP_AI) -> str:
    """The text the worker burns into the video's last card (returned to it verbatim as `disclaimer_card`): since
    news-v26 the caption's own disclaimer (`disclaimer_text`) — the owner's "keep it simple" final screen, whatever
    the worker or the video features. `authorship` is validated (ValueError for an unknown one) and changes nothing."""
    _authorship(authorship, "disclaimer_card")
    return disclaimer_text(run_date)


#: Who wrote an image's words: "ai" — the class-A writer's lesson (drop 1). "template" — the
#: code-owned news templates (drop 2), whose footer names its source (and, per family, its filing or
#: fiscal date) instead of an AI line.
IMAGE_AUTHORSHIPS: Tuple[str, ...] = AUTHORSHIPS

# ── the picture footer: ONE short line (restyle, owner-approved 2026-11-19) ────────────────────────
#
# Owner, 2026-11-19: "if we can't remove, then say it shortly". Until news-v22 every picture burned the long
# footer ("Educational only · not investment advice · <AI line or Source: … · as-of> · Caydex · Not affiliated
# with anyone named"). Since the restyle a picture burns ONE short grey line per family (RESTYLE_SPEC §1):
# "Educational only" and the brand leave the picture (the brand is now its top row: `schemas.marketing.
# BRAND_ROW_WORD`), and so do the AI line and "Not affiliated with anyone named" (a picture never names a
# person). The CAPTION then still carried the full disclaimer; since news-v26 (owner 2026-11-28) it ends with the
# one sentence and the date (`disclaimer_text`). The platform AI flags are unchanged (`made_with_ai`).

#: Every picture footer opens with it; a LESSON picture's footer is exactly this.
IMAGE_FOOTER_HEAD = "Not investment advice"
#: The template families' source words (RESTYLE_SPEC §1), verbatim — the only `source` a template footer takes.
#: Never the data vendor (rules §1: never name or credit FMP on a public asset): the table is closed.
FOOTER_SOURCE_FORM4 = "SEC Form 4"
FOOTER_SOURCE_13F = "SEC Form 13F"
FOOTER_SOURCE_STATEMENTS = "company financial statements"
FOOTER_SOURCE_EARNINGS = "company results and analyst consensus"
FOOTER_SOURCE_CONGRESS = "congressional disclosures"
FOOTER_SOURCE_FILINGS = "company filings"
#: The theme angle "who's biggest" (market value — market cap is allowed, owner 2026-09-28; never a price).
FOOTER_SOURCE_FILINGS_MARKET = "company filings and market data"

_FOOTER_MON = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
_FOOTER_MONTH = (r"(?:January|February|March|April|May|June|July|August|September|October|November"
                 r"|December)")
_FOOTER_DAY = rf"{_FOOTER_MON} [1-9][0-9]?"
_FOOTER_DATE = rf"{_FOOTER_DAY}, [0-9]{{4}}"
#: `news_templates.window_image`: "Oct 5, 2026", "Oct 5–9, 2026", "Sep 28–Oct 2, 2026", "Dec 29, 2025–Jan 4, 2026"
#: (an EN DASH, never a hyphen).
_FOOTER_WINDOW = (rf"(?:{_FOOTER_DATE}–{_FOOTER_DATE}"
                  rf"|{_FOOTER_DAY}(?:–(?:{_FOOTER_MON} )?[1-9][0-9]?)?, [0-9]{{4}})")
#: Per source, the shape of what may follow it (the `when` slot), or None when the family's footer ends at its
#: source. Form 4: the filing dates; 13F: the filing's date, or its amendment's ("amended", never both — the owner
#: dropped "quarter ended"); Money Map: the fiscal year (a theme's "growth + profit": its rows' years); Congress: the
#: disclosure month. The earnings, stakes and
#: themes footers end at their source (RESTYLE_SPEC §1): their dates are drawn elsewhere on the picture (a stake's
#: "As of" line) or said in the caption and the alt text.
FOOTER_WHEN_PATTERNS: Dict[str, Optional[str]] = {
    FOOTER_SOURCE_FORM4: rf"filed {_FOOTER_WINDOW}",
    FOOTER_SOURCE_13F: rf"(?:filed|amended) {_FOOTER_DATE}",
    # news-v23 phase 3 (2026-11-20): the theme's "growth + profit" picture states each company's LATEST fiscal year, so
    # its footer names the years its rows are of — one ("fiscal 2025"), two ("fiscal 2025 or 2026", the theme sub
    # line's own wording) or a span ("fiscal 2024 to 2026"); a Money Map's is still its one year
    FOOTER_SOURCE_STATEMENTS: r"fiscal [0-9]{4}(?: (?:or|to) [0-9]{4})?",
    FOOTER_SOURCE_EARNINGS: None,
    FOOTER_SOURCE_CONGRESS: rf"{_FOOTER_MONTH} [0-9]{{4}}",
    FOOTER_SOURCE_FILINGS: None,
    FOOTER_SOURCE_FILINGS_MARKET: None,
}
_FOOTER_WHEN_RES: Dict[str, Optional["re.Pattern[str]"]] = {
    s: (re.compile(p) if p is not None else None) for s, p in FOOTER_WHEN_PATTERNS.items()}
#: Every source a template footer may name, in the order `image_footer_problem` tries them (the LONGEST first:
#: "company filings" is a prefix of "company filings and market data").
IMAGE_FOOTER_SOURCES: Tuple[str, ...] = tuple(sorted(FOOTER_WHEN_PATTERNS, key=len, reverse=True))
#: A stored footer longer than this is refused before it is parsed (the longest a family writes is ~80).
IMAGE_FOOTER_MAX_CHARS = 120
_FOOTER_SOURCE_LEAD = f"{IMAGE_FOOTER_HEAD} · Source: "


def image_footer(run_date: date, authorship: str = AUTHORSHIP_AI, *, source: Optional[str] = None,
                 when: Optional[str] = None) -> str:
    """The ONE short line the worker burns into every post picture (restyle 2026-11-19; drop 1 2026-10-09 for the
    first footer) — code-owned copy the server then requires among the picture's declared on-screen text. Pinned
    verbatim per family and run through the public-copy scan in tests/test_marketing_post_copy.py (nothing scans it
    at runtime).

    "ai" (a lesson picture): exactly IMAGE_FOOTER_HEAD ("Not investment advice"); `source` / `when` are refused.
    `run_date` is no longer drawn (the owner's short line carries no date) and is kept for the callers.
    "template" (a news picture): "Not investment advice · Source: <source>" (+ " · <when>"), where `source` is one of
    FOOTER_WHEN_PATTERNS EXACTLY (a family's words, never a free slot) and `when` is required, in its family's shape,
    exactly when the family takes one (None otherwise). ValueError for an unknown authorship, a source outside the
    table, or a `when` that is missing, extra or of the wrong shape — never a footer worded for a guess."""
    if _authorship(authorship, "image_footer") == AUTHORSHIP_AI:
        if source is not None or when is not None:
            raise ValueError("image_footer: source / when belong to the 'template' footer only")
        return IMAGE_FOOTER_HEAD
    if not isinstance(source, str) or source not in FOOTER_WHEN_PATTERNS:
        raise ValueError(f"image_footer: the template footer's source {str(source)[:60]!r} is not one of "
                         f"{IMAGE_FOOTER_SOURCES}")
    pattern = _FOOTER_WHEN_RES[source]
    if pattern is None:
        if when is not None:
            raise ValueError(f"image_footer: a {source!r} footer carries no date")
        return f"{_FOOTER_SOURCE_LEAD}{source}"
    if not isinstance(when, str) or len(when) > IMAGE_FOOTER_MAX_CHARS or pattern.fullmatch(when) is None:
        raise ValueError(f"image_footer: a {source!r} footer needs its date in the shape "
                         f"{FOOTER_WHEN_PATTERNS[source]!r} (got {str(when)[:60]!r})")
    return f"{_FOOTER_SOURCE_LEAD}{source} · {when}"


def image_footer_problem(footer: Any, authorship: Any, *, source: Optional[str] = None) -> Optional[str]:
    """Why a STORED picture footer is not one `image_footer` writes today, or None. The server's check (run_service's
    post-image registration, `news_templates.validate_package`): a footer of an older version — the long news-v22
    one ("Educational only · … · Caydex · Not affiliated with anyone named") included — or a hand-edited one is
    refused, never drawn. `authorship`: "ai" (exactly IMAGE_FOOTER_HEAD) or "template" (the family form, its source
    from the closed table, its `when` in that source's shape). `source`: when given, the template footer must name
    exactly that family source (a series' own). Bounded (IMAGE_FOOTER_MAX_CHARS before any parse); pure; never
    raises."""
    if not isinstance(footer, str):
        return f"not a string ({type(footer).__name__})"
    if len(footer) > IMAGE_FOOTER_MAX_CHARS:
        return f"{len(footer)} chars (max {IMAGE_FOOTER_MAX_CHARS}): not a short footer"
    if authorship == AUTHORSHIP_AI:
        return None if footer == IMAGE_FOOTER_HEAD else "not the lesson footer"
    if authorship != AUTHORSHIP_TEMPLATE:
        return f"unknown authorship {str(authorship)[:20]!r}"
    if not footer.startswith(_FOOTER_SOURCE_LEAD):
        return "not a template footer (it must open with the short head and its source)"
    rest = footer[len(_FOOTER_SOURCE_LEAD):]
    for src in IMAGE_FOOTER_SOURCES:
        if rest == src:
            when: Optional[str] = None
        elif rest.startswith(f"{src} · "):
            when = rest[len(src) + 3:]
        else:
            continue
        if source is not None and src != source:
            return f"names the source {src!r}, not {source!r}"
        pattern = _FOOTER_WHEN_RES[src]
        if pattern is None:
            return None if when is None else f"a {src!r} footer carries no date"
        if when is None or pattern.fullmatch(when) is None:
            return f"a {src!r} footer's date is missing or not in its shape"
        return None
    return "names no source of the closed family table"


#: Every `marketing_posts.format` (mirrors `schemas.marketing.POST_FORMATS`; a test pins them equal)
#: and the ones a template post can take (`schemas.marketing.FROZEN_POST_FORMATS`).
_POST_FORMATS: Tuple[str, ...] = ("video", "carousel", "image", "text", "podcast", "article")
_TEMPLATE_FORMATS: Tuple[str, ...] = ("video", "image", "text")


def made_with_ai(authorship: str, fmt: str, *, ai_art: bool = False) -> bool:
    """The platform "made with AI" flag a post of this authorship and format carries
    (`marketing_posts.metadata.made_with_ai`, stamped by create_posts; the X outlet ANDs it with
    MARKETING_X_MADE_WITH_AI). "ai" → always True (an AI wrote the words). "template" → True for a
    video (its narration is voiced with AI); a template text post was written by a fixed template from
    public data (owner decision 4, 2026-10-09), and so was a template IMAGE post — UNLESS its picture
    drew the per-post AI art: `ai_art=True` (create_posts passes it only when the run's verified post image
    declared the accepted art's sha256) makes a template image post True. That reverses the 2026-10-09 rule
    "made_with_ai is False on template image posts" for such a picture only — owner decision 2026-11-15
    (workstream C, "Google draws, Claude checks": the burned "AI illustration" label plus this flag are the
    disclosure; no caption sentence). `ai_art` never changes a text post (it has no picture) or a video
    (already True). ValueError for an unknown authorship or format, for a format no template post takes,
    and for an `ai_art` that is not a bool — never a guessed flag."""
    who = _authorship(authorship, "made_with_ai")
    if not isinstance(fmt, str) or fmt not in _POST_FORMATS:
        raise ValueError(f"made_with_ai: unknown format {str(fmt)[:40]!r}")
    if not isinstance(ai_art, bool):
        raise ValueError(f"made_with_ai: ai_art must be a bool, not {type(ai_art).__name__}")
    if who == AUTHORSHIP_AI:
        return True
    if fmt not in _TEMPLATE_FORMATS:
        raise ValueError(f"made_with_ai: a template post is never a {fmt!r} post")
    return fmt == "video" or (fmt == "image" and ai_art)


#: The caption fields whose every post is a narrated video (the PRIMARY format map's video platforms): until
#: news-v25 `disclaimer_for` worded them with the narrated-video disclaimer; it still refuses `video=False` on them.
NARRATED_FIELDS: Tuple[str, ...] = ("tiktok", "youtube_description", "instagram")
#: The caption fields an EXTRA video post may be captioned from (Batch 3, 2026-10-20) — the platforms whose
#: primary post is a picture or text and that may also post the day's video. Mirrors
#: `schemas.marketing.EXTRA_VIDEO_PLATFORMS` (a test pins them equal): never x (X never posts two formats),
#: never bluesky (its video is deferred), never a narrated field (its primary post already is the video).
EXTRA_VIDEO_FIELDS: Tuple[str, ...] = ("facebook", "linkedin", "threads")
#: The fields `video=True` is refused on: an X post never carries the narrated video (X never posts two formats),
#: and the YouTube title carries no disclaimer at all.
_NEVER_NARRATED = frozenset({"x", "youtube_title"})


def disclaimer_for(field: str, run_date: date, authorship: str = AUTHORSHIP_AI, *,
                   video: Optional[bool] = None, style: str = CAPTION_STYLE_V1) -> Optional[str]:
    """The disclaimer a caption FIELD ends with: `disclaimer_text(run_date)` — the same one sentence and date on every
    field since news-v26 (owner 2026-11-28) — and None for the YouTube title (the description carries it; a 100-char
    title cannot). `authorship` and `video` (Batch 3: None — the per-platform rule; True — an EXTRA video post's
    caption; False — a text or picture post) no longer change a word, but are still checked: ValueError for an
    unknown authorship, for `video` that is not None or a bool, for True on X or the YouTube title (never a narrated
    video post) and for False on a narrated field (every such post is the video) — a caller bug, never a guessed
    line."""
    _authorship(authorship, "disclaimer_for")
    if video is not None and not isinstance(video, bool):
        raise ValueError(f"disclaimer_for: video must be None or a bool, not {type(video).__name__}")
    if video is True and field in _NEVER_NARRATED:
        raise ValueError(f"disclaimer_for: {str(field)[:40]!r} never carries the narrated-video disclaimer")
    if video is False and field in NARRATED_FIELDS:
        raise ValueError(f"disclaimer_for: every {str(field)[:40]!r} post is a narrated video")
    _style(style, "disclaimer_for")
    if field == "youtube_title":
        return None  # the description carries it; a 100-char title cannot
    return caption_disclaimer_text(run_date, style)


def hashtags_for(field: str, category: str, style: str = CAPTION_STYLE_V1) -> List[str]:
    """The code-owned tags of a caption field. "story" (a template series with a `_SERIES_TAGS` row): that row's
    first `_STORY_TAGS_PER_PLATFORM[field]` tags; anything else exactly as before."""
    if _style(style, "hashtags_for") == CAPTION_STYLE_STORY and category in _SERIES_TAGS:
        return list(_SERIES_TAGS[category][:_STORY_TAGS_PER_PLATFORM.get(field, 0)])
    n = _TAGS_PER_PLATFORM.get(field, 0)
    tags = [_CATEGORY_TAG.get(category, "#investing")] + list(_BASE_TAGS)
    out: List[str] = []
    for t in tags:
        if t not in out:
            out.append(t)
    return out[:n]


#: What the caption's code-owned VALUE LINE may say about the app: decided at WRITE time
#: (`smart_link.store_state()`, read once per generation by `script_service`) and threaded in here —
#: never read here, so this module stays pure. Prelaunch while MARKETING_APP_STORE_URL is unset or
#: invalid; preorder while it is valid and MARKETING_APP_STORE_PREORDER is on; live otherwise.
STORE_PRELAUNCH = "prelaunch"
STORE_PREORDER = "preorder"
STORE_LIVE = "live"
STORE_STATES: Tuple[str, ...] = (STORE_PRELAUNCH, STORE_PREORDER, STORE_LIVE)
#: The one sentence every caption but the YouTube title carries about what Caydex is (owner wording,
#: 2026-10-05) — the YouTube description carries the claim-free PRODUCT_LINE in its place while its
#: store line says where (`cta_for`). Nothing scans code-owned copy at runtime — compliance, grounding
#: and the judge read only model text — so tests/test_marketing_post_copy.py pins every line verbatim
#: and runs it through the public-copy scan. "on the App Store" stays true on a pre-order page too, so a
#: forgotten flag never makes a false claim; it never says "now", "available", "download" or "free".
#: The PRELAUNCH line makes no availability claim at all (2026-10-07): the app has been on the App Store
#: since 2026-10-05, so prelaunch is now reached only by an unset or mistyped URL — and "coming soon"
#: would then be false.
VALUE_PRODUCT = "Caydex: AI research on public companies"
#: The claim-free PRODUCT LINE: what Caydex is, and nothing about where or when. It is the prelaunch value
#: line, and the line the YouTube description's CTA opens with in EVERY state (review F7, 2026-10-16): there
#: the store line that follows says where to find the app, so the live / pre-order value line before it
#: would say "on the App Store" twice in one breath.
PRODUCT_LINE = f"{VALUE_PRODUCT}."
_VALUE_LINES: Dict[str, str] = {
    STORE_PRELAUNCH: PRODUCT_LINE,
    STORE_PREORDER: f"{VALUE_PRODUCT} — pre-order on the App Store.",
    STORE_LIVE: f"{VALUE_PRODUCT} — on the App Store.",
}


def normalize_store_state(state: Any) -> str:
    """A member of STORE_STATES; anything else (None, a typo, wrong case, a non-string) is the
    PRELAUNCH state — the line that claims least."""
    return state if isinstance(state, str) and state in _VALUE_LINES else STORE_PRELAUNCH


def value_line(store_state: Any = STORE_PRELAUNCH) -> str:
    """The value line for a store state (an unknown state reads as prelaunch)."""
    return _VALUE_LINES[normalize_store_state(store_state)]


#: The App Store STORE LINE (owner decision 6, 2026-10-15; its live wording owner 2026-12-03): where a link cannot
#: be tapped, the post tells the reader where to get the app instead — Apple: most downloads follow a search.
#: Code-owned and pinned verbatim like the value line (tests/test_marketing_post_copy.py runs each through the
#: public-copy scan). Two places carry it, and only while the store state is live or preorder (STORE_LINE_STATES;
#: prelaunch means an unset or mistyped store URL, so nothing points at the store then): the YouTube description's
#: CTA (`cta_for`: after the claim-free PRODUCT_LINE, never after a value line that already says "on the App Store"
#: — review F7, 2026-10-16) and the automatic first comment `run_service.create_posts` stamps for the platforms in
#: MARKETING_FIRST_COMMENT_PLATFORMS (`schemas.marketing.POST_METADATA_FIRST_COMMENT`; `outlet_upload_post` sends
#: it). As a comment each must fit the tightest comment limit of those platforms (TikTok's 150 characters; a test
#: pins it). Per state (`store_line`):
#: * LIVE — DOWNLOAD_LINE, "Download Caydex on the App Store." (news-v26, owner 2026-12-03: "change the YouTube
#:   description and first comment too", after "for the last screen. change "Search" to "Download""): the end card's
#:   live voice line, the ONE constant (END_CARD_VOICE reads it; schemas.marketing.VIDEO_DOWNLOAD_CTA is it without
#:   the full stop, pinned equal). The owner's word overrides the old wording rule ("never 'download'") for THIS line
#:   only, and only while it is true — the app is live; the value line keeps that rule.
#: * PRE-ORDER — SEARCH_LINE, "Search Caydex on the App Store." (owner decision 6; never "now", "available",
#:   "download" or "free"): a pre-order cannot be downloaded, and its page is found by the same search. It is also
#:   what a live day's YouTube description and first comment said before news-v26, so a post created then still
#:   carries it (`outlet_upload_post.FIRST_COMMENT_TEXTS` keeps sending it).
SEARCH_LINE = "Search Caydex on the App Store."
DOWNLOAD_LINE = "Download Caydex on the App Store."
STORE_LINES: Dict[str, str] = {STORE_PREORDER: SEARCH_LINE, STORE_LIVE: DOWNLOAD_LINE}
STORE_LINE_STATES: Tuple[str, ...] = (STORE_PREORDER, STORE_LIVE)


def store_line(store_state: Any = STORE_PRELAUNCH) -> Optional[str]:
    """The store line of `store_state` — DOWNLOAD_LINE while live, SEARCH_LINE during a pre-order — or None in
    prelaunch and for anything that is not one of the three exact names, which reads as prelaunch
    (`normalize_store_state`). `store_line(s) is None` is THE predicate "nothing points at the store": the YouTube
    CTA, the first comment, the end card's App Store CTA (`script_service.end_card_cta`) and its off-store warning
    (`run_service`) all read it."""
    return STORE_LINES.get(normalize_store_state(store_state))


#: The SHORT END CARD of every video (news-v26 — owner decisions 2026-11-28, on Alphabet's 13F spotlight video: "for
#: the final screen, keep it simple like use only "educational,...... not investment advice" sentence and date Nov 28,
#: 2026 only. and move this sentence below. AI only read "Download Caydex on the App Store" only, no need to read the
#: whole disclaim." and, of the CTA, "add a download icon"; then "Every video (Recommended)" — "All company posts and
#: the weekly lesson end the same way. ...") — the captions' own wording then changed too (owner 2026-11-28: the one
#: sentence and the date, `disclaimer_text`). Drawn only by a `video_v3` worker for a run that froze the `short_end`
#: video feature (`script_service`); every other video ends on the disclaimer card (`disclaimer_card`: the same
#: sentence and date in one paragraph, under today's CTA). Code-owned and pinned verbatim
#: (tests/test_marketing_post_copy.py, with the public-copy scan's findings for each line).
#: The one sentence the end card draws under the CTA: DISCLAIMER_SENTENCE, the captions' own.
END_CARD_NOTE = DISCLAIMER_SENTENCE
#: The line the end card's VOICE says, per store state (the owner's explicit 2026-11-28 wording: the value line and
#: SEARCH_LINE keep their rule — never "now", "available", "download" or "free"). "Download" is true only while the
#: app is live; a pre-order page is pre-ordered from, so that state says so; prelaunch (an unset or mistyped store
#: URL) speaks NO line — the end card then draws the claim-free CTA silently. Since the owner's 2026-12-03 decision
#: ("for the last screen. change "Search" to "Download". change for all") every video's last screen also DRAWS the
#: live line, without its full stop (schemas.marketing.VIDEO_DOWNLOAD_CTA, pinned equal) — for a video_v3 holder only
#: (`script_service.end_card_cta`); and since "change the YouTube description and first comment too" (2026-12-03)
#: the live line is also the live STORE LINE of the YouTube description and the first comment — DOWNLOAD_LINE, one
#: constant for all four. A pre-order's store line stays SEARCH_LINE (its spoken line says "Pre-order").
END_CARD_VOICE: Dict[str, str] = {
    STORE_LIVE: DOWNLOAD_LINE,
    STORE_PREORDER: "Pre-order Caydex on the App Store.",
}
#: The store states whose end card draws the DOWNLOAD icon beside its CTA (DESIGN_REVIEW_2 L4: a download glyph on a
#: pre-order page would say what the spoken line was reworded to avoid).
END_CARD_ICON_STATES: Tuple[str, ...] = (STORE_LIVE,)
END_CARD_KEYS: Tuple[str, ...] = ("note", "date", "voice", "icon")


def end_card_date(run_date: date) -> str:
    """The date the end card draws, alone: "Nov 28, 2026" (the captions' own date form, `disclaimer_text`)."""
    return _date_label(run_date)


#: The SOFT last line (owner 2026-12-10, "do B for the last spoken line"): on a LIVE day of an ISO week the test arm
#: names B (`end_card_arm`), the end card's VOICE says what the viewer can do in Caydex, per series, instead of
#: DOWNLOAD_LINE — still "on the App Store", never "download", "now", "free" or "available", never a trade verb
#: ("buy", "bought", "sold"; Congress says "disclosures"), each ≤ 64 characters (the worker's END_VOICE_MAX_CHARS).
#: Keyed by `run_service.series_badge_id` (a template's series, a lesson's template id); anything else the default.
#: Only the SPOKEN line changes: the end card still DRAWS "Download Caydex on the App Store" with its icon (owner
#: 2026-12-03), and the YouTube description and first comment keep DOWNLOAD_LINE. A pre-order keeps its own line.
END_CARD_SOFT_VOICE: Dict[str, str] = {
    "ceo_buys": "Track insider filings like these in Caydex on the App Store.",
    "insider_buys": "Track insider filings like these in Caydex on the App Store.",
    "insider_spotlight": "Track insider filings like these in Caydex on the App Store.",
    "thirteen_f": "Track 13F filings like this in Caydex on the App Store.",
    "thirteen_f_spotlight": "Track 13F filings like this in Caydex on the App Store.",
    "congress_count": "Track Congress disclosures in Caydex on the App Store.",
    # the animated Money Map's last content line already says "Look up how a company makes money, in the app.", and
    # its word cap (money_map_anim.MM_ANIM_NARRATION_WORDS) was measured with the 6-word download line: ≤ 6 words —
    # the already-approved search line (owner decision 6), the soft CTA without "download"
    "money_map": SEARCH_LINE,
    "earnings": "Track earnings reports in Caydex on the App Store.",
    "theme_explainer": "Explore more themes like this in Caydex on the App Store.",
    "company_stakes": "Track company filings like this in Caydex on the App Store.",
}
END_CARD_SOFT_DEFAULT = "Learn more ideas like this in Caydex on the App Store."
#: The test arms: A = DOWNLOAD_LINE (the control), B = the soft line. Alternated by ISO WEEK, never by day (the series
#: are fixed by weekday, so a daily switch would tie the ending to the series) — B on odd ISO weeks.
END_CARD_ARMS: Tuple[str, ...] = ("A", "B")


def end_card_arm(run_date: Any) -> Optional[str]:
    """The last line's test arm of `run_date` ("A" on an even ISO week, "B" on an odd one), None without a date."""
    if not isinstance(run_date, date) or isinstance(run_date, datetime):
        return None
    return "B" if run_date.isocalendar()[1] % 2 == 1 else "A"


def end_card_voice(store_state: Any = STORE_PRELAUNCH, run_date: Any = None, series: Any = None,
                   soft: bool = False) -> Optional[str]:
    """The store line the end card's voice says in `store_state` — None in prelaunch, and for anything that is not
    one of the three exact names (`normalize_store_state`: the state that claims least). On a LIVE day in arm B
    (`end_card_arm(run_date)`) the series' soft line (`END_CARD_SOFT_VOICE`, else END_CARD_SOFT_DEFAULT) — only when
    `soft` is True (the write-time switch MARKETING_END_LINE_AB; off = today's line every week)."""
    state = normalize_store_state(store_state)
    if soft is True and state == STORE_LIVE and end_card_arm(run_date) == "B":
        return END_CARD_SOFT_VOICE.get(series, END_CARD_SOFT_DEFAULT) if isinstance(series, str) \
            else END_CARD_SOFT_DEFAULT
    return END_CARD_VOICE.get(state)


def end_card(run_date: date, store_state: Any = STORE_PRELAUNCH, series: Any = None,
             soft: bool = False) -> Dict[str, Any]:
    """The frozen end-card block (`output.end_card`, sent as the read-back's `end_card`): {"note": END_CARD_NOTE,
    "date": "Nov 28, 2026", "voice": the state's store line or None, "icon": the state draws the download icon}.
    Deterministic and pure; `run_date` must be a date (TypeError otherwise)."""
    if not isinstance(run_date, date) or isinstance(run_date, datetime):
        raise TypeError("end_card: run_date must be a date")
    state = normalize_store_state(store_state)
    return {"note": END_CARD_NOTE, "date": end_card_date(run_date), "voice": end_card_voice(state, run_date, series, soft),
            "icon": state in END_CARD_ICON_STATES}


def end_card_problem(stored: Any, run_date: Any, store_state: Any, series: Any = None) -> Optional[str]:
    """Why `stored` is not exactly the end-card block of `run_date` and `store_state` (`end_card`), or None when it
    is: not an object, other keys, a note, date, voice or icon other than the code-owned ones. Pure; never raises."""
    if not isinstance(stored, dict):
        return "not an object"
    if set(stored) != set(END_CARD_KEYS):
        return "not exactly the keys note, date, voice, icon"
    if not isinstance(run_date, date) or isinstance(run_date, datetime):
        return "no run date to check its date against"
    want = end_card(run_date, store_state, series)
    # 2026-12-10 (the last-line A/B, MARKETING_END_LINE_AB read at WRITE time, so not replayable here): the voice is
    # either the state's own line or — on a live day of arm B — this series' soft line; both code-owned for this day
    soft = end_card_voice(store_state, run_date, series, soft=True)
    for key in END_CARD_KEYS:
        if key == "voice" and stored[key] == soft and type(stored[key]) is type(soft):
            continue
        if stored[key] != want[key] or type(stored[key]) is not type(want[key]):
            return f"its {key} is not the code-owned one for this day and store state"
    return None


def cta_for(field: str, *, allow_x_url: bool = False, store_state: Any = STORE_PRELAUNCH,
            style: str = CAPTION_STYLE_V1) -> Optional[str]:
    """The code-owned call to action of a caption field: the value line, then where to go. TikTok and
    Instagram captions are not clickable ("Link in bio."); X is link-free unless `allow_x_url` (a URL
    makes an X post cost $0.20 instead of $0.015); the YouTube description carries NO link (a Shorts
    description link cannot be tapped, 2026-10-15): while the store state is live or preorder, the
    claim-free PRODUCT_LINE then the state's store line (`store_line`: DOWNLOAD_LINE live since news-v26,
    SEARCH_LINE pre-order) — the store line alone says where, so "on the App Store" is said once (review F7,
    2026-10-16) — and in prelaunch the value line alone (that state's value line IS the product line), with
    no store line; everything else carries its own `/go/<platform>` smart link. The YouTube title carries
    none (the description does)."""
    if field == "youtube_title":
        return None
    if (_style(style, "cta_for") == CAPTION_STYLE_STORY and normalize_store_state(store_state) == STORE_LIVE
            and field != "youtube_description"):
        # story captions (owner 2026-12-11, "still keep the download link"): while the app is live, the store line
        # itself — DOWNLOAD_LINE verbatim, the one "download" the copy rules allow — then where to tap
        if field in ("tiktok", "instagram"):
            return f"{DOWNLOAD_LINE} Link in bio."
        if field == "x":
            return f"{DOWNLOAD_LINE} {go_link('x')}" if allow_x_url else DOWNLOAD_LINE
        return f"{DOWNLOAD_LINE} {go_link(field)}"
    line = value_line(store_state)
    if field in ("tiktok", "instagram"):
        return f"{line} Link in bio."
    if field == "x":
        return f"{line} {go_link('x')}" if allow_x_url else line
    if field == "youtube_description":
        where = store_line(store_state)
        return f"{PRODUCT_LINE} {where}" if where else line
    return f"{line} Learn more: {go_link(field)}"


def go_link(platform: str) -> str:
    """A platform's smart link — the ONE spelling `cta_for` writes and `carries_go_link` reads."""
    return f"{LINK_BASE_URL}/{platform}"


#: A character that would make `.../go/x` the start of a LONGER slug (`.../go/xyz`, `.../go/x_early`).
_SLUG_TAIL_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


def carries_go_link(platform: Any, caption: Any) -> bool:
    """Does `caption` carry `platform`'s OWN smart link — `go_link(platform)` not followed by another
    slug character, so `/go/x` is never `/go/xyz`? Pure; False for a non-string caption or an empty or
    non-string platform. Link-bearing today: bluesky, facebook, linkedin and threads; X only when its
    caption was composed with `allow_x_url`. TikTok and Instagram say "Link in bio.", and the YouTube
    description has carried the App Store line (`store_line`) instead of `/go/youtube` since 2026-10-15 — a
    YouTube caption composed before that still carries the link and still reads True here. The
    publisher opens a campaign's /go early window (`publish_clock`) only for such a post, so a new
    YouTube post opens none: nothing in it can be tapped, so no scanner fetches a link of it."""
    if not isinstance(platform, str) or not platform or not isinstance(caption, str):
        return False
    link = go_link(platform)
    start = 0
    while True:
        i = caption.find(link, start)
        if i < 0:
            return False
        end = i + len(link)
        if end >= len(caption) or caption[end] not in _SLUG_TAIL_CHARS:
            return True
        start = i + 1


def _suffix(field: str, category: str, run_date: date, allow_x_url: bool,
            store_state: Any = STORE_PRELAUNCH, *, authorship: str = AUTHORSHIP_AI,
            style: str = CAPTION_STYLE_V1) -> str:
    _authorship(authorship, "_suffix")
    parts: List[str] = []
    tags = hashtags_for(field, category, style)
    cta = cta_for(field, allow_x_url=allow_x_url, store_state=store_state, style=style)
    # "v1": hashtags → CTA → disclaimer; "story" (owner 2026-12-11): CTA → hashtags → disclaimer, the disclaimer
    # still last (`check_composed`)
    for piece in ((cta, " ".join(tags)) if style == CAPTION_STYLE_STORY else (" ".join(tags), cta)):
        if piece:
            parts.append(piece)
    disc = disclaimer_for(field, run_date, authorship, style=style)
    if disc:
        parts.append(disc)
    return "".join("\n\n" + p for p in parts)


# ── length accounting ─────────────────────────────────────────────────────────

_X_URL_WEIGHT = 23


def _x_char_weight(ch: str) -> int:
    o = ord(ch)
    if o <= 0x10FF or 0x2000 <= o <= 0x200D or 0x2010 <= o <= 0x201F or 0x2032 <= o <= 0x2037:
        return 1
    return 2


_WS_SPLIT_RE = re.compile(r"(\s+)")


def x_weighted_length(text: str) -> int:
    """twitter-text v3 weighting: most Latin = 1, CJK/emoji = 2, any URL = 23. A URL ends at ANY
    whitespace — splitting on spaces alone counted a URL glued to text by a newline character
    by character (over) or swallowed the text after it into its flat 23 (under). Whitespace is
    weighted like any other character."""
    total = 0
    for token in _WS_SPLIT_RE.split(text or ""):
        if token.startswith(("http://", "https://")):
            total += _X_URL_WEIGHT
        else:
            total += _weigh_with_bare_domains(token)
    return total


def _plain_typo(span: str) -> bool:
    """A glued abbreviation ("U.S.dollar", "e.g.the", "vs.the", "U.S.Economy") that X does not
    autolink: counted character by character, as X counts it. Round 3 (W3VAC-10, W3-SWW-3) kept
    its own list of tails known not to be TLDs here; round 4 (residual d) moved that list to
    `tlds.NON_TLD_TAILS` and made the link validator's exemption (`_is_abbreviation_run`) use
    it too, so the two agree: "U.S.markets", "U.S.Markets", "e.g.bank", "i.e.one", "e.g.you" and
    "vs.best" end in real gTLDs X DOES link — the validator rejects them and this counter weighs
    them as URLs. Over-counting costs a `too_long` the repair round can fix; under-counting would
    let X refuse an approved post at publish time."""
    return _is_abbreviation_run(span.lower())


def _domain_spans(token: str) -> List[Tuple[int, int]]:
    """The (start, end) spans of `token` X autolinks as a bare domain ("investor.gov"), without
    overlaps. A glued abbreviation whose tail is known not to be a TLD ("U.S.dollar", "e.g.the")
    is text, not a link (`_plain_typo`)."""
    spans = sorted(m.span() for rx in DOMAIN_SHAPE_RES for m in rx.finditer(token)
                   if not _plain_typo(m.group(0)))
    out: List[Tuple[int, int]] = []
    covered = [False] * len(token)
    for start, end in spans:
        if any(covered[start:end]):
            continue  # the other pattern already counted this domain
        covered[start:end] = [True] * (end - start)
        out.append((start, end))
    return out


def _weigh_with_bare_domains(token: str) -> int:
    """X autolinks a bare domain ("investor.gov") too and counts it as 23 whatever its length.
    The validators reject a domain in a body (`link`) EXCEPT a glued abbreviation whose tail is
    known not to be a TLD (`compliance._is_abbreviation_run`: "U.S.dollar", "e.g.the"); those
    are counted as text (`_plain_typo`), every other domain-shaped span as a URL."""
    spans = _domain_spans(token)
    if not spans:
        return sum(_x_char_weight(c) for c in token)
    covered = [False] * len(token)
    for start, end in spans:
        covered[start:end] = [True] * (end - start)
    rest = sum(_x_char_weight(c) for c, inside in zip(token, covered) if not inside)
    return rest + len(spans) * _X_URL_WEIGHT


def x_link_tokens(text: str) -> List[str]:
    """Every span X would turn into a link — a scheme URL token or a bare domain — in the order
    they appear. The SAME definition `x_weighted_length` counts at 23, so the publisher's
    publish-time URL guard (a post with a URL costs $0.20 instead of $0.015 on X) and the length
    counter can never disagree about what a link is."""
    out: List[str] = []
    for token in _WS_SPLIT_RE.split(text or ""):
        if not token or token.isspace():
            continue
        if token.startswith(("http://", "https://")):
            out.append(token)
            continue
        out.extend(token[start:end] for start, end in _domain_spans(token))
    return out


def measured_length(field: str, text: str) -> int:
    """Length as the platform counts it. Bluesky counts graphemes; code points are always ≥
    graphemes, so counting code points is the conservative choice with no extra dependency."""
    if field == "x":
        return x_weighted_length(text)
    return len(text or "")


def body_budget(field: str, category: str, run_date: date, *, allow_x_url: bool = False,
                store_state: Any = STORE_PRELAUNCH, authorship: str = AUTHORSHIP_AI,
                style: str = CAPTION_STYLE_V1) -> int:
    """Maximum body length for `field` (model-written, or a template's), after the code-owned
    suffix (which carries the run's value line and the authorship's disclaimer, so the budget
    depends on `store_state` and `authorship` too)."""
    _authorship(authorship, "body_budget")
    if field in _COMPUTED_BUDGET:
        # The suffix already starts with its own "\n\n" separator and its length is additive
        # (it is whitespace-separated from the body), so the budget is exactly what is left.
        suffix = _suffix(field, category, run_date, allow_x_url, store_state, authorship=authorship, style=style)
        return max(_MIN_BODY, LIMITS[field] - measured_length(field, suffix))
    return _BODY_CAPS[field]


# ── composition ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ComposedPost:
    platform: str
    title: Optional[str]
    caption: str

    def as_dict(self) -> Dict[str, Optional[str]]:
        return {"platform": self.platform, "title": self.title, "caption": self.caption}


def compose(platform: str, bodies: Dict[str, str], *, category: str, run_date: date,
            allow_x_url: bool = False, store_state: Any = STORE_PRELAUNCH,
            authorship: str = AUTHORSHIP_AI, style: str = CAPTION_STYLE_V1) -> ComposedPost:
    _authorship(authorship, "compose")
    if platform == "youtube":
        desc = bodies["youtube_description"] + _suffix(
            "youtube_description", category, run_date, allow_x_url, store_state, authorship=authorship, style=style)
        return ComposedPost("youtube", bodies["youtube_title"], desc)
    return ComposedPost(
        platform, None,
        bodies[platform] + _suffix(platform, category, run_date, allow_x_url, store_state,
                                   authorship=authorship, style=style),
    )


def _forbidden_chars(field: str, text: Optional[str]) -> List[Violation]:
    bad = FORBIDDEN_CHARS.get(field)
    if not bad or not text:
        return []
    found = [c for c in bad if c in text]   # ≤ 12 linear `in` scans
    if not found:
        return []
    brackets = [c for c in found if c not in _LINE_BREAKS]
    fixes = []
    if brackets:
        # Not "beats": the commonest '>' line in finance copy ("time in the market > timing
        # the market") becomes a famous saying with it (round 2, w2ww-3).
        fixes.append(f"{' and '.join(repr(c) for c in brackets)} is refused - rephrase it in "
                     "plain words, or use an arrow (→)")
    if len(brackets) < len(found):
        fixes.append("a line break is refused - keep the title on one line")
    return [Violation(field, "platform_forbidden_char", "; ".join(fixes))]


def check_composed(post: ComposedPost, run_date: date, authorship: str = AUTHORSHIP_AI, *,
                   video: Optional[bool] = None, style: str = CAPTION_STYLE_V1) -> List[Violation]:
    """The composed caption ends with its disclaimer (`disclaimer_for`: since news-v26 the one sentence and the run's
    date, whatever the authorship or format) exactly once, fits the platform, and carries no character the
    platform's API refuses (`FORBIDDEN_CHARS`). A template post also must not carry an AI line
    ("authorship_mismatch"): it would claim an AI wrote what a template wrote. `video` (Batch 3) is checked as
    `disclaimer_for` checks it — None, the per-platform rule; True, an EXTRA video post's caption."""
    who = _authorship(authorship, "check_composed")
    out: List[Violation] = []
    field = "youtube_description" if post.platform == "youtube" else post.platform
    disc = disclaimer_for(field, run_date, who, video=video, style=style)
    if disc and (not post.caption.endswith(disc) or post.caption.count(disc) != 1):
        out.append(Violation(post.platform, "disclaimer_missing", "must end with the disclaimer once"))
    n = measured_length(field, post.caption)
    if n > LIMITS[field]:
        out.append(Violation(post.platform, "over_platform_limit", f"{n} > {LIMITS[field]}"))
    out.extend(_forbidden_chars(field, post.caption))
    if post.platform == "youtube":
        t = measured_length("youtube_title", post.title or "")
        if not post.title or t > LIMITS["youtube_title"]:
            out.append(Violation("youtube", "over_platform_limit", f"title {t}"))
        out.extend(_forbidden_chars("youtube_title", post.title))
    if who == AUTHORSHIP_TEMPLATE:
        text = f"{post.title or ''}\n{post.caption}".casefold()
        said = [line for line in AI_DISCLOSURES if line.casefold() in text]
        if said:
            out.append(Violation(post.platform, "authorship_mismatch",
                                 f"a template post says {said[0]!r} - its words are a template's"))
    return out


def extra_video_caption(platform: str, caption: str, run_date: date, authorship: str = AUTHORSHIP_AI) -> str:
    """The caption of `platform`'s EXTRA video post (Batch 3, 2026-10-20): its OWN accepted `caption` — the one
    `compose` wrote and `check_composed` passed — with the code-owned disclaimer at its end swapped for the one an
    extra VIDEO post ends with (`disclaimer_for(..., video=True)`). Since news-v26 (owner 2026-11-28: one sentence and
    the date on every caption) the two are the same, so the extra caption IS the accepted caption, character for
    character: no new model text, nothing for the judge to read, and the first line (where the template rules forbid
    a person's name) is the accepted one.

    ValueError — never a guessed caption — when `platform` is not one of EXTRA_VIDEO_FIELDS; when `caption` is
    not a string ending, exactly once, with the disclaimer of `run_date` (a caption this module did not compose,
    another day's, or one composed before news-v26 with the old per-authorship wording); for an unknown authorship;
    or when the caption fails `check_composed(video=True)` (the codes are named). Pure; the messages never carry
    caption text."""
    who = _authorship(authorship, "extra_video_caption")
    if not isinstance(platform, str) or platform not in EXTRA_VIDEO_FIELDS:
        raise ValueError(f"extra_video_caption: {str(platform)[:40]!r} takes no extra video post "
                         f"(one of {EXTRA_VIDEO_FIELDS})")
    if not isinstance(run_date, date) or isinstance(run_date, datetime):
        raise ValueError(f"extra_video_caption: run_date must be a date, not {type(run_date).__name__}")
    # news-v31: the caption's own style is the one whose code-owned disclaimer it ends with ("v1" first; the two
    # sentences differ, so at most one matches)
    style = next((st for st in CAPTION_STYLES
                  if isinstance(caption, str) and caption.endswith(disclaimer_for(platform, run_date, who, style=st)
                                                                   or "\0")), CAPTION_STYLE_V1)
    text = disclaimer_for(platform, run_date, who, style=style)
    if not isinstance(caption, str) or not text or not caption.endswith(text) or caption.count(text) != 1:
        raise ValueError(f"extra_video_caption: the {platform} caption does not end, once, with its "
                         f"disclaimer of {run_date.isoformat()}")
    out = caption[:len(caption) - len(text)] + disclaimer_for(platform, run_date, who, video=True, style=style)
    problems = check_composed(ComposedPost(platform, None, out), run_date, who, video=True, style=style)
    if problems:
        raise ValueError(f"extra_video_caption: the {platform} video caption fails its checks "
                         f"({', '.join(sorted({v.code for v in problems}))})")
    return out
