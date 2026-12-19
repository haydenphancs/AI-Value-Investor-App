"""Source-scan guard over the iOS whale layer.

There is no XCTest target, and — unlike ~10 other features — NOTHING covered the whale
half of the Swift tree. `test_whale_schema_parity.py` and `IOS_PROFILE_KEYS` in
`test_whale_return_provenance.py` are hardcoded PYTHON transcriptions of Swift
`CodingKeys`: they fail when the Pydantic schema drifts, and cannot fail when the Swift
drifts. This file closes that direction by reading the Swift itself.

⚠️ Written against the three vacuity traps recorded in `project_source_scan_guard_vacuity`:

  1. COMMENTS ARE STRIPPED FIRST. The explanatory comment beside each of these fixes
     names every token the assertions grep for, so an un-stripped scan would pass on
     prose after the code was reverted.
  2. DECLARATIONS ARE BRACE-BOUNDED. Asserting against a whole file passes when the
     token lives in a different type — exactly how a fix to a preview-only duplicate
     screen once looked like a fix to the live one.
  3. THE EXTRACTOR IS TESTED. `test_extractor_is_not_silently_empty` fails if any
     bounded slice comes back empty, so a renamed type degrades to a red test rather
     than to a guard that silently checks nothing.

Mutation-tested by hand: each assertion was watched to go red against the pre-fix source.
"""

import re
from pathlib import Path
from typing import Dict, List, Tuple

import pytest

IOS = Path("../frontend/ios/ios")

FILES = {
    "dtos": IOS / "Models/WhaleDTOs.swift",
    "profile_models": IOS / "Models/WhaleProfileModels.swift",
    "tracking_models": IOS / "Models/TrackingModels.swift",
    "profile_vm": IOS / "ViewModels/WhaleProfileViewModel.swift",
    "tracking_vm": IOS / "ViewModels/TrackingViewModel.swift",
    "profile_view": IOS / "Views/Screens/WhaleProfileView.swift",
    "tracking_view": IOS / "Views/Screens/TrackingView.swift",
    "app_error": IOS / "Core/Utilities/AppError.swift",
    "stats_sheet": IOS / "Views/Molecules/WhalePortfolioStatsInfoSheet.swift",
    "service": IOS / "Views/Screens/WhaleService.swift",
    "group_vm": IOS / "ViewModels/TradeGroupDetailViewModel.swift",
    "group_view": IOS / "Views/Screens/TradeGroupDetailView.swift",
    "all_whales": IOS / "Views/Screens/AllWhalesView.swift",
    "destination": IOS / "Models/AlertDestination.swift",
    "alert_detail": IOS / "Views/Screens/AlertDetailView.swift",
    "alert_cover": IOS / "Views/Modifiers/AlertDestinationCover.swift",
    "club_view": IOS / "Views/Screens/TrillionClubDetailView.swift",
    "home_view": IOS / "Views/Screens/HomeDashboardView.swift",
}


# ── extraction ───────────────────────────────────────────────────────────────


def _code_only(src: str) -> str:
    """Strip comments and string literals so an assertion can only match real code."""
    src = re.sub(r"/\*(?:.|\n)*?\*/", "", src)          # block comments
    src = re.sub(r"(?m)^\s*///.*$", "", src)            # doc comments
    src = re.sub(r"(?m)^\s*//.*$", "", src)             # whole-line comments
    src = re.sub(r"(?m)\s+//(?!/).*$", "", src)         # trailing comments
    return src


def _braced(src: str, decl_pattern: str) -> str:
    """The body of the FIRST declaration matching `decl_pattern`, brace-matched.

    Brace-matched rather than "scan forward to the next landmark": deleting the thing
    under test makes a landmark-bounded window GROW until it finds an unrelated match,
    which is the failure mode that makes these guards pass vacuously.
    """
    m = re.search(decl_pattern, src)
    if not m:
        return ""
    i = src.index("{", m.start())
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[i : j + 1]
    return ""


def _src(key: str) -> str:
    p = FILES[key]
    assert p.exists(), f"missing {p} — this guard is only meaningful if it reads real source"
    return _code_only(p.read_text(encoding="utf-8"))


# ── the extractor itself ─────────────────────────────────────────────────────

_BOUNDED = [
    ("profile_models", r"struct WhaleProfile\b"),
    ("profile_models", r"struct WhaleBehaviorSummary\b"),
    ("profile_models", r"struct WhaleTradeGroup\b"),
    ("tracking_models", r"struct TrendingWhale\b"),
    ("tracking_models", r"struct WhaleTradeGroupActivity\b"),
    ("profile_vm", r"class WhaleProfileViewModel\b"),
    ("tracking_view", r"struct FollowedWhalesRow\b"),
    ("dtos", r"struct LenientArray\b"),
    ("stats_sheet", r"struct WhalePortfolioStatsInfoSheet\b"),
]


@pytest.mark.parametrize("key,pattern", _BOUNDED)
def test_extractor_is_not_silently_empty(key, pattern):
    """A renamed type must fail loudly here, not quietly disarm every assertion below."""
    body = _braced(_src(key), pattern)
    assert len(body) > 80, f"{pattern} in {key} extracted {len(body)} chars — guard is vacuous"


def test_comment_stripper_removes_prose_but_keeps_code():
    sample = '''
    // isLocked showPaywall bullish
    /// isLocked showPaywall bullish
    let real = isLocked  // isLocked
    '''
    out = _code_only(sample)
    assert out.count("isLocked") == 1, out


# ── backend ↔ iOS field parity, read from the Swift side ─────────────────────


def test_profile_dto_declares_every_backend_key():
    """The other direction from `test_whale_schema_parity.py`: that file pins the
    Pydantic shape against a hardcoded list, so editing the SWIFT breaks nothing."""
    from app.schemas.whale import WhaleProfileResponse

    body = _braced(_src("dtos"), r"struct WhaleProfileDTO\b")
    assert body
    backend_keys = set(WhaleProfileResponse.model_construct().model_dump().keys())
    missing = {k for k in backend_keys if f'"{k}"' not in body and k not in body}
    assert not missing, (
        f"WhaleProfileDTO does not decode backend field(s) {sorted(missing)} — "
        "a field iOS ignores is a feature that silently does not ship"
    )


def test_trending_whale_dto_declares_every_backend_key():
    from app.schemas.whale import TrendingWhaleResponse

    body = _braced(_src("dtos"), r"struct TrendingWhaleDTO\b")
    assert body
    for k in TrendingWhaleResponse.model_construct().model_dump():
        assert f'"{k}"' in body or k in body, f"TrendingWhaleDTO is missing {k}"


def test_new_whale_error_codes_are_mapped_on_ios():
    """A backend ErrorCode with no iOS branch falls through to a generic message."""
    body = _src("app_error")
    for code in ("WHALE_FOLLOW_LOCKED", "WHALE_PROFILE_UNAVAILABLE", "WHALE_NOT_FOUND"):
        assert f'"{code}"' in body, f"{code} has no AppError branch"


def test_stat_tile_fields_stay_non_optional_on_the_swift_side():
    """`ytd_return` / `portfolio_value` must decode as non-Optional `Double`.

    The backend guarantees a number and uses the `*_status` fields to say "don't believe
    it". If the Swift ever went Optional the two halves would disagree about who carries
    the doubt.
    """
    body = _braced(_src("dtos"), r"struct WhaleProfileDTO\b")
    assert re.search(r"let portfolioValue:\s*Double(?!\?)", body), body[:0] or "portfolioValue must be non-Optional Double"
    assert re.search(r"let ytdReturn:\s*Double(?!\?)", body), "ytdReturn must be non-Optional Double"


def test_provenance_fields_stay_optional_on_the_swift_side():
    """Swift synthesises `decodeIfPresent` only for Optionals, so a
    non-Optional-with-default throws `keyNotFound` against a backend that predates the
    field and fails the WHOLE profile decode on every installed build."""
    body = _braced(_src("dtos"), r"struct WhaleProfileDTO\b")
    for field in ("returnStatus", "returnWindowYears", "portfolioStatus",
                  "portfolioAsOf", "filingDate", "isLocked", "tierRequired"):
        assert re.search(rf"let {field}:\s*\w+\?", body), f"{field} must stay Optional"


# ── the behavioural fixes ────────────────────────────────────────────────────


def test_behavior_summary_colour_is_direction_aware():
    """The backend emits Accumulating / Reducing / Rebalancing / Holding. Painting the
    verb `bullish` unconditionally rendered a net-selling whale's "Reducing" in GREEN."""
    body = _braced(_src("profile_models"), r"struct WhaleBehaviorSummary\b")
    assert body
    assert "color(forAction" in body, "the action colour must be derived from the action"
    assert not re.search(
        r"actionPart\.foregroundColor\s*=\s*AppColors\.bullish", body
    ), "the primary action verb is still hardcoded to bullish"


def test_followed_whales_row_does_not_take_the_last_word_of_an_institution():
    """`.components(separatedBy: " ").last` rendered "Tiger Global Management" as
    "Management" — and "AQR Capital Management" identically."""
    body = _braced(_src("tracking_view"), r"struct FollowedWhalesRow\b")
    assert body
    assert "shortName" in body, "the caption must go through the category-aware helper"
    assert "category" in body, "the helper must branch on whale.category"


def test_follower_count_has_a_singular_form():
    body = _braced(_src("tracking_models"), r"struct TrendingWhale\b")
    assert body
    fn = _braced(body, r"var formattedFollowers")
    assert fn, "formattedFollowers not found"
    assert "1 follower" in fn or "follower\"" in fn, "no singular form"
    assert "followersCount / 1000" not in fn, (
        "integer division under-counts: 1,999 rendered as '1K followers'"
    )


def test_profile_follow_button_is_plan_gated():
    """A locked Follow tap must raise the paywall BEFORE the optimistic write. Without
    it the server 403s, `reportMutationFailure` falls to its generic-toast arm, and the
    pill animates in and snaps back with no mention of the plan."""
    body = _braced(_src("profile_vm"), r"class WhaleProfileViewModel\b")
    fn = _braced(body, r"func toggleFollow\(\)")
    assert fn, "toggleFollow not found"
    assert "isLocked" in fn, "toggleFollow does not consult profile.isLocked"
    assert "showPaywall" in fn, "toggleFollow does not raise the paywall"
    # The gate must precede the service call, or the optimistic state is created anyway.
    assert fn.index("isLocked") < fn.index("whaleService.toggleFollow"), (
        "the plan gate must run BEFORE the service mutation"
    )


def test_profile_load_error_routes_through_app_error_and_does_not_lie():
    body = _braced(_src("profile_vm"), r"class WhaleProfileViewModel\b")
    assert "AppError.from(" in body, (
        ".claude/rules/ios-swiftui.md requires every error through AppError.from(_:)"
    )
    assert "Showing cached data." not in body, (
        "the old copy claimed cached data while loadSampleProfile() was a no-op"
    )
    assert "loadSampleProfile" not in body, "the dead no-op fallback must be gone"


def test_profile_load_is_cancellable():
    body = _braced(_src("profile_vm"), r"class WhaleProfileViewModel\b")
    assert "loadTask" in body and "loadTask?.cancel()" in body, (
        "concurrent loads must cancel, or a stale response can overwrite a fresh one"
    )


def test_whale_arrays_decode_leniently():
    """One malformed row must not empty the whole tab."""
    vm = _src("tracking_vm")
    assert "LenientArray<TrendingWhaleDTO>" in vm, "roster decode is still all-or-nothing"
    assert "LenientArray<WhaleTradeGroupActivityDTO>" in vm, "feed decode is still all-or-nothing"
    lenient = _braced(_src("dtos"), r"struct LenientArray\b")
    assert lenient and "droppedCount" in lenient, "drops must be counted and logged"


def test_identity_change_clears_whale_state():
    """Follow-derived state is identity-scoped; leaving it up hands account B account
    A's followed investors and Recent Trades (.claude/rules/auth.md §7)."""
    # Name-tolerant: this hook has been called `reloadForIdentityChange` and
    # `handleIdentityChange`. What must not drift is that SOME identity hook clears the
    # follow-derived state — so match either, and fail loudly if neither exists rather
    # than silently checking nothing.
    body = _braced(_src("tracking_vm"), r"func (?:reload|handle)IdentityChange\s*\(")
    assert body, "no identity-change hook found on TrackingViewModel"
    for field in ("trackedWhales", "allWhaleTrades", "groupedWhaleTrades"):
        assert f"{field} = []" in body, f"{field} is not cleared on identity change"


def test_whale_roster_failure_is_surfaced():
    """An unexplained empty roster reads as 'we track nobody'."""
    vm = _src("tracking_vm")
    assert "whalesErrorMessage" in vm, "a roster load failure is still silent"
    assert "whalesErrorMessage" in _src("tracking_view"), "nothing renders the error"


def test_congressional_activity_dates_are_not_relative():
    """A STOCK Act disclosure is 30-45 days behind the trade, so 'Today' over a filing
    about a six-week-old trade states something false."""
    body = _braced(_src("tracking_models"), r"struct WhaleTradeGroupActivity\b")
    fn = _braced(body, r"var formattedDate")
    assert fn, "formattedDate not found"
    assert "politicians" in fn, "congressional rows still use relative wording"
    assert "Disclosed" in fn, "congressional rows must be labelled as disclosures"
    # This used to pin the `days > 0` guard (a future date rendered "-3 days ago"). Since
    # 2026-10-09 no row is relative at all — 13F rows name their quarter
    # (test_ios_whale_13f_quarter_label.py) — so a negative count has nowhere to appear.
    for relative in ('"Today"', '"Yesterday"', ' ago"'):
        assert relative not in fn, f"a whale activity date is relative again ({relative})"


def test_risk_badge_hides_when_the_backend_has_no_classification():
    """`WhaleRiskProfile.fromBackend("")` defaults to `.moderate`, so a whale that has
    never been hydrated (`risk_profile: ""` — Mark Kelly in production) rendered a
    confident "Moderate" badge for a filer nothing is known about."""
    models = _src("profile_models")
    body = _braced(models, r"struct WhaleProfile\b")
    assert body, "WhaleProfile not found"
    assert "riskProfileRaw" in body, "the raw backend string must be preserved"
    assert "hasRiskProfile" in body, "no predicate distinguishing 'no classification'"

    view = _braced(_src("profile_view"), r"struct WhaleProfileHeader\b")
    assert view, "WhaleProfileHeader not found"
    assert "hasRiskProfile" in view, "the badge is still rendered unconditionally"


def test_whale_endpoint_has_no_bare_string_error_details():
    """A bare-string `detail` renders as `{"detail": "..."}`, which iOS
    `APIErrorResponse` cannot decode — the user gets a generic failure with no copy
    and no action (invariant #3)."""
    src = Path("app/api/v1/endpoints/whales.py").read_text(encoding="utf-8")
    src = re.sub(r'"""(?:.|\n)*?"""', "", src)
    src = re.sub(r"(?m)^\s*#.*$", "", src)
    src = re.sub(r"(?m)\s+#.*$", "", src)
    bare = re.findall(r"detail\s*=\s*[\"']", src)
    assert not bare, (
        f"{len(bare)} bare-string HTTPException detail(s) in whales.py — "
        "use make_error_body(...) so iOS can decode the error"
    )


# ── Activity disclosure (migration 145) ──────────────────────────────────────


def test_activity_fields_reach_both_dtos():
    dtos = _src("dtos")
    roster = _braced(dtos, r"struct TrendingWhaleDTO\b")
    profile = _braced(dtos, r"struct WhaleProfileDTO\b")
    assert roster and profile
    for key in ("activity_status", "activity_label"):
        assert f'"{key}"' in roster, f"TrendingWhaleDTO does not decode {key}"
        assert f'"{key}"' in profile, f"WhaleProfileDTO does not decode {key}"
    for key in ("last_activity_date", "lifecycle_note"):
        assert f'"{key}"' in profile, f"WhaleProfileDTO does not decode {key}"


def test_activity_survives_a_follow_toggle():
    """`withFollowing` rebuilds every field BY HAND, so a field missed there silently
    defaults away — a dormant fund would look active the moment you followed it."""
    body = _braced(_src("tracking_models"), r"struct TrendingWhale\b")
    fn = _braced(body, r"func withFollowing")
    assert fn, "withFollowing not found"
    assert "activityStatus:" in fn and "activityLabel:" in fn, (
        "activity is not threaded through withFollowing"
    )


def test_the_curated_note_wins_over_the_derived_label():
    """A human can say WHY a filer went quiet; no amount of filing data can."""
    body = _braced(_src("profile_models"), r"struct WhaleProfile\b")
    fn = _braced(body, r"var activityNotice")
    assert fn, "activityNotice not found"
    assert fn.index("lifecycleNote") < fn.index("activityLabel"), (
        "the curated note must be preferred over the derived label"
    )


def test_congress_can_never_be_rendered_as_stopped_filing():
    """`hasStoppedFiling` drives the warmer treatment. It must key only on the two 13F /
    curated statuses — a sitting senator who simply hasn't traded is `quiet`, and calling
    that "stopped filing" would be a false statement about a real person."""
    body = _braced(_src("profile_models"), r"struct WhaleProfile\b")
    fn = _braced(body, r"var hasStoppedFiling")
    assert fn, "hasStoppedFiling not found"
    assert '"quiet"' not in fn and '"none"' not in fn, (
        "a quiet or never-traded congressional filer must not read as 'stopped filing'"
    )
    assert '"dormant"' in fn


def test_the_roster_actually_renders_the_chip():
    body = _braced(_src("tracking_view"), r"struct WhaleCard\b")
    assert body, "WhaleCard not found"
    assert "hasActivityNotice" in body, "the roster row never checks for a notice"
    assert "TintedTagBadge" in body, "the chip should reuse the generic capsule atom"


def test_the_profile_actually_renders_the_notice():
    body = _braced(_src("profile_view"), r"struct WhaleProfileHeader\b")
    assert body, "WhaleProfileHeader not found"
    assert "hasActivityNotice" in body and "WhaleActivityNotice" in body


def test_the_notice_uses_text_role_tokens_only():
    """A `*Graphic` token fails the DEBUG launch contrast audit."""
    body = _braced(_src("profile_view"), r"struct WhaleActivityNotice\b")
    assert body, "WhaleActivityNotice not found"
    assert "Graphic" not in body, "graphic-role tokens must not escape the chart layer"
    assert "AppColors.caution" in body or "AppColors.textMuted" in body


def test_the_stat_tiles_are_not_blanked_by_dormancy():
    """Burry's $1.37B really WAS his Q3 2025 book. The fix is disclosure, never deletion —
    a dormant filer must not start rendering an em-dash where a real number belongs."""
    body = _braced(_src("profile_view"), r"struct WhalePortfolioStats\b")
    assert body, "WhalePortfolioStats not found"
    for token in ("hasActivityNotice", "hasStoppedFiling", "activityStatus"):
        assert token not in body, (
            f"WhalePortfolioStats must not gate its value on {token} — "
            "dormancy qualifies the number, it does not delete it"
        )


# ── the portfolio-stats info sheet's 13F facts ───────────────────────────────
# Per the SEC's Form 13F FAQ a 13F is filed UP TO 45 days after the quarter ends (filers
# often file sooner), and the list of 13(f) securities includes some non-equity ones —
# certain convertible notes and options. The sheet used to say positions are "always at
# least six weeks old" and that bonds never appear on a 13F: both false.
#
# The wording matches `TrillionClubInfoSheet` (pinned in `test_ios_trillion_club_guards.py`
# §7.9). Until 2026-10-09 it had to differ from that sheet's "we leave those out": the whale
# holdings builders summed put/call and PRN rows into this figure. They now return
# `_whale_common.thirteen_f_holdings` — share positions only (owner decision 2026-10-09) — so
# "we leave those out" and a "stock positions" definition are TRUE here too. The claim that
# must never come back is the opposite one: that the figure counts options or convertible
# notes. If the backend ever counts those rows again, change the copy AND this guard together.

_SHEET_SECTION = re.compile(
    r'section\(\s*title:\s*(?P<title>"__S\d+__"|\w+)\s*,\s*'
    r'body:\s*(?P<body>"__S\d+__"(?:\s*\+\s*"__S\d+__")*)\s*\)'
)

# Matched per SENTENCE, after "U.S." is folded to "US" so its periods don't end one.
_FALSE_13F_CLAIMS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"\b(?:always|at least|no less than|never less than)\b[^.]*\b(?:six|6)[\s-]weeks?\b", re.I),
     "positions called always / at least six weeks old (a 13F is filed UP TO 45 days after)"),
    (re.compile(r"\bdue 45 days\b|\b45 days late\b|\bdelayed(?: by)? 45 days\b", re.I),
     "45 days stated as a fixed delay instead of a deadline"),
    (re.compile(r"\bonly (?:covers|lists|includes|reports|shows)\b[^.]*\bstocks?\b", re.I),
     "a 13F called stocks-only (it lists some convertible notes and options)"),
    (re.compile(r"\bbonds?\b[^.]*\bnever\b|\bnever\b[^.]*\bbonds?\b", re.I),
     "bonds said never to appear (convertible notes do)"),
]

# A sentence of the figure's own section that names options / convertible notes must be
# saying they are LEFT OUT: since 2026-10-09 the figure is share positions only.
_FIGURE_NON_STOCK = re.compile(r"\b(?:options?|convertible)", re.I)
_EXCLUSION_CUE = re.compile(r"\b(?:left out|leaves? out|exclud\w*|without|not|never)\b|n't\b", re.I)


def _sheet_sections(raw: str) -> Dict[str, str]:
    """title → body text of every `section(title:body:)` call in the sheet's struct.

    Comments stripped, literals lifted by the scanner the Trillion guards use; imported
    here rather than at module top so a break in the Trillion schema module can only
    fail these tests, not the collection of every whale guard above. A non-literal title
    (`asOfTitle`) is keyed by its identifier.
    """
    from test_trillion_club_schema_parity import scan_swift, type_body

    code, strings = scan_swift(raw)
    body = type_body(code, "WhalePortfolioStatsInfoSheet")
    out: Dict[str, str] = {}
    for m in _SHEET_SECTION.finditer(body):
        title = m.group("title")
        if title.startswith('"'):
            title = strings[int(title[4:-3])]
        out[title] = "".join(strings[int(i)] for i in re.findall(r'"__S(\d+)__"', m.group("body")))
    return out


def _sentences(text: str) -> List[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text.replace("U.S.", "US")) if s.strip()]


def stats_sheet_13f_violations(raw: str) -> List[str]:
    sections = _sheet_sections(raw)
    figure = sections.get("What the portfolio figure is")
    leaves_out = sections.get("What a 13F leaves out")
    timing = sections.get("asOfTitle")
    if figure is None or leaves_out is None or timing is None:
        # Fail loudly: a renamed title must not quietly disarm every check below.
        return [f"a 13F section is missing — scan drifted (found {sorted(sections)})"]

    out: List[str] = []
    for title, text in sections.items():
        for sentence in _sentences(text):
            out += [f"{title!r}: {label}" for rx, label in _FALSE_13F_CLAIMS if rx.search(sentence)]
    if not re.search(r"\b(?:up to|within) 45 days\b", timing):
        out.append("the filing lag is not stated as a deadline ('up to' / 'within' 45 days)")
    if "convertible notes" not in leaves_out or not re.search(r"\boptions\b", leaves_out):
        out.append("the sheet no longer says a 13F lists some securities besides stocks")
    for sentence in _sentences(figure):
        if _FIGURE_NON_STOCK.search(sentence) and not _EXCLUSION_CUE.search(sentence):
            out.append("the figure is said to count options / convertible notes — it is share "
                       "positions only (2026-10-09)")
    return out


def _stats_sheet_raw() -> str:
    p = FILES["stats_sheet"]
    assert p.exists(), f"missing {p} — this guard is only meaningful if it reads real source"
    return p.read_text(encoding="utf-8")


def _swap_once(src: str, old: str, new: str) -> str:
    assert src.count(old) == 1, f"mutation anchor {old!r} found {src.count(old)}× — the source drifted"
    return src.replace(old, new)


def test_stats_sheet_states_the_13f_facts_correctly():
    assert stats_sheet_13f_violations(_stats_sheet_raw()) == []


def test_stats_sheet_scan_ignores_comments():
    """The file's header comment quotes both false claims; they must not count."""
    raw = _stats_sheet_raw()
    assert "six weeks" in raw and "bonds never" in raw, "anti-vacuity: the comment moved"
    assert stats_sheet_13f_violations(raw) == []


_OLD_TIMING = (
    '"13F filings are due 45 days after the quarter ends, so "\n'
    '                            + "the most recent positions anyone can see are always at "\n'
    '                            + "least six weeks old and may already have changed. That "\n'
    '                            + "delay is set by law, not by us."'
)
_NEW_TIMING = (
    '"A 13F is filed up to 45 days after the quarter ends, so "\n'
    '                            + "its positions are usually several weeks old when they "\n'
    '                            + "appear and may already have changed. That delay is set "\n'
    '                            + "by law, not by us."'
)


@pytest.mark.parametrize("old,new", [
    # The pre-2026-09-24 timing paragraph, verbatim.
    (_NEW_TIMING, _OLD_TIMING),
    # "always … six weeks" alone, with the deadline wording kept.
    ('"its positions are usually several weeks old when they "',
     '"its positions are always at least six weeks old when they "'),
    # The pre-2026-09-24 scope sentence, verbatim.
    ('"Form 13F lists U.S.-listed stocks and some other "\n'
     '                            + "securities, such as convertible notes and options. "',
     '"Form 13F only covers U.S.-listed stocks. Bonds, cash, "\n'
     '                            + "and other securities never appear. "'),
    # Bonds put back on the never-appears list.
    ('"cash, real estate and short positions never appear on "',
     '"cash, bonds, real estate and short positions never appear on "'),
    # Convertible notes dropped from the list.
    ('"securities, such as convertible notes and options. "', '"securities, such as options. "'),
    # The figure said to count options again (the pre-2026-10-09 backend truth).
    ('"It\'s the total value of the holdings this filer "',
     '"It\'s the total value, options included, of the holdings this filer "'),
    ('"It\'s the total value of the holdings this filer "',
     '"It\'s the total value of the stocks and convertible notes this filer "'),
    # A renamed section title must fail, not disarm the guard.
    ('title: "What a 13F leaves out"', 'title: "What 13F filings omit"'),
])
def test_stats_sheet_guard_fires(old, new):
    assert stats_sheet_13f_violations(_swap_once(_stats_sheet_raw(), old, new))


@pytest.mark.parametrize("old,new", [
    # The Trillion sheet's clause — true for the whale figure too since 2026-10-09.
    ('"securities, such as convertible notes and options. "',
     '"securities, such as convertible notes and options — we leave those out. "'),
    # The figure defined as stock positions.
    ('"It\'s the total value of the holdings this filer "',
     '"It\'s the total value of this filer\'s U.S.-listed stock positions, as "'),
    # The exclusion said in the figure's own section.
    ('"It\'s the total value of the holdings this filer "',
     '"Options and convertible notes are left out. It\'s the total value of the holdings this filer "'),
])
def test_stats_sheet_accepts_the_share_only_wording(old, new):
    assert stats_sheet_13f_violations(_swap_once(_stats_sheet_raw(), old, new)) == []


# ── Sector Exposure info sheet (2026-12-10) ──────────────────────────────────
#
# Since THIRTEEN_F_DIFF_VERSION 5 the donut is the SHARE holdings' company-profile sectors
# (`_whale_common.sectors_from_holdings`); it used to be FMP's industry breakdown, which
# counted option notional (Burry's PLTR / NVDA puts drew "Technology 79.5%"). The sheet must
# say options are left out and must not promise what the app does not do: the old copy
# claimed "U.S.-listed stocks only" (ETFs / funds show as Other) and "over time" (no sector
# history is shown).


def sector_sheet_violations(raw: str) -> List[str]:
    body = _braced(raw, r"struct SectorExposureInfoSheet\b")
    if not body:
        return ["SectorExposureInfoSheet not found — scan drifted"]
    # Comments stripped, string literals kept: the copy IS the string literals.
    code = _code_only(body)
    text = " ".join(re.findall(r'"((?:[^"\\]|\\.)*)"', code))
    out: List[str] = []
    if not re.search(r"\boptions\b[^.]*\bleft out\b", text, re.I):
        out.append("the sheet no longer says options are left out of the sector weights")
    if re.search(r"U\.S\.-listed stocks only", text):
        out.append("the sheet claims 'U.S.-listed stocks only' — ETFs and funds show as Other")
    if re.search(r"\bover time\b|\bacross quarters\b", text, re.I):
        out.append("the sheet promises sector history the app does not show")
    return out


def _profile_view_raw() -> str:
    p = FILES["profile_view"]
    assert p.exists(), f"missing {p} — this guard is only meaningful if it reads real source"
    return p.read_text(encoding="utf-8")


def test_sector_sheet_states_the_share_only_source():
    assert sector_sheet_violations(_profile_view_raw()) == []


@pytest.mark.parametrize("old,new", [
    ("Options are left out; ", ""),
    ("Options are left out; ", "Options are included; "),
    ("Sector weights come from the stock positions in the latest 13F filing",
     "Sector weights come from the latest 13F filing and cover U.S.-listed stocks only"),
    ('text: "See how diversified or concentrated their portfolio is"',
     'text: "Track shifts in sector allocation over time"'),
    ("struct SectorExposureInfoSheet", "struct SectorExposureSheetRenamed"),
])
def test_sector_sheet_guard_fires(old, new):
    assert sector_sheet_violations(_swap_once(_profile_view_raw(), old, new))


def test_sector_sheet_scan_ignores_comments():
    raw = _swap_once(
        _profile_view_raw(), "Options are left out; ",
        "",
    )
    # The comment sits INSIDE the sheet's braces, where the scan looks.
    raw = _swap_once(
        raw, "struct SectorExposureInfoSheet: View {",
        'struct SectorExposureInfoSheet: View {\n    // "Options are left out" — prose, not copy\n',
    )
    assert sector_sheet_violations(raw)


# ── 2026-12-19 deep check: follows, stale data, honest figures ───────────────


def _body(key: str, pattern: str) -> str:
    body = _braced(_src(key), pattern)
    assert len(body) > 30, f"{pattern} not found in {key} — this guard would be vacuous"
    return body


def test_a_failed_follow_reverts_to_what_the_server_said():
    """Follow then Unfollow tapped quickly while offline ended on "Following", on disk too:
    each failure restored the optimistic value from before its own tap."""
    svc = _src("service")
    toggle = _body("service", r"func toggleFollow\(_ whaleId: String")
    failure = toggle[toggle.index("} catch {"):]
    assert "self.settleTap(tap, for: whaleId)" in failure
    assert "wasFollowing" not in failure, "never revert to the pre-tap optimistic value"
    settle = _braced(svc, r"func settleTap\(")
    assert "guard pendingTaps[whaleId] == tap else { return }" in settle
    assert "showConfirmed(whaleId)" in settle
    assert "confirmedFollowIds.contains(whaleId)" in _braced(svc, r"func showConfirmed\(")
    assert "encode(confirmedFollowIds)" in _braced(svc, r"func saveFollowedWhales\(\)")
    sync = _braced(svc, r"func syncFromAPIResponse\(")
    assert "for whaleId in pendingTaps.keys" in sync, "a roster read must not undo a pending tap"
    reset = _braced(svc, r"func reset\(\)")
    for cleared in ("confirmedFollowIds = []", "pendingTaps.removeAll()", "followedWhaleIds = []"):
        assert cleared in reset, f"reset() leaves {cleared.split()[0]} for the next account"


def test_a_plan_refusal_opens_the_plan_sheet_on_both_surfaces():
    """Pro at its limit passes the client gate; the server's 403 ended as a toast."""
    toggle = _body("service", r"func toggleFollow\(_ whaleId: String")
    assert "if case .planUpgradeRequired = AppError.from(error), onPlanRefusal?() == true {" in toggle
    for key, func, flag in (
        ("profile_vm", r"func toggleFollow\(\)", "self.showPaywall = true"),
        ("tracking_vm", r"func toggleFollowWhale\(", "self.showWhalePaywall = true"),
    ):
        body = _body(key, func)
        closure = _braced(body, r"onPlanRefusal: ")
        assert flag in closure and "return true" in closure, key


def test_a_refusal_that_lands_after_the_user_left_is_a_toast():
    """Tracking stays mounted behind the other tabs: the sheet opened over Home, or waited and
    opened by itself on the next visit to Whales."""
    closure = _braced(_body("tracking_vm", r"func toggleFollowWhale\("), r"onPlanRefusal: ")
    gate = "guard self.isTrackingTabActive, self.selectedTab == .whales else { return false }"
    assert gate in closure and closure.index(gate) < closure.index("self.showWhalePaywall = true")
    assert closure.index("reloadForFollowChange()") < closure.index(gate), "the stale row is re-read either way"
    sync = _braced(_src("tracking_view"), r"\.onChange\(of: isActiveTab, initial: true\)")
    assert "viewModel.isTrackingTabActive = isActive" in sync


def test_a_withdrawn_tap_says_nothing():
    failure = _body("service", r"func toggleFollow\(_ whaleId: String")
    failure = failure[failure.index("} catch {"):]
    newest = failure.index("let isNewestTap = self.pendingTaps[whaleId] == tap")
    assert newest < failure.index("self.settleTap(tap")         # settling clears the entry
    guard = failure.index("guard isNewestTap else {")
    assert guard < failure.index("onPlanRefusal?()") < failure.index("reportMutationFailure(")


# One line each, inside its own declaration: every one of these could be deleted with the rest
# of this file still green (audit, 2026-12-19).
@pytest.mark.parametrize("key,decl,needed", [
    ("service", r"func toggleFollow\(_ whaleId: String", "pendingTaps[whaleId] = tap"),
    ("service", r"func toggleFollow\(_ whaleId: String", "self.confirmedChangeCount &+= 1"),
    ("service", r"func toggleFollow\(_ whaleId: String",
     "self.recordConfirmed(whaleId, isFollowing: response.isFollowing)"),
    ("service", r"func reconcileLocalFollow\(", "guard pendingTaps[whaleId] == nil else { return }"),
    ("profile_vm", r"func toggleFollow\(\)", "let isFollowing = whaleService.isFollowing(whaleId)"),
    ("profile_vm", r"func toggleFollow\(\)", "updatedProfile.isFollowing = isFollowing"),
    ("tracking_vm", r"func toggleFollowWhale\(",
     "let newFollowing = WhaleService.shared.isFollowing(whale.id)"),
    ("tracking_vm", r"func loadWhaleList\(",
     "guard WhaleService.shared.confirmedChangeCount == followChanges else { return false }"),
    ("tracking_vm", r"func loadWhaleData\(", "whaleLoadsInFlight -= 1"),
    ("tracking_vm", r"func reloadForFollowChange\(\)", "self?.activityReloadTask = nil"),
    ("profile_models", r"struct WhaleTradeGroup\b.*?var isBalanced: Bool",
     "guard tradeCount > 1, abs(netAmount) < 0.01 else { return false }"),
    ("profile_models", r"func netLabel\(", 'let sign = netAction == .bought ? "+" : "-"'),
    ("tracking_models", r"struct WhaleTradeGroupActivity\b.*?var isBalanced: Bool",
     'tradeCount > 1 && totalAmount.trimmingCharacters(in: .whitespaces) == "$0"'),
    ("tracking_view", r"struct WhaleTradeCard\b",
     'Text(activity.isBalanced ? "BALANCED" : activity.action.rawValue)'),
])
def test_the_one_line_rules_are_still_there(key, decl, needed):
    src, (outer, _, inner) = _src(key), decl.partition(".*?")
    body = _braced(_braced(src, outer), inner) if inner else _braced(src, outer)
    assert needed in body, f"{key}: {decl}"


def test_both_answers_of_a_superseded_trade_group_load_are_dropped():
    load = _body("group_vm", r"func loadTradeGroup\(\)")
    assert load.count("guard token == loadToken else { return }") == 2
    locked = load[load.index("case .planUpgradeRequired:"):load.index("case .notFound:")]
    assert "appError.message" not in locked, "the server's text is about following, not these trades"


def test_a_purchase_reloads_the_roster_and_a_retry_reloads_both_halves():
    view = _body("tracking_view", r"struct TrackingContentViewWithBinding\b")
    observer = _braced(view, r"\.onChange\(of: appState\.entitlementGeneration\)")
    assert "viewModel.reloadWhalesAfterPlanChange()" in observer
    assert "reloadForFollowChange()" in _body("tracking_vm", r"func reloadWhalesAfterPlanChange\(")
    assert "loadWhaleData()" in _body("tracking_vm", r"func retryWhaleList\(\)"), (
        "Retry used to re-read the roster only, so a failed Recent Trades feed never came back"
    )


def test_an_older_whale_answer_is_dropped():
    reload = _body("tracking_vm", r"func reloadForFollowChange\(\)")
    sleep = reload.index("Task.sleep")
    for token in ("whaleListToken", "whaleActivityToken"):
        assert reload.index(f"{token} &+= 1") < sleep, "drop what is in flight NOW, not after the pause"
        assert f"{token} &+= 1" in _body("tracking_vm", r"func handleIdentityChange\(")
    for func, token in (("loadWhaleList", "whaleListToken"), ("loadWhaleActivityFeed", "whaleActivityToken")):
        body = _body("tracking_vm", rf"func {func}\(")
        assert body.count(f"guard token == {token} else {{ return false }}") >= 2, (
            f"{func}: both the answer and the failure of a superseded request are ignored"
        )
    roster = _body("tracking_vm", r"func loadWhaleList\(")
    assert "guard token == whaleListToken" in roster[roster.index("Task.sleep"):], (
        "a load replaced during its backoff must not send one more request"
    )


def test_whales_refresh_when_old_and_never_while_gated():
    due = _body("tracking_vm", r"func refreshWhalesIfDue\(")
    assert "guard !whalesRequiresSignIn, !whalesIsReconnecting else { return }" in due
    assert ">= Self.whaleRefreshAge" in due
    assert "refreshWhalesIfDue()" in _body("tracking_vm", r"func loadIfNeeded\(")
    assert _src("tracking_view").count("viewModel.refreshWhalesIfDue()") == 2


def test_a_missing_timeline_says_why():
    tab = _body("tracking_view", r"struct WhalesTabContent\b")
    assert "viewModel.recentTradesPlaceholder" in tab and "viewModel.whalesStaleNotice" in tab
    slot = _body("tracking_vm", r"var recentTradesPlaceholder")
    assert "whaleActivityErrorMessage" in slot
    last = slot[slot.rindex("guard "):]
    assert "hasLoadedWhaleActivity" in last and "return .noneDisclosed" in last, (
        "'no trades' may only be said after the feed answered"
    )
    assert "covered.allSatisfy({ activityFollowIds.contains($0.id) })" in last, (
        "a first follow must not read 'no trades yet' before the feed knows about it"
    )
    assert "isLoadingWhales" not in slot, "a quiet refresh must not take the notice (and Retry) away"
    load = _body("tracking_vm", r"func loadWhaleData\(")
    assert "if activityLoaded { activityFollowIds = WhaleService.shared.confirmedFollowIds }" in load
    assert "activityFollowIds = []" in _body("tracking_vm", r"func handleIdentityChange\(")
    assert "hasLoadedWhaleActivity = false" in _body("tracking_vm", r"func handleIdentityChange\(")


def test_the_timeline_tail_counts_filings():
    section = _body("tracking_view", r"struct WhaleTradesTimelineSection\b")
    assert "more filing" in section and "more trade" not in section


def test_a_members_net_is_never_the_midpoint_and_a_balanced_group_has_no_direction():
    net = _body("profile_models", r"func netLabel\(")
    congress = net[net.index("if isCongressional"):]
    congress = congress[: congress.index("let sign")]
    assert "amount: netAmountRange" in congress and "netAmount)" not in congress.replace("abs(netAmount)", "")
    # Amounts nobody could read net to 0, and the server's action is then a guess.
    unread = _braced(congress, r"if netAmountRange == nil, abs\(netAmount\) < 0\.01")
    assert "trades.allSatisfy { $0.action == first.action }" in unread
    assert "direction: oneWay ? first.action : nil" in unread and "netAction" not in unread
    assert 'WhaleNetLabel(amount: nil, word: "Balanced", direction: nil)' in net
    assert net.index("if isBalanced") < net.index("if isCongressional")
    amount = _body("profile_models", r"func displayAmount\(whaleIsCongressional: Bool\)")
    assert "(isCongressional || whaleIsCongressional) ? nil : formattedAmount" in amount
    card = _body("profile_view", r"struct WhaleTradeGroupCard\b")
    assert "group.netLabel(" in card and "netAction" not in card
    row = _body("tracking_view", r"struct WhaleTradeCard\b")
    assert "activity.category != .politicians, !activity.isBalanced" in row


def test_a_weight_change_is_in_points_and_uncoloured():
    """new weight − old weight moves when only the rest of the book moved: a green "+15.0%"
    read as a purchase the filer never made."""
    label = _body("profile_models", r"var weightChangeLabel: String\?")
    assert '"%+.1f pts"' in label and "guard c != 0 else { return nil }" in label
    row = _body("profile_view", r"struct WhaleHoldingRow\b")
    assert "holding.weightChangeLabel" in row
    assert "bullish" not in row and "bearish" not in row


def test_disclosure_dates_carry_the_year():
    group = _body("profile_models", r"struct WhaleTradeGroup\b")
    formatter = _braced(group, r"static let shortDateFormatter")
    assert 'dateFormat = "MMM d, yyyy"' in formatter
    assert '"MMM d"' not in group
    assert '"en_US_POSIX"' in formatter and ".gregorian" in formatter


def test_the_behaviour_sentence_names_its_filing_and_is_past_tense():
    body = _body("profile_models", r"func formattedSummary\(filingQuarter: String\?\)")
    assert "this investor was " in body and "currently" not in body


def test_a_long_trade_group_is_lazy_collision_proof_and_counted_honestly():
    view = _body("group_view", r"struct TradeGroupDetailView\b")
    stack = _braced(view, r"LazyVStack\(")
    assert "viewModel.filteredTrades.enumerated()), id: \\.offset" in stack
    assert "whaleIsCongressional: viewModel.showsCongressionalTrades" in stack
    assert "Showing all" not in view, "the count line is the view model's"
    label = _body("group_vm", r"var countLabel: String\?")
    filtered = _braced(label, r"if selectedFilter != \.all")
    assert "all" not in re.findall(r'"([^"]*)"', filtered)[0].split()
    assert label.index("if selectedFilter != .all") < label.index("Showing all")
    assert label.index("if total > held { return") < label.index("Showing all")


def test_a_removed_or_plan_locked_group_offers_no_retry():
    load = _body("group_vm", r"func loadTradeGroup\(\)")
    removed = load[load.index("case .notFound:"): load.index("default:")]
    assert "isRemoved = true" in removed and "These trades are no longer available." in removed
    assert "isRemoved = false" in load[: load.index("request(")], "a reload must clear it"
    assert "appError.isCancellation" in load
    assert "!isPlanLocked && !isRemoved" in _body("group_vm", r"var canRetry: Bool")
    view = _body("group_view", r"struct TradeGroupDetailView\b")
    assert "} else if viewModel.canRetry {" in view
    assert "PaywallView(context: .whaleDetail)" in view


def test_a_missing_whale_offers_no_retry_and_a_failed_refresh_is_said():
    load = _body("profile_vm", r"func loadProfile\(\)")
    assert "if case .notFound = appError { self.isMissing = true }" in load
    assert "self.whaleService.confirmedChangeCount == followChanges" in load, (
        "a profile read before a follow landed must not undo it"
    )
    view = _body("profile_view", r"struct WhaleProfileView\b")
    assert "if !viewModel.isMissing {" in view
    assert "if let message = viewModel.errorMessage {" in view


def test_the_avatar_is_the_same_on_every_screen_and_launch():
    avatar = _body("profile_view", r"struct WhaleAvatarView\b")
    assert "hashValue" not in avatar, "seeded per process: the colour changed on every launch"
    assert "category: avatarCategory" in _body("profile_view", r"struct WhaleProfileHeader\b")
    card = _body("tracking_view", r"struct WhaleTradeCard\b")
    assert "WhaleAvatarView(" in card and '"person.fill"' not in card


def test_whale_search_ignores_stray_spaces():
    view = _body("all_whales", r"struct AllWhalesView\b")
    assert "trimmingCharacters(in: .whitespacesAndNewlines)" in _braced(view, r"var searchQuery: String")
    assert "let query = searchQuery" in _braced(view, r"var searchResults: ")
    assert "searchResults.isEmpty && !searchQuery.isEmpty" in view


def test_a_members_row_in_an_alert_leads_to_the_congress_section():
    body = _body("destination", r"static func destinations\(\s*forRollupItem ticker")
    arm = body[body.index("case .whaleTrade where isCongress:"):]
    assert "section: .congress" in arm[: arm.index("case .whaleTrade:")]
    assert "destinationRows(for: item.ticker, isCongress: item.isCongress)" in _src("alert_detail")


@pytest.mark.parametrize("key,cover", [
    ("alert_cover", r"\.fullScreenCover\(item: coverDestination\)"),
    ("club_view", r"\.fullScreenCover\(item: \$profileTarget\)"),
    ("home_view", r"\.fullScreenCover\(item: \$signalDetailTarget\)"),
])
def test_a_cover_that_can_show_a_profile_shows_its_errors(key, cover):
    """A cover draws above the root's toast, so a refused Follow in it said nothing."""
    body = _body(key, cover)
    host = body.index(".errorPresentationHost()")
    for injected in (".environment(appState)", r".environment(\.appState, appState)"):
        assert host < body.index(injected), "the host reads appState, so it goes inside the injection"
