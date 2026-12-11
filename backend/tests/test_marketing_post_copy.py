"""
Adversarial tests for the code-owned half of every public post
(`app/services/marketing/post_copy.py`): disclaimer, call to action, hashtags, length budgets.

Pinned promises (module docstring, rules/marketing.md §1, Phase 2 plan §6):
* every composed caption ENDS with its disclaimer, exactly once — since news-v26 (owner 2026-11-28: "i just want
  "Educational, impersonal information — not investment advice." And Date. that's all.") the one sentence and the
  run's date on every field, platform, format and authorship; publisher is "Caydex" (the developer is an Apple
  Individual account and terms.html says "operated by Caydex") — never "Caydex Inc.", never "financial
  advisor";
* CTA per platform, opened by ONE code-owned VALUE LINE saying what Caydex is, worded by the
  store state threaded in (prelaunch the claim-free "Caydex: AI research on public companies.",
  preorder "… — pre-order on the App Store.", live "… — on the App Store."; anything unknown words
  as prelaunch, the line that claims least): TikTok/Instagram the line + "Link in bio."; X the line alone, link-free
  unless allowed; the YouTube description NO link since 2026-10-15 (a Shorts description link cannot be
  tapped) — while live/preorder the claim-free PRODUCT LINE ("Caydex: AI research on public
  companies.") + the App Store SEARCH LINE, which says where on its own, so "on the App Store" is said
  once (review F7, 2026-10-16), and in prelaunch the line alone; everything else the line + its own
  https://caydexinvest.com/go/<platform> smart link; the YouTube title carries none. Nothing scans the
  value line, the product line or the search line at runtime (compliance, grounding and the judge read
  only model text), so they are pinned verbatim here and run through the public-copy scan — those
  tests are their ONLY guard;
* `carries_go_link` is exactly the set of captions that carry their own /go link (the publisher
  opens a campaign's early /go window only for those) — no longer the YouTube description;
* hashtags only from the curated constants (a model-written tag is how names and tickers get in);
* the X/Threads/Bluesky body budget is the platform limit minus the code-owned suffix (value line
  included, so it depends on the store state), measured the way the platform counts (X: URL = 23,
  CJK/emoji = 2), and nothing is ever sliced;
* Batch 3 (2026-10-20): the per-FORMAT disclaimer — `disclaimer_for(video=True)`; `extra_video_caption` swaps ONLY
  the code-owned disclaimer of a Facebook / LinkedIn / Threads caption (refusing anything else) — since news-v26 the
  same one sentence and date, so the extra caption is the accepted caption; the two digests computed before Batch 3
  and the restyle come back exactly when the old disclaimers are written back (`_as_before_news_v26`): nothing but
  the disclaimer moved.

A test marked `# BUG:` asserts the promised behaviour and fails today.

Category 1 (pure): no network, no Supabase.
"""

from __future__ import annotations

import html
import json
import re
import string
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

import pytest

from app.schemas.marketing import POST_PLATFORMS
from app.services.marketing import post_copy as pc
from app.services.marketing.compliance import clean, scan_text

BACKEND = Path(__file__).resolve().parents[1]
TERMS_HTML = BACKEND / "app" / "templates" / "legal" / "terms.html"

DATE = date(2026, 9, 23)
STATES = pc.STORE_STATES
COMPUTED = ("x", "threads", "bluesky")
VIDEO_FIELDS = ("tiktok", "youtube_description", "instagram")
CATEGORIES = ("blueprints", "battles", "valueTraps", "foundation", "analysis", "strategies",
              "mastery", "unknown-category", "")
HOSTILE_CATEGORIES = ("#warrenbuffett", "buffett", "$AAPL", "valueTraps ", "BLUEPRINTS",
                      "link in bio", "\u0000")

BODIES = {
    "tiktok": "Three habits that quietly compound over a decade.",
    "youtube_title": "Three habits that compound",
    "youtube_description": "A short lesson on habits that compound over time.",
    "instagram": "Three habits that quietly compound.",
    "facebook": "Three habits that quietly compound over a decade.",
    "x": "Three habits that quietly compound.",
    "threads": "Three habits that quietly compound.",
    "bluesky": "Three habits that quietly compound.",
    "linkedin": "Three habits that quietly compound over a decade.",
}

CURATED_TAGS = frozenset(pc._CATEGORY_TAG.values()) | frozenset(pc._BASE_TAGS) | {"#investing"}


def _field(platform: str) -> str:
    return "youtube_description" if platform == "youtube" else platform


def _body_of_length(field: str, n: int, unit: str = "a") -> str:
    """A body whose platform-measured length is exactly `n` (unit weight must divide n)."""
    w = pc.measured_length(field, unit)
    body = unit * (n // w) + "a" * (n % w)
    assert pc.measured_length(field, body) == n
    return body


# ── the table itself ─────────────────────────────────────────────────────────


def test_every_caption_field_has_a_limit_and_every_platform_is_a_known_outlet():
    assert set(pc.LIMITS) == set(pc.CAPTION_FIELDS)
    assert set(pc.PLATFORMS) <= set(POST_PLATFORMS)
    assert pc.LIMITS["x"] == 280
    assert pc.LIMITS["bluesky"] == 300
    assert pc.LIMITS["threads"] == 500
    assert pc.LIMITS["youtube_title"] == 100


def test_every_body_cap_leaves_room_under_the_limit():
    for field in pc.CAPTION_FIELDS:
        assert 0 < pc.body_budget(field, "blueprints", DATE) <= pc.LIMITS[field], field


# ── disclaimer ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("platform", pc.PLATFORMS)
@pytest.mark.parametrize("category", ["blueprints", "foundation", "unknown-category"])
@pytest.mark.parametrize("allow_x_url", [False, True])
@pytest.mark.parametrize("state", STATES)
def test_disclaimer_is_present_exactly_once_and_last(platform, category, allow_x_url, state):
    post = pc.compose(platform, BODIES, category=category, run_date=DATE, allow_x_url=allow_x_url,
                      store_state=state)
    disc = pc.disclaimer_for(_field(platform), DATE)
    assert disc
    assert post.caption.endswith(disc)
    assert post.caption.count(disc) == 1
    assert post.caption.startswith(BODIES[_field(platform)])   # never sliced
    assert pc.check_composed(post, DATE) == []


def test_youtube_title_carries_no_disclaimer_the_description_does():
    assert pc.disclaimer_for("youtube_title", DATE) is None
    post = pc.compose("youtube", BODIES, category="blueprints", run_date=DATE)
    assert post.title == BODIES["youtube_title"]
    assert post.caption.endswith(pc.disclaimer_for("youtube_description", DATE))


#: news-v26 (owner decision 2026-11-28: "i just want "Educational, impersonal information — not investment advice."
#: And Date. that's all."): the ONE sentence every caption ends with (and the video's last card draws), the date after.
_SENTENCE = "Educational, impersonal information — not investment advice."
#: Everything a disclaimer said until news-v25 that the owner removed — none of it may come back into the code-owned
#: disclaimer (the value line, a separate paragraph, still names the publisher: "Caydex: AI research …").
_REMOVED_CLAUSES = ("Caydex", "not a recommendation", "not an offer", "Investing involves risk", "loss of principal",
                    "Written with AI assistance", "AI-assisted", "Script and narration generated with AI",
                    "narration voiced with AI", "Built by a fixed template", "Not affiliated with anyone named",
                    "Educational only")


@pytest.mark.parametrize("field", pc.CAPTION_FIELDS)
@pytest.mark.parametrize("authorship", pc.AUTHORSHIPS)
def test_news_v26_every_field_ends_with_the_one_sentence_and_the_date(field, authorship):
    got = pc.disclaimer_for(field, DATE, authorship)
    if field == "youtube_title":
        assert got is None
        return
    assert got == f"{_SENTENCE} Sep 23, 2026" == pc.disclaimer_text(DATE)
    assert pc.disclaimer_for(field, DATE, authorship, video=None) == got
    if field != "x":                     # every field that can carry the video words it the same way
        assert pc.disclaimer_for(field, DATE, authorship, video=True) == got
    if field not in VIDEO_FIELDS:        # ... and a picture or text post too
        assert pc.disclaimer_for(field, DATE, authorship, video=False) == got


def _all_disclaimers(run_date: date):
    """Every disclaimer the module writes since news-v26: the captions' (`disclaimer_text`, which every field's
    `disclaimer_for` returns) and the video card's, for either authorship — the same string."""
    return {"caption": pc.disclaimer_text(run_date), "card": pc.disclaimer_card(run_date),
            "card_template": pc.disclaimer_card(run_date, "template")}


@pytest.mark.parametrize("variant", ["caption", "card", "card_template"])
def test_disclaimer_content(variant):
    d = _all_disclaimers(DATE)[variant]
    low = d.lower()
    assert d == f"{_SENTENCE} Sep 23, 2026"
    assert "not investment advice" in low
    for gone in _REMOVED_CLAUSES:
        assert gone.casefold() not in d.casefold(), gone
    assert not re.search(r"\bAI\b", d)
    for banned in ("financial advisor", "financial adviser", "investment advisor",
                   "investment adviser"):
        assert banned not in low
    assert not re.search(r"caydex,?\s+inc", low)


def test_news_v26_the_disclaimer_refuses_a_datetime_or_a_non_date():
    from datetime import datetime

    for junk in (datetime(2026, 9, 23, 12, 0), "2026-09-23", None, 20260923):
        with pytest.raises(ValueError, match="run_date"):
            pc.disclaimer_text(junk)
        with pytest.raises(ValueError, match="run_date"):
            pc.disclaimer_card(junk)


def test_publisher_is_caydex():
    assert pc.PUBLISHER == "Caydex"


def test_news_v26_video_and_text_share_the_one_disclaimer():
    """Until news-v25 a narrated video said "Script and narration generated with AI" and a text post "Written with AI
    assistance"; since the owner's decision both end with the one sentence and the date, and the AI disclosure is
    the platforms' own flag (`made_with_ai`, unchanged — owner: "Keep them on (Recommended)")."""
    for field in pc.EXTRA_VIDEO_FIELDS:
        assert pc.disclaimer_for(field, DATE, video=True) == pc.disclaimer_for(field, DATE, video=False)
    for field in VIDEO_FIELDS:
        assert pc.disclaimer_for(field, DATE) == pc.disclaimer_text(DATE)
    assert pc.made_with_ai("ai", "text") and pc.made_with_ai("ai", "video") and pc.made_with_ai("template", "video")
    assert not pc.made_with_ai("template", "text") and not pc.made_with_ai("template", "image")


@pytest.mark.parametrize("run_date, label", [
    (date(2026, 9, 23), "Sep 23, 2026"),
    (date(2027, 1, 5), "Jan 5, 2027"),
    (date(2028, 2, 29), "Feb 29, 2028"),
])
def test_dated_variants_carry_the_run_date(run_date, label):
    assert pc.disclaimer_text(run_date) == f"{_SENTENCE} {label}"
    assert pc.disclaimer_card(run_date) == pc.disclaimer_card(run_date, "template") == f"{_SENTENCE} {label}"
    assert pc.end_card_date(run_date) == label


def test_a_caption_checked_against_another_date_fails():
    post = pc.compose("tiktok", BODIES, category="blueprints", run_date=DATE)
    assert "disclaimer_missing" in [v.code for v in pc.check_composed(post, date(2026, 9, 24))]


# ── publisher ↔ terms.html ──────────────────────────────────────────────────


def _terms_text(path: Path = None) -> str:
    raw = (path or TERMS_HTML).read_text(encoding="utf-8")
    raw = re.sub(r"<!--.*?-->", " ", raw, flags=re.S)          # comments say nothing binding
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    return re.sub(r"\s+", " ", text)


def test_terms_names_the_publisher_the_disclaimer_uses():
    text = _terms_text()
    assert pc.PUBLISHER in text
    assert f"operated by {pc.PUBLISHER}" in text


def test_no_caydex_inc_anywhere():
    pattern = re.compile(r"caydex,?\s+inc(?:\.|orporated|\b)", re.IGNORECASE)
    assert not pattern.search(_terms_text())
    texts = list(_all_disclaimers(DATE).values()) + [pc.PUBLISHER]
    texts += [pc.compose(p, BODIES, category="blueprints", run_date=DATE).caption
              for p in pc.PLATFORMS]
    # The value line names the publisher too ("Caydex: AI research …"), in every store state.
    texts += [pc.value_line(s) for s in STATES]
    texts += [pc.compose(p, BODIES, category="blueprints", run_date=DATE, allow_x_url=a,
                         store_state=s).caption
              for p in pc.PLATFORMS for s in STATES for a in (False, True)]
    for t in texts:
        assert not pattern.search(t), t


# ── call to action ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("field", ["tiktok", "instagram"])
def test_non_clickable_platforms_say_link_in_bio(field, state):
    expected = f"{pc.value_line(state)} Link in bio."
    assert pc.cta_for(field, store_state=state) == expected
    assert pc.cta_for(field, allow_x_url=True, store_state=state) == expected
    assert "http" not in expected and "/go/" not in expected and pc.x_link_tokens(expected) == []


@pytest.mark.parametrize("field", ["tiktok", "instagram"])
def test_the_default_cta_is_the_prelaunch_line(field):
    """No state passed = prelaunch: the line that claims least (`cta_for`'s default)."""
    assert pc.cta_for(field) == "Caydex: AI research on public companies. Link in bio."
    assert pc.cta_for("x") == "Caydex: AI research on public companies."


@pytest.mark.parametrize("state", STATES)
def test_x_is_link_free_unless_allowed(state):
    assert pc.cta_for("x", store_state=state) == pc.value_line(state)
    caption = pc.compose("x", BODIES, category="blueprints", run_date=DATE, store_state=state).caption
    assert "http" not in caption and "caydexinvest" not in caption
    assert pc.x_link_tokens(caption) == []
    assert pc.cta_for("x", allow_x_url=True, store_state=state) == (
        f"{pc.value_line(state)} https://caydexinvest.com/go/x")
    caption = pc.compose("x", BODIES, category="blueprints", run_date=DATE, allow_x_url=True,
                         store_state=state).caption
    assert pc.x_link_tokens(caption) == ["https://caydexinvest.com/go/x"]


@pytest.mark.parametrize("state", STATES)
def test_youtube_title_has_no_cta_and_the_description_carries_the_store_line_never_a_link(state):
    """Owner decision 6 (2026-10-15): a Shorts description link cannot be tapped, so the description
    says where to get the app instead — while the app is on the store (live / preorder) the claim-free
    product line, then the store line, which says where on its own (review F7, 2026-10-16: the live /
    pre-order value line before it said "on the App Store" twice): news-v26 (owner 2026-12-03, "change the
    YouTube description and first comment too") "Download Caydex on the App Store." live, "Search Caydex on
    the App Store." during a pre-order (it cannot be downloaded); in prelaunch (an unset or mistyped store
    URL) the value line alone, which is the product line."""
    assert pc.cta_for("youtube_title", store_state=state) is None
    assert pc.cta_for("youtube_title", allow_x_url=True, store_state=state) is None
    expected = {"prelaunch": pc.value_line(state),
                "preorder": "Caydex: AI research on public companies. Search Caydex on the App Store.",
                "live": "Caydex: AI research on public companies. Download Caydex on the App Store."}[state]
    for allow in (False, True):
        cta = pc.cta_for("youtube_description", allow_x_url=allow, store_state=state)
        assert cta == expected
        assert cta.startswith(pc.PRODUCT_LINE)
        assert "http" not in cta and "caydexinvest" not in cta and "/go/" not in cta
        assert pc.x_link_tokens(cta) == []
        assert not any(c in cta for c in pc.FORBIDDEN_CHARS["youtube_description"])


@pytest.mark.parametrize("field, campaign", [
    ("facebook", "facebook"), ("threads", "threads"),
    ("bluesky", "bluesky"), ("linkedin", "linkedin"), ("x", "x"),
])
@pytest.mark.parametrize("state", STATES)
def test_smart_link_cta_shape(field, campaign, state):
    cta = pc.cta_for(field, allow_x_url=True, store_state=state)
    (url,) = re.findall(r"https?://\S+", cta)
    u = urlparse(url)
    assert u.scheme == "https"
    assert u.netloc == "caydexinvest.com"
    assert u.path == f"/go/{campaign}"
    assert not u.query and not u.fragment
    assert re.fullmatch(r"[a-z0-9_-]{1,40}", campaign)
    assert campaign in POST_PLATFORMS
    # The link is the CTA's LAST token (nothing glued after it) and the value line opens it.
    assert cta.endswith(url) and cta.startswith(pc.value_line(state))
    assert url == pc.go_link(campaign)


@pytest.mark.parametrize("field", [f for f in pc.CAPTION_FIELDS if f != "x"])
@pytest.mark.parametrize("state", STATES)
def test_allow_x_url_changes_only_x(field, state):
    assert pc.cta_for(field, store_state=state) == pc.cta_for(field, allow_x_url=True, store_state=state)


@pytest.mark.parametrize("platform", pc.PLATFORMS)
@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("allow_x_url", [False, True])
def test_the_cta_is_in_the_composed_caption(platform, state, allow_x_url):
    caption = pc.compose(platform, BODIES, category="blueprints", run_date=DATE,
                         allow_x_url=allow_x_url, store_state=state).caption
    cta = pc.cta_for(_field(platform), allow_x_url=allow_x_url, store_state=state)
    assert cta, platform   # every platform's caption field has a CTA (only the YouTube TITLE has none)
    assert caption.count(cta) == 1


# ── the value line: what Caydex is, worded by the store state ─────────────────
#
# Code-owned copy that NO runtime check scans: writer_service scans each model BODY before it is
# composed, check_composed checks only the disclaimer / length / refused characters, the judge reads
# only model text and create_posts copies the composed captions word for word. These tests are the
# line's only compliance guard — keep them strict (exact scan result, exact wording).

#: Owner wording (2026-10-05). Changing a line must be a deliberate edit HERE, and the new line must
#: pass test_every_value_line_passes_the_public_copy_scan unchanged. The prelaunch line lost its
#: "— coming soon to iPhone." on 2026-10-07 (review): the app is live, so prelaunch now means an unset
#: or mistyped store URL, and a caption must never call a released app "coming soon".
_VALUE_GOLDEN = {
    "prelaunch": "Caydex: AI research on public companies.",
    "preorder": "Caydex: AI research on public companies — pre-order on the App Store.",
    "live": "Caydex: AI research on public companies — on the App Store.",
}


def test_the_store_state_names_are_pinned():
    assert (pc.STORE_PRELAUNCH, pc.STORE_PREORDER, pc.STORE_LIVE) == ("prelaunch", "preorder", "live")
    assert pc.STORE_STATES == ("prelaunch", "preorder", "live")
    assert pc.VALUE_PRODUCT == "Caydex: AI research on public companies"


def test_smart_link_decides_with_the_same_three_names():
    """smart_link spells the names as its OWN literals (the request path never imports this module);
    a drift there (say "pre-order") would make every caption silently claim the prelaunch line."""
    from app.services.marketing import smart_link

    assert (smart_link.STORE_PRELAUNCH, smart_link.STORE_PREORDER, smart_link.STORE_LIVE) == (
        pc.STORE_PRELAUNCH, pc.STORE_PREORDER, pc.STORE_LIVE)
    assert {smart_link.STORE_PRELAUNCH, smart_link.STORE_PREORDER, smart_link.STORE_LIVE} == set(pc.STORE_STATES)


@pytest.mark.parametrize("state", sorted(_VALUE_GOLDEN))
def test_the_value_line_is_pinned_verbatim(state):
    assert set(_VALUE_GOLDEN) == set(pc.STORE_STATES)
    assert pc.value_line(state) == _VALUE_GOLDEN[state]
    if state == pc.STORE_PRELAUNCH:
        assert pc.value_line(state) == pc.VALUE_PRODUCT + "."
    else:
        assert pc.value_line(state).startswith(pc.VALUE_PRODUCT + " — ")


def test_the_prelaunch_line_makes_no_availability_claim():
    """Review 2026-10-07: prelaunch is reached after the release only through an unset or mistyped
    MARKETING_APP_STORE_URL, so its line may say what Caydex is and nothing about where or when."""
    low = pc.value_line(pc.STORE_PRELAUNCH).lower()
    for word in ("soon", "store", "iphone", "order", "launch", "coming", "app", "ios", "release"):
        assert not re.search(rf"(?<![a-z]){word}(?![a-z])", low), word


def test_the_default_value_line_is_prelaunch():
    assert pc.value_line() == _VALUE_GOLDEN["prelaunch"]
    assert pc.normalize_store_state(pc.STORE_PRELAUNCH) == "prelaunch"


def test_the_product_line_is_the_claim_free_prelaunch_line():
    """The PRODUCT_LINE opens the YouTube description's CTA in EVERY state (review F7, 2026-10-16), so it
    must claim nothing about where or when: it is the prelaunch value line, character for character —
    which test_the_prelaunch_line_makes_no_availability_claim and the scans below hold to that."""
    assert pc.PRODUCT_LINE == "Caydex: AI research on public companies." == _VALUE_GOLDEN["prelaunch"]
    assert pc.PRODUCT_LINE == pc.value_line(pc.STORE_PRELAUNCH) == pc.VALUE_PRODUCT + "."
    for state in (pc.STORE_PREORDER, pc.STORE_LIVE):   # never a store-claiming line
        assert pc.PRODUCT_LINE != pc.value_line(state) and "App Store" in pc.value_line(state)


#: What follows the value line in each caption field's CTA (design WORDING, 2026-10-05), as
#: (allow_x_url off, allow_x_url on): TikTok and Instagram " Link in bio."; X the line ALONE, or the
#: line + " " + its /go link only with allow_x_url; every other field but the YouTube description
#: " Learn more: " + its own /go link. The YouTube description has its own whole CTA
#: (`_YOUTUBE_CTA_GOLDEN`); the YouTube title has no CTA at all.
_CTA_TAILS = {
    "tiktok": (" Link in bio.", " Link in bio."),
    "instagram": (" Link in bio.", " Link in bio."),
    "x": ("", " https://caydexinvest.com/go/x"),
    "facebook": (" Learn more: https://caydexinvest.com/go/facebook",) * 2,
    "threads": (" Learn more: https://caydexinvest.com/go/threads",) * 2,
    "bluesky": (" Learn more: https://caydexinvest.com/go/bluesky",) * 2,
    "linkedin": (" Learn more: https://caydexinvest.com/go/linkedin",) * 2,
}
#: The YouTube description's whole CTA per state, with no link (owner decision 6, 2026-10-15): while the
#: app is on the store (live / preorder) the claim-free product line + the store line — the store line
#: alone says where, so "on the App Store" is said ONCE (review F7, 2026-10-16: the value line before it
#: said it too) — and in prelaunch the value line alone (the product line), with no store line. news-v26
#: (owner 2026-12-03, "change the YouTube description and first comment too"): "Download …" live; a
#: pre-order keeps "Search …".
_YOUTUBE_CTA_GOLDEN = {
    "prelaunch": "Caydex: AI research on public companies.",
    "preorder": "Caydex: AI research on public companies. Search Caydex on the App Store.",
    "live": "Caydex: AI research on public companies. Download Caydex on the App Store.",
}


@pytest.mark.parametrize("allow_x_url", [False, True])
@pytest.mark.parametrize("state", STATES)
def test_every_cta_is_pinned_verbatim(state, allow_x_url):
    """Every field's whole CTA, character for character, in every state. The computed budgets pin
    only the X / Threads / Bluesky CTA LENGTHS; this pins the words of the Facebook, LinkedIn and
    YouTube-description CTAs too — code-owned copy nothing scans at runtime."""
    assert set(_CTA_TAILS) | {"youtube_title", "youtube_description"} == set(pc.CAPTION_FIELDS)
    assert set(_YOUTUBE_CTA_GOLDEN) == set(pc.STORE_STATES)
    for field, tails in _CTA_TAILS.items():
        assert pc.cta_for(field, allow_x_url=allow_x_url, store_state=state) == (
            _VALUE_GOLDEN[state] + tails[allow_x_url]), field
    assert pc.cta_for("youtube_description", allow_x_url=allow_x_url, store_state=state) == (
        _YOUTUBE_CTA_GOLDEN[state])
    assert pc.cta_for("youtube_title", allow_x_url=allow_x_url, store_state=state) is None


#: Words a line about the app must never carry: a recommendation / performance / data-vendor word,
#: an availability claim the store page may not back ("now", "available", "download", "get it",
#: "free" — the live line must stay true on a pre-order page), or AI hype ("AI-powered picks").
_VALUE_DENYLIST = ("pick", "signal", "guarantee", "return", "profit", "beat", "advice", "recommend",
                   "fmp", "financial modeling prep", "download", "free", "now", "available", "get",
                   "powered", "invest", "buy", "sell", "stock", "price")


#: What the public-copy scan may find in each code-owned value line: the brand, and — on the PRE-ORDER
#: line only — its own App Store call to action. `compliance._APP_STORE_CTA_RE`'s availability shapes
#: (2026-10-07) exist to keep that claim out of MODEL text; this code-owned line is the one place
#: allowed to make it. Anything else (a pick, a return, a person) is a finding.
_VALUE_SCAN = {
    "prelaunch": [("brand_mention", "caydex")],
    "live": [("brand_mention", "caydex")],
    "preorder": [("brand_mention", "caydex"), ("brand_mention", " - pre-order on the app store")],
}


@pytest.mark.parametrize("state", STATES)
def test_every_value_line_passes_the_public_copy_scan(state):
    line = pc.value_line(state)
    # Strict: the brand (and the pre-order line's own store CTA) is all the scan finds, in every mode.
    assert [(v.code, v.detail) for v in scan_text("f", clean(line), allow_emoji=True)] == _VALUE_SCAN[state]
    assert [(v.code, v.detail) for v in scan_text("f", clean(line), allow_emoji=False,
                                                  strict_instruments=True)] == _VALUE_SCAN[state]
    assert [(v.code, v.detail) for v in scan_text("f", clean(line), allow_emoji=False,
                                                  strict_instruments=False)] == _VALUE_SCAN[state]
    assert clean(line) == line                       # what is stored is what was pinned
    assert not re.search(r"[0-9%$]", line)           # no number, no price, no percentage
    assert pc.x_link_tokens(line) == []              # no link X would weigh or bill
    assert not any(c in line for c in pc.FORBIDDEN_CHARS["youtube_title"])
    assert line.count("\n") == 0
    low = line.lower()
    for word in _VALUE_DENYLIST:
        assert not re.search(rf"(?<![a-z]){re.escape(word)}", low), (state, word)


@pytest.mark.parametrize("state", STATES)
def test_every_value_line_scans_clean_under_every_items_own_settings(state):
    """The line rides on EVERY item's captions, so it must pass the scan exactly as a body of that
    item would be scanned (`writer_service._scan`: the item's strict-instrument mode, its company
    terms and its fact-sheet words). The bare scan is not enough: a tier-2 word beside a name only
    an item's OWN terms know ("… on Kirkland, a discount brand …") scans clean there and is a
    class_b_evaluative verdict on the Costco, Apple and NVIDIA case studies' posts."""
    from app.services.marketing import content_pool

    line = clean(pc.value_line(state))
    items = [content_pool.get_item(k) for k in content_pool.eligible_keys()]
    # Anti-vacuity: both kinds, with their different strict modes, are really scanned.
    assert len(items) >= 30
    assert {i.kind for i in items} == {content_pool.MONEY_MOVES, content_pool.JOURNEY}
    assert any(i.company_terms for i in items)
    for item in items:
        got = scan_text("x", line, allow_emoji=True,
                        strict_instruments=content_pool.strict_instruments(item.kind),
                        company_terms=item.company_terms, sheet_words=item.grounding.tokens)
        assert [(v.code, v.detail) for v in got] == _VALUE_SCAN[state], (state, item.key)


# ── the store line: what to do on the App Store where a link cannot be tapped (2026-10-15; 2026-12-03) ─
#
# Code-owned copy like the value line, carried in two places and only while the store state is live or
# preorder: the YouTube description's CTA (a Shorts description link cannot be tapped) and the automatic
# first comment `create_posts` stamps for the Upload-Post platforms the owner lists. Nothing scans
# either at runtime — these tests are its only guard.
#
# news-v26 (owner 2026-12-03: "change the YouTube description and first comment too"): the LIVE store line
# is "Download Caydex on the App Store." — the end card's live voice line, ONE constant (DOWNLOAD_LINE). The
# PRE-ORDER store line stays "Search Caydex on the App Store." (owner decision 6, 2026-10-15). The owner's
# wording rule (never "now", "available", "download" or "free") is overridden for the live line ONLY, for
# the word "download" ONLY; the value line and the search line keep it whole.

#: Owner wording (decision 6, 2026-10-15; never "now", "available", "download" or "free"). Changing it
#: must be a deliberate edit HERE, and the new line must pass the scans below unchanged.
_SEARCH_GOLDEN = "Search Caydex on the App Store."
#: Owner wording (news-v26, 2026-12-03: "change the YouTube description and first comment too").
_DOWNLOAD_GOLDEN = "Download Caydex on the App Store."
_STORE_GOLDEN = {"live": _DOWNLOAD_GOLDEN, "preorder": _SEARCH_GOLDEN, "prelaunch": None}
#: What the public-copy scan may find in each store line, in every mode: the brand — and, in the LIVE line
#: only, the word "download" (`compliance.BRAND_TERMS`, which keeps a MODEL "download" out of every body);
#: this code-owned line is the one place allowed to say it (the owner's override). Nothing else.
_STORE_SCAN = {
    _SEARCH_GOLDEN: [("brand_mention", "caydex")],
    _DOWNLOAD_GOLDEN: [("brand_mention", "download"), ("brand_mention", "caydex")],
}
#: The owner's override, word by word: the one denylist word each store line may say.
_STORE_DENYLIST_OVERRIDE = {_SEARCH_GOLDEN: (), _DOWNLOAD_GOLDEN: ("download",)}


def _denylist_for(line: str):
    return tuple(w for w in _VALUE_DENYLIST if w not in _STORE_DENYLIST_OVERRIDE[line])


def test_the_store_lines_are_pinned_verbatim():
    assert pc.SEARCH_LINE == _SEARCH_GOLDEN
    assert pc.DOWNLOAD_LINE == _DOWNLOAD_GOLDEN
    assert pc.STORE_LINES == {pc.STORE_PREORDER: _SEARCH_GOLDEN, pc.STORE_LIVE: _DOWNLOAD_GOLDEN}
    assert pc.STORE_LINE_STATES == (pc.STORE_PREORDER, pc.STORE_LIVE) == tuple(pc.STORE_LINES)
    # ONE constant, never two spellings: the live store line IS the end card's live voice line.
    assert pc.END_CARD_VOICE[pc.STORE_LIVE] is pc.DOWNLOAD_LINE
    # The override is the live line's alone: the other three denylist checks keep "download".
    assert "download" in _VALUE_DENYLIST and _STORE_DENYLIST_OVERRIDE[_SEARCH_GOLDEN] == ()


def test_the_old_search_line_api_is_gone():
    """news-v26 renamed the per-state lookup: a caller still asking for `search_line` would quietly keep
    "Search …" on a live day, so the old names must not exist (an AttributeError at import, never a drift)."""
    assert not hasattr(pc, "search_line")
    assert not hasattr(pc, "SEARCH_LINE_STATES")


@pytest.mark.parametrize("state, expected", list(_STORE_GOLDEN.items()))
def test_the_store_line_rides_only_while_the_app_is_on_the_store(state, expected):
    assert pc.store_line(state) == expected
    assert pc.store_line(store_state=state) == expected


@pytest.mark.parametrize("junk", [None, "", "LIVE", " live", "live\n", "Preorder", "pre-order", "available",
                                  1, True, 0, b"live", ["live"], {"live": 1}, 1.5])
def test_an_unknown_store_state_never_carries_a_store_line(junk):
    """Anything but the three exact names reads as prelaunch — the state that claims least — so no
    store line, in the CTA or as a comment; never a raise (a list or dict must not reach a lookup)."""
    assert pc.store_line(junk) is None
    assert pc.store_line() is None
    assert pc.cta_for("youtube_description", store_state=junk) == _VALUE_GOLDEN["prelaunch"]


@pytest.mark.parametrize("line", [_SEARCH_GOLDEN, _DOWNLOAD_GOLDEN])
@pytest.mark.parametrize("kw", [dict(allow_emoji=True), dict(allow_emoji=False, strict_instruments=True),
                                dict(allow_emoji=False, strict_instruments=False)])
def test_the_store_lines_pass_the_public_copy_scan(line, kw):
    assert [(v.code, v.detail) for v in scan_text("f", clean(line), **kw)] == _STORE_SCAN[line]
    assert clean(line) == line                       # what is stored is what was pinned
    assert not re.search(r"[0-9%$]", line)           # no number, no price, no percentage
    assert pc.x_link_tokens(line) == [] and "http" not in line and "/" not in line
    assert not any(c in line for c in pc.FORBIDDEN_CHARS["youtube_title"])
    assert line.count("\n") == 0 and line == line.strip()
    assert not contains_banned_copy(line) and not contains_forecast(line)
    low = line.lower()
    for word in _denylist_for(line):
        assert not re.search(rf"(?<![a-z]){re.escape(word)}", low), word
    # As an automatic first comment it must fit the tightest comment limit of the platforms that can
    # carry one (schemas.FIRST_COMMENT_PLATFORMS): TikTok's 150 characters.
    assert len(line) <= 150


@pytest.mark.parametrize("line", [_SEARCH_GOLDEN, _DOWNLOAD_GOLDEN])
def test_the_store_lines_scan_clean_under_every_items_own_settings(line):
    """It rides on EVERY item's YouTube description and first comments, so it must pass the scan
    exactly as a body of that item would be scanned (the item's strict-instrument mode, company terms
    and fact-sheet words) — see the value line's twin above."""
    from app.services.marketing import content_pool

    text = clean(line)
    items = [content_pool.get_item(k) for k in content_pool.eligible_keys()]
    assert len(items) >= 30 and any(i.company_terms for i in items)   # anti-vacuity
    for item in items:
        got = scan_text("x", text, allow_emoji=True,
                        strict_instruments=content_pool.strict_instruments(item.kind),
                        company_terms=item.company_terms, sheet_words=item.grounding.tokens)
        assert [(v.code, v.detail) for v in got] == _STORE_SCAN[line], item.key


@pytest.mark.parametrize("body", [
    "Download it on the App Store.",
    "You can download Caydex on the App Store.",
    "Download the app on the App Store today.",
    "The app is free to download on the App Store.",
    "DOWNLOAD Caydex now.",
])
@pytest.mark.parametrize("kw", [dict(allow_emoji=True), dict(allow_emoji=False, strict_instruments=True),
                                dict(allow_emoji=False, strict_instruments=False)])
def test_a_model_body_saying_download_is_still_refused(body, kw):
    """The owner's override is for the CODE-OWNED live store line only. A model body that tells the reader
    to download the app is still a `brand_mention` (`compliance.BRAND_TERMS`) in every scan mode — the
    writer never sees a store line, and nothing about news-v26 loosened the body scan."""
    codes = [(v.code, v.detail) for v in scan_text("f", clean(body), **kw)]
    assert ("brand_mention", "download") in codes, body


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("allow_x_url", [False, True])
@pytest.mark.parametrize("authorship", ["ai", "template"])
@pytest.mark.parametrize("category", ["blueprints", "foundation", "unknown-category", "news:ceo_buys"])
def test_the_composed_youtube_description_carries_the_store_line_and_no_link(state, allow_x_url, authorship,
                                                                            category):
    post = pc.compose("youtube", BODIES, category=category, run_date=DATE, allow_x_url=allow_x_url,
                      store_state=state, authorship=authorship)
    caption = post.caption
    assert pc.x_link_tokens(caption) == [] and "caydexinvest" not in caption and "/go/" not in caption
    assert not pc.carries_go_link("youtube", caption)
    want = _STORE_GOLDEN[state]
    for line in (_SEARCH_GOLDEN, _DOWNLOAD_GOLDEN):   # its OWN state's line once, the other never
        assert caption.count(line) == (1 if line == want else 0), (state, line)
    disc = pc.disclaimer_for("youtube_description", DATE, authorship)
    if want is not None:   # right after the claim-free product line, before the disclaimer
        assert f"\n\n{pc.PRODUCT_LINE} {want}\n\n{disc}" in caption
    else:                  # the value line (the product line) alone, then the disclaimer
        assert f"\n\n{pc.value_line(state)}\n\n{disc}" in caption
    assert caption.endswith(disc)
    # Review F7 (2026-10-16): "App Store" once while the app is on the store (BODIES never name it), never
    # in prelaunch; and no store-claiming value line — the store line alone says where.
    assert caption.count("App Store") == (0 if state == pc.STORE_PRELAUNCH else 1)
    assert pc.value_line(pc.STORE_LIVE) not in caption and pc.value_line(pc.STORE_PREORDER) not in caption
    assert "pre-order" not in caption.lower() and caption.count(pc.VALUE_PRODUCT) == 1
    # "download" only in the LIVE description, only inside its store line (BODIES never say it).
    assert caption.lower().count("download") == (1 if state == pc.STORE_LIVE else 0)
    assert pc.check_composed(post, DATE, authorship) == []


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("authorship", ["ai", "template"])
@pytest.mark.parametrize("body", [
    # A case study may name its own company's App Store (writer_prompts: "a case study's own App Store is
    # fine"), even twice, even with the store's own words in it.
    "Apple's App Store takes a cut of every app sale, and the App Store fee shapes how developers price.",
    "Why apps on the App Store cost what they cost.",
])
def test_the_youtube_cta_says_where_once_whatever_the_body_says(state, authorship, body):
    """Review F7 (2026-10-16) is about the CODE-OWNED part: whatever the body says, the part after it says
    "App Store" exactly once while the app is on the store (live / preorder) and never in prelaunch, opens
    with the claim-free product line, carries no store-claiming value line and no link — the body never
    changes the CTA, and nothing of the body is touched (never sliced, never de-duplicated)."""
    bodies = {**BODIES, "youtube_description": body}
    post = pc.compose("youtube", bodies, category="battles", run_date=DATE, store_state=state,
                      authorship=authorship)
    assert post.caption.startswith(body + "\n\n")
    suffix = post.caption[len(body):]
    on_store = state != pc.STORE_PRELAUNCH
    want = pc.store_line(state)
    assert suffix.count("App Store") == (1 if on_store else 0)
    assert (suffix.count(want) if want else 0) == (1 if on_store else 0)
    assert suffix.count(pc.VALUE_PRODUCT) == suffix.count(pc.PRODUCT_LINE) == 1
    assert pc.value_line(pc.STORE_LIVE) not in suffix and pc.value_line(pc.STORE_PREORDER) not in suffix
    assert pc.x_link_tokens(suffix) == [] and not pc.carries_go_link("youtube", post.caption)
    assert pc.check_composed(post, DATE, authorship) == []


#: What the public-copy scan finds in the YouTube description's WHOLE CTA, read as one text exactly as it
#: is published (review F7, 2026-10-16): the brand — once per "Caydex" — and, in the LIVE CTA only, the
#: store line's "download" (news-v26, the owner's override); never the pre-order line's store claim, which
#: the YouTube CTA no longer carries.
_YOUTUBE_CTA_SCAN = {
    "prelaunch": [("brand_mention", "caydex")],
    "preorder": [("brand_mention", "caydex"), ("brand_mention", "caydex")],
    "live": [("brand_mention", "caydex"), ("brand_mention", "download"), ("brand_mention", "caydex")],
}


@pytest.mark.parametrize("state", STATES)
def test_the_youtube_cta_says_on_the_app_store_once_and_passes_the_public_copy_scan(state):
    """Review F7 (2026-10-16): the live / pre-order YouTube description read "Caydex: AI research on public
    companies — on the App Store. Search Caydex on the App Store." The store line says where on its own,
    so the line before it is the claim-free product line: "App Store" once (none in prelaunch), never
    "pre-order", and the owner's wording rule (never "now", "available", "download" or "free") over the
    WHOLE CTA, not just its parts — minus "download" in the LIVE CTA only (news-v26, the owner's override
    for the store line). Scanned as one text, the way it is published."""
    cta = pc.cta_for("youtube_description", store_state=state)
    assert set(_YOUTUBE_CTA_SCAN) == set(pc.STORE_STATES)
    for kw in (dict(allow_emoji=True), dict(allow_emoji=False, strict_instruments=True),
               dict(allow_emoji=False, strict_instruments=False)):
        assert [(v.code, v.detail) for v in scan_text("f", clean(cta), **kw)] == _YOUTUBE_CTA_SCAN[state], kw
    assert clean(cta) == cta and cta == cta.strip() and "\n" not in cta
    assert not re.search(r"[0-9%$]", cta)
    assert cta.count("App Store") == cta.count("on the App Store") == (0 if state == pc.STORE_PRELAUNCH else 1)
    assert cta.count("Caydex") == (1 if state == pc.STORE_PRELAUNCH else 2)
    assert "order" not in cta.lower() and "—" not in cta    # no store-claiming value line inside it
    assert not contains_banned_copy(cta) and not contains_forecast(cta)
    low = cta.lower()
    line = pc.store_line(state)
    denylist = _denylist_for(line) if line else _VALUE_DENYLIST
    for word in denylist:
        assert not re.search(rf"(?<![a-z]){re.escape(word)}", low), (state, word)
    assert low.count("download") == (1 if state == pc.STORE_LIVE else 0)


def test_the_youtube_cta_scans_clean_under_every_items_own_settings():
    """It rides on EVERY lesson's YouTube description, so it is scanned as a body of that item would be —
    the item's strict-instrument mode, company terms and fact-sheet words (see the value line's twin)."""
    from app.services.marketing import content_pool

    items = [content_pool.get_item(k) for k in content_pool.eligible_keys()]
    assert len(items) >= 30 and any(i.company_terms for i in items)   # anti-vacuity
    for state in STATES:
        cta = clean(pc.cta_for("youtube_description", store_state=state))
        for item in items:
            got = scan_text("x", cta, allow_emoji=True,
                            strict_instruments=content_pool.strict_instruments(item.kind),
                            company_terms=item.company_terms, sheet_words=item.grounding.tokens)
            assert [(v.code, v.detail) for v in got] == _YOUTUBE_CTA_SCAN[state], (state, item.key)


def test_no_other_caption_carries_a_store_line():
    """Only the YouTube description says one, and only its own state's: every other platform keeps its own
    CTA (a /go link, or "Link in bio." where captions cannot be tapped) — news-v26 changed the YouTube
    description's live line and nothing else."""
    for state in STATES:
        for allow in (False, True):
            for platform in pc.PLATFORMS:
                for authorship in ("ai", "template"):
                    caption = pc.compose(platform, BODIES, category="blueprints", run_date=DATE,
                                         allow_x_url=allow, store_state=state, authorship=authorship).caption
                    on_yt = platform == "youtube" and state != pc.STORE_PRELAUNCH
                    assert (pc.store_line(state) in caption if pc.store_line(state) else False) is on_yt, \
                        (platform, state, allow)
                    for line in (pc.SEARCH_LINE, pc.DOWNLOAD_LINE):
                        if line != pc.store_line(state) or not on_yt:
                            assert line not in caption, (platform, state, allow, line)


def _parts(caption: str, body: str, line: str, disclaimer: str):
    assert caption.startswith(body)
    return caption.index(line), len(body), caption.rindex(disclaimer)


def _caption_line(platform: str, state: str) -> str:
    """The line about the app a composed caption carries: the run's value line — but on the YouTube
    description the claim-free product line in every state (review F7, 2026-10-16: its search line says
    where; in prelaunch the two lines are the same)."""
    return pc.PRODUCT_LINE if platform == "youtube" else pc.value_line(state)


@pytest.mark.parametrize("platform", pc.PLATFORMS)
@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("allow_x_url", [False, True])
def test_every_caption_but_the_youtube_title_carries_the_value_line_once(platform, state, allow_x_url):
    post = pc.compose(platform, BODIES, category="blueprints", run_date=DATE,
                      allow_x_url=allow_x_url, store_state=state)
    field = _field(platform)
    disc = pc.disclaimer_for(field, DATE)
    line = _caption_line(platform, state)
    assert post.caption.count(pc.VALUE_PRODUCT) == 1
    assert post.caption.count(line) == 1
    for other in STATES:   # the run's state is the one worded — never another state's claim
        if pc.value_line(other) != line:
            assert pc.value_line(other) not in post.caption, (platform, state, other)
    at, body_end, disc_at = _parts(post.caption, BODIES[field], line, disc)
    assert body_end <= at < disc_at                  # after the body, before the disclaimer
    for tag in re.finditer(r"#\w+", post.caption):   # hashtags come before it
        assert tag.start() < at
    assert post.caption.endswith(disc) and post.caption.count(disc) == 1
    assert pc.check_composed(post, DATE) == []
    if platform == "youtube":
        assert pc.VALUE_PRODUCT not in (post.title or "")
        assert post.title == BODIES["youtube_title"]


@pytest.mark.parametrize("junk", [None, "", "invalid", "LIVE", " live", "preorder\n", "Preorder",
                                  "pre-order", 1, True, 0, b"live", ["live"], {"live": 1}, 1.5])
def test_an_unknown_store_state_words_as_prelaunch(junk):
    """Anything but the three exact names — wrong case, padding, a typo, a non-string, an
    unhashable value — is the PRELAUNCH line and the PRELAUNCH budget: the line that claims least.
    Never a raise (a list or dict must not reach a dict lookup)."""
    assert pc.normalize_store_state(junk) == pc.STORE_PRELAUNCH
    assert pc.value_line(junk) == _VALUE_GOLDEN["prelaunch"]
    for field in pc.CAPTION_FIELDS:
        for allow in (False, True):
            assert pc.cta_for(field, allow_x_url=allow, store_state=junk) == pc.cta_for(
                field, allow_x_url=allow, store_state=pc.STORE_PRELAUNCH), field
    for field in COMPUTED:
        assert pc.body_budget(field, "blueprints", DATE, store_state=junk) == pc.body_budget(
            field, "blueprints", DATE, store_state=pc.STORE_PRELAUNCH), field
    for platform in pc.PLATFORMS:
        assert pc.compose(platform, BODIES, category="blueprints", run_date=DATE, store_state=junk) == \
            pc.compose(platform, BODIES, category="blueprints", run_date=DATE)


#: body_budget(field, "blueprints", DATE) per state, computed by hand from the suffix:
#: X 280 − ("\n\n#businessstrategy" 19 + "\n\n" + line + "\n\n" + 73-char disclaimer — news-v26, the one sentence
#: and "Sep 23, 2026"; until news-v25 the 60-char short one); the em dashes weigh 1 on X. Threads 500 − (19 + 2 + line
#: + " Learn more: " 13 + 35-char link + 75). Bluesky 300 − (2 + line + 13 + 35 + 75) — no hashtag. Lines: prelaunch
#: 40, preorder 69, live 59. (prelaunch: X 280 − 136 = 144; Threads 500 − 184 = 316; Bluesky 300 − 165 = 135.)
_BUDGET_GOLDEN = {
    "x": {"prelaunch": 144, "preorder": 115, "live": 125},
    "threads": {"prelaunch": 316, "preorder": 287, "live": 297},
    "bluesky": {"prelaunch": 135, "preorder": 106, "live": 116},
}


@pytest.mark.parametrize("field", sorted(_BUDGET_GOLDEN))
@pytest.mark.parametrize("state", STATES)
def test_the_value_line_costs_the_computed_budgets(field, state):
    """Any wording change that eats a computed budget has to be a deliberate edit here."""
    assert len(_VALUE_GOLDEN[state]) == {"prelaunch": 40, "preorder": 69, "live": 59}[state]
    # Every character of the line weighs 1 on X — the em dash (U+2014) of the store lines included —
    # so X spends exactly its length (a CJK character or an emoji would weigh 2 and shrink the budget).
    assert ("—" in _VALUE_GOLDEN[state]) is (state != pc.STORE_PRELAUNCH) and pc._x_char_weight("—") == 1
    assert pc.x_weighted_length(_VALUE_GOLDEN[state]) == len(_VALUE_GOLDEN[state])
    assert pc.body_budget(field, "blueprints", DATE, store_state=state) == _BUDGET_GOLDEN[field][state]
    with_url = pc.body_budget(field, "blueprints", DATE, allow_x_url=True, store_state=state)
    # The X link adds " " + a 23-weight URL; nothing else changes, on X or anywhere else.
    assert with_url == _BUDGET_GOLDEN[field][state] - (24 if field == "x" else 0)


# ── carries_go_link: the captions that carry their OWN /go link ───────────────


@pytest.mark.parametrize("allow_x_url", [False, True])
@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("category", ["blueprints", "foundation", "unknown-category"])
def test_the_link_bearing_platforms_are_exactly_those_whose_caption_carries_its_go_link(
        allow_x_url, state, category):
    got = {p for p in pc.PLATFORMS
           if pc.carries_go_link(p, pc.compose(p, BODIES, category=category, run_date=DATE,
                                               allow_x_url=allow_x_url, store_state=state).caption)}
    # Not YouTube since 2026-10-15: its description carries the search line, not /go/youtube.
    assert got == {"bluesky", "facebook", "linkedin", "threads"} | ({"x"} if allow_x_url else set())


@pytest.mark.parametrize("platform", [p for p in pc.PLATFORMS if p not in ("tiktok", "instagram", "youtube")])
def test_go_link_is_the_tail_of_its_cta(platform):
    cta = pc.cta_for(_field(platform), allow_x_url=True)
    assert pc.go_link(platform) == f"https://caydexinvest.com/go/{platform}"
    assert cta.endswith(" " + pc.go_link(platform))


_X = "https://caydexinvest.com/go/x"


@pytest.mark.parametrize("platform, caption, expected", [
    ("x", f"Body.\n\n{_X}", True),                      # at the very end
    ("x", f"{_X}.", True),                              # a sentence's full stop
    ("x", f"{_X}\nmore", True),                         # a line break
    ("x", f"{_X} more", True),                          # a space
    ("x", f"see {_X}yz", False),                        # /go/xyz is another slug
    ("x", f"{_X}_early", False),                        # /go/x_early is another slug
    ("x", f"{_X}-2", False),
    ("x", f"{_X}9", False),
    ("x", f"{_X}Y", False),
    ("x", f"{_X}yz then {_X}.", True),                  # a later exact link still counts
    ("x", "http://caydexinvest.com/go/x", False),       # not the spelling cta_for writes
    ("x", "https://caydexinvest.com/go/X", False),      # another (case-different) slug
    ("x", "https://caydexinvest.com/go/bluesky", False),  # another platform's link
    ("threads", "Learn more: https://caydexinvest.com/go/bluesky", False),
    ("bluesky", "Learn more: https://caydexinvest.com/go/bluesky", True),
    # A YouTube caption composed BEFORE 2026-10-15 still carries its link (and still opens the window).
    ("youtube", "Learn more: https://caydexinvest.com/go/youtube", True),
    # …one composed since carries no link: the product line + the search line, or the line alone in prelaunch.
    ("youtube", _YOUTUBE_CTA_GOLDEN["live"], False),
    ("youtube", _YOUTUBE_CTA_GOLDEN["prelaunch"], False),
    ("tiktok", f"{_VALUE_GOLDEN['live']} Link in bio.", False),
    ("x", "", False),
    ("x", None, False),
    ("x", 123, False),
    ("x", [_X], False),
    ("", _X, False),
    # An empty platform is never a campaign, even where an empty slug WOULD match: the bare /go/
    # prefix followed by nothing, a query or a space (go_link('') is exactly that prefix).
    ("", "https://caydexinvest.com/go/", False),
    ("", "Learn more: https://caydexinvest.com/go/?ct=x", False),
    ("", "https://caydexinvest.com/go/ then text", False),
    (None, _X, False),
    (5, _X, False),
])
def test_carries_go_link_reads_only_the_platforms_own_link(platform, caption, expected):
    assert pc.carries_go_link(platform, caption) is expected


#: The characters that continue a /go slug, as the /go design states the rule: the caption carries
#: go_link(platform) NOT followed by an ASCII letter, digit, '_' or '-'.
_SLUG_CONTINUES = frozenset(string.ascii_letters + string.digits + "_-")


@pytest.mark.parametrize("platform", ["x", "bluesky", "youtube"])
def test_carries_go_link_ends_the_slug_at_every_ascii_character_a_slug_cannot_hold(platform):
    """Every one of the 128 ASCII characters, glued after the link at the end of a caption and in
    the middle of one: exactly the slug characters make it another slug ('/go/xyz', '/go/x_early',
    '/go/x-2', '/go/X9'); everything else — '.', ',', ')', '?', '/', '#', a space, a line break, a
    control character — ends the slug, so the link counts."""
    link = pc.go_link(platform)
    assert len(_SLUG_CONTINUES) == 64      # 52 letters, 10 digits, '_' and '-'
    for code in range(128):
        ch = chr(code)
        expected = ch not in _SLUG_CONTINUES
        assert pc.carries_go_link(platform, link + ch) is expected, (platform, repr(ch))
        assert pc.carries_go_link(platform, f"Body.\n\n{link}{ch} tail") is expected, (platform, repr(ch))
        # A glued slug character does not hide an exact link later in the same caption.
        assert pc.carries_go_link(platform, f"{link}{ch} then {link}") is True, (platform, repr(ch))


# ── hashtags ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("field", pc.CAPTION_FIELDS)
@pytest.mark.parametrize("category", CATEGORIES + HOSTILE_CATEGORIES)
def test_hashtags_come_only_from_the_curated_constants(field, category):
    tags = pc.hashtags_for(field, category)
    assert set(tags) <= CURATED_TAGS
    assert len(tags) == len(set(tags))
    assert len(tags) <= 3
    if field == "x":
        assert len(tags) <= 1


def test_every_corpus_category_has_its_own_curated_tag():
    mm = json.loads((BACKEND / "data" / "money_moves.json").read_text(encoding="utf-8"))
    jl = json.loads((BACKEND / "data" / "journey_lessons.json").read_text(encoding="utf-8"))
    cats = {a.get("category") for a in mm["articles"]} | {l.get("level") for l in jl["lessons"]}
    cats.discard(None)
    assert cats
    assert cats <= set(pc._CATEGORY_TAG), cats - set(pc._CATEGORY_TAG)


@pytest.mark.parametrize("tag", sorted(CURATED_TAGS))
def test_every_curated_tag_passes_the_person_and_brand_scan(tag):
    got = {v.code for v in scan_text("f", clean(tag))}
    assert got <= {"hashtag"}, got
    assert re.fullmatch(r"#[a-z]{3,30}", tag)


@pytest.mark.parametrize("platform", pc.PLATFORMS)
@pytest.mark.parametrize("category", CATEGORIES + HOSTILE_CATEGORIES)
def test_composed_captions_carry_only_curated_tags(platform, category):
    caption = pc.compose(platform, BODIES, category=category, run_date=DATE).caption
    suffix = caption[len(BODIES[_field(platform)]):]
    assert set(re.findall(r"#\w+", suffix)) <= CURATED_TAGS


@pytest.mark.parametrize("platform", pc.PLATFORMS)
@pytest.mark.parametrize("category", [h for h in HOSTILE_CATEGORIES if h != "link in bio"])
def test_a_hostile_category_is_never_echoed(platform, category):
    caption = pc.compose(platform, BODIES, category=category, run_date=DATE).caption
    assert category not in caption


# ── length budgets ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("field", COMPUTED)
@pytest.mark.parametrize("category", CATEGORIES)
@pytest.mark.parametrize("allow_x_url", [False, True])
@pytest.mark.parametrize("state", STATES)
def test_a_body_of_exactly_the_budget_fits(field, category, allow_x_url, state):
    budget = pc.body_budget(field, category, DATE, allow_x_url=allow_x_url, store_state=state)
    assert budget >= pc._MIN_BODY
    bodies = dict(BODIES, **{field: _body_of_length(field, budget)})
    post = pc.compose(field, bodies, category=category, run_date=DATE, allow_x_url=allow_x_url,
                      store_state=state)
    assert pc.measured_length(field, post.caption) <= pc.LIMITS[field]
    assert pc.check_composed(post, DATE) == []


@pytest.mark.parametrize("field", COMPUTED)
@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("allow_x_url", [False, True])
def test_budget_is_tight(field, state, allow_x_url):
    budget = pc.body_budget(field, "blueprints", DATE, allow_x_url=allow_x_url, store_state=state)
    bodies = dict(BODIES, **{field: _body_of_length(field, budget + 1)})
    post = pc.compose(field, bodies, category="blueprints", run_date=DATE, allow_x_url=allow_x_url,
                      store_state=state)
    assert pc.measured_length(field, post.caption) == pc.LIMITS[field] + 1


@pytest.mark.parametrize("field", COMPUTED)
def test_the_budget_is_the_one_for_the_state_the_caption_is_composed_with(field):
    """A body sized to one state's budget fits exactly the states whose line is no longer — it
    overflows when composed with a longer line, so the prompt and the validator must use the run's
    own state, never a default. Since 2026-10-07 the claim-free prelaunch line is the shortest."""
    budgets = {s: pc.body_budget(field, "blueprints", DATE, store_state=s) for s in STATES}
    assert budgets[pc.STORE_PREORDER] < budgets[pc.STORE_LIVE] < budgets[pc.STORE_PRELAUNCH], budgets
    for sized in STATES:
        body = _body_of_length(field, budgets[sized])
        for state in STATES:
            post = pc.compose(field, dict(BODIES, **{field: body}), category="blueprints", run_date=DATE,
                              store_state=state)
            assert (pc.check_composed(post, DATE) == []) is (budgets[state] >= budgets[sized]), (field, sized, state)


@pytest.mark.parametrize("unit", ["\u65e5", "\U0001F680", "\u00e9"])
@pytest.mark.parametrize("allow_x_url", [False, True])
@pytest.mark.parametrize("state", STATES)
def test_x_budget_holds_with_weighted_characters(unit, allow_x_url, state):
    budget = pc.body_budget("x", "blueprints", DATE, allow_x_url=allow_x_url, store_state=state)
    body = _body_of_length("x", budget, unit)
    post = pc.compose("x", dict(BODIES, x=body), category="blueprints", run_date=DATE,
                      allow_x_url=allow_x_url, store_state=state)
    assert pc.x_weighted_length(post.caption) <= 280
    assert pc.check_composed(post, DATE) == []
    over = pc.compose("x", dict(BODIES, x=body + "\u65e5" * 10), category="blueprints",
                      run_date=DATE, allow_x_url=allow_x_url, store_state=state)
    assert "over_platform_limit" in [v.code for v in pc.check_composed(over, DATE)]


@pytest.mark.parametrize("field", [f for f in pc.CAPTION_FIELDS if f not in COMPUTED])
@pytest.mark.parametrize("category", CATEGORIES)
def test_a_body_at_its_editorial_cap_always_composes_within_the_limit(field, category):
    budget = pc.body_budget(field, category, DATE)
    bodies = dict(BODIES, **{field: "a" * budget})
    platform = "youtube" if field.startswith("youtube") else field
    post = pc.compose(platform, bodies, category=category, run_date=DATE)
    assert pc.check_composed(post, DATE) == []


# ── X weighting ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("text, n", [
    ("", 0),
    ("abc", 3),
    ("a b", 3),
    ("https://caydexinvest.com/go/x", 23),
    ("http://a.co", 23),
    ("see https://example.com/a-very-long-path-well-over-twenty-three-characters now", 31),
    ("\u65e5\u672c", 4),                      # CJK = 2
    ("\U0001F680", 2),                        # emoji = 2
    ("\u201cok\u201d", 4),                    # curly quotes are in the weight-1 ranges
    ("a\u2013b", 3),                          # en dash too
    ("caf\u00e9", 4),
])
def test_x_weighted_length(text, n):
    assert pc.x_weighted_length(text) == n


def test_x_weighted_length_tolerates_none():
    assert pc.x_weighted_length(None) == 0  # type: ignore[arg-type]


@pytest.mark.parametrize("text, n", [
    pytest.param("https://caydexinvest.com/go/x\nabc", 27, id="url_newline_text"),
    pytest.param("abc\nhttps://caydexinvest.com/go/x", 27, id="text_newline_url"),
    pytest.param("https://caydexinvest.com/go/x\n\n" + "a" * 300, 325, id="url_then_300_chars"),
])
def test_x_url_is_23_when_newline_separated(text, n):
    assert pc.x_weighted_length(text) == n


def test_bluesky_counts_code_points_which_is_at_least_graphemes():
    decomposed = "e\u0301"          # one grapheme, two code points
    assert pc.measured_length("bluesky", decomposed) == 2
    assert pc.measured_length("threads", decomposed) == 2


# ── check_composed ───────────────────────────────────────────────────────────


def test_missing_disclaimer_is_flagged():
    post = pc.ComposedPost("tiktok", None, "Just a body.")
    assert "disclaimer_missing" in [v.code for v in pc.check_composed(post, DATE)]


def test_duplicated_disclaimer_is_flagged():
    body = "Echoed: " + pc.disclaimer_text(DATE)
    post = pc.compose("x", dict(BODIES, x=body), category="blueprints", run_date=DATE)
    assert "disclaimer_missing" in [v.code for v in pc.check_composed(post, DATE)]


def test_text_after_the_disclaimer_is_flagged():
    post = pc.compose("linkedin", BODIES, category="blueprints", run_date=DATE)
    tampered = pc.ComposedPost(post.platform, post.title, post.caption + " Follow us.")
    assert "disclaimer_missing" in [v.code for v in pc.check_composed(tampered, DATE)]


@pytest.mark.parametrize("platform", pc.PLATFORMS)
def test_over_limit_caption_is_flagged_and_never_sliced(platform):
    field = _field(platform)
    big = "a" * (pc.LIMITS[field] + 1)
    post = pc.compose(platform, dict(BODIES, **{field: big}), category="blueprints", run_date=DATE)
    assert post.caption.startswith(big)
    assert "over_platform_limit" in [v.code for v in pc.check_composed(post, DATE)]


@pytest.mark.parametrize("title, ok", [("t" * 100, True), ("t" * 101, False), ("", False),
                                       (None, False), ("\u65e5" * 100, True)])
def test_youtube_title_limit(title, ok):
    desc = "Body." + "\n\n" + pc.disclaimer_for("youtube_description", DATE)
    post = pc.ComposedPost("youtube", title, desc)
    got = [v for v in pc.check_composed(post, DATE) if v.code == "over_platform_limit"]
    assert (got == []) is ok


def test_as_dict_shape():
    post = pc.compose("youtube", BODIES, category="blueprints", run_date=DATE)
    assert set(post.as_dict()) == {"platform", "title", "caption"}
    assert post.as_dict()["platform"] == "youtube"


# ── the legal text is pinned verbatim ────────────────────────────────────────

#: Golden values for DATE. Changing the legal text must be a deliberate edit HERE. news-v26 (owner 2026-11-28): ONE
#: sentence and the date, on every caption and the video card. The landing page keeps its own `_DISCLAIMER`
#: (test_marketing_smart_link.py): it is not a caption and the owner's decision did not name it.
_GOLDEN = {
    "caption": "Educational, impersonal information — not investment advice. Sep 23, 2026",
    "card": "Educational, impersonal information — not investment advice. Sep 23, 2026",
    "card_template": "Educational, impersonal information — not investment advice. Sep 23, 2026",
}


@pytest.mark.parametrize("variant", sorted(_GOLDEN))
def test_disclaimer_wording_is_pinned_verbatim(variant):
    assert _all_disclaimers(DATE)[variant] == _GOLDEN[variant]
    assert pc.DISCLAIMER_SENTENCE == _SENTENCE == pc.END_CARD_NOTE


@pytest.mark.parametrize("platform", pc.PLATFORMS)
@pytest.mark.parametrize("authorship", pc.AUTHORSHIPS)
@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("allow_x_url", [False, True])
def test_news_v26_every_composed_caption_ends_with_the_one_disclaimer_paragraph(platform, authorship, state,
                                                                                 allow_x_url):
    """The caption's LAST paragraph is exactly the one sentence and the date — no "Caydex ·", no risk or "not a
    recommendation" clause, no AI or template line, no non-affiliation line — and everything above it is the body,
    the curated tags and the value line + CTA, exactly as `hashtags_for` / `cta_for` write them."""
    field = _field(platform)
    category = "news:thirteen_f" if authorship == "template" else "blueprints"
    post = pc.compose(platform, BODIES, category=category, run_date=DATE, allow_x_url=allow_x_url,
                      store_state=state, authorship=authorship)
    head, tail = post.caption.rsplit("\n\n", 1)
    assert tail == _GOLDEN["caption"]
    parts = [BODIES[field]] + ([" ".join(t)] if (t := pc.hashtags_for(field, category)) else [])
    parts.append(pc.cta_for(field, allow_x_url=allow_x_url, store_state=state))
    assert head == "\n\n".join(parts)
    for gone in _REMOVED_CLAUSES[1:]:
        assert gone.casefold() not in post.caption.casefold(), gone
    assert pc.check_composed(post, DATE, authorship) == []


# ── characters an outlet refuses (YouTube: '<', '>' anywhere; a title is one line) ──


def _yt(title: str = BODIES["youtube_title"], desc: str = BODIES["youtube_description"]) -> pc.ComposedPost:
    return pc.compose("youtube", dict(BODIES, youtube_title=title, youtube_description=desc),
                      category="blueprints", run_date=DATE)


def _forbidden(post: pc.ComposedPost):
    return [(v.field, v.code) for v in pc.check_composed(post, DATE) if v.code == "platform_forbidden_char"]


@pytest.mark.parametrize("title", [
    "Price > value?", "Myth -> fact", "< 5 minutes a day", "Mood swings <> business value",
    "Emotion < logic", "Two\nlines", "Two\r\nlines", "Two lines", "Two lines", "a\x85b",
])
def test_a_youtube_title_with_a_refused_character_is_flagged(title):
    assert _forbidden(_yt(title=title)) == [("youtube_title", "platform_forbidden_char")]


@pytest.mark.parametrize("desc", ["Patience > timing.", "Emotion < 5 minutes of thought.",
                                  "Fear -> greed -> regret."])
def test_a_youtube_description_with_a_bracket_is_flagged(desc):
    assert _forbidden(_yt(desc=desc)) == [("youtube_description", "platform_forbidden_char")]


@pytest.mark.parametrize("title, desc", [
    ("Fear → opportunity", "A lesson → in patience."),     # U+2192 is allowed
    ("‹angle› quotes", "Single ‹guillemets› are fine."),
    (BODIES["youtube_title"], "Paragraph one.\n\nParagraph two."),   # a description may break lines
])
def test_youtube_accepts_arrows_guillemets_and_description_paragraphs(title, desc):
    assert pc.check_composed(_yt(title=title, desc=desc), DATE) == []


def test_a_full_width_bracket_is_caught_once_cleaned_as_it_is_stored():
    title = clean("Price ＞ value")          # NFKC folds '＞' to '>' — that is what ships
    assert ">" in title
    assert _forbidden(_yt(title=title)) == [("youtube_title", "platform_forbidden_char")]


@pytest.mark.parametrize("platform", [p for p in pc.PLATFORMS if p != "youtube"])
def test_a_bracket_is_not_refused_on_other_outlets(platform):
    field = _field(platform)
    post = pc.compose(platform, dict(BODIES, **{field: "Patience > timing."}),
                      category="blueprints", run_date=DATE)
    assert pc.check_composed(post, DATE) == []


@pytest.mark.parametrize("category", CATEGORIES)
@pytest.mark.parametrize("allow_x_url", [False, True])
@pytest.mark.parametrize("state", STATES)
def test_the_code_owned_suffix_never_contains_a_refused_character(category, allow_x_url, state):
    for field, bad in pc.FORBIDDEN_CHARS.items():
        suffix = pc._suffix(field, category, DATE, allow_x_url, state)
        assert not any(c in suffix for c in bad), (field, suffix)
    assert _forbidden(_yt()) == []
    post = pc.compose("youtube", BODIES, category=category, run_date=DATE, allow_x_url=allow_x_url,
                      store_state=state)
    assert _forbidden(post) == []


def test_the_refused_character_table_covers_every_line_separator_for_the_title():
    for sep in ("\n", "\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", " ", " "):
        assert len(f"a{sep}b".splitlines()) == 2
        assert sep in pc.FORBIDDEN_CHARS["youtube_title"], repr(sep)


# ── why check_composed's LENGTH arm is a backstop today (and when it would not be) ──


def _eligible_categories():
    from app.services.marketing import content_pool

    cats = {content_pool.get_item(k).category for k in content_pool.eligible_keys()}
    assert cats
    return sorted(cats)


@pytest.mark.parametrize("allow_x_url", [False, True])
@pytest.mark.parametrize("state", STATES)
def test_every_budget_plus_its_suffix_fits_the_platform_and_never_hits_the_floor(allow_x_url, state):
    """A body at its budget always composes within the platform limit, and no computed budget is
    clamped up to _MIN_BODY (a clamp would make check_composed's length arm load-bearing — and
    silently drop that outlet every day). Fails the moment a suffix grows too long — the value line
    made it longer in every state (worst: preorder + X URLs on, 102 for mastery, 22 above the floor),
    and the hostile / unknown categories carry their own fallback hashtag."""
    categories = list(dict.fromkeys(list(_eligible_categories()) + list(CATEGORIES) + list(HOSTILE_CATEGORIES)))
    for category in categories:
        for field in pc.CAPTION_FIELDS:
            suffix = pc._suffix(field, category, DATE, allow_x_url, state)
            budget = pc.body_budget(field, category, DATE, allow_x_url=allow_x_url, store_state=state)
            assert budget + pc.measured_length(field, suffix) <= pc.LIMITS[field], (field, category)
            if field in COMPUTED:
                assert pc.LIMITS[field] - pc.measured_length(field, suffix) > pc._MIN_BODY, (field, category)


def test_the_tightest_computed_budget_is_the_measured_one():
    """Pins the worst margin the design measured: preorder (the longest line) with X URLs on, in the
    category with the longest hashtag (mastery) — 89 since news-v26 (the one-sentence disclaimer is 13 characters
    longer than the old short one; 102 before), still 9 above _MIN_BODY."""
    worst = min(pc.body_budget(f, c, DATE, allow_x_url=a, store_state=s)
                for f in COMPUTED for c in _eligible_categories() for a in (False, True) for s in STATES)
    assert worst == 89 == pc.body_budget("x", "mastery", DATE, allow_x_url=True, store_state=pc.STORE_PREORDER)
    assert worst - pc._MIN_BODY == 9


# ── X counts a bare domain as a URL (defence in depth; content-A handoff) ─────


@pytest.mark.parametrize("text,expected", [
    ("investor.gov", 23),
    ("see investor.gov.", 4 + 23 + 1),                       # trailing period is not the domain
    ("a-very-very-long-subdomain.example-domain.com", 23),   # long → still 23
    ("Learn.Money", 23),                                     # cased gTLD, autolinked too
    ("U.S. e.g. i.e. 3.14 v2.0", len("U.S. e.g. i.e. 3.14 v2.0")),  # not domains
    ("plain words", 11),
    # Round 3 (W3VAC-10): a glued abbreviation the link validator allows and X cannot link is
    # text; one whose tail IS a gTLD X links keeps the URL weight (never under-count).
    ("U.S.dollar", 10), ("e.g.the", 7), ("vs.the", 6),
    ("U.S.markets", 23), ("e.g.bank", 23),
])
def test_x_weights_a_bare_domain_as_a_url(text, expected):
    assert pc.x_weighted_length(text) == expected


# ── x_link_tokens: ONE definition of a link for the length counter and the publish guard ──────
# (Phase 5: X charges $0.20 instead of $0.015 for a post with a URL, so the publisher refuses any
# link token before the claim; the counter weighs each one at 23. If the two ever disagreed, a
# caption could pass the length check while carrying a link the guard misses, or vice versa.)

_LINK_TABLE = [
    ("", []),
    ("plain words", []),
    ("U.S.dollar", []), ("e.g.the", []), ("vs.the", []), ("U.S.Economy", []), ("e.g.,the", []),
    ("U.S. e.g. i.e. 3.14 v2.0", []),
    ("AI-assisted. Caydex", []),
    ("Learn.Money", ["Learn.Money"]),
    ("Learn.Money.", ["Learn.Money"]),
    ("investor.gov", ["investor.gov"]),
    ("investor.gov.", ["investor.gov"]),
    ("see investor.gov.", ["investor.gov"]),
    ("caydex.com", ["caydex.com"]), ("CAYDEX.COM", ["CAYDEX.COM"]), ("www.caydex.com", ["www.caydex.com"]),
    ("U.S.markets", ["U.S.markets"]), ("e.g.bank", ["e.g.bank"]),
    ("https://caydexinvest.com/go/x", ["https://caydexinvest.com/go/x"]),
    ("http://a.co", ["http://a.co"]),
    ("https://", ["https://"]),
    ("abc\nhttps://caydexinvest.com/go/x", ["https://caydexinvest.com/go/x"]),
    ("https://caydexinvest.com/go/x\nabc", ["https://caydexinvest.com/go/x"]),
    ("https://a.co tail", ["https://a.co"]),
    # a scheme glued to text is still a link (the domain inside it)
    ("readhttps://caydex.com", ["caydex.com"]),
    ("see:https://caydex.com/x", ["caydex.com"]),
    ("(https://caydex.com)", ["caydex.com"]),
    ("two: a.co and https://b.co/x", ["a.co", "https://b.co/x"]),
    ("U.S.dollar e.g.the investor.gov", ["investor.gov"]),
    ("日本 investor.gov \U0001F4C8", ["investor.gov"]),
    ("a.co b.co", ["a.co", "b.co"]),
]


def _weight(text: str) -> int:
    return sum(pc._x_char_weight(c) for c in text)


@pytest.mark.parametrize("text, links", _LINK_TABLE)
def test_x_link_tokens_finds_exactly_the_links(text, links):
    assert pc.x_link_tokens(text) == links


@pytest.mark.parametrize("text", [t for t, _ in _LINK_TABLE] + list(BODIES.values()) + [None])
def test_x_link_tokens_agrees_with_the_weighted_length(text):
    """x_weighted_length == every character's weight, minus each link's characters, plus 23 a link —
    exactly when the guard and the counter agree on WHERE every link is."""
    links = pc.x_link_tokens(text)
    rest = text or ""
    pos = 0
    for tok in links:   # each token is a substring, in order, never overlapping the previous one
        i = rest.find(tok, pos)
        assert i >= 0, (text, tok)
        pos = i + len(tok)
    expected = _weight(text or "") - sum(_weight(t) for t in links) + pc._X_URL_WEIGHT * len(links)
    assert pc.x_weighted_length(text) == expected


def test_x_link_tokens_agrees_with_the_counter_on_every_real_draft_and_composed_caption():
    corpus = json.loads((BACKEND / "tests" / "data" / "marketing_real_drafts_2026_09_24.json").read_text())
    texts = [row[2] for row in corpus["honest"] if isinstance(row, list) and len(row) > 2]
    assert len(texts) > 1000   # anti-vacuity: the corpus is really read
    for allow in (False, True):
        for platform in COMPUTED:
            for state in STATES:
                texts.append(pc.compose(platform, BODIES, category="mastery", run_date=DATE,
                                        allow_x_url=allow, store_state=state).caption)
    for text in texts:
        links = pc.x_link_tokens(text)
        expected = _weight(text) - sum(_weight(t) for t in links) + pc._X_URL_WEIGHT * len(links)
        assert pc.x_weighted_length(text) == expected, text


def _real_bodies(field: str):
    corpus = json.loads((BACKEND / "tests" / "data" / "marketing_real_drafts_2026_09_24.json").read_text())
    bodies = [row[2] for row in corpus["honest"] if isinstance(row, list) and len(row) > 2 and row[1] == field]
    assert len(bodies) >= 20, field   # anti-vacuity: the real X / Bluesky bodies are really there
    return bodies


@pytest.mark.parametrize("category", CATEGORIES)
@pytest.mark.parametrize("state", STATES)
def test_the_composed_x_caption_carries_no_link(category, state):
    """allow_x_url=False is the shipped setting: no CTA link, so nothing the publisher's URL guard
    would refuse comes from the code-owned suffix (value line included), and no real body adds one."""
    for body in _real_bodies("x"):
        post = pc.compose("x", {**BODIES, "x": body}, category=category, run_date=DATE, store_state=state)
        assert pc.x_link_tokens(post.caption) == [], post.caption
        assert "caydexinvest.com" not in post.caption
        assert not pc.carries_go_link("x", post.caption)


@pytest.mark.parametrize("category", CATEGORIES)
@pytest.mark.parametrize("state", STATES)
def test_the_composed_bluesky_caption_has_exactly_one_go_link_and_no_hashtag(category, state):
    for body in _real_bodies("bluesky"):
        post = pc.compose("bluesky", {**BODIES, "bluesky": body}, category=category, run_date=DATE,
                          store_state=state)
        assert pc.x_link_tokens(post.caption) == [f"{pc.LINK_BASE_URL}/bluesky"], post.caption
        assert post.caption.count("https://") == 1 and post.caption.count("/go/") == 1
        assert not re.search(r"(?<!\S)#\w", post.caption), post.caption
        assert pc.carries_go_link("bluesky", post.caption)


# ── the post image's footer (drop 1, 2026-10-09; ONE short line since the restyle, news-v23) ──────────────
#
# Code-owned copy burned into every post image (`pc.image_footer`), required by the server among the
# image's declared on-screen text. Nothing scans it at runtime — like the value line, these tests are
# its only guard: pinned verbatim, and scanned exactly like the caption disclaimers it stands beside.
# Restyle (owner-approved 2026-11-19, "if we can't remove, then say it shortly"): a lesson picture's footer is
# "Not investment advice" alone — "Educational only", the AI line, the date and the brand left the PICTURE (the brand
# is its top row); every CAPTION keeps them, unchanged (the digests below prove it).

#: The lesson footer of news-v22 and before — what the picture said until the restyle (the digest write-back below).
_OLD_AI_FOOTER = "Educational only · not investment advice · Written with AI assistance · {d} · Caydex"
_FOOTER_GOLDEN = {
    date(2026, 10, 9): "Not investment advice",
    date(2027, 1, 5): "Not investment advice",
    date(2028, 2, 29): "Not investment advice",
}


@pytest.mark.parametrize("run_date", sorted(_FOOTER_GOLDEN))
def test_the_image_footer_is_pinned_verbatim(run_date):
    assert pc.image_footer(run_date) == _FOOTER_GOLDEN[run_date]
    assert pc.image_footer(run_date, "ai") == _FOOTER_GOLDEN[run_date]
    assert pc.image_footer(run_date, authorship="ai") == _FOOTER_GOLDEN[run_date]
    assert pc.IMAGE_FOOTER_HEAD == "Not investment advice"


def test_the_lesson_picture_footer_is_the_short_line_and_the_caption_ends_with_the_one_sentence():
    """The restyle moved the AI line, the date and the brand OFF the picture; since news-v26 (owner 2026-11-28) the
    captions end with the one sentence and the date (no AI line either — the platform flags carry it), and nothing
    on the picture is narrated or a claim."""
    footer = pc.image_footer(DATE)
    low = footer.lower()
    assert footer == "Not investment advice"
    assert "educational" not in low and "caydex" not in low and not re.search(r"\bAI\b", footer)
    assert "narrat" not in low and "voice" not in low
    for banned in ("financial advisor", "financial adviser", "investment advisor", "investment adviser"):
        assert banned not in low
    # ... and every caption ends with the one sentence and the run's date
    for field in pc.CAPTION_FIELDS:
        assert pc.disclaimer_for(field, DATE) in (None, f"{_SENTENCE} Sep 23, 2026"), field


@pytest.mark.parametrize("authorship", ["template", "AI", "Ai", "", "human", None, 1, "ai "])
def test_the_image_footer_refuses_any_authorship_but_ai(authorship):
    """`template` (drop 2) words a footer only with its family's `source` (tests at the end of this file), so a bare
    "template" call still raises; anything else is a typo — never a footer worded for a guess."""
    with pytest.raises(ValueError):
        pc.image_footer(DATE, authorship)


#: What the public-copy scan finds in the one disclaimer of news-v26 (the sentence and the date): its own "investment
#: advice", nothing else — no brand, no purpose label ("Educational, impersonal information" is not "educational
#: only"), no date word a rule reads.
_DISCLAIMER_SCAN = [("banned_phrase", "investment advice"), ("code_owned", "advice")]
#: What the public-copy scan found in the caption's SHORT disclaimer until news-v25 (and, until the restyle, in the
#: picture footer) — still the reading of every "Educational only" label (the theme and footer tests below):
#: the disclaimer's own "investment advice" and "Educational only" (2026-10-31: the purpose label is the notice's
#: job, so model text that writes it is `code_owned` — this pin is the proof the row matches the notice's own
#: wording), the brand, and nothing else.
_FOOTER_SCAN = [("banned_phrase", "investment advice"), ("brand_mention", "caydex"), ("code_owned", "advice"),
                ("code_owned", "educational only")]
#: ... and in every short PICTURE footer since the restyle (news-v23): its own "investment advice", nothing else —
#: no brand (the brand row is its own string), no purpose label, no source or date word a rule reads.
_SHORT_FOOTER_SCAN = [("banned_phrase", "investment advice"), ("code_owned", "advice")]


@pytest.mark.parametrize("run_date", sorted(_FOOTER_GOLDEN))
def test_the_image_footer_passes_the_public_copy_scan(run_date):
    from app.schemas.marketing import ONSCREEN_TEXT_MAX_CHARS

    footer = pc.image_footer(run_date)
    for kw in ({"allow_emoji": True}, {"allow_emoji": False, "strict_instruments": True},
               {"allow_emoji": False, "strict_instruments": False}):
        assert [(v.code, v.detail) for v in scan_text("f", clean(footer), **kw)] == _SHORT_FOOTER_SCAN, kw
    # Anti-vacuity: the scan reads the caption disclaimer (news-v26: the one sentence and the date) the same way.
    assert [(v.code, v.detail) for v in scan_text("f", clean(pc.disclaimer_text(DATE)))] == _DISCLAIMER_SCAN
    assert clean(footer) == footer                    # what is stored is what was pinned
    assert not re.search(r"[%$]", footer)             # no price, no percentage
    assert pc.x_link_tokens(footer) == []             # no link
    assert "\n" not in footer and "·" not in footer  # one short line, no separator
    assert len(footer) <= ONSCREEN_TEXT_MAX_CHARS     # declarable as on-screen text
    low = footer.lower()
    for word in ("pick", "signal", "guarantee", "return", "profit", "beat", "recommend", "fmp",
                 "download", "free", "buy", "sell", "stock", "price", "app store"):
        assert not re.search(rf"(?<![a-z]){re.escape(word)}", low), word


def test_the_image_footer_scans_like_a_disclaimer_under_every_items_own_settings():
    """It rides on every lesson's image, so it is scanned as a body of that item would be."""
    from app.services.marketing import content_pool

    footer = clean(pc.image_footer(DATE))
    items = [content_pool.get_item(k) for k in content_pool.eligible_keys()]
    assert len(items) >= 30 and any(i.company_terms for i in items)
    for item in items:
        got = scan_text("x", footer, allow_emoji=True,
                        strict_instruments=content_pool.strict_instruments(item.kind),
                        company_terms=item.company_terms, sheet_words=item.grounding.tokens)
        assert [(v.code, v.detail) for v in got] == _SHORT_FOOTER_SCAN, item.key


# ── authorship (drop 2, contract D8; owner decision 4 of 2026-10-09) ─────────────────────────────
#
# "ai" is the class-A lesson writer — every call above uses the default. "template" is the
# code-owned news templates of classes C/F. Until news-v25 their disclaimers said a fixed template built
# the words from public data, a narrated video disclosed its AI voice and the non-affiliation line rode on
# every one; since news-v26 (owner 2026-11-28) both authorships end with the same one sentence and date,
# and a template caption that SAYS an AI wrote it is still an authorship mismatch. Nothing scans this copy
# at runtime, so these tests are its only guard.

import hashlib  # noqa: E402

from app.services.trillion_club.copy_rules import contains_banned_copy, contains_forecast  # noqa: E402

TEMPLATE = "template"
NEWS_CATEGORIES = ("news:ceo_buys", "news:insider_buys", "news:thirteen_f", "news:congress_count",
                   "news:company_stakes", "news:earnings", "news:money_map", "news:theme_explainer",
                   # the spotlight lane (news-v22, 2026-11-15)
                   "news:insider_spotlight", "news:thirteen_f_spotlight")
JUNK_AUTHORSHIPS = ("AI", "Template", "template ", " ai", "", "human", "writer", None, 1, True,
                    ["ai"], ("template",), b"ai")


def _ai_outputs(**kw):
    """Every output the module produces for an "ai" lesson, in a fixed order (`kw` is {} or
    {"authorship": "ai"}): disclaimers, footer, hashtags, budgets, suffixes, composed captions and
    their violations (clean and broken bodies, the right and a wrong date)."""
    rows = []
    for d in (date(2026, 9, 23), date(2027, 1, 5), date(2028, 2, 29)):
        # news-v26: the roles the old long / long-video disclaimers and card played, as the module words them now
        rows.append(["long", str(d), pc.disclaimer_for("facebook", d, **kw)])
        rows.append(["long_video", str(d), pc.disclaimer_for("tiktok", d, **kw)])
        rows.append(["card", str(d), pc.disclaimer_card(d, **kw)])
        rows.append(["footer", str(d), pc.image_footer(d, **kw)])
        for field in pc.CAPTION_FIELDS:
            rows.append(["disclaimer_for", field, str(d), pc.disclaimer_for(field, d, **kw)])
    rows.append(["short", pc.disclaimer_for("x", DATE, **kw)])
    bad_bodies = dict(BODIES, youtube_title="Price > value\nnow", x="a" * 300,
                      youtube_description="Patience > timing.")
    for category in CATEGORIES + HOSTILE_CATEGORIES:
        for field in pc.CAPTION_FIELDS:
            rows.append(["tags", category, field, pc.hashtags_for(field, category)])
        for state in STATES + ("junk",):
            for allow in (False, True):
                for field in pc.CAPTION_FIELDS:
                    rows.append(["budget", category, state, allow, field,
                                 pc.body_budget(field, category, DATE, allow_x_url=allow,
                                                store_state=state, **kw)])
                    rows.append(["suffix", category, state, allow, field,
                                 pc._suffix(field, category, DATE, allow, state, **kw)])
                for platform in pc.PLATFORMS:
                    for bodies in (BODIES, bad_bodies):
                        post = pc.compose(platform, bodies, category=category, run_date=DATE,
                                          allow_x_url=allow, store_state=state, **kw)
                        for checked_on in (DATE, date(2026, 9, 24)):
                            rows.append(["compose", category, state, allow, platform, post.as_dict(),
                                         [v.as_dict() for v in pc.check_composed(post, checked_on, **kw)]])
    return rows


def _ai_digest(**kw) -> str:
    blob = json.dumps(_ai_outputs(**kw), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


#: sha256 of `_ai_outputs()` computed on the drop-1 module BEFORE the authorship keyword existed
#: (2026-10-09). Any change to an ai-authored output — a disclaimer, the footer, a suffix, a budget,
#: a composed caption or a violation — fails here: Learn's copy stays byte for byte what it was.
_AI_DIGEST_BEFORE_AUTHORSHIP = "2300ab6a9d9db454f974f9189e0c9536225fcafa5d3cf18c1dd0aabec2be794e"
#: …and since the search line (owner decision 6, 2026-10-15) — the ONE deliberate change: the YouTube
#: description's CTA lost its /go link and, while the app is on the store, opens with the claim-free
#: product line before the search line (review F7, 2026-10-16: never "on the App Store" twice).
#: `_as_before_the_search_line` writes the old CTA back and must reproduce the digest above exactly, so
#: nothing else moved.
_AI_DIGEST_SEARCH_LINE = "cee49707caa89f7c33955dc18ecb489951ce66f2c1dcc1732ac20f88d210ddc2"
#: …and since the restyle (news-v23, owner-approved 2026-11-19) — the ONE deliberate change: the lesson PICTURE's
#: footer is the short line ("Not investment advice"). `_as_before_the_restyle` writes the old footer back and must
#: reproduce `_AI_DIGEST_SEARCH_LINE` exactly, so no caption, disclaimer, budget or suffix moved.
_AI_DIGEST_RESTYLE = "1031cb8dfe49de808d954d2a335d9ce6107850253b57932228955856a85b7101"
#: …and since news-v26 (owner 2026-11-28: "i just want "Educational, impersonal information — not investment
#: advice." And Date. that's all.") — the ONE deliberate change: every disclaimer is the one sentence and the date.
#: `_as_before_news_v26` writes the old disclaimers back (and with them what they moved: the X / Threads / Bluesky
#: budgets, an over-limit count, and the date check of the once-undated short form) and must reproduce
#: `_AI_DIGEST_RESTYLE` exactly, so nothing else — no body, tag, value line, CTA, footer or other verdict — moved.
_AI_DIGEST_NEWS_V26 = "e2e8d749fdc87c6edba16f13cdac9699ae6e6de67b5ba5de10f91323e8f12e6b"
#: …and since slice 4 of news-v26 (owner 2026-12-03: "change the YouTube description and first comment too") — the
#: ONE deliberate change: the LIVE YouTube description's store line says "Download Caydex on the App Store." (the
#: end card's live voice line, `post_copy.DOWNLOAD_LINE`). `_as_before_the_download_line` writes "Search …" back on
#: exactly the live YouTube-description rows and must reproduce `_AI_DIGEST_NEWS_V26` exactly, so nothing else — no
#: body, budget, other platform's caption, pre-order line, disclaimer or verdict — moved.
_AI_DIGEST_DOWNLOAD_LINE = "942f1e3f27884e9f8379376c24056a6e358a59943bf5a90190555ebe56dd82d6"

_LEGACY_RISK = ("Caydex · Educational, impersonal information — not investment advice, not a recommendation, not an "
                "offer. Investing involves risk, including loss of principal. ")
#: Every disclaimer the module wrote until news-v25, per (authorship, role); "{d}" is the run date's label. The
#: write-back's source — and the record of what the owner removed.
_LEGACY = {
    ("ai", "long"): _LEGACY_RISK + "Written with AI assistance. {d}.",
    ("ai", "long_video"): _LEGACY_RISK + "Script and narration generated with AI. {d}.",
    ("ai", "short"): "Educational only, not investment advice. AI-assisted. Caydex",
    ("ai", "card"): ("Educational, impersonal information — not investment advice. Investing involves risk. Script and "
                     "narration generated with AI. Caydex · {d}"),
    ("template", "long"): _LEGACY_RISK + ("Built by a fixed template from public data. Not affiliated with anyone "
                                          "named. {d}."),
    ("template", "long_video"): (_LEGACY_RISK + "Built by a fixed template from public data; narration voiced with AI. "
                                 "Not affiliated with anyone named. {d}."),
    ("template", "short"): "Educational only, not investment advice. Not affiliated with anyone named. Caydex",
    ("template", "card"): ("Educational, impersonal information — not investment advice. Investing involves risk. Built "
                           "by a fixed template from public data; narration voiced with AI. Not affiliated with anyone "
                           "named. Caydex · {d}"),
}


def _label(d: date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def _legacy_for(field: str, d: date, authorship: str) -> Optional[str]:
    """What `disclaimer_for(field, d, authorship)` returned until news-v25 (video=None): the short form on X / Threads
    / Bluesky, the narrated long form on the video platforms, the long form elsewhere, none on the YouTube title."""
    if field == "youtube_title":
        return None
    role = "short" if field in COMPUTED else "long_video" if field in VIDEO_FIELDS else "long"
    return _LEGACY[(authorship, role)].format(d=_label(d))


def _swap_tail(text: str, new: str, old: str) -> str:
    assert text.endswith(new) and text.count(new) == 1, text[-120:]
    return text[:len(text) - len(new)] + old


def _as_before_news_v26(rows, authorship: str):
    """A deep copy of `_ai_outputs()` / `_template_outputs()` rows with every news-v26 disclaimer written back as
    news-v25 wrote it — and what the disclaimer's length and form moved with it: the X / Threads / Bluesky budget (the
    module's own rule, `max(_MIN_BODY, LIMIT − measured suffix)`, over the written-back suffix), the count in an
    over-limit verdict, and the wrong-date `disclaimer_missing` verdict of an X / Threads / Bluesky caption (the old
    short form carried no date). Returns (rows, how many rows it touched)."""
    out, touched = json.loads(json.dumps(rows, ensure_ascii=False)), 0
    new = pc.disclaimer_text(DATE)
    for row in out:
        kind = row[0]
        if kind in ("long", "long_video", "card"):
            d = date.fromisoformat(row[1])
            assert row[2] == pc.disclaimer_text(d), row
            row[2] = _LEGACY[(authorship, kind)].format(d=_label(d))
        elif kind == "short":
            assert row[1] == new, row
            row[1] = _LEGACY[(authorship, "short")]
        elif kind == "disclaimer_for":
            if row[3] is None:
                continue
            row[3] = _legacy_for(row[1], date.fromisoformat(row[2]), authorship)
        elif kind == "budget":
            _kind, category, state, allow, field, _budget = row
            if field not in COMPUTED:
                continue
            suffix = pc._suffix(field, category, DATE, allow, state, authorship=authorship)
            old_suffix = _swap_tail(suffix, new, _legacy_for(field, DATE, authorship))
            row[5] = max(pc._MIN_BODY, pc.LIMITS[field] - pc.measured_length(field, old_suffix))
        elif kind == "suffix":
            field = row[4]
            if field == "youtube_title":
                continue
            row[5] = _swap_tail(row[5], new, _legacy_for(field, DATE, authorship))
        elif kind == "compose":
            platform, post = row[4], row[5]
            field = _field(platform)
            old = _legacy_for(field, DATE, authorship)
            post["caption"] = _swap_tail(post["caption"], new, old)
            verdicts = []
            for v in row[6]:
                if v["code"] == "disclaimer_missing" and field in COMPUTED:
                    continue                    # the old short form had no date to miss
                m = re.fullmatch(r"([0-9]+) > ([0-9]+)", v["detail"]) if v["code"] == "over_platform_limit" else None
                if m is not None:
                    n = int(m.group(1)) - pc.measured_length(field, new) + pc.measured_length(field, old)
                    v = {**v, "detail": f"{n} > {m.group(2)}"}
                verdicts.append(v)
            row[6] = verdicts
        else:
            continue
        touched += 1
    return out, touched
#: What the YouTube-description CTA said after the value line before 2026-10-15.
_OLD_YOUTUBE_TAIL = " Learn more: https://caydexinvest.com/go/youtube"


def _search_era_youtube_cta(state) -> str:
    """The YouTube-description CTA from 2026-10-15 until slice 4 of news-v26 (2026-12-03), hard-coded so a later
    change to the module can never leak into this write-back: the claim-free product line then "Search …" while
    the app is on the store (live or preorder), the value line alone otherwise (prelaunch, or a junk state)."""
    if state in (pc.STORE_LIVE, pc.STORE_PREORDER):
        return f"{pc.PRODUCT_LINE} {_SEARCH_GOLDEN}"
    return pc.value_line(state)


def _as_before_the_download_line(rows):
    """A deep copy of `_ai_outputs()` / `_template_outputs()` rows with every LIVE YouTube-description store line
    written back as it was before slice 4 of news-v26 (owner 2026-12-03: "change the YouTube description and first
    comment too"): "Search Caydex on the App Store." in place of "Download Caydex on the App Store.", and how many
    rows that touched. The store line ends the CTA, a "\\n\\n"-separated part of the suffix, so the replacement
    cannot reach anything else; and no other row may carry the new line at all."""
    out, touched = json.loads(json.dumps(rows, ensure_ascii=False)), 0
    new = f"\n\n{pc.PRODUCT_LINE} {_DOWNLOAD_GOLDEN}\n\n"
    old = f"\n\n{pc.PRODUCT_LINE} {_SEARCH_GOLDEN}\n\n"
    for row in out:
        if row[0] == "suffix" and row[4] == "youtube_description":
            holder, key = row, 5
        elif row[0] == "compose" and row[4] == "youtube":
            holder, key = row[5], "caption"
        else:
            continue
        if row[2] != pc.STORE_LIVE:
            assert _DOWNLOAD_GOLDEN not in holder[key], row[:5]
            continue
        assert holder[key].count(new) == 1 and holder[key].count(_DOWNLOAD_GOLDEN) == 1, (row[:5], holder[key])
        holder[key] = holder[key].replace(new, old)
        touched += 1
    blob = json.dumps(out, ensure_ascii=False)
    assert _DOWNLOAD_GOLDEN not in blob and "download" not in blob.lower()   # nothing else said it
    return out, touched


def _as_before_the_search_line(rows):
    """A deep copy of `_ai_outputs()` rows with every YouTube-description CTA written back as it was
    before 2026-10-15 (the value line + " Learn more: <its /go link>"), and how many rows that touched.
    The CTA is a "\\n\\n"-separated part of the suffix, so the replacement cannot reach anything else."""
    out, touched = json.loads(json.dumps(rows, ensure_ascii=False)), 0
    for row in out:
        if row[0] == "suffix" and row[4] == "youtube_description":
            slot = (row, 5)
        elif row[0] == "compose" and row[4] == "youtube":
            slot = (row[5], "caption")
        else:
            continue
        holder, key = slot
        state = row[2]
        new = f"\n\n{_search_era_youtube_cta(state)}\n\n"
        old = f"\n\n{pc.value_line(state)}{_OLD_YOUTUBE_TAIL}\n\n"
        assert holder[key].count(new) == 1, (row[:5], holder[key])
        holder[key] = holder[key].replace(new, old)
        touched += 1
    return out, touched


def _as_before_the_restyle(rows):
    """A deep copy of `_ai_outputs()` rows with every picture-footer row written back as news-v22 wrote it (the long
    line with the AI line, the date and the brand), and how many rows that touched — the footer rows alone."""
    out, touched = json.loads(json.dumps(rows, ensure_ascii=False)), 0
    for row in out:
        if row[0] == "footer":
            d = date.fromisoformat(row[1])
            assert row[2] == pc.IMAGE_FOOTER_HEAD, row
            row[2] = _OLD_AI_FOOTER.format(d=f"{d:%b} {d.day}, {d.year}")
            touched += 1
    return out, touched


def test_every_ai_output_is_byte_identical_to_before_authorship_but_the_youtube_cta_and_the_disclaimer():
    rows = _ai_outputs()
    assert len(rows) == 6584   # anti-vacuity: the whole matrix is really walked
    assert _ai_digest() == _AI_DIGEST_DOWNLOAD_LINE
    assert _ai_digest(authorship="ai") == _AI_DIGEST_DOWNLOAD_LINE
    # slice 4 of news-v26: only the LIVE YouTube-description store line moved — 16 categories × 2 X-URL settings of
    # one suffix row and 2 bodies × 2 check dates of composed YouTube captions; written back, news-v26 comes back
    rows, live = _as_before_the_download_line(rows)
    assert live == 16 * 2 * (1 + 2 * 2)
    blob = json.dumps(rows, ensure_ascii=False, sort_keys=True)
    assert hashlib.sha256(blob.encode("utf-8")).hexdigest() == _AI_DIGEST_NEWS_V26
    # news-v26: only the disclaimer moved — written back, the restyle's digest comes back exactly
    rows, moved = _as_before_news_v26(rows, "ai")
    assert moved == _AI_ROWS_MOVED_BY_NEWS_V26
    blob = json.dumps(rows, ensure_ascii=False, sort_keys=True)
    assert hashlib.sha256(blob.encode("utf-8")).hexdigest() == _AI_DIGEST_RESTYLE
    # news-v23: only the three picture-footer rows moved — written back, the search-line digest comes back exactly
    rows, footers = _as_before_the_restyle(rows)
    assert footers == 3
    blob = json.dumps(rows, ensure_ascii=False, sort_keys=True)
    assert hashlib.sha256(blob.encode("utf-8")).hexdigest() == _AI_DIGEST_SEARCH_LINE
    before, touched = _as_before_the_search_line(rows)
    # 16 categories × 4 states × 2 X-URL settings: one suffix row, and 2 bodies × 2 check dates of composed
    # YouTube captions — every one of them, and nothing else, differs from the pre-2026-10-15 module.
    assert touched == 16 * 4 * 2 * (1 + 2 * 2)
    blob = json.dumps(before, ensure_ascii=False, sort_keys=True)
    assert hashlib.sha256(blob.encode("utf-8")).hexdigest() == _AI_DIGEST_BEFORE_AUTHORSHIP


#: The rows of `_ai_outputs()` the news-v26 write-back touches: per date the three role rows and the eight dated
#: `disclaimer_for` rows (the YouTube title has none) = 3 × 11; the "short" row; and per (category × state × X-URL)
#: the three computed budgets, the eight dated suffixes and the 8 platforms × 2 bodies × 2 check dates composed rows
#: = 16 × 4 × 2 × (3 + 8 + 32).
_AI_ROWS_MOVED_BY_NEWS_V26 = 3 * 11 + 1 + 16 * 4 * 2 * (3 + 8 + 32)


def test_the_authorship_names_and_lines_are_pinned():
    assert pc.AUTHORSHIPS == ("ai", "template")
    assert (pc.AUTHORSHIP_AI, pc.AUTHORSHIP_TEMPLATE) == pc.AUTHORSHIPS
    assert pc.IMAGE_AUTHORSHIPS == pc.AUTHORSHIPS
    assert pc.AI_DISCLOSURES == ("Written with AI assistance", "AI-assisted",
                                 "Script and narration generated with AI")
    # news-v26 (owner 2026-11-28): the template note and the non-affiliation line are no longer written anywhere
    for gone in ("NON_AFFILIATION", "TEMPLATE_NOTE_TEXT", "TEMPLATE_NOTE_VIDEO", "disclaimer_long",
                 "disclaimer_short"):
        assert not hasattr(pc, gone), gone


def test_the_template_authorship_name_matches_the_schema():
    from app.schemas import marketing as sch

    if not hasattr(sch, "TEMPLATE_AUTHORSHIP"):
        pytest.skip("schemas.marketing.TEMPLATE_AUTHORSHIP (contract D2) is not declared yet")
    assert sch.TEMPLATE_AUTHORSHIP == pc.AUTHORSHIP_TEMPLATE


def _template_disclaimers(run_date: date):
    """The disclaimers a template post carries since news-v26: every field's and the card's — the one sentence."""
    out = {f: pc.disclaimer_for(f, run_date, TEMPLATE) for f in pc.CAPTION_FIELDS if f != "youtube_title"}
    out["card"] = pc.disclaimer_card(run_date, TEMPLATE)
    return out


@pytest.mark.parametrize("variant", sorted(pc.CAPTION_FIELDS[:1] + ("x", "card")))
def test_the_template_disclaimers_are_pinned_verbatim(variant):
    assert _template_disclaimers(DATE)[variant] == _GOLDEN["caption"]
    assert pc.disclaimer_card(DATE, authorship=TEMPLATE) == _GOLDEN["card_template"]


def test_template_copy_never_claims_an_ai_wrote_it():
    for variant, text in _template_disclaimers(DATE).items():
        for line in pc.AI_DISCLOSURES:
            assert line.casefold() not in text.casefold(), (variant, line)
        assert not re.search(r"\bAI\b", text) and "narrat" not in text.lower() and "voice" not in text.lower()
        assert text == _template_disclaimers(DATE)["x"] == _all_disclaimers(DATE)["caption"], variant


@pytest.mark.parametrize("kw", [{"allow_emoji": True}, {"allow_emoji": False, "strict_instruments": True},
                                {"allow_emoji": False, "strict_instruments": False}])
def test_the_one_disclaimer_passes_the_public_copy_scan(kw):
    text = pc.disclaimer_text(DATE)
    assert [(v.code, v.detail) for v in scan_text("f", clean(text), **kw)] == _DISCLAIMER_SCAN
    assert clean(text) == text
    assert "\n" not in text
    assert pc.x_link_tokens(text) == []
    assert not re.search(r"[%$#]", text)
    assert not re.search(r"caydex,?\s+inc", text.lower())
    assert not contains_banned_copy(text) and not contains_forecast(text)


def test_the_one_disclaimer_scans_clean_under_every_items_own_settings():
    """It rides on every lesson's every caption, so it is scanned as a body of that item would be."""
    from app.services.marketing import content_pool

    items = [content_pool.get_item(k) for k in content_pool.eligible_keys()]
    assert len(items) >= 30
    text = clean(pc.disclaimer_text(DATE))
    for item in items:
        got = scan_text("threads", text, allow_emoji=True,
                        strict_instruments=content_pool.strict_instruments(item.kind),
                        company_terms=item.company_terms, sheet_words=item.grounding.tokens)
        assert [(v.code, v.detail) for v in got] == _DISCLAIMER_SCAN, item.key


def _template_copy_strings():
    """Every code-owned string a template post can carry: the disclaimers, card, footer, value lines,
    CTAs and the news hashtags."""
    out = list(_template_disclaimers(DATE).values())
    out += [golden for _source, _when, golden in _TEMPLATE_FOOTER_GOLDEN]   # news-v23: every family's short footer
    out += [pc.value_line(s) for s in STATES]
    out += [pc.SEARCH_LINE, pc.DOWNLOAD_LINE]   # the YouTube CTA's tail and the automatic first comment
    out += [c for f in pc.CAPTION_FIELDS for s in STATES for a in (False, True)
            if (c := pc.cta_for(f, allow_x_url=a, store_state=s))]
    out += [pc._CATEGORY_TAG[c] for c in NEWS_CATEGORIES]
    return out


def test_template_copy_passes_the_news_templates_runtime_word_rules():
    """`news_templates` scans every output string with `copy_rules.BANNED_COPY` + `FORECAST_COPY`
    (contract D7 A8), the code-owned suffix included: none of it may trip either."""
    strings = _template_copy_strings()
    assert len(strings) > 20   # anti-vacuity
    for s in strings:
        assert not contains_banned_copy(s), s
        assert not contains_forecast(s), s


@pytest.mark.parametrize("field", pc.CAPTION_FIELDS)
def test_disclaimer_for_no_longer_words_the_authorship(field):
    got = pc.disclaimer_for(field, DATE, TEMPLATE)
    assert got == pc.disclaimer_for(field, DATE, authorship=TEMPLATE) == pc.disclaimer_for(field, DATE)
    assert got == (None if field == "youtube_title" else _GOLDEN["caption"])


@pytest.mark.parametrize("platform", pc.PLATFORMS)
@pytest.mark.parametrize("category", NEWS_CATEGORIES)
@pytest.mark.parametrize("allow_x_url", [False, True])
@pytest.mark.parametrize("state", STATES)
def test_a_template_caption_ends_with_the_one_disclaimer_once(platform, category, allow_x_url, state):
    post = pc.compose(platform, BODIES, category=category, run_date=DATE, allow_x_url=allow_x_url,
                      store_state=state, authorship=TEMPLATE)
    field = _field(platform)
    disc = pc.disclaimer_for(field, DATE, TEMPLATE)
    assert post.caption.startswith(BODIES[field])                 # never sliced
    assert post.caption.endswith(disc) and post.caption.count(disc) == 1
    assert post.caption.count(_caption_line(platform, state)) == 1
    assert post.caption.count(pc.VALUE_PRODUCT) == 1
    assert pc.check_composed(post, DATE, TEMPLATE) == []
    assert pc.check_composed(post, DATE, authorship=TEMPLATE) == []
    for line in pc.AI_DISCLOSURES:
        assert line not in post.caption
    # news-v26: the two authorships end the same way, so each reads clean as the other (the authorship_mismatch rule
    # below is what keeps an AI line out of a template caption)
    assert pc.check_composed(post, DATE) == []
    ai_post = pc.compose(platform, BODIES, category=category, run_date=DATE, allow_x_url=allow_x_url,
                         store_state=state)
    assert pc.check_composed(ai_post, DATE, TEMPLATE) == []
    assert post.caption.rsplit("\n\n", 1)[1] == ai_post.caption.rsplit("\n\n", 1)[1] == _GOLDEN["caption"]
    tags = re.findall(r"#\w+", post.caption)
    assert tags == pc.hashtags_for(field, category)
    if tags:
        assert tags[0] == pc._CATEGORY_TAG[category]


@pytest.mark.parametrize("line", pc.AI_DISCLOSURES + ("written with ai assistance", "AI-ASSISTED"))
@pytest.mark.parametrize("platform", ["x", "facebook", "youtube"])
def test_a_template_post_that_says_an_ai_wrote_it_is_an_authorship_mismatch(line, platform):
    field = _field(platform)
    bodies = dict(BODIES, **{field: f"Three CEOs disclosed purchases. {line}."})
    post = pc.compose(platform, bodies, category="news:ceo_buys", run_date=DATE, authorship=TEMPLATE)
    got = [(v.field, v.code) for v in pc.check_composed(post, DATE, TEMPLATE)]
    assert got == [(platform, "authorship_mismatch")]
    if platform == "youtube":   # the title is read too
        post = pc.compose("youtube", dict(BODIES, youtube_title=f"CEO purchases ({line})"),
                          category="news:ceo_buys", run_date=DATE, authorship=TEMPLATE)
        assert [(v.field, v.code) for v in pc.check_composed(post, DATE, TEMPLATE)] == \
            [("youtube", "authorship_mismatch")]
    # The ai check is untouched: a lesson body may mention AI (its own disclaimer says so anyway).
    ai_post = pc.compose(platform, bodies, category="blueprints", run_date=DATE)
    assert "authorship_mismatch" not in [v.code for v in pc.check_composed(ai_post, DATE)]


#: body_budget(field, "news:ceo_buys", DATE, authorship="template") per state (allow_x_url off), by
#: hand: the disclaimer is 73 characters since news-v26 (the one sentence and "Sep 23, 2026"; the template short
#: form of news-v25 was 81), the tag "#secfilings" 11.
#: X 280 − ("\n\n#secfilings" 13 + "\n\n" + line + "\n\n" 2 + 73) → live 131, prelaunch 150, preorder 121.
_TEMPLATE_BUDGET_GOLDEN = {
    "x": {"prelaunch": 150, "preorder": 121, "live": 131},
    "threads": {"prelaunch": 322, "preorder": 293, "live": 303},
    "bluesky": {"prelaunch": 135, "preorder": 106, "live": 116},
}


@pytest.mark.parametrize("field", sorted(_TEMPLATE_BUDGET_GOLDEN))
@pytest.mark.parametrize("state", STATES)
def test_the_template_computed_budgets_are_pinned(field, state):
    assert len(pc.disclaimer_for(field, DATE, TEMPLATE)) == 73
    assert pc.body_budget(field, "news:ceo_buys", DATE, store_state=state, authorship=TEMPLATE) == \
        _TEMPLATE_BUDGET_GOLDEN[field][state]
    # A body of exactly the budget fits; one more character does not.
    budget = _TEMPLATE_BUDGET_GOLDEN[field][state]
    for n, ok in ((budget, True), (budget + 1, False)):
        post = pc.compose(field, {**BODIES, field: _body_of_length(field, n)}, category="news:ceo_buys",
                          run_date=DATE, store_state=state, authorship=TEMPLATE)
        assert (pc.check_composed(post, DATE, TEMPLATE) == []) is ok, (field, state, n)


@pytest.mark.parametrize("field", pc.CAPTION_FIELDS)
def test_a_template_body_cap_is_the_editorial_cap_where_there_is_room(field):
    if field in COMPUTED:
        # news-v26: one disclaimer for both authorships — a template body has exactly the room a lesson's has
        assert pc.body_budget(field, "news:money_map", DATE, authorship=TEMPLATE) == \
            pc.body_budget(field, "news:money_map", DATE)
    else:
        assert pc.body_budget(field, "news:money_map", DATE, authorship=TEMPLATE) == pc._BODY_CAPS[field]


@pytest.mark.parametrize("allow_x_url", [False, True])
@pytest.mark.parametrize("state", STATES)
def test_every_template_budget_plus_its_suffix_fits_and_never_hits_the_floor(allow_x_url, state):
    for category in NEWS_CATEGORIES + ("news:unknown_series",):
        for field in pc.CAPTION_FIELDS:
            suffix = pc._suffix(field, category, DATE, allow_x_url, state, authorship=TEMPLATE)
            budget = pc.body_budget(field, category, DATE, allow_x_url=allow_x_url, store_state=state,
                                    authorship=TEMPLATE)
            assert budget + pc.measured_length(field, suffix) <= pc.LIMITS[field], (field, category)
            if field in COMPUTED:
                assert pc.LIMITS[field] - pc.measured_length(field, suffix) > pc._MIN_BODY, (field, category)
            for bad in pc.FORBIDDEN_CHARS.get(field, ""):
                assert bad not in suffix, (field, repr(bad))


def test_the_tightest_template_budget_is_the_measured_one():
    """Preorder (the longest value line) with X URLs on, in the series with the longest tag
    (#industrytrends): 93 since news-v26 (the one-sentence disclaimer is 8 characters shorter than the template short
    form; 85 before) — still above _MIN_BODY. Every template SHORT headline is designed to fit it."""
    worst = min(pc.body_budget(f, c, DATE, allow_x_url=a, store_state=s, authorship=TEMPLATE)
                for f in COMPUTED for c in NEWS_CATEGORIES for a in (False, True) for s in STATES)
    assert worst == 93 == pc.body_budget("x", "news:theme_explainer", DATE, allow_x_url=True,
                                         store_state=pc.STORE_PREORDER, authorship=TEMPLATE)
    assert worst > pc._MIN_BODY


_NEWS_TAGS = {
    "news:ceo_buys": "#secfilings", "news:insider_buys": "#secfilings", "news:thirteen_f": "#secfilings",
    "news:congress_count": "#congress", "news:company_stakes": "#businessnews",
    "news:earnings": "#earnings", "news:money_map": "#businessmodel",
    "news:theme_explainer": "#industrytrends",
    # the spotlight lane (news-v22, 2026-11-15): filings, like the Form 4 / 13F roundups
    "news:insider_spotlight": "#secfilings", "news:thirteen_f_spotlight": "#secfilings",
}


def test_the_news_hashtags_are_pinned():
    assert {k: v for k, v in pc._CATEGORY_TAG.items() if k.startswith("news:")} == _NEWS_TAGS
    assert set(_NEWS_TAGS) == set(NEWS_CATEGORIES)


@pytest.mark.parametrize("category", NEWS_CATEGORIES)
def test_a_news_category_gets_its_tag_and_the_base_tags_per_platform(category):
    tag = _NEWS_TAGS[category]
    assert pc.hashtags_for("x", category) == [tag]
    assert pc.hashtags_for("threads", category) == [tag]
    for field in ("tiktok", "instagram", "youtube_description", "linkedin"):
        assert pc.hashtags_for(field, category) == [tag, "#investing", "#financialliteracy"]
    for field in ("bluesky", "facebook", "youtube_title"):
        assert pc.hashtags_for(field, category) == []
    assert pc.hashtags_for("x", "news:unknown_series") == ["#investing"]


def test_every_shipped_series_has_its_news_tag():
    from app.services.marketing import selection

    series = getattr(selection, "SERIES", None)
    if series is None:
        pytest.skip("selection.SERIES (contract D3) is not declared yet")
    # Every registered series has its news tag (news-v22, 2026-11-15: the spotlight pair shipped with its templates
    # — the strict pin the lane work relaxed while the pair was registered ahead of them is back).
    assert {f"news:{s.id}" for s in series} == set(NEWS_CATEGORIES)
    for s in series:
        assert pc.hashtags_for("x", f"news:{s.id}") != ["#investing"], s.id


# ── made_with_ai ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("fmt", ["video", "carousel", "image", "text", "podcast", "article"])
def test_an_ai_post_is_always_made_with_ai(fmt):
    assert pc.made_with_ai("ai", fmt) is True


@pytest.mark.parametrize("fmt, expected", [("video", True), ("image", False), ("text", False)])
def test_a_template_post_is_made_with_ai_only_as_a_narrated_video(fmt, expected):
    assert pc.made_with_ai(TEMPLATE, fmt) is expected


@pytest.mark.parametrize("fmt", ["carousel", "podcast", "article"])
def test_a_template_post_never_takes_a_format_the_templates_do_not_make(fmt):
    with pytest.raises(ValueError):
        pc.made_with_ai(TEMPLATE, fmt)


@pytest.mark.parametrize("fmt", ["", "Video", "video ", "reel", None, 1, ["video"], b"video"])
@pytest.mark.parametrize("authorship", ["ai", TEMPLATE])
def test_made_with_ai_refuses_an_unknown_format(fmt, authorship):
    with pytest.raises(ValueError):
        pc.made_with_ai(authorship, fmt)


def test_the_made_with_ai_format_tables_mirror_the_schema():
    from app.schemas import marketing as sch

    assert pc._POST_FORMATS == sch.POST_FORMATS
    assert pc._TEMPLATE_FORMATS == sch.FROZEN_POST_FORMATS


# Per-post art (workstream C; owner decision 2026-11-15, reversing 2026-10-09's "False on template image posts" for a
# picture that DREW the AI art): `ai_art` makes a template IMAGE post True — never a text post (no picture), and a
# video is True already.
@pytest.mark.parametrize("fmt, ai_art, expected", [
    ("image", True, True), ("image", False, False),
    ("text", True, False), ("text", False, False),
    ("video", True, True), ("video", False, True),
])
def test_a_template_image_post_is_made_with_ai_only_when_its_picture_drew_the_art(fmt, ai_art, expected):
    assert pc.made_with_ai(TEMPLATE, fmt, ai_art=ai_art) is expected


@pytest.mark.parametrize("fmt", ["video", "carousel", "image", "text", "podcast", "article"])
@pytest.mark.parametrize("ai_art", [True, False])
def test_an_ai_post_stays_made_with_ai_whatever_the_art(fmt, ai_art):
    assert pc.made_with_ai("ai", fmt, ai_art=ai_art) is True


@pytest.mark.parametrize("fmt", ["video", "image", "text"])
def test_without_art_the_flag_is_exactly_todays(fmt):
    """The default is no art: every call that predates the art (create_posts on a day without it) answers as before."""
    assert pc.made_with_ai(TEMPLATE, fmt) is pc.made_with_ai(TEMPLATE, fmt, ai_art=False)
    assert pc.made_with_ai("ai", fmt) is pc.made_with_ai("ai", fmt, ai_art=False) is True


@pytest.mark.parametrize("bad", [1, 0, None, "yes", "True", [True]])
@pytest.mark.parametrize("authorship", ["ai", TEMPLATE])
def test_ai_art_must_be_a_real_bool_never_a_guess(bad, authorship):
    with pytest.raises(ValueError, match="ai_art"):
        pc.made_with_ai(authorship, "image", ai_art=bad)


@pytest.mark.parametrize("fmt", ["carousel", "podcast", "article"])
def test_art_never_opens_a_format_no_template_post_takes(fmt):
    with pytest.raises(ValueError):
        pc.made_with_ai(TEMPLATE, fmt, ai_art=True)


def test_the_made_with_ai_docstring_records_the_dated_owner_decision():
    doc = pc.made_with_ai.__doc__ or ""
    assert "2026-10-09" in doc and "2026-11-15" in doc and "ai_art" in doc


# ── an unknown authorship is a ValueError everywhere ─────────────────────────


@pytest.mark.parametrize("junk", JUNK_AUTHORSHIPS)
def test_every_function_refuses_an_unknown_authorship(junk):
    post = pc.compose("x", BODIES, category="news:ceo_buys", run_date=DATE)
    calls = [
        lambda: pc.disclaimer_card(DATE, junk),
        lambda: pc.disclaimer_for("facebook", DATE, junk, video=True),
        lambda: pc.disclaimer_for("x", DATE, junk),
        lambda: pc.disclaimer_for("youtube_title", DATE, junk),   # even where no disclaimer is worded
        lambda: pc._suffix("x", "news:ceo_buys", DATE, False, authorship=junk),
        lambda: pc.body_budget("x", "news:ceo_buys", DATE, authorship=junk),
        lambda: pc.body_budget("tiktok", "news:ceo_buys", DATE, authorship=junk),   # a fixed cap too
        lambda: pc.compose("x", BODIES, category="news:ceo_buys", run_date=DATE, authorship=junk),
        lambda: pc.compose("youtube", BODIES, category="news:ceo_buys", run_date=DATE, authorship=junk),
        lambda: pc.check_composed(post, DATE, junk),
        lambda: pc.image_footer(DATE, junk, source=pc.FOOTER_SOURCE_FORM4, when="filed Oct 5–9, 2026"),
        lambda: pc.made_with_ai(junk, "video"),
    ]
    for i, call in enumerate(calls):
        with pytest.raises(ValueError):
            call()


# ── the template image footer (ONE short line per family since the restyle, news-v23) ───────────────
#
# RESTYLE_SPEC §1 (owner-approved 2026-11-19): "Not investment advice · Source: <family source>" (+ " · <date>" for
# the families that date their picture). The source words are a CLOSED table (`pc.FOOTER_WHEN_PATTERNS`), never a
# free slot; the date has its family's shape. "Educational only", the brand and "Not affiliated with anyone named"
# left the picture; the captions keep them (`_template_outputs` digest, unchanged).

_TEMPLATE_FOOTER_GOLDEN = [
    (pc.FOOTER_SOURCE_FORM4, "filed Nov 17–18, 2026",
     "Not investment advice · Source: SEC Form 4 · filed Nov 17–18, 2026"),
    (pc.FOOTER_SOURCE_FORM4, "filed Nov 16, 2026", "Not investment advice · Source: SEC Form 4 · filed Nov 16, 2026"),
    (pc.FOOTER_SOURCE_FORM4, "filed Sep 28–Oct 2, 2026",
     "Not investment advice · Source: SEC Form 4 · filed Sep 28–Oct 2, 2026"),
    (pc.FOOTER_SOURCE_FORM4, "filed Dec 31, 2026–Jan 4, 2027",
     "Not investment advice · Source: SEC Form 4 · filed Dec 31, 2026–Jan 4, 2027"),
    (pc.FOOTER_SOURCE_13F, "filed Nov 13, 2026", "Not investment advice · Source: SEC Form 13F · filed Nov 13, 2026"),
    (pc.FOOTER_SOURCE_13F, "amended Nov 14, 2026",
     "Not investment advice · Source: SEC Form 13F · amended Nov 14, 2026"),
    (pc.FOOTER_SOURCE_STATEMENTS, "fiscal 2025",
     "Not investment advice · Source: company financial statements · fiscal 2025"),
    # news-v23 phase 3 (2026-11-20): the theme's "growth + profit" picture — its rows' latest fiscal years
    (pc.FOOTER_SOURCE_STATEMENTS, "fiscal 2025 or 2026",
     "Not investment advice · Source: company financial statements · fiscal 2025 or 2026"),
    (pc.FOOTER_SOURCE_STATEMENTS, "fiscal 2024 to 2026",
     "Not investment advice · Source: company financial statements · fiscal 2024 to 2026"),
    (pc.FOOTER_SOURCE_EARNINGS, None, "Not investment advice · Source: company results and analyst consensus"),
    (pc.FOOTER_SOURCE_CONGRESS, "November 2026",
     "Not investment advice · Source: congressional disclosures · November 2026"),
    (pc.FOOTER_SOURCE_FILINGS, None, "Not investment advice · Source: company filings"),
    (pc.FOOTER_SOURCE_FILINGS_MARKET, None, "Not investment advice · Source: company filings and market data"),
]


def test_the_template_footer_sources_are_the_spec_words_verbatim():
    assert (pc.FOOTER_SOURCE_FORM4, pc.FOOTER_SOURCE_13F, pc.FOOTER_SOURCE_STATEMENTS, pc.FOOTER_SOURCE_EARNINGS,
            pc.FOOTER_SOURCE_CONGRESS, pc.FOOTER_SOURCE_FILINGS, pc.FOOTER_SOURCE_FILINGS_MARKET) == (
        "SEC Form 4", "SEC Form 13F", "company financial statements", "company results and analyst consensus",
        "congressional disclosures", "company filings", "company filings and market data")
    assert set(pc.FOOTER_WHEN_PATTERNS) == set(pc.IMAGE_FOOTER_SOURCES)
    assert {s for s, _w, _g in _TEMPLATE_FOOTER_GOLDEN} == set(pc.IMAGE_FOOTER_SOURCES)   # every family pinned
    # the families that end at their source, and the ones that date their picture
    assert {s for s, p in pc.FOOTER_WHEN_PATTERNS.items() if p is None} == {
        pc.FOOTER_SOURCE_EARNINGS, pc.FOOTER_SOURCE_FILINGS, pc.FOOTER_SOURCE_FILINGS_MARKET}


@pytest.mark.parametrize("source, when, golden", _TEMPLATE_FOOTER_GOLDEN)
def test_the_template_image_footer_is_pinned_verbatim(source, when, golden):
    from app.schemas.marketing import ONSCREEN_TEXT_MAX_CHARS, validate_onscreen_text

    for run_date in (DATE, date(2028, 2, 29)):   # the date is the family's, never the run date
        assert pc.image_footer(run_date, TEMPLATE, source=source, when=when) == golden
        assert pc.image_footer(run_date, authorship=TEMPLATE, source=source, when=when) == golden
    assert golden.startswith(f"{pc.IMAGE_FOOTER_HEAD} · Source: {source}")
    assert pc.PUBLISHER not in golden and "Not affiliated with anyone named" not in golden
    assert len(golden) <= pc.IMAGE_FOOTER_MAX_CHARS <= ONSCREEN_TEXT_MAX_CHARS
    validate_onscreen_text([golden])   # declarable as on-screen text
    assert pc.image_footer_problem(golden, TEMPLATE) is None
    assert pc.image_footer_problem(golden, TEMPLATE, source=source) is None


@pytest.mark.parametrize("source, when, golden", _TEMPLATE_FOOTER_GOLDEN)
def test_the_template_image_footer_passes_the_public_copy_scan(source, when, golden):
    for kw in ({"allow_emoji": True}, {"allow_emoji": False, "strict_instruments": True},
               {"allow_emoji": False, "strict_instruments": False}):
        assert [(v.code, v.detail) for v in scan_text("f", clean(golden), **kw)] == _SHORT_FOOTER_SCAN, kw
    assert clean(golden) == golden and "\n" not in golden
    assert not re.search(r"\bAI\b", golden) and "Written with AI" not in golden
    assert pc.x_link_tokens(golden) == []
    assert not contains_banned_copy(golden) and not contains_forecast(golden)
    assert not re.search(r"[%$]", golden)
    low = golden.lower()
    for word in ("fmp", "financial modeling prep", "pick", "signal", "recommend", "buy", "sell", "price", "caydex",
                 "educational", "affiliated", "quarter"):
        assert not re.search(rf"(?<![a-z]){re.escape(word)}", low), word


@pytest.mark.parametrize("kw", [
    {}, {"when": "filed Oct 5–9, 2026"},
    {"source": pc.FOOTER_SOURCE_FORM4}, {"source": pc.FOOTER_SOURCE_13F}, {"source": pc.FOOTER_SOURCE_STATEMENTS},
    {"source": pc.FOOTER_SOURCE_CONGRESS},
    {"source": pc.FOOTER_SOURCE_EARNINGS, "when": "filed Oct 5, 2026"},
    {"source": pc.FOOTER_SOURCE_FILINGS, "when": "fiscal 2025"},
])
def test_the_template_image_footer_needs_exactly_its_familys_date(kw):
    with pytest.raises(ValueError):
        pc.image_footer(DATE, TEMPLATE, **kw)


@pytest.mark.parametrize("source", [
    "SEC Form 4 filings", "SEC Form 13F-HR/A", "sec form 4", "SEC Form 4 ", " SEC Form 4", "FMP",
    "Financial Modeling Prep", "https://www.sec.gov", "company revenue breakdowns; grouping by Caydex",
    "Nscale Form S-1 (Sep 18, 2026)", "", None, 4, b"SEC Form 4", ["SEC Form 4"],
])
def test_a_source_outside_the_family_table_is_refused(source):
    """The source is CODE-OWNED: the old free slot (a stake's own document title, the vendor's name, a link) is gone."""
    with pytest.raises(ValueError):
        pc.image_footer(DATE, TEMPLATE, source=source, when="filed Oct 5, 2026")
    with pytest.raises(ValueError):
        pc.image_footer(DATE, TEMPLATE, source=source)


@pytest.mark.parametrize("source, bad", [
    (pc.FOOTER_SOURCE_FORM4, "Filed Oct 5–9, 2026"),          # the old as-of label (capital F)
    (pc.FOOTER_SOURCE_FORM4, "filed Oct 5-9, 2026"),          # a hyphen, never the en dash
    (pc.FOOTER_SOURCE_FORM4, "filed Oct 5–9"),                # no year
    (pc.FOOTER_SOURCE_FORM4, "filed October 5, 2026"),
    (pc.FOOTER_SOURCE_FORM4, "filed Oct 5, 2026 · Caydex"),
    (pc.FOOTER_SOURCE_13F, "Quarter ended Sep 30, 2026 · filed Nov 14, 2026"),   # the owner dropped the quarter
    (pc.FOOTER_SOURCE_13F, "filed Nov 13, 2026 · amended Nov 14, 2026"),        # one date, never both
    (pc.FOOTER_SOURCE_13F, "filed Nov 31st, 2026"),
    (pc.FOOTER_SOURCE_STATEMENTS, "Fiscal 2025"), (pc.FOOTER_SOURCE_STATEMENTS, "fiscal 2025, ended Aug 31, 2025"),
    (pc.FOOTER_SOURCE_CONGRESS, "Nov 2026"), (pc.FOOTER_SOURCE_CONGRESS, "November 2026 · as of Nov 18, 2026"),
    (pc.FOOTER_SOURCE_CONGRESS, "november 2026"),
    (pc.FOOTER_SOURCE_FORM4, "filed Oct 5, 2026\n"), (pc.FOOTER_SOURCE_FORM4, " filed Oct 5, 2026"),
    (pc.FOOTER_SOURCE_FORM4, "filed Oct 5, 2026 " + "x" * 200),
])
def test_a_date_outside_its_familys_shape_is_refused(source, bad):
    with pytest.raises(ValueError):
        pc.image_footer(DATE, TEMPLATE, source=source, when=bad)


@pytest.mark.parametrize("kw", [{"source": pc.FOOTER_SOURCE_FORM4}, {"when": "fiscal 2025"},
                                {"source": pc.FOOTER_SOURCE_13F, "when": "filed Nov 13, 2026"},
                                {"as_of": "Fiscal 2025"}])
def test_the_ai_image_footer_refuses_a_source_or_date(kw):
    """The ai footer has no slot for them: a caller passing one has confused the two authorships (and the old
    `as_of` keyword is gone — a caller still passing it fails loudly)."""
    with pytest.raises((ValueError, TypeError)):
        pc.image_footer(DATE, **kw)
    with pytest.raises((ValueError, TypeError)):
        pc.image_footer(DATE, "ai", **kw)


#: Every picture footer a release before the restyle wrote (news-v22): the server refuses each as a stored footer.
_LONG_FOOTERS = [
    "Educational only · not investment advice · Written with AI assistance · Oct 9, 2026 · Caydex",
    ("Educational only · not investment advice · Source: SEC Form 4 filings · Filed Nov 9–15, 2026 · Caydex · "
     "Not affiliated with anyone named"),
    ("Educational only · not investment advice · Source: SEC Form 13F · Quarter ended Sep 30, 2026 · filed Nov 13, "
     "2026 · Caydex · Not affiliated with anyone named"),
    ("Educational only · not investment advice · Source: company financial statements · Fiscal 2025, ended Aug 31, "
     "2025 · Caydex · Not affiliated with anyone named"),
]


@pytest.mark.parametrize("footer", _LONG_FOOTERS)
@pytest.mark.parametrize("authorship", ["ai", TEMPLATE])
def test_image_footer_problem_refuses_the_long_footer_of_before_the_restyle(footer, authorship):
    assert pc.image_footer_problem(footer, authorship) is not None


@pytest.mark.parametrize("footer, authorship, source, ok", [
    ("Not investment advice", "ai", None, True),
    ("Not investment advice", TEMPLATE, None, False),          # a lesson's footer is never a template's
    ("Not investment advice · Source: company filings", "ai", None, False),
    ("Not investment advice · Source: company filings", TEMPLATE, None, True),
    ("Not investment advice · Source: company filings", TEMPLATE, pc.FOOTER_SOURCE_FILINGS, True),
    ("Not investment advice · Source: company filings", TEMPLATE, pc.FOOTER_SOURCE_FILINGS_MARKET, False),
    ("Not investment advice · Source: company filings and market data", TEMPLATE, pc.FOOTER_SOURCE_FILINGS, False),
    ("Not investment advice · Source: company filings and market data", TEMPLATE, None, True),
    ("Not investment advice · Source: SEC Form 4 · filed Nov 9–15, 2026", TEMPLATE, pc.FOOTER_SOURCE_FORM4, True),
    ("Not investment advice · Source: SEC Form 4 · filed Nov 9–15, 2026", TEMPLATE, pc.FOOTER_SOURCE_13F, False),
    ("Not investment advice · Source: SEC Form 4", TEMPLATE, None, False),                    # its date is missing
    ("Not investment advice · Source: company filings · fiscal 2025", TEMPLATE, None, False),  # a date it never takes
    ("Not investment advice · Source: SEC Form 4 filings · filed Nov 9, 2026", TEMPLATE, None, False),
    ("Not investment advice · Source: FMP", TEMPLATE, None, False),
    ("not investment advice", "ai", None, False), ("Not investment advice ", "ai", None, False),
    ("Not investment advice · Caydex", "ai", None, False),
    ("Not investment advice · Source: company filings", "human", None, False),
    (None, "ai", None, False), (3, TEMPLATE, None, False), ("x" * 10_000, TEMPLATE, None, False),
])
def test_image_footer_problem_accepts_exactly_what_image_footer_writes(footer, authorship, source, ok):
    assert (pc.image_footer_problem(footer, authorship, source=source) is None) is ok


def test_image_footer_problem_agrees_with_image_footer_on_every_family():
    """What `image_footer` writes, `image_footer_problem` accepts — and nothing that differs by one character."""
    for source, when, golden in _TEMPLATE_FOOTER_GOLDEN:
        written = pc.image_footer(DATE, TEMPLATE, source=source, when=when)
        assert pc.image_footer_problem(written, TEMPLATE, source=source) is None
        for mutant in (written + ".", written[:-1], written.replace("·", "-", 1), written.upper(),
                       "Educational only · " + written, written + " · Caydex"):
            assert pc.image_footer_problem(mutant, TEMPLATE) is not None, mutant


# ══ Batch 3 (2026-10-20): the per-FORMAT disclaimer of an EXTRA video post ══════════════════════════════
#
# Owner decision 2 (2026-10-15): Facebook, LinkedIn and Threads may also post the day's narrated video. Their
# caption's disclaimer is composed per PLATFORM (the text wording), so their EXTRA video post carries the
# platform's OWN accepted caption with only that code-owned disclaimer swapped for the narrated-video one
# (`extra_video_caption`). Nothing scans this copy at runtime: these tests are its guard. `video=None` — every
# caller before Batch 3 — must stay byte for byte what it was.

from datetime import timedelta  # noqa: E402

from app.schemas import marketing as schemas  # noqa: E402

_BATCH3_DATES = {date(2026, 9, 23): "Sep 23, 2026", date(2027, 1, 5): "Jan 5, 2027",
                 date(2028, 2, 29): "Feb 29, 2028"}


@pytest.mark.parametrize("authorship", ["ai", TEMPLATE])
@pytest.mark.parametrize("run_date", sorted(_BATCH3_DATES))
def test_batch3_disclaimer_for_reads_video_and_still_checks_it(authorship, run_date):
    """news-v26: `video` (None, True, False) no longer changes a word — every field's disclaimer is the one sentence and
    the date — and check_composed gives the same verdicts with and without video=None, on clean and broken captions."""
    want = f"{_SENTENCE} {_BATCH3_DATES[run_date]}"
    for field in pc.CAPTION_FIELDS:
        expected = None if field == "youtube_title" else want
        assert pc.disclaimer_for(field, run_date, authorship) == expected, field
        assert pc.disclaimer_for(field, run_date, authorship, video=None) == expected, field
        if field not in VIDEO_FIELDS and field != "youtube_title":
            assert pc.disclaimer_for(field, run_date, authorship, video=False) == want, field
    assert pc.NARRATED_FIELDS == VIDEO_FIELDS
    category = "news:ceo_buys" if authorship == TEMPLATE else "blueprints"
    bad = dict(BODIES, youtube_title="Price > value\nnow", x="a" * 300, youtube_description="Patience > timing.")
    for platform in pc.PLATFORMS:
        for bodies in (BODIES, bad):
            post = pc.compose(platform, bodies, category=category, run_date=run_date, store_state="live",
                              authorship=authorship)
            for checked_on in (run_date, run_date + timedelta(days=1)):
                plain = [v.as_dict() for v in pc.check_composed(post, checked_on, authorship)]
                assert [v.as_dict() for v in pc.check_composed(post, checked_on, authorship, video=None)] == plain
                # the disclaimer is dated on EVERY field now (the old X / Threads / Bluesky form was not)
                assert ("disclaimer_missing" in {v["code"] for v in plain}) is (checked_on != run_date)
            assert pc.check_composed(post, run_date, authorship) == [] or bodies is bad


#: sha256 of `_template_outputs()` computed on the module BEFORE Batch 3 (2026-10-20): every template-authored
#: disclaimer, budget, suffix, composed caption and verdict. The ai outputs are pinned above
#: (`_AI_DIGEST_SEARCH_LINE`); together they say the per-format disclaimer changed nothing a caller already
#: had.
_TEMPLATE_DIGEST_BEFORE_BATCH3 = "fb0f9906fd5bd2c688cabbca9687362354f8c1ac6ac791680b08b5648c29906c"
#: …and since news-v26 (owner 2026-11-28): the one sentence and the date. `_as_before_news_v26` writes the old
#: template disclaimers back and must reproduce `_TEMPLATE_DIGEST_BEFORE_BATCH3` exactly.
_TEMPLATE_DIGEST_NEWS_V26 = "d611c691caec5f9ae57e6e201b149a09ea0bba7cb27d666e297a9e7cde0b3890"
#: …and since slice 4 of news-v26 (owner 2026-12-03): the live YouTube description's "Download …" store line.
#: `_as_before_the_download_line` writes "Search …" back and must reproduce `_TEMPLATE_DIGEST_NEWS_V26` exactly.
_TEMPLATE_DIGEST_DOWNLOAD_LINE = "718f3f19d15d028720ea85369b79309097f50fe7e7aa35f4f4d1a0e09bcd0abb"


def _template_outputs():
    rows = []
    for d in sorted(_BATCH3_DATES):
        # news-v26: the roles the old long / long-video disclaimers and card played, as the module words them now
        rows.append(["long", str(d), pc.disclaimer_for("facebook", d, TEMPLATE)])
        rows.append(["long_video", str(d), pc.disclaimer_for("tiktok", d, TEMPLATE)])
        rows.append(["card", str(d), pc.disclaimer_card(d, TEMPLATE)])
        for field in pc.CAPTION_FIELDS:
            rows.append(["disclaimer_for", field, str(d), pc.disclaimer_for(field, d, TEMPLATE)])
    rows.append(["short", pc.disclaimer_for("x", DATE, TEMPLATE)])
    bad_bodies = dict(BODIES, youtube_title="Price > value\nnow", x="a" * 300, youtube_description="Patience > timing.")
    # the categories that existed before Batch 3 (news-v22's two spotlight categories are pinned by their own test:
    # every output of theirs is the Form 4 roundup's, `test_news_v22_the_spotlight_categories_compose_as_the_roundups`)
    for category in NEWS_CATEGORIES[:8] + CATEGORIES[:2]:
        for state in STATES + ("junk",):
            for allow in (False, True):
                for field in pc.CAPTION_FIELDS:
                    rows.append(["budget", category, state, allow, field,
                                 pc.body_budget(field, category, DATE, allow_x_url=allow, store_state=state,
                                                authorship=TEMPLATE)])
                    rows.append(["suffix", category, state, allow, field,
                                 pc._suffix(field, category, DATE, allow, state, authorship=TEMPLATE)])
                for platform in pc.PLATFORMS:
                    for bodies in (BODIES, bad_bodies):
                        post = pc.compose(platform, bodies, category=category, run_date=DATE, allow_x_url=allow,
                                          store_state=state, authorship=TEMPLATE)
                        for checked_on in (DATE, date(2026, 9, 24)):
                            rows.append(["compose", category, state, allow, platform, post.as_dict(),
                                         [v.as_dict() for v in pc.check_composed(post, checked_on, TEMPLATE)]])
    return rows


def test_batch3_every_template_output_is_byte_identical_to_before_batch3_but_the_disclaimer():
    rows = _template_outputs()
    assert len(rows) == 4037   # anti-vacuity: the whole matrix is really walked
    blob = json.dumps(rows, ensure_ascii=False, sort_keys=True)
    assert hashlib.sha256(blob.encode("utf-8")).hexdigest() == _TEMPLATE_DIGEST_DOWNLOAD_LINE
    # slice 4 of news-v26: only the LIVE YouTube-description store line moved (10 categories × 2 X-URL settings × one
    # suffix row and 2 bodies × 2 check dates of composed YouTube captions); written back, news-v26 comes back
    rows, live = _as_before_the_download_line(rows)
    assert live == 10 * 2 * (1 + 2 * 2)
    blob = json.dumps(rows, ensure_ascii=False, sort_keys=True)
    assert hashlib.sha256(blob.encode("utf-8")).hexdigest() == _TEMPLATE_DIGEST_NEWS_V26
    # news-v26: only the disclaimer moved — written back, the pre-Batch-3 digest comes back exactly
    before, moved = _as_before_news_v26(rows, TEMPLATE)
    # per date the three role rows and eight dated disclaimer_for rows; the short row; per (10 categories × 4 states
    # × 2 X-URL settings) three computed budgets, eight suffixes and 8 platforms × 2 bodies × 2 check dates
    assert moved == 3 * 11 + 1 + 10 * 4 * 2 * (3 + 8 + 32)
    blob = json.dumps(before, ensure_ascii=False, sort_keys=True)
    assert hashlib.sha256(blob.encode("utf-8")).hexdigest() == _TEMPLATE_DIGEST_BEFORE_BATCH3
    # and the ai outputs, through the authorship digest the drop-2 test already pins (news-v26's, slice 4)
    assert _ai_digest() == _AI_DIGEST_DOWNLOAD_LINE


@pytest.mark.parametrize("category", ["news:insider_spotlight", "news:thirteen_f_spotlight"])
def test_news_v22_the_spotlight_categories_compose_as_the_roundups(category):
    """The spotlight lane's two categories (news-v22, 2026-11-15) carry the filings tag (#secfilings), so every budget,
    suffix and composed caption is the Form 4 roundup's byte for byte — no new copy anywhere in this module."""
    assert NEWS_CATEGORIES[:8] == ("news:ceo_buys", "news:insider_buys", "news:thirteen_f", "news:congress_count",
                                   "news:company_stakes", "news:earnings", "news:money_map", "news:theme_explainer")
    assert pc._CATEGORY_TAG[category] == pc._CATEGORY_TAG["news:ceo_buys"] == "#secfilings"
    for state in STATES:
        for allow in (False, True):
            for field in pc.CAPTION_FIELDS:
                assert pc.body_budget(field, category, DATE, allow_x_url=allow, store_state=state,
                                      authorship=TEMPLATE) == pc.body_budget(
                    field, "news:ceo_buys", DATE, allow_x_url=allow, store_state=state, authorship=TEMPLATE)
            for platform in pc.PLATFORMS:
                a = pc.compose(platform, BODIES, category=category, run_date=DATE, allow_x_url=allow,
                               store_state=state, authorship=TEMPLATE)
                b = pc.compose(platform, BODIES, category="news:ceo_buys", run_date=DATE, allow_x_url=allow,
                               store_state=state, authorship=TEMPLATE)
                assert a.as_dict() == b.as_dict() and pc.check_composed(a, DATE, TEMPLATE) == []


@pytest.mark.parametrize("authorship", ["ai", TEMPLATE])
def test_batch3_video_true_is_refused_on_x_and_the_youtube_title(authorship):
    for field in ("x", "youtube_title"):
        with pytest.raises(ValueError, match="never carries"):
            pc.disclaimer_for(field, DATE, authorship, video=True)
    x_post = pc.compose("x", BODIES, category="blueprints", run_date=DATE, authorship=authorship)
    with pytest.raises(ValueError):
        pc.check_composed(x_post, DATE, authorship, video=True)
    # every other field takes video=True — and since news-v26 words it as every caption: the one sentence and date
    for field in [f for f in pc.CAPTION_FIELDS if f not in ("x", "youtube_title")]:
        text = pc.disclaimer_for(field, DATE, authorship, video=True)
        assert text == pc.disclaimer_for(field, DATE, authorship) == _GOLDEN["caption"], field
    # False on a narrated field would under-disclose the narration; a non-bool is never read as one
    for field in VIDEO_FIELDS:
        with pytest.raises(ValueError, match="narrated video"):
            pc.disclaimer_for(field, DATE, authorship, video=False)
    for junk in ("yes", 1, 0, "", [], "True"):
        with pytest.raises(ValueError, match="None or a bool"):
            pc.disclaimer_for("facebook", DATE, authorship, video=junk)


def _fits_threads_to_the_limit(authorship: str, state: str) -> str:
    """A Threads body whose composed TEXT caption is exactly 500 characters (its limit)."""
    category = "news:ceo_buys" if authorship == TEMPLATE else "blueprints"
    budget = pc.body_budget("threads", category, DATE, store_state=state, authorship=authorship)
    return "a" * budget


@pytest.mark.parametrize("platform", pc.EXTRA_VIDEO_FIELDS)
@pytest.mark.parametrize("authorship", ["ai", TEMPLATE])
@pytest.mark.parametrize("state", ["live", "prelaunch"])
@pytest.mark.parametrize("allow_x_url", [False, True])
def test_batch3_extra_video_caption_is_the_accepted_caption_since_news_v26(platform, authorship, state, allow_x_url):
    """Until news-v25 the swap put in the narrated-video disclaimer; since news-v26 the video post's disclaimer is the
    one sentence and the date too, so the extra caption is the accepted caption, character for character."""
    category = "news:ceo_buys" if authorship == TEMPLATE else "blueprints"
    post = pc.compose(platform, BODIES, category=category, run_date=DATE, allow_x_url=allow_x_url,
                      store_state=state, authorship=authorship)
    assert pc.check_composed(post, DATE, authorship) == []
    got = pc.extra_video_caption(platform, post.caption, DATE, authorship)
    assert got == post.caption
    assert got.endswith(_GOLDEN["caption"]) and got.count(_GOLDEN["caption"]) == 1
    assert got.count(pc.VALUE_PRODUCT) == 1 and pc.carries_go_link(platform, got)
    for line in pc.AI_DISCLOSURES:
        assert line.casefold() not in got.casefold()
    assert pc.check_composed(pc.ComposedPost(platform, None, got), DATE, authorship, video=True) == []
    assert pc.extra_video_caption(platform, post.caption, DATE, authorship=authorship) == got     # deterministic


@pytest.mark.parametrize("authorship", ["ai", TEMPLATE])
def test_batch3_extra_video_caption_refuses(authorship):
    category = "news:ceo_buys" if authorship == TEMPLATE else "blueprints"
    posts = {p: pc.compose(p, BODIES, category=category, run_date=DATE, store_state="live", authorship=authorship)
             for p in pc.PLATFORMS}
    for platform in pc.EXTRA_VIDEO_FIELDS:
        caption = posts[platform].caption
        legacy = _swap_tail(caption, _GOLDEN["caption"], _legacy_for(platform, DATE, authorship))
        refused = [
            ("not composed by post_copy", f"copy {platform}", DATE, authorship),
            ("the disclaimer cut", caption[:-5], DATE, authorship),
            ("text after the disclaimer", caption + " More.", DATE, authorship),
            ("the disclaimer twice", caption + "\n\n" + pc.disclaimer_for(platform, DATE, authorship), DATE,
             authorship),
            # news-v26: a caption composed under the old per-authorship wording is not today's (a lesson accepted
            # before the deploy loses its extra video posts, never gets a guessed caption)
            ("the news-v25 wording", legacy, DATE, authorship),
            ("not a string", None, DATE, authorship),
            ("bytes", caption.encode("utf-8"), DATE, authorship),
            ("a date string", caption, DATE.isoformat(), authorship),
            ("another date", caption, DATE + timedelta(days=1), authorship),   # dated on every field now
        ]
        for label, cap, day, who in refused:
            with pytest.raises(ValueError):
                pc.extra_video_caption(platform, cap, day, who)
    for junk in ("ai ", "AI", None, 1, "human"):
        with pytest.raises(ValueError):
            pc.extra_video_caption("facebook", posts["facebook"].caption, DATE, junk)
    # never a platform whose PRIMARY post is the video, never X (two formats), never Bluesky (deferred)
    for platform, caption in [("tiktok", posts["tiktok"].caption), ("instagram", posts["instagram"].caption),
                              ("youtube", posts["youtube"].caption), ("youtube_description", posts["youtube"].caption),
                              ("x", posts["x"].caption), ("bluesky", posts["bluesky"].caption),
                              ("FACEBOOK", posts["facebook"].caption), (None, posts["facebook"].caption),
                              (7, posts["facebook"].caption)]:
        with pytest.raises(ValueError, match="takes no extra video post"):
            pc.extra_video_caption(platform, caption, DATE, authorship)
    # a Threads caption at its 500-character limit is the extra video's caption too (the same disclaimer, news-v26)
    for state in ("live", "prelaunch"):
        bodies = dict(BODIES, threads=_fits_threads_to_the_limit(authorship, state))
        full = pc.compose("threads", bodies, category=category, run_date=DATE, store_state=state,
                          authorship=authorship)
        assert len(full.caption) == pc.LIMITS["threads"] == 500 and pc.check_composed(full, DATE, authorship) == []
        assert pc.extra_video_caption("threads", full.caption, DATE, authorship) == full.caption


def test_batch3_a_refusal_never_carries_caption_text():
    secret = "Northwind Capital disclosed nothing"
    for cap in (secret, f"{secret}\n\n" + pc.disclaimer_for("facebook", DATE) + " tail"):
        with pytest.raises(ValueError) as ei:
            pc.extra_video_caption("facebook", cap, DATE)
        assert "Northwind" not in str(ei.value)


def test_batch3_extra_video_fields_mirror_the_schema():
    assert pc.EXTRA_VIDEO_FIELDS == schemas.EXTRA_VIDEO_PLATFORMS == ("facebook", "linkedin", "threads")
    assert set(pc.EXTRA_VIDEO_FIELDS) == set(schemas.EXTRA_POST_FORMATS_BY_PLATFORM)
    assert set(pc.EXTRA_VIDEO_FIELDS) <= set(pc.PLATFORMS) & set(pc.CAPTION_FIELDS)
    assert not set(pc.EXTRA_VIDEO_FIELDS) & set(pc.NARRATED_FIELDS)
    # the narrated fields are exactly the PRIMARY map's video platforms (YouTube's caption is its description)
    video_platforms = {p for p, fmts in schemas.POST_FORMATS_BY_PLATFORM.items() if "video" in fmts}
    assert {("youtube" if f == "youtube_description" else f) for f in pc.NARRATED_FIELDS} == video_platforms
    # a Threads video caption is capped in BYTES at the number Threads caps its text in characters
    assert schemas.THREADS_VIDEO_CAPTION_MAX_BYTES == pc.LIMITS["threads"] == 500
    # every extra pair's caption ends like its platform's own (news-v26: the one sentence and the date)
    for platform, fmts in schemas.EXTRA_POST_FORMATS_BY_PLATFORM.items():
        assert fmts == ("video",)
        for authorship in pc.AUTHORSHIPS:
            assert pc.disclaimer_for(platform, DATE, authorship, video=True) == \
                pc.disclaimer_for(platform, DATE, authorship) == _GOLDEN["caption"]


# ── news-v22: the closed first-line prefixes (owner decision 2026-11-15 "Loosen caption hype words") ──────────────
#
# `news_templates.FIRST_LINE_PREFIXES` open a template caption's first line; this module only counts them. X weighs
# each emoji 2 (twitter-text v3), so a prefix costs X one more than its code points; Bluesky counts code points; the
# emoji is 4 UTF-8 bytes (Threads' picture-post cap is in bytes). design_content step 7: 13 / 27 / 15 on X.


@pytest.mark.parametrize("pid, x_weight, code_points", [
    ("insider.breaking", 13, 12), ("insider.alert", 27, 26), ("thirteen_f.filing", 15, 14),
    ("earnings.breaking", 13, 12)])
def test_news_v22_a_first_line_prefix_costs_x_its_emoji_twice(pid, x_weight, code_points):
    from app.services.marketing import news_templates as T

    head = T.FIRST_LINE_PREFIXES[pid] + " "
    assert pc.x_weighted_length(head) == pc.measured_length("x", head) == x_weight == len(head) + 1
    assert pc.measured_length("bluesky", head) == pc.measured_length("threads", head) == code_points == len(head)
    assert len(head.encode("utf-8")) == code_points + 3
    # a prefixed body that fills X's template budget exactly composes at 280 weighted; one character more is refused
    category = "news:insider_spotlight"
    budget = pc.body_budget("x", category, DATE, store_state=pc.STORE_LIVE, authorship=TEMPLATE)
    body = head + "a" * (budget - x_weight)
    post = pc.compose("x", {"x": body}, category=category, run_date=DATE, store_state=pc.STORE_LIVE,
                      authorship=TEMPLATE)
    assert pc.x_weighted_length(post.caption) == pc.LIMITS["x"] and pc.check_composed(post, DATE, TEMPLATE) == []
    over = pc.compose("x", {"x": body + "a"}, category=category, run_date=DATE, store_state=pc.STORE_LIVE,
                      authorship=TEMPLATE)
    assert "over_platform_limit" in {v.code for v in pc.check_composed(over, DATE, TEMPLATE)}
    # the composed caption keeps the prefix at position 0 and its code-owned suffix whole
    assert post.caption.startswith(head) and post.caption.endswith(pc.disclaimer_for("x", DATE, TEMPLATE))


@pytest.mark.parametrize("when", ["fiscal 2025 and 2026", "fiscal 2025 or", "fiscal 2025–2026", "fiscal 25 or 26",
                                  "fiscal 2025 or 2026 or 2027", "fiscal 2025, 2026", "fiscal year 2025"])
def test_phase3_the_statements_footer_takes_only_one_year_two_years_or_a_span(when):
    """news-v23 phase 3 (2026-11-20): the statements family's date is one fiscal year (a Money Map), or — the theme's
    "growth + profit" rows — two years ("fiscal 2025 or 2026", the theme sub line's own wording) or a span ("fiscal 2024
    to 2026"); anything else is refused, at write and at the server's re-check."""
    with pytest.raises(ValueError):
        pc.image_footer(DATE, TEMPLATE, source=pc.FOOTER_SOURCE_STATEMENTS, when=when)
    bad = f"{pc.IMAGE_FOOTER_HEAD} · Source: {pc.FOOTER_SOURCE_STATEMENTS} · {when}"
    assert pc.image_footer_problem(bad, TEMPLATE) is not None


# ── news-v26: the SHORT END CARD of every video (owner decisions 2026-11-28) ──────────────────────────────────────────
#
# "for the final screen, keep it simple like use only "educational,...... not investment advice" sentence and date Nov
# 28, 2026 only. and move this sentence below. AI only read "Download Caydex on the App Store" only, no need to read
# the whole disclaim." — `post_copy.end_card`: the note (the one sentence), the date alone, the line the voice says
# (per store state) and whether the CTA draws the download icon. Code-owned; nothing scans it at runtime, so these
# tests are its only guard.

_END_VOICE_GOLDEN = {"live": "Download Caydex on the App Store.", "preorder": "Pre-order Caydex on the App Store."}
#: What the public-copy scan finds in each spoken store line: the brand, and — the owner's explicit wording for the
#: SPOKEN line only — "download" (live) or the pre-order CTA (preorder). Nothing else.
_END_VOICE_SCAN = {"live": [("brand_mention", "download"), ("brand_mention", "caydex")],
                   "preorder": [("brand_mention", "caydex"), ("brand_mention", "pre-order caydex on the app store")]}


def test_news_v26_the_end_card_texts_are_pinned_verbatim():
    assert pc.END_CARD_NOTE == "Educational, impersonal information — not investment advice." == _SENTENCE
    assert pc.END_CARD_VOICE == _END_VOICE_GOLDEN
    assert pc.END_CARD_ICON_STATES == (pc.STORE_LIVE,)
    assert pc.END_CARD_KEYS == ("note", "date", "voice", "icon")
    # the note is the captions' own sentence, and the card's date is the captions' own date
    assert pc.disclaimer_text(DATE) == f"{pc.END_CARD_NOTE} {pc.end_card_date(DATE)}"


@pytest.mark.parametrize("state, voice, icon", [("live", "Download Caydex on the App Store.", True),
                                                ("preorder", "Pre-order Caydex on the App Store.", False),
                                                ("prelaunch", None, False)])
def test_news_v26_the_end_card_per_store_state(state, voice, icon):
    """Live: "Download…" spoken, the download icon drawn. Pre-order: the line says pre-order and NO download icon
    (DESIGN_REVIEW_2 L4: a download glyph on a pre-order page would say what the line was reworded to avoid).
    Prelaunch (an unset or mistyped store URL): no line at all — the claim-free CTA shows silently."""
    got = pc.end_card(DATE, state)
    assert got == {"note": _SENTENCE, "date": "Sep 23, 2026", "voice": voice, "icon": icon}
    assert pc.end_card_voice(state) == voice
    assert pc.end_card_problem(got, DATE, state) is None


@pytest.mark.parametrize("junk", [None, "", "LIVE", " live", "Preorder", "pre-order", 1, True, ["live"], {"live": 1}])
def test_news_v26_an_unknown_store_state_ends_like_prelaunch(junk):
    assert pc.end_card(DATE, junk) == pc.end_card(DATE, pc.STORE_PRELAUNCH)
    assert pc.end_card_voice(junk) is None


@pytest.mark.parametrize("state", ["live", "preorder"])
def test_news_v26_the_spoken_store_lines_pass_the_public_copy_scan_with_only_their_own_findings(state):
    line = pc.END_CARD_VOICE[state]
    for kw in ({"allow_emoji": True}, {"allow_emoji": False, "strict_instruments": True},
               {"allow_emoji": False, "strict_instruments": False}):
        assert [(v.code, v.detail) for v in scan_text("f", clean(line), **kw)] == _END_VOICE_SCAN[state], kw
    assert clean(line) == line and "\n" not in line and pc.x_link_tokens(line) == []
    assert not re.search(r"[%$#]", line) and not contains_banned_copy(line) and not contains_forecast(line)
    for word in ("now", "available", "free", "today", "best", "#1"):
        assert not re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", line.lower()), word
    # the AUDIO word table holds each spoken word: none over the schema's per-word cap
    from app.schemas.marketing import AUDIO_WORD_MAX_CHARS
    assert all(len(w) <= AUDIO_WORD_MAX_CHARS for w in line.split())


def test_news_v26_download_is_said_only_by_the_live_end_card_voice():
    """The owner's "Download" is the LIVE store line's alone — the end card's SPOKEN line, the last screen's DRAWN CTA
    (the same words, `test_news_v26_the_drawn_download_cta_is_the_live_voice_line_and_scans_like_it`) and, since slice 4
    (owner 2026-12-03: "change the YouTube description and first comment too"), the live YouTube description's store
    line and the live first comment — ONE constant, `DOWNLOAD_LINE`. The value line, the pre-order search line and
    every OTHER caption CTA keep the old rule (never "download", "now", "available" or "free")."""
    for state in STATES:
        assert "download" not in pc.value_line(state).lower()
        for field in pc.CAPTION_FIELDS:
            for allow in (False, True):
                cta = (pc.cta_for(field, allow_x_url=allow, store_state=state) or "").lower()
                said = field == "youtube_description" and state == pc.STORE_LIVE
                assert cta.count("download") == (1 if said else 0), (field, state, allow)
                if said:   # only inside the store line, never anywhere else in the CTA
                    assert cta == f"{pc.PRODUCT_LINE} {pc.DOWNLOAD_LINE}".lower()
    assert "download" not in pc.SEARCH_LINE.lower() and "download" not in pc.DISCLAIMER_SENTENCE.lower()
    assert [s for s, v in pc.END_CARD_VOICE.items() if "download" in v.lower()] == ["live"]
    assert [s for s, v in pc.STORE_LINES.items() if "download" in v.lower()] == ["live"]
    assert pc.END_CARD_VOICE[pc.STORE_LIVE] is pc.STORE_LINES[pc.STORE_LIVE] is pc.DOWNLOAD_LINE


def test_news_v26_the_drawn_download_cta_is_the_live_voice_line_and_scans_like_it():
    """Owner 2026-12-03 ("for the last screen. change "Search" to "Download". change for all"): a live day's last
    screen DRAWS the spoken line without its full stop (schemas VIDEO_DOWNLOAD_CTA, mirrored by marketing/cards.py) —
    code-owned and never scanned at runtime, so this is its guard: exactly the spoken line's findings (the brand, the
    owner's "download"), none of the banned availability words. Pre-order keeps "Search …" (on the screen, in the
    YouTube description and as the first comment); live, all four say DOWNLOAD_LINE (slice 4, 2026-12-03)."""
    from app.schemas import marketing as sch

    assert sch.VIDEO_DOWNLOAD_CTA + "." == pc.END_CARD_VOICE[pc.STORE_LIVE] == pc.DOWNLOAD_LINE
    assert pc.store_line(pc.STORE_LIVE) == pc.DOWNLOAD_LINE and pc.store_line(pc.STORE_PREORDER) == pc.SEARCH_LINE
    assert sch.VIDEO_END_CARD_CTA + "." == pc.SEARCH_LINE == "Search Caydex on the App Store."
    line = sch.VIDEO_DOWNLOAD_CTA
    for kw in ({"allow_emoji": True}, {"allow_emoji": False, "strict_instruments": True},
               {"allow_emoji": False, "strict_instruments": False}):
        assert [(v.code, v.detail) for v in scan_text("f", clean(line), **kw)] == _END_VOICE_SCAN["live"], kw
    assert clean(line) == line and pc.x_link_tokens(line) == [] and not re.search(r"[%$#.]", line)
    assert not contains_banned_copy(line) and not contains_forecast(line)
    for word in ("now", "available", "free", "today", "best", "#1"):
        assert not re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", line.lower()), word


def test_news_v26_end_card_problem_refuses_anything_but_the_code_owned_block():
    good = pc.end_card(DATE, "live")
    assert pc.end_card_problem(good, DATE, "live") is None
    bad = [
        (None, "not an object"), ([], "not an object"), ("x", "not an object"),
        ({k: v for k, v in good.items() if k != "icon"}, "keys"),
        ({**good, "extra": 1}, "keys"),
        ({**good, "note": "Educational only."}, "note"),
        ({**good, "date": "Sep 24, 2026"}, "date"),
        ({**good, "voice": "Download Caydex now."}, "voice"),
        ({**good, "voice": None}, "voice"),
        ({**good, "icon": False}, "icon"),
        ({**good, "icon": 1}, "icon"),          # a 1 is not True: the type must match too
    ]
    for block, why in bad:
        problem = pc.end_card_problem(block, DATE, "live")
        assert problem is not None and why in problem, (block, problem)
    # another day's block, or the block of another store state, is not this one
    assert pc.end_card_problem(good, DATE + timedelta(days=1), "live") is not None
    assert pc.end_card_problem(good, DATE, "preorder") is not None
    assert pc.end_card_problem(pc.end_card(DATE, "preorder"), DATE, "live") is not None
    from datetime import datetime
    for day in (None, "2026-09-23", datetime(2026, 9, 23, 1)):
        assert pc.end_card_problem(good, day, "live") is not None
    with pytest.raises(TypeError):
        pc.end_card(datetime(2026, 9, 23, 1), "live")


# ── 2026-12-10: the last spoken line's A/B (owner: "do B for the last spoken line") ────────────────────────────────

_SOFT_SERIES = ("ceo_buys", "insider_buys", "insider_spotlight", "thirteen_f", "thirteen_f_spotlight",
                "congress_count", "money_map", "earnings", "theme_explainer", "company_stakes")


def test_the_soft_lines_cover_every_shipped_series_and_read_like_the_store_line():
    from app.services.marketing import selection

    assert set(pc.END_CARD_SOFT_VOICE) == set(selection.SHIPPED_SERIES) == set(_SOFT_SERIES)
    for line in [*pc.END_CARD_SOFT_VOICE.values(), pc.END_CARD_SOFT_DEFAULT]:
        assert line.endswith(" on the App Store.") and "Caydex" in line and len(line) <= 64   # worker END_VOICE cap
        assert clean(line) == line and "\n" not in line and pc.x_link_tokens(line) == []
        assert not re.search(r"[%$#]", line) and not contains_banned_copy(line) and not contains_forecast(line)
        for word in ("download", "now", "available", "free", "today", "best", "#1", "buy", "buys", "bought", "sold",
                     "sell", "invest", "profit", "trade"):
            assert not re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", line.lower()), (line, word)
        for kw in ({"allow_emoji": True}, {"allow_emoji": False, "strict_instruments": True},
                   {"allow_emoji": False, "strict_instruments": False}):
            assert [v.code for v in scan_text("f", clean(line), **kw)] == ["brand_mention"], (line, kw)
        from app.schemas.marketing import AUDIO_WORD_MAX_CHARS
        assert all(len(w) <= AUDIO_WORD_MAX_CHARS for w in line.split())
    assert "disclosures" in pc.END_CARD_SOFT_VOICE["congress_count"]                  # Congress: never "bought"


@pytest.mark.parametrize("day, arm", [(date(2026, 12, 7), "A"),    # ISO week 50 (Monday)
                                      (date(2026, 12, 13), "A"),   # its Sunday: the same week, the same arm
                                      (date(2026, 12, 14), "B"),   # week 51
                                      (date(2026, 12, 31), "B"),   # week 53 (2026 has 53)
                                      (date(2027, 1, 4), "B")])    # week 1 of 2027: two B weeks meet at the year end
def test_the_arm_alternates_by_iso_week(day, arm):
    assert pc.end_card_arm(day) == arm
    assert pc.end_card_arm(None) is None and pc.end_card_arm("2026-12-14") is None


def test_the_soft_line_is_spoken_only_live_in_arm_b_with_the_switch():
    a, b = date(2026, 12, 7), date(2026, 12, 14)
    assert pc.end_card(b, "live", "ceo_buys")["voice"] == pc.DOWNLOAD_LINE                    # switch off
    assert pc.end_card(a, "live", "ceo_buys", soft=True)["voice"] == pc.DOWNLOAD_LINE          # arm A
    got = pc.end_card(b, "live", "ceo_buys", soft=True)
    assert got["voice"] == pc.END_CARD_SOFT_VOICE["ceo_buys"] and got["icon"] is True          # the CTA still drawn
    assert pc.end_card(b, "live", "myth_vs_fact", soft=True)["voice"] == pc.END_CARD_SOFT_DEFAULT
    assert pc.end_card(b, "live", None, soft=True)["voice"] == pc.END_CARD_SOFT_DEFAULT
    assert pc.end_card(b, "preorder", "ceo_buys", soft=True)["voice"] == "Pre-order Caydex on the App Store."
    assert pc.end_card(b, "prelaunch", "ceo_buys", soft=True)["voice"] is None
    assert pc.end_card(b, "live", "ceo_buys", soft="yes")["voice"] == pc.DOWNLOAD_LINE         # exact True only
    # the read-back accepts either code-owned line of THIS day and series, nothing else
    assert pc.end_card_problem(got, b, "live", "ceo_buys") is None
    assert pc.end_card_problem(pc.end_card(b, "live", "ceo_buys"), b, "live", "ceo_buys") is None
    assert pc.end_card_problem(got, b, "live", "thirteen_f") is not None                        # another series' line
    assert pc.end_card_problem(pc.end_card(b, "live", "thirteen_f", soft=True), b, "live", "ceo_buys") is not None
    assert pc.end_card_problem(dict(got, date=pc.end_card_date(a)), a, "live", "ceo_buys") is not None   # arm A day
    assert pc.end_card_problem(dict(got, voice="Track it in Caydex."), b, "live", "ceo_buys") is not None


def test_the_money_map_soft_line_keeps_the_animated_word_budget():
    """Review 2026-12-10: money_map_anim.MM_ANIM_NARRATION_WORDS was measured with the 6-word download line spoken
    after the narration; the Money Map's B-week line must not be longer."""
    assert len(pc.END_CARD_SOFT_VOICE["money_map"].split()) <= len(pc.DOWNLOAD_LINE.split()) == 6


# ── news-v31: the story captions' suffix (owner 2026-12-11; captions only) ───────────────────────────────────────────

STORY = pc.CAPTION_STYLE_STORY
STORY_CATEGORIES = tuple(pc._SERIES_TAGS)


def test_news_v31_the_story_disclaimer_is_the_short_dated_line_and_only_in_captions():
    assert pc.caption_disclaimer_text(DATE, STORY) == "Not investment advice. Sep 23, 2026"
    assert pc.caption_disclaimer_text(DATE) == pc.disclaimer_text(DATE)            # v1 unchanged
    # the video end card, the disclaimer card and the picture footer keep the long sentence (captions only)
    assert pc.END_CARD_NOTE == pc.DISCLAIMER_SENTENCE == (
        "Educational, impersonal information — not investment advice.")
    assert pc.CAPTION_DISCLAIMER_SENTENCE not in pc.disclaimer_card(DATE, pc.AUTHORSHIP_TEMPLATE)
    for bad in ("Story", "", None, 1):
        with pytest.raises(ValueError):
            pc.caption_disclaimer_text(DATE, bad)
    from datetime import datetime
    with pytest.raises(ValueError):
        pc.caption_disclaimer_text(datetime(2026, 9, 23), STORY)


def test_news_v31_series_tags_are_closed_curated_and_counted_per_platform():
    assert pc._STORY_TAGS_PER_PLATFORM == {"tiktok": 5, "instagram": 5, "youtube_description": 3, "linkedin": 3,
                                           "facebook": 2, "x": 1, "threads": 1, "bluesky": 1}
    assert set(STORY_CATEGORIES) == {f"news:{s}" for s in (
        "ceo_buys", "insider_buys", "insider_spotlight", "thirteen_f", "thirteen_f_spotlight", "congress_count",
        "earnings", "money_map", "theme_explainer", "company_stakes")}
    assert pc._SERIES_TAGS["news:thirteen_f"][0] == "#13f" and pc._SERIES_TAGS["news:ceo_buys"][1] == "#form4"
    for cat in STORY_CATEGORIES:
        for field in pc.CAPTION_FIELDS:
            tags = pc.hashtags_for(field, cat, STORY)
            assert tags == list(pc._SERIES_TAGS[cat][:pc._STORY_TAGS_PER_PLATFORM.get(field, 0)])
            assert all(pc.hashtag_problem(t) is None for t in tags)
            # never a person, a ticker or cashtag, a Congress narrowing or a call to trade
            # (the scan refuses every "#" in model text, so the tag's WORD is what it reads)
            assert not any(scan_text("tags", t[1:]) for t in tags), (cat, field)
    assert pc.hashtags_for("youtube_title", "news:earnings", STORY) == []
    # a lesson category (no `_SERIES_TAGS` row) keeps the v1 tags in either style
    for cat in CATEGORIES:
        for field in pc.CAPTION_FIELDS:
            assert pc.hashtags_for(field, cat, STORY) == pc.hashtags_for(field, cat)


@pytest.mark.parametrize("tag", sorted(pc.HASHTAG_DENYLIST))
def test_news_v31_every_denylisted_tag_is_refused(tag):
    assert pc.hashtag_problem(tag) == "denylisted"
    assert all(tag not in tags for tags in pc._SERIES_TAGS.values())


@pytest.mark.parametrize("tag, ok", [
    ("#13f", True), ("#form4", True), ("#ab", True), ("#" + "a" * 30, True),
    ("#a", False), ("#" + "a" * 31, False), ("#Form4", False), ("13f", False), ("#13-f", False),
    ("#form_4", False), ("#form4 ", False), ("$AAPL", False), ("", False), (None, False), ("#ü", False),
])
def test_news_v31_the_hashtag_shape(tag, ok):
    assert (pc.hashtag_problem(tag) is None) is ok


@pytest.mark.parametrize("platform", pc.PLATFORMS)
@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("allow_x_url", [False, True])
def test_news_v31_story_suffix_order_cta_then_tags_then_the_disclaimer_last(platform, state, allow_x_url):
    field = _field(platform)
    bodies = {"youtube_title": "Title", field: "Body line."}
    post = pc.compose(platform, bodies, category="news:thirteen_f", run_date=DATE, allow_x_url=allow_x_url,
                      store_state=state, authorship=pc.AUTHORSHIP_TEMPLATE, style=STORY)
    blocks = post.caption.split("\n\n")
    assert blocks[0] == "Body line." and blocks[-1] == "Not investment advice. Sep 23, 2026"
    tags = pc.hashtags_for(field, "news:thirteen_f", STORY)
    cta = pc.cta_for(field, allow_x_url=allow_x_url, store_state=state, style=STORY)
    assert blocks[1:-1] == [b for b in (cta, " ".join(tags)) if b]
    assert pc.check_composed(post, DATE, pc.AUTHORSHIP_TEMPLATE, style=STORY) == []
    # read as a v1 caption, it does not end with its disclaimer: a story caption is never passed as a v1 one
    assert {v.code for v in pc.check_composed(post, DATE, pc.AUTHORSHIP_TEMPLATE)} == {"disclaimer_missing"}
    # the one "download" the copy rules allow is the code-owned store line, and only while live
    if state == pc.STORE_LIVE and field != "youtube_description":
        assert cta.startswith(pc.DOWNLOAD_LINE)
        if field in ("tiktok", "instagram"):
            assert cta == f"{pc.DOWNLOAD_LINE} Link in bio."
        elif field == "x":
            assert (pc.go_link("x") in cta) is allow_x_url
        else:
            assert pc.carries_go_link(platform, post.caption)
    else:
        assert cta == pc.cta_for(field, allow_x_url=allow_x_url, store_state=state)


def test_news_v31_the_story_suffix_is_shorter_than_v1_on_the_tight_outlets():
    for field in ("x", "bluesky", "threads"):
        story = pc.body_budget(field, "news:ceo_buys", DATE, store_state=pc.STORE_LIVE,
                               authorship=pc.AUTHORSHIP_TEMPLATE, style=STORY)
        v1 = pc.body_budget(field, "news:ceo_buys", DATE, store_state=pc.STORE_LIVE,
                            authorship=pc.AUTHORSHIP_TEMPLATE)
        assert story >= v1, field


@pytest.mark.parametrize("platform", pc.EXTRA_VIDEO_FIELDS)
def test_news_v31_the_extra_video_caption_keeps_a_story_caption_as_is(platform):
    post = pc.compose(platform, {platform: "Body line."}, category="news:earnings", run_date=DATE,
                      store_state=pc.STORE_LIVE, authorship=pc.AUTHORSHIP_TEMPLATE, style=STORY)
    assert pc.extra_video_caption(platform, post.caption, DATE, pc.AUTHORSHIP_TEMPLATE) == post.caption
    v1 = pc.compose(platform, {platform: "Body line."}, category="news:earnings", run_date=DATE,
                    store_state=pc.STORE_LIVE, authorship=pc.AUTHORSHIP_TEMPLATE)
    assert pc.extra_video_caption(platform, v1.caption, DATE, pc.AUTHORSHIP_TEMPLATE) == v1.caption
    with pytest.raises(ValueError):            # another day's story caption is not this day's
        pc.extra_video_caption(platform, post.caption, date(2026, 9, 24), pc.AUTHORSHIP_TEMPLATE)
