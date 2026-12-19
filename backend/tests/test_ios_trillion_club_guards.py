"""Home › "Trillion-Dollar Club Bets" — the iOS invariants that must not regress.

There is no XCTest target, so these read the Swift source (comments stripped and string
literals lifted out by the same scanner `test_trillion_club_schema_parity.py` uses, every
check brace-bounded to the declaration it is about). Each guard is a function returning its
violations, and each has an in-memory MUTATION test beside it: the defect is re-introduced into
the real source text, and the guard must fire. A guard that cannot fail proves nothing
(`project_source_scan_guard_vacuity`).

What is pinned, and why:
  1. The section is a PLAIN horizontal ScrollView + HStack: no `Lazy*` (a lazy container of
     self-sizing cards hung Home at 100% CPU), no `.scrollPosition` (writes its binding during
     layout — banned app-wide), no `GeometryReader`, and no endless loop.
  2. Chips are LABELS, never Buttons — a chip that looks tappable and ignores taps is a dead
     control — and each carries a full-sentence VoiceOver label.
  3. Gain/loss colour appears in ONE place, `ClubHoldingRow.ink`: green = more shares, red =
     fewer (owner, 2026-12-18, reversing the 2026-09 "always grey" rule). "Newly reported"
     stays blue, and the chip's words always say it is about shares.
  4. The detail reloads on `appState.entitlementGeneration` (a purchase unlocks in place), and
     every cover it and Home present injects BOTH `AppState` spellings and is cleared by
     Home's `.onPresentationReset`.
  5. Copy: the plan's exact strings exist, and no user-facing literal uses a banned word
     (picks, conviction, bullish, worth, bought, "-backed", follow/copy/mirror…), matched on
     word boundaries so "Alphabet", "Holdings" and "Photonics" stay legal.
  6. The endpoint, its auth policy, the error mapping and the paywall context are wired.
  7. The 2026-09-24 hardening fixes, each pinned where it was made: the info sheet's member
     list carries its own meaning, the section presents nothing itself, the whole card is the
     tap target, card text wraps, the Club member chip sits under the name, sentences stay out
     of `FlowLayout`, the sheet's titles are headings,
     the 13F facts, the source-neutral / profile-honest explainers, the Commitment sentence,
     and the detail's no-filing / gap / history-lock rules.
  8. The 2026-12-18 redesign: every holding row draws a logo and opens its stock page, a stake
     row opens something, locked rows are placeholders, no Button sits inside a Button.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Callable, Iterable, List, Tuple

import pytest

from test_trillion_club_schema_parity import match_brace, scan_swift, type_body

REPO = Path(__file__).resolve().parents[2]
IOS = REPO / "frontend" / "ios" / "ios"
BACKEND = REPO / "backend"

MODELS = IOS / "Models/TrillionClubModels.swift"
SECTION = IOS / "Views/Organisms/TrillionClubSection.swift"
CARD = IOS / "Views/Molecules/TrillionClubCard.swift"
CHIP = IOS / "Views/Molecules/ClubStakeChip.swift"
ROW = IOS / "Views/Molecules/ClubHoldingRow.swift"
LOGO_TILE = IOS / "Views/Molecules/ClubLogoTile.swift"
STAKE_ROW = IOS / "Views/Molecules/ClubStakeRow.swift"
SOURCE_ROW = IOS / "Views/Molecules/ClubSourceRow.swift"
BRAND = IOS / "Views/Molecules/ClubBrand.swift"
VALUE_CARD = IOS / "Views/Molecules/ClubValueHistoryCard.swift"
INFO = IOS / "Views/Molecules/TrillionClubInfoSheet.swift"
DETAIL = IOS / "Views/Screens/TrillionClubDetailView.swift"
DETAIL_VM = IOS / "ViewModels/TrillionClubDetailViewModel.swift"
HOME = IOS / "Views/Screens/HomeDashboardView.swift"
WHALE = IOS / "Views/Screens/WhaleProfileView.swift"
ENDPOINT = IOS / "Core/Services/APIEndpoint.swift"
APP_ERROR = IOS / "Core/Utilities/AppError.swift"
SUBSCRIPTION = IOS / "Models/SubscriptionModels.swift"

VIEW_FILES = [SECTION, CARD, CHIP, ROW, LOGO_TILE, STAKE_ROW, SOURCE_ROW, VALUE_CARD, INFO, DETAIL]
NEW_FILES = [MODELS, *VIEW_FILES, DETAIL_VM]


def _src(path: Path) -> str:
    if not path.is_file():
        pytest.skip(f"{path} not present")
    return path.read_text(encoding="utf-8")


def _code(src: str) -> str:
    """Comments stripped, string literals replaced by placeholders."""
    return scan_swift(src)[0]


def _strings(src: str) -> List[str]:
    return scan_swift(src)[1]


def _closure_after(code: str, anchor: str) -> str:
    """The `{…}` block that opens at or after `anchor` (brace-bounded)."""
    at = code.find(anchor)
    assert at != -1, f"anchor {anchor!r} not found — the scan drifted"
    brace = code.index("{", at + len(anchor) - 1)
    return code[brace:match_brace(code, brace + 1) + 1]


# ══════════════════════════════════════════════════════════════════════════════════════
# 1. The section: plain, non-looping, no layout traps
# ══════════════════════════════════════════════════════════════════════════════════════

_LAYOUT_TRAPS = [
    (re.compile(r"\bLazy[HV](?:Stack|Grid)\b"), "a Lazy* container"),
    (re.compile(r"\.scrollPosition\s*\("), ".scrollPosition"),
    (re.compile(r"\bGeometryReader\b"), "GeometryReader"),
    (re.compile(r"\bScrollViewReader\b|\bscrollTo\s*\(|\bThemeCarouselLoop\b"), "an endless-loop mechanism"),
]


def layout_violations(src: str) -> List[str]:
    code = _code(src)
    return [label for rx, label in _LAYOUT_TRAPS if rx.search(code)]


def section_shape_violations(src: str) -> List[str]:
    body = type_body(_code(src), "TrillionClubSection")
    out = layout_violations(src)
    if "ScrollView(.horizontal" not in body:
        out.append("not a horizontal ScrollView")
    if not re.search(r"\bHStack\s*\(", body):
        out.append("no plain HStack")
    if ".scrollTargetBehavior(.viewAligned)" not in body:
        out.append("no view-aligned paging")
    if not re.search(r"if\s+!group\.isEmpty\s*\{", body):
        out.append("not hidden when empty")
    return out


def test_section_is_a_plain_non_looping_row():
    src = _src(SECTION)
    body = type_body(_code(src), "TrillionClubSection")
    assert "TrillionClubCard(" in body, "anti-vacuity: the section no longer builds cards"
    assert section_shape_violations(src) == []


@pytest.mark.parametrize("path", VIEW_FILES, ids=lambda p: p.name)
def test_no_layout_trap_in_any_club_view(path):
    src = _src(path)
    if path == DETAIL:
        src = _without_fold_scroll(src)
    assert layout_violations(src) == [], path.name


def _without_fold_scroll(detail_src: str) -> str:
    """The detail may scroll programmatically ONCE: back to the title of a list the reader
    just folded (section 9). Any second reader or scrollTo still trips the trap."""
    src = _replace_once(detail_src, "ScrollViewReader { proxy in", "Group {")
    return _replace_once(src, "proxy.scrollTo(list, anchor:", "noop(list, anchor:")


def test_the_fold_scroll_exemption_covers_only_itself():
    src = _src(DETAIL)
    extra = src.replace("foldedList = nil", "foldedList = nil; proxy.scrollTo(0)", 1)
    assert layout_violations(_without_fold_scroll(extra)) != []


@pytest.mark.parametrize("mutation", [
    ("HStack(alignment: .top, spacing: AppSpacing.md) {", "LazyHStack(alignment: .top, spacing: AppSpacing.md) {"),
    (".scrollTargetBehavior(.viewAligned)", ".scrollTargetBehavior(.viewAligned).scrollPosition(id: $x)"),
    ("ScrollView(.horizontal, showsIndicators: false) {", "GeometryReader { _ in }\nScrollView(.horizontal, showsIndicators: false) {"),
    ("ScrollView(.horizontal, showsIndicators: false) {", "ScrollViewReader { proxy in }\nScrollView(.horizontal, showsIndicators: false) {"),
    (".scrollTargetBehavior(.viewAligned)", ".scrollTargetBehavior(.paging)"),
    ("if !group.isEmpty {", "if true {"),
])
def test_section_guard_fires_on_each_trap(mutation):
    src = _src(SECTION)
    old, new = mutation
    assert old in src
    assert section_shape_violations(src.replace(old, new, 1)) != []


def test_a_trap_mentioned_only_in_a_comment_does_not_fire():
    """The file header NAMES every trap it avoids — stripping comments is load-bearing."""
    src = _src(SECTION)
    assert "LazyVStack" in src or "Lazy*" in src, "anti-vacuity: the header no longer names the trap"
    assert ".scrollPosition(id:)" in src
    assert layout_violations(src) == []


# ── 1b. Two-tile columns, and a lone last tile keeps a tile's height ──────────────────
# The row is `.fixedSize(vertical)` and a tile's label is `maxHeight: .infinity`, so a column
# holding ONE tile would stretch it to two tiles' height — unless a flexible blank takes the
# second slot. But only beside a FULL column: with one company the blank itself would set the
# row to a tile plus ~10pt and halve the tile (verified on a render, 2026-09-24).


def column_violations(src: str) -> List[str]:
    body = type_body(_code(src), "TrillionClubSection")
    out = []
    if "Array(stride(from: 0, to: group.companies.count, by: 2))" not in body:
        out.append("the tiles are not grouped into columns of two")
    if ".containerRelativeFrame(.horizontal)" not in body:
        out.append("a column's width no longer comes from the container (two columns per row)")
    col = (_closure_after(body, "private func column(startingAt")
           if "private func column(startingAt" in body else "")
    blank = re.search(r"\}\s*else\s+if\s+group\.companies\.count\s*>\s*2\s*\{\s*Color\.clear\b", col)
    if not blank:
        out.append("an odd last column has no guarded flexible blank (its tile would stretch, or a lone tile halve)")
    return out


def test_columns_hold_two_tiles_and_a_lone_tile_keeps_its_height():
    assert column_violations(_src(SECTION)) == []


def test_column_guard_fires():
    src = _src(SECTION)
    for old, new in [
        ("            } else if group.companies.count > 2 {\n", "            } else {\n"),
        ("                Color.clear\n                    .accessibilityHidden(true)\n", ""),
        (".containerRelativeFrame(.horizontal) { length, _ in", ".frame(width: 174); let _ = { (length: CGFloat, _: Axis) in"),
    ]:
        assert column_violations(_replace_once(src, old, new)), old


# ══════════════════════════════════════════════════════════════════════════════════════
# 2. Chips are labels, not Buttons, and speak a full sentence
# ══════════════════════════════════════════════════════════════════════════════════════


def chip_violations(src: str) -> List[str]:
    code = _code(src)
    body = type_body(code, "ClubStakeChip")
    out = []
    for name, block in (("chip", body), ("chip group", type_body(code, "ClubChipGroup"))):
        if re.search(r"\bButton\b|\.onTapGesture\b|\bNavigationLink\b|\bLink\s*\(", block):
            out.append(f"the {name} is tappable")
    if ".accessibilityLabel(chip.accessibilityText(source: source))" not in body:
        out.append("no full-sentence VoiceOver label (naming the stake's source)")
    if ".accessibilityElement(children: .ignore)" not in body:
        out.append("VoiceOver reads the fragments instead of the sentence")
    return out


def test_chip_is_a_plain_label_with_a_sentence():
    src = _src(CHIP)
    assert "TintedTagBadge(" in type_body(_code(src), "ClubStakeChip"), "anti-vacuity"
    assert chip_violations(src) == []


@pytest.mark.parametrize("mutation", [
    ("        TintedTagBadge(\n", "        Button(action: {}) { EmptyView() }\n        TintedTagBadge(\n"),
    (".accessibilityLabel(chip.accessibilityText(source: source))", ".accessibilityLabel(chip.label)"),
    (".accessibilityLabel(chip.accessibilityText(source: source))", ".accessibilityLabel(chip.accessibilityText)"),
    ("            ForEach(sentences) { chip in\n", "            Button(\"x\") {}\n            ForEach(sentences) { chip in\n"),
    (".accessibilityElement(children: .ignore)", ".accessibilityElement(children: .contain)"),
])
def test_chip_guard_fires(mutation):
    src = _src(CHIP)
    old, new = mutation
    assert old in src
    assert chip_violations(src.replace(old, new, 1)) != []


def test_chip_sentences_are_full_sentences():
    strings = _strings(_src(MODELS))
    body = type_body(_code(_src(MODELS)), "ClubChip", kind="enum")
    assert "accessibilityText" in body
    for label in ("Private: not publicly traded, so there's no market price.",
                  "Non-U.S. listed: listed outside the U.S., so it never appears on a 13F.",
                  "Tied to a deal: this stake came with a business agreement between the two companies."):
        assert label in strings


# ══════════════════════════════════════════════════════════════════════════════════════
# 3. No gain/loss colour anywhere in the section
# ══════════════════════════════════════════════════════════════════════════════════════

_DIRECTIONAL = re.compile(
    r"AppColors\.(?:gain|loss|bullish|bearish)\w*|\bColor\.(?:green|red)\b|\(\s*\.(?:green|red)\s*\)")


_INK = "static func ink(_ direction: ClubShareChangeTag.Direction) -> Color"


def colour_violations(src: str) -> List[str]:
    """Directional colours outside `ClubHoldingRow.ink`, and a wrong mapping inside it."""
    code = _code(src)
    out: List[str] = []
    if _INK in code:
        ink = _closure_after(code, _INK)
        code = code.replace(ink, "")
        for case, token in ((".up", "gain"), (".down", "loss"), (".new", "primaryBlue"),
                            (".other, .unchanged", "textSecondary")):
            if not re.search(rf"case {re.escape(case)}: return AppColors\.{token}\b", ink):
                out.append(f"{case} is not inked with {token}")
    return out + _DIRECTIONAL.findall(code)


@pytest.mark.parametrize("path", VIEW_FILES, ids=lambda p: p.name)
def test_directional_colour_only_means_shares(path):
    src = _src(path)
    assert "AppColors." in _code(src), f"anti-vacuity: {path.name} stripped to nothing"
    assert (_INK in _code(src)) is (path == ROW)
    assert colour_violations(src) == [], f"{path.name} inks with a gain/loss colour"


@pytest.mark.parametrize("token", ["AppColors.gain", "AppColors.lossGraphic", "AppColors.bullish",
                                   "AppColors.bearish", "Color.green", "AppColors.gainFill"])
def test_colour_guard_fires(token):
    src = _src(ROW)
    # "Newly reported" in green would read as a purchase; so would a green value line.
    assert colour_violations(_replace_once(src, "case .new: return AppColors.primaryBlue",
                                           f"case .new: return {token}")) != []
    assert colour_violations(_replace_once(src, ".foregroundColor(AppColors.textPrimary)",
                                           f".foregroundColor({token})")) != []


def test_the_coloured_chip_always_says_shares():
    """The colour means SHARES, so the words beside it must say so."""
    code, strings = scan_swift(_src(MODELS))
    tag = _closure_after(code, "var shareChangeTag: ClubShareChangeTag?")
    for case, word in (("increased", "More shares"), ("decreased", "Fewer shares")):
        arm = tag[tag.index(f"case .{case}:"):]
        arm = arm[:arm.index("direction:")]
        said = [strings[int(i)] for i in re.findall(r'__S(\d+)__', arm)]
        assert word in said and any(t.endswith(" shares") for t in said), said


def test_a_colour_named_in_a_comment_does_not_fire():
    assert colour_violations("// never AppColors.gain here\nlet x = AppColors.textSecondary\n") == []


# ══════════════════════════════════════════════════════════════════════════════════════
# 4. Entitlement reload, covers, and the presentation reset
# ══════════════════════════════════════════════════════════════════════════════════════


def detail_reload_violations(src: str) -> List[str]:
    code = _code(src)
    body = type_body(code, "TrillionClubDetailView")
    out = []
    if not re.search(r"@Environment\(AppState\.self\)\s+private\s+var\s+appState", body):
        out.append("does not read AppState")
    anchor = ".onChange(of: appState.entitlementGeneration)"
    if anchor not in body:
        return out + ["does not observe entitlementGeneration"]
    closure = _closure_after(body, anchor)
    if "viewModel.load()" not in closure:
        out.append("observes entitlementGeneration but does not reload")
    if re.search(r"\.onChange\(of:\s*appState\.user\.tier", body):
        out.append("observes user.tier (fires on every cold launch of a paid account)")
    return out


def test_detail_reloads_when_a_purchase_lands():
    assert detail_reload_violations(_src(DETAIL)) == []


@pytest.mark.parametrize("mutation", [
    (".onChange(of: appState.entitlementGeneration)", ".onChange(of: appState.presentationResetToken)"),
    ("                Task { await viewModel.load() }\n            }\n            .inAppBrowser",
     "                Task { }\n            }\n            .inAppBrowser"),
    ("@Environment(AppState.self) private var appState", "@Environment(\\.appState) private var appState"),
])
def test_detail_reload_guard_fires(mutation):
    src = _src(DETAIL)
    old, new = mutation
    assert old in src
    assert detail_reload_violations(src.replace(old, new, 1)) != []


_BOTH_ENVS = (".environment(appState)", ".environment(\\.appState, appState)")


def cover_violations(src: str, covers: Iterable[Tuple[str, str]]) -> List[str]:
    """Each `(binding, presented view)` cover must present that view and inject BOTH envs."""
    code = _code(src)
    out = []
    for binding, view in covers:
        anchor = f".fullScreenCover(item: ${binding})"
        if anchor not in code:
            out.append(f"no cover for {binding}")
            continue
        closure = _closure_after(code, anchor)
        if view not in closure:
            out.append(f"{binding} does not present {view}")
        for env in _BOTH_ENVS:
            if env not in closure:
                out.append(f"{binding} cover lacks {env}")
    return out


# Berkshire's "Open profile" moved off the Home tile on 2026-09-24 (the tiles carry a name
# and one line); the detail screen keeps it and presents the profile itself (`_DETAIL_COVERS`).
_HOME_COVERS = [("trillionClubTarget", "TrillionClubDetailView(slug:")]
_DETAIL_COVERS = [("selectedTicker", "TickerDetailView(tickerSymbol:"),
                  ("profileTarget", "WhaleProfileView(whaleId:")]


def test_home_covers_inject_both_app_states():
    assert cover_violations(_src(HOME), _HOME_COVERS) == []


def test_detail_covers_inject_both_app_states():
    assert cover_violations(_src(DETAIL), _DETAIL_COVERS) == []


def test_cover_guard_fires_when_an_injection_is_dropped():
    src = _src(HOME)
    code_anchor = "TrillionClubDetailView(slug: target.slug)\n            }\n            .environment(appState)\n            .environment(\\.appState, appState)"
    assert code_anchor in src
    mutated = src.replace(code_anchor, "TrillionClubDetailView(slug: target.slug)\n            }\n            .environment(appState)")
    assert cover_violations(mutated, _HOME_COVERS) != []
    swapped = src.replace("TrillionClubDetailView(slug: target.slug)", "ThemeDetailView(slug: target.slug)", 1)
    assert cover_violations(swapped, _HOME_COVERS) != []


def reset_violations(src: str) -> List[str]:
    code = _code(src)
    body = type_body(code, "HomeDashboardView")
    reset = _closure_after(body, ".onPresentationReset")
    return [f"{name} is not cleared" for name, _ in _HOME_COVERS
            if not re.search(rf"\b{name}\s*=\s*nil\b", reset)]


def test_home_reset_clears_the_club_presentation():
    assert "themeDetailTarget = nil" in _closure_after(type_body(_code(_src(HOME)), "HomeDashboardView"),
                                                       ".onPresentationReset"), "anti-vacuity"
    assert reset_violations(_src(HOME)) == []


def test_reset_guard_fires():
    src = _src(HOME)
    assert "            trillionClubTarget = nil\n" in src
    assert reset_violations(src.replace("            trillionClubTarget = nil\n", "", 1)) != []


def test_paywall_sheet_names_the_context_and_injects_app_state():
    code = _code(_src(DETAIL))
    closure = _closure_after(code, ".sheet(isPresented: $showPaywall)")
    assert "PaywallView(context: .trillionClub)" in closure
    assert ".environment(\\.appState, appState)" in closure


def test_section_sits_between_frontiers_and_the_disclaimer():
    body = type_body(_code(_src(HOME)), "HomeDashboardView")
    content = _closure_after(body, "private var content: some View")
    themes = content.find("TrendingThemesSection(")
    club = content.find("TrillionClubSection(")
    disclaimer = content.find("InlineDisclaimerNotice()")
    assert -1 not in (themes, club, disclaimer), "a section moved out of Home's content"
    assert themes < club < disclaimer
    assert re.search(r"if\s+!data\.trillionClub\.isEmpty\s*\{\s*TrillionClubSection\(", content)


# ══════════════════════════════════════════════════════════════════════════════════════
# 5. Copy
# ══════════════════════════════════════════════════════════════════════════════════════

TITLE = "Trillion-Dollar Club Bets"

BANNED: List[Tuple[str, re.Pattern]] = [
    ("picks", re.compile(r"\bpicks?\b", re.I)),
    ("smart money", re.compile(r"\bsmart\s+money\b", re.I)),
    ("conviction", re.compile(r"\bconviction\b", re.I)),
    ("bullish", re.compile(r"\bbullish\b", re.I)),
    ("bearish", re.compile(r"\bbearish\b", re.I)),
    ("hot", re.compile(r"\bhot\b", re.I)),
    ("loaded up", re.compile(r"\bloaded\s+up\b", re.I)),
    ("vote of confidence", re.compile(r"\bvote\s+of\s+confidence\b", re.I)),
    ("endorse", re.compile(r"\bendors(?:e|es|ed|ement)\b", re.I)),
    ("secret", re.compile(r"\bsecret\b", re.I)),
    ("hidden", re.compile(r"\bhidden\b", re.I)),
    ("-backed", re.compile(r"\w-backed\b", re.I)),
    ("worth", re.compile(r"\bworth\b", re.I)),
    ("bought / buys / buying", re.compile(r"\b(?:bought|buys|buying)\b", re.I)),
    ("follow / copy / mirror", re.compile(r"\b(?:follow|copy|mirror)(?:s|ing|ed)?\b", re.I)),
    ("bet(s) outside the title", re.compile(r"\bbets?\b", re.I)),
]


def banned_hits(text: str) -> List[str]:
    """Banned words in ONE user-facing string. The section title is the only place "Bets"
    may appear, so it is removed before the scan, never whitelisted as a word."""
    text = text.replace(TITLE, "")
    return [name for name, rx in BANNED if rx.search(text)]


@pytest.mark.parametrize("text", ["Alphabet", "Holdings", "Photonics", "Coherent", "Hotel Shilla",
                                  "Mitsubishi", TITLE, "What the $1 trillion companies own in other companies",
                                  "not a recommendation to buy, sell or hold any security",
                                  "committed up to $10B", "not necessarily a new purchase"])
def test_banned_words_do_not_fire_on_legal_text(text):
    assert banned_hits(text) == [], text


@pytest.mark.parametrize("text", ["bullish", "They loaded up on it", "Their top picks", "NVIDIA-backed",
                                  "worth $5B", "Nvidia bought Intel", "Follow their strategy",
                                  "copy this", "a hot stock", "the secret portfolio", "hidden gems",
                                  "high conviction", "Smart Money", "your bets", "Bet on it",
                                  "a vote of confidence", "an endorsement"])
def test_banned_words_fire_on_advice_text(text):
    assert banned_hits(text) != [], text


def _user_literals(path: Path) -> List[str]:
    """Every string literal in the file, minus the logger messages (developer-facing, never
    shown) and the sample-data URLs (addresses, not copy)."""
    src = _src(path)
    code, strings = scan_swift(src)
    logged = set()
    for m in re.finditer(r"\.(?:debug|info|notice|warning|error|fault)\(\s*\"__S(\d+)__\"", code):
        logged.add(int(m.group(1)))
    out = []
    for i, s in enumerate(strings):
        if i in logged:
            continue
        s = re.sub(r"https://\S+", "", s)
        out.append(s)
    return out


@pytest.mark.parametrize("path", NEW_FILES, ids=lambda p: p.name)
def test_no_banned_word_in_any_club_string(path):
    literals = _user_literals(path)
    if not literals:
        # A file may carry no copy of its own (the section, since its ⓘ went on 2026-09-24) —
        # then every Text it draws must be TrillionClubCopy, which the models' scan covers.
        texts = re.findall(r"\bText\(([^)]*)\)", _code(_src(path)))
        assert texts and all(t.startswith("TrillionClubCopy.") for t in texts), \
            f"anti-vacuity: no literals parsed from {path.name}, and its text is not all TrillionClubCopy"
        return
    hits = [(s[:90], banned_hits(s)) for s in literals if banned_hits(s)]
    assert not hits, f"{path.name}: {hits}"


def test_the_literal_scan_would_catch_a_planted_word():
    src = _src(MODELS)
    anchor = '"+\\(TrillionClubFormat.grouped(more)) more in the details"'
    assert anchor in src
    mutated = src.replace(anchor, '"+\\(TrillionClubFormat.grouped(more)) more bullish picks"')
    _, strings = scan_swift(mutated)
    assert any(banned_hits(s) for s in strings)


def _paywall_arm(case: str, prop: str) -> str:
    code, strings = scan_swift(_src(SUBSCRIPTION))
    enum_body = type_body(code, "PaywallContext", kind="enum")
    m = re.search(rf"var {prop}: String \{{", enum_body)
    assert m, f"PaywallContext.{prop} not found"
    block = enum_body[m.end():match_brace(enum_body, m.end())]
    arm = re.search(rf"case \.{case}:\s*return \"__S(\d+)__\"", block)
    assert arm, f"PaywallContext.{prop} has no .{case} arm"
    return strings[int(arm.group(1))]


def test_paywall_context_has_clean_copy():
    headline = _paywall_arm("trillionClub", "headline")
    sub = _paywall_arm("trillionClub", "subheadline")
    assert headline and sub
    assert banned_hits(headline) == [] and banned_hits(sub) == []
    assert "priorit" not in (headline + sub).lower()   # the paywall-copy rule
    assert _paywall_arm("trillionClub", "featureKey") == "whale_detail"


def test_the_plans_exact_copy_is_present():
    models = _strings(_src(MODELS))
    required = [
        TITLE,
        "What the $1 trillion companies own in other companies",
        "Informational only — not a recommendation to buy, sell or hold any security.",
        "13F filer",
        "Private", "Non-U.S. listed", "Tied to a deal", "Commitment", "Club member",
        "Newly reported", "No longer reported",
        "First time on a 13F — not necessarily a new purchase",
        "Left the filing — sold, merged, too small to report, or kept confidential",
        "Open profile",
    ]
    for text in required:
        assert text in models, f"missing copy: {text!r}"
    rule = next(s for s in models if "straight trading days" in s)
    assert "joins after 10 straight trading days closing at $1 trillion or more" in rule
    assert "leaves after 20 straight days below" in rule
    assert any("Not a recommendation" in s for s in _strings(_src(INFO))) or \
        "TrillionClubCopy.detailFooter" in _code(_src(INFO))


def test_whale_help_copy_no_longer_reads_as_advice():
    """The Berkshire card links to the whale profile, so its help sheets must not say
    "follow their strategy", "bullish" or "conviction" (plan M5)."""
    code, strings = scan_swift(_src(WHALE))
    for sheet in ("SectorExposureInfoSheet", "RecentTradesInfoSheet"):
        body = type_body(code, sheet)
        literals = [strings[int(i)] for i in re.findall(r'"__S(\d+)__"', body)]
        assert len(literals) > 5, f"anti-vacuity: {sheet} parsed no copy"
        hits = [(s, banned_hits(s)) for s in literals if banned_hits(s) or "opportunit" in s.lower()]
        assert not hits, f"{sheet}: {hits}"


# ══════════════════════════════════════════════════════════════════════════════════════
# 6. Endpoint, auth policy, error mapping
# ══════════════════════════════════════════════════════════════════════════════════════


def test_endpoint_path_matches_the_backend_route():
    code, strings = scan_swift(_src(ENDPOINT))
    assert re.search(r"^\s*case getTrillionClubDetail\(slug: String\)", code, flags=re.MULTILINE)
    arm = re.search(r"case \.getTrillionClubDetail\(let slug\):\s*return \"__S(\d+)__\"", code)
    assert arm, "no path arm"
    assert strings[int(arm.group(1))] == "/api/v1/home/trillion-club/\\(slug)"
    home = (BACKEND / "app/api/v1/endpoints/home.py").read_text(encoding="utf-8")
    api = (BACKEND / "app/api/v1/api.py").read_text(encoding="utf-8")
    assert '@router.get("/trillion-club/{slug}"' in home
    assert re.search(r'include_router\(home\.router,\s*prefix="/home"', api)


def test_endpoint_is_sign_in_required():
    from test_ios_auth_policy_parity import _policy_by_case
    policies = _policy_by_case(_src(ENDPOINT))
    assert len(policies) >= 140, "anti-vacuity: the policy parser drifted"
    assert policies.get("getTrillionClubDetail") == "signInRequired"


def test_not_found_code_is_mapped_to_a_typed_error():
    from app.api.error_response import ErrorCode
    assert ErrorCode.TRILLION_CLUB_COMPANY_NOT_FOUND.value == "TRILLION_CLUB_COMPANY_NOT_FOUND"
    code, strings = scan_swift(_src(APP_ERROR))
    idx = strings.index("TRILLION_CLUB_COMPANY_NOT_FOUND")
    m = re.search(rf'if code == "__S{idx}__" \{{\s*return \.notFound\(resource: "__S(\d+)__"\)', code)
    assert m, "TRILLION_CLUB_COMPANY_NOT_FOUND falls through to a generic error"
    assert strings[int(m.group(1))] == "company"


def test_view_model_routes_errors_through_app_error():
    code = _code(_src(DETAIL_VM))
    body = type_body(code, "TrillionClubDetailViewModel", kind="class")
    assert "AppError.from(error)" in body
    assert ".getTrillionClubDetail(slug: slug)" in body
    assert "generation == loadGeneration" in body, "a stale reload could overwrite a fresh one"
    assert re.search(r"final class TrillionClubDetailViewModel:\s*ObservableObject", code)


# ══════════════════════════════════════════════════════════════════════════════════════
# 7. Hardening fixes (2026-09-24) — one guard per fix, each mutation-tested below it
# ══════════════════════════════════════════════════════════════════════════════════════

THEME = IOS / "Theme/AppTheme.swift"
FILTER_CHIP = IOS / "Views/Atoms/AccentFilterChip.swift"


def _chain_after(block: str, anchor: str) -> str:
    """The modifier lines (`.x(...)`) that directly follow the line holding `anchor`."""
    at = block.find(anchor)
    assert at != -1, f"anchor {anchor!r} not found — the scan drifted"
    lines = block[at:].split("\n")
    out = [lines[0]]
    for line in lines[1:]:
        if not line.strip().startswith("."):
            break
        out.append(line)
    return "\n".join(out)


def _replace_once(src: str, old: str, new: str) -> str:
    assert src.count(old) == 1, f"mutation anchor {old[:60]!r} is not unique — update the mutation"
    return src.replace(old, new)


# ── 7.1 The info sheet's member list carries its own meaning ─────────────────────────
# The detail used to pass `otherMembers` (EVERY other member) to the sheet's only list, captioned
# "Members with no disclosed stake large enough for a card." — and named Microsoft, Alphabet and
# nine more carded companies as having no disclosed stake.

_NO_CARD = "no disclosed stake"


def members_violations(info_src: str, detail_src: str, home_src: str) -> List[str]:
    out = []
    code, strings = scan_swift(info_src)
    sheet = type_body(code, "TrillionClubInfoSheet")
    members = type_body(sheet, "Members", kind="enum")
    caption = _closure_after(members, "var caption: String?")
    arm = re.search(r'case \.withoutCard:\s*return "__S(\d+)__"', caption)
    if not arm or _NO_CARD not in strings[int(arm.group(1))].lower():
        out.append("the no-card caption is not the .withoutCard arm")
    if not re.search(r"case \.others:\s*return nil", caption):
        out.append(".others carries a caption")
    if sum(_NO_CARD in s.lower() for s in strings) != 1:
        out.append("the no-card sentence is written somewhere other than the .withoutCard arm")
    view = sheet.replace(members, "")
    if "members.heading" not in view or "members.caption" not in view:
        out.append("the sheet does not render the list's own heading and caption")
    detail = type_body(_code(detail_src), "TrillionClubDetailView")
    if "TrillionClubInfoSheet(members: .others(viewModel.detail?.otherMembers" not in detail:
        out.append("the detail's sheet does not pass .others(otherMembers)")
    if ".withoutCard(" in detail:
        out.append("the detail puts a list under the no-card caption")
    # Since 2026-09-24 the detail's ⓘ is the ONLY door to the sheet (the Home section has none),
    # so Home must not present one — and whatever it would pass could not be the detail's list.
    home = type_body(_code(home_src), "HomeDashboardView")
    if "TrillionClubInfoSheet(" in home:
        out.append("Home presents the club info sheet again (the section has no ⓘ; each detail does)")
    return out


def test_the_member_list_is_never_mislabelled():
    assert members_violations(_src(INFO), _src(DETAIL), _src(HOME)) == []


def test_member_guard_fires():
    info, detail, home = _src(INFO), _src(DETAIL), _src(HOME)
    as_no_card = _replace_once(detail, "TrillionClubInfoSheet(members: .others(", "TrillionClubInfoSheet(members: .withoutCard(")
    assert members_violations(info, as_no_card, home)
    swapped = _replace_once(
        info,
        'case .withoutCard: return "Members with no disclosed stake large enough for a card."\n'
        "            case .others: return nil",
        "case .withoutCard: return nil\n"
        '            case .others: return "Members with no disclosed stake large enough for a card."')
    assert members_violations(swapped, detail, home)
    home_sheet = _replace_once(home, "        // Trillion-Dollar Club: a company's stakes.",
                               "        .sheet(isPresented: .constant(false)) { TrillionClubInfoSheet(members: .withoutCard([])) }\n"
                               "        // Trillion-Dollar Club: a company's stakes.")
    assert members_violations(info, detail, home_sheet)


# ── 7.2 The section presents nothing, and has no ⓘ of its own ─────────────────────
# A sheet owned by the section escaped Home's `.onPresentationReset` (a push tapped while it was
# open queued BEHIND it). Since 2026-09-24 the header has no ⓘ at all (owner: every company's
# detail carries one), so Home presents no club info sheet either.


def section_presentation_violations(section_src: str, home_src: str) -> List[str]:
    out = []
    body = type_body(_code(section_src), "TrillionClubSection")
    if re.search(r"\.sheet\s*\(|\.fullScreenCover\s*\(|\.popover\s*\(|@State\b", body):
        out.append("the section owns a presentation Home's reset cannot reach")
    if re.search(r"\bonInfoTap\b|\bImage\(systemName:|\bButton\b", body):
        out.append("the section header grew a button again (each company's detail carries the ⓘ)")
    home = type_body(_code(home_src), "HomeDashboardView")
    if re.search(r"\bshowTrillionClubInfo\b", home):
        out.append("Home still keeps a club info-sheet presentation")
    return out


def test_the_section_presents_nothing_and_has_no_info_button():
    assert section_presentation_violations(_src(SECTION), _src(HOME)) == []


def test_section_presentation_guard_fires():
    section, home = _src(SECTION), _src(HOME)
    anchor = "    let onCompanyTap: (TrillionClubCompany) -> Void\n"
    owned = _replace_once(section, anchor, anchor + "    @State private var showInfo = false\n")
    assert section_presentation_violations(owned, home)
    sheet = _replace_once(section, "                .scrollTargetBehavior(.viewAligned)\n",
                          "                .scrollTargetBehavior(.viewAligned)\n                .sheet(isPresented: .constant(false)) { EmptyView() }\n")
    assert section_presentation_violations(sheet, home)
    title = "                .accessibilityAddTraits(.isHeader)\n"
    info = _replace_once(section, title, title + '            Button { } label: { Image(systemName: "info.circle") }\n')
    assert section_presentation_violations(info, home)
    kept = _replace_once(home, "    @State private var trillionClubTarget: TrillionClubTarget?\n",
                         "    @State private var trillionClubTarget: TrillionClubTarget?\n    @State private var showTrillionClubInfo = false\n")
    assert section_presentation_violations(section, kept)


# ── 7.3 The whole card is the tap target ───────────────────────────────────────────


def card_tap_violations(card_src: str) -> List[str]:
    card = type_body(_code(card_src), "TrillionClubCard")
    body = _closure_after(card, "var body: some View")
    m = re.search(r"Button\(action:\s*onTap\)\s*\{", body)
    if not m:
        return ["no main Button"]
    label = body[m.end() - 1:match_brace(body, m.end()) + 1]
    out = []
    if not re.search(r"\.frame\(maxWidth:\s*\.infinity,\s*maxHeight:\s*\.infinity", label):
        out.append("the Button's label does not take the card's full height")
    if ".contentShape(Rectangle())" not in label:
        out.append("the Button's empty area is not hit-testable")
    if re.search(r"\bSpacer\s*\(", body):
        out.append("a Spacer in the card body is card surface outside the Button")
    return out


def test_the_whole_card_is_the_tap_target():
    assert card_tap_violations(_src(CARD)) == []


def test_card_tap_guard_fires():
    src = _src(CARD)
    assert card_tap_violations(_replace_once(src, ".frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)",
                                             ".frame(maxWidth: .infinity, alignment: .leading)"))
    assert card_tap_violations(_replace_once(src, "                logoBand\n                textBand\n",
                                             "                logoBand\n                Spacer(minLength: 0)\n                textBand\n"))


# ── 7.4 A tile is a name and one line, and every tile is the same height ─────────────
# 2026-09-24 owner redesign: the 292pt card listed market value, a badge, the top holdings,
# the change line, dates and two stakes with chips, grew to its content, and read as a wall of
# text. Tiles now mirror Emerging Frontiers: a fixed logo band, the name, `cardLine`. Equal
# height is by construction — a fixed band, and a text band that is always the same number of
# lines (one scaled line each at the standard sizes; a name that RESERVES two at AX sizes).

_TILE_DETAIL_CONTENT = (r"\bClubHoldingRow\b", r"\bClubChipGroup\b", r"\bClubStakeChip\b", r"\bfigureText\b",
                        r"\bsourceText\b", r"\bstakes\b", r"\btopHoldings\b", r"\bmarketValueLine\b",
                        r"\bholdingsStatLine\b", r"\bchangeLine\b", r"\bbadgeText\b", r"\bmoreStakesText\b",
                        # A second control or a glyph grows ONE tile (Berkshire's old "Open profile").
                        r"\bLabel\s*\(", r"\bopenProfile\b", r"\bwhaleId\b", r"\bImage\(systemName:")


def tile_violations(card_src: str) -> List[str]:
    card = type_body(_code(card_src), "TrillionClubCard")
    out = [f"the tile draws detail content: {pat}" for pat in _TILE_DETAIL_CONTENT if re.search(pat, card)]
    if len(re.findall(r"\bButton\s*\(", card)) != 1:
        out.append("the tile has more than its one Button")
    # Structure, not just words: the label is the band and the text band, nothing else.
    body = _closure_after(card, "var body: some View")
    stack = re.search(r"VStack\([^)]*\)\s*\{", body)
    parts = body[stack.end():match_brace(body, stack.end())].split() if stack else []
    if parts != ["logoBand", "textBand"]:
        out.append(f"the tile's label is not exactly the logo band and the text band: {parts}")
    if "private var textBand: some View" in card:
        band = _closure_after(card, "private var textBand: some View")
        inner = re.search(r"VStack\([^)]*\)\s*\{", band)
        rows = band[inner.end():match_brace(band, inner.end())] if inner else ""
        rows = rows.replace(_chain_after(rows, "Text(company.cardLine)") if "Text(company.cardLine)" in rows else "", "")
        if rows.split() != ["nameText"]:
            out.append(f"the text band is not exactly the name and cardLine: {rows.split()}")
    texts = sorted(re.findall(r"\bText\(([^)]*)\)", card))
    if texts != ["company.cardLine", "company.monogram", "company.name"]:
        out.append(f"the tile's text is not exactly the name + cardLine (+ the monogram tile): {texts}")
    if not re.search(r"static let bandHeight: CGFloat = \d+", card) or ".frame(height: Self.bandHeight)" not in card:
        out.append("the logo band is not a fixed height")
    line = _chain_after(card, "Text(company.cardLine)") if "Text(company.cardLine)" in card else ""
    if ".lineLimit(1)" not in line or ".minimumScaleFactor(" not in line:
        out.append("the tile's line is not one line scaled before it truncates")
    name = (_closure_after(card, "private var nameText: some View")
            if "private var nameText: some View" in card else "")
    # From xxLarge, not only the AX sizes: the name's font hits its 1.4x cap at xxxLarge.
    if ("dynamicTypeSize >= .xxLarge" not in name or ".lineLimit(2, reservesSpace: true)" not in name
            or ".lineLimit(1)" not in name or ".minimumScaleFactor(" not in name):
        out.append("the name does not keep one line count per text size (tiles would differ in height)")
    return out


def test_a_tile_is_a_name_and_one_line_at_a_fixed_height():
    assert tile_violations(_src(CARD)) == []


def test_tile_guard_fires():
    src = _src(CARD)
    for old, new in [
        ("Text(company.cardLine)", "Text(company.marketValueLine ?? \"\")"),
        ("            nameText\n", "            nameText\n            ClubHoldingRow(position: company.topHoldings[0], style: .compact)\n"),
        (".lineLimit(2, reservesSpace: true)", ".lineLimit(2)"),
        ("dynamicTypeSize >= .xxLarge", "dynamicTypeSize.isAccessibilitySize"),
        ("                .minimumScaleFactor(0.8)\n        }\n", "                .minimumScaleFactor(0.8)\n"
         "            Label(TrillionClubCopy.openProfile, systemImage: \"person.crop.circle\")\n        }\n"),
        ("                logoBand\n                textBand\n", "                logoBand\n                textBand\n"
         "                Text(company.cardLine)\n"),
        (".frame(height: Self.bandHeight)", ".frame(minHeight: Self.bandHeight)"),
        ("                .lineLimit(1)\n                .minimumScaleFactor(0.8)\n        }", "        }"),
    ]:
        assert tile_violations(_replace_once(src, old, new)), old


# ── 7.5 The holding row gives the NAME the room ────────────────────────────────────


def row_room_violations(row_src: str) -> List[str]:
    body = _closure_after(_code(row_src), "private var row: some View")
    out = []
    if ".lineLimit(1)" in body:
        out.append("the name is capped at one line")
    if "if dynamicTypeSize.isAccessibilitySize { changeTag }" not in body \
            or "if !dynamicTypeSize.isAccessibilitySize {" not in body:
        out.append("at the largest text sizes the chip still sits beside the name")
    return out


def test_holding_row_gives_the_name_room():
    assert row_room_violations(_src(ROW)) == []


def test_row_room_guard_fires():
    src = _src(ROW)
    assert row_room_violations(_replace_once(src, ".lineLimit(2)", ".lineLimit(1)"))
    assert row_room_violations(_replace_once(src, "if dynamicTypeSize.isAccessibilitySize { changeTag }", ""))


# ── 7.6 Sentences stay out of FlowLayout ───────────────────────────────────────────
# FlowLayout measured and placed each child at its ONE-LINE width until 2026-09-24, so a sentence
# inside it never wrapped: "Small position · under 1% …" ran into the weight column, and "Listed
# since … — not on a 13F yet" (279pt) ran past a 260pt card. The atom now caps a child at the row
# width (pinned by test_ios_flow_layout_guards.py); sentences still get a line of their own.


def flow_violations(src: str) -> List[str]:
    code = _code(src)
    out = []
    for m in re.finditer(r"FlowLayout\([^)]*\)\s*\{", code):
        block = code[m.end() - 1:match_brace(code, m.end()) + 1]
        if re.search(r"\bText\(|\.listedSince|ForEach\(chips\)|ForEach\(sentences\)|goneText|footnote", block):
            out.append(f"a sentence can reach FlowLayout: {block[:80]!r}")
    return out


def chip_group_violations(chip_src: str, card_src: str, detail_src: str) -> List[str]:
    """`ClubChipGroup` keeps its word/sentence split for whatever draws stake chips next, and
    neither the Home tile nor the detail draws them any more (2026-09-24 redesign: a stake
    row is name, figure and source; `rowFigureText` says what a figure-less stake is)."""
    out = []
    group = type_body(_code(chip_src), "ClubChipGroup")
    if "filter(\\.isSentence)" not in group or "ForEach(words)" not in group or "ForEach(sentences)" not in group:
        out.append("ClubChipGroup no longer splits word chips from sentence chips")
    for name, src in (("card", card_src), ("detail", detail_src)):
        code = _code(src)
        for drawn in ("ClubChipGroup(", "ClubStakeChip(", ".chips(onThirteenFCard:"):
            if drawn in code:
                out.append(f"the {name} draws stake chips again ({drawn})")
    return out


@pytest.mark.parametrize("path,has_flow", [(ROW, False), (DETAIL, False), (CHIP, True), (INFO, True),
                                           (CARD, False)], ids=lambda p: getattr(p, "name", str(p)))
def test_no_sentence_inside_a_flow_layout(path, has_flow):
    """The card lays its chips out only through `ClubChipGroup` (no FlowLayout of its own)."""
    code = _code(_src(path))
    assert ("FlowLayout(" in code) is has_flow, f"{path.name}: FlowLayout presence changed — re-derive"
    assert flow_violations(_src(path)) == []


def test_no_screen_draws_stake_chips():
    assert chip_group_violations(_src(CHIP), _src(CARD), _src(DETAIL)) == []


def test_flow_guards_fire():
    card = _replace_once(_src(CARD), "Text(company.cardLine)",
                         "FlowLayout(spacing: AppSpacing.xs) { ForEach(chips) { ClubStakeChip(chip: $0) } }")
    assert flow_violations(card) and chip_group_violations(_src(CHIP), card, _src(DETAIL))
    chip = _replace_once(_src(CHIP), "ForEach(words) {", "ForEach(chips) {")
    assert flow_violations(chip) and chip_group_violations(chip, _src(CARD), _src(DETAIL))
    detail = _replace_once(_src(DETAIL), "        ClubStakeRow(\n",
                           "        ClubChipGroup(chips: stake.chips(onThirteenFCard: true), source: stake.sourceTitle)\n"
                           "        ClubStakeRow(\n")
    assert chip_group_violations(_src(CHIP), _src(CARD), detail)


# ── 7.7 Text on the header clears 4.5:1 over ANY brand colour ─────────────────────
# Judged as if the colour were white, so the contrast must come from the scrim alone.


def _token_hex(theme_src: str, name: str) -> Tuple[str, str]:
    m = re.search(rf'static let {name} = Color\(lightHex: "([0-9A-Fa-f]{{6}})", darkHex: "([0-9A-Fa-f]{{6}})"', theme_src)
    assert m, f"AppColors.{name} not found as a lightHex/darkHex pair"
    return m.group(1), m.group(2)


def _rgb(hexstr: str) -> Tuple[float, float, float]:
    return tuple(int(hexstr[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _luminance(rgb) -> float:
    def lin(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a, b) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def hero_contrast(detail_src: str, theme_src: str) -> Tuple[float, float]:
    """(title ink over the scrim's bottom stop, button glyph over its disc), over WHITE.
    The title block is the header's last child, under the logo, so it sits in the lower third."""
    detail = type_body(_code(detail_src), "TrillionClubDetailView")
    hero = _closure_after(detail, "private func hero(_ detail: TrillionClubDetail) -> some View")
    stops = [float(x) for x in re.findall(r"\.black\.opacity\(([\d.]+)\)", hero)]
    assert len(stops) == 3 and stops == sorted(stops), f"the scrim drifted: {stops}"
    white = (1.0, 1.0, 1.0)
    over = lambda alpha: _contrast(white, (1 - alpha,) * 3)  # noqa: E731
    icon = _closure_after(detail, "private func floatingIcon(_ name: String) -> some View")
    assert "AppColors.mediaScrim" in icon and "AppColors.textOnAccent" in icon
    disc = float(re.search(r"static let mediaScrim = Color\(lightHex: \"000000\", lightAlpha: ([\d.]+)",
                           theme_src).group(1))
    return over(stops[2]), over(disc)


def test_hero_text_is_legible_over_white():
    title, button = hero_contrast(_src(DETAIL), _src(THEME))
    assert title >= 7 and button >= 4.5, (title, button)


def test_hero_contrast_guard_fires():
    weak = _replace_once(_src(DETAIL), ".black.opacity(0.78)", ".black.opacity(0.45)")
    assert hero_contrast(weak, _src(THEME))[0] < 4.5


# ── 7.8 Section titles are VoiceOver headings ─────────────────────────────────────


def heading_violations(info_src: str, detail_src: str) -> List[str]:
    out = []
    sheet = type_body(_code(info_src), "TrillionClubInfoSheet")
    section = _closure_after(sheet, "private func section(title: String, body: String) -> some View")
    if ".accessibilityAddTraits(.isHeader)" not in _chain_after(section, "Text(title)"):
        out.append("an info-sheet section title is not a heading")
    if ".accessibilityElement(children: .combine)" in section:
        out.append("an info-sheet section is combined into one element (its title stops being a heading)")
    if ".accessibilityAddTraits(.isHeader)" not in _chain_after(sheet, "Text(members.heading)"):
        out.append("the member list's title is not a heading")
    for decl in ("private var introCard: some View", "private var legend: some View"):
        if ".accessibilityAddTraits(.isHeader)" not in _chain_after(_closure_after(sheet, decl), "Text("):
            out.append(f"{decl}: its title is not a heading")
    detail = type_body(_code(detail_src), "TrillionClubDetailView")
    if ".accessibilityAddTraits(.isHeader)" not in _chain_after(
            _closure_after(detail, "private func sectionTitle("), "Text(title)"):
        out.append("the detail's section titles are not headings")
    for decl in ("private func holdingsSection(", "private func stakesSection(", "private func sourcesSection("):
        if "sectionTitle(" not in _closure_after(detail, decl):
            out.append(f"{decl} draws its own title")
    return out


def test_section_titles_are_headings():
    assert heading_violations(_src(INFO), _src(DETAIL)) == []


def test_heading_guard_fires():
    info, detail = _src(INFO), _src(DETAIL)
    title = ("                .fixedSize(horizontal: false, vertical: true)\n"
             "                .accessibilityAddTraits(.isHeader)\n"
             "            Text(body)")
    assert heading_violations(_replace_once(info, title, title.replace("                .accessibilityAddTraits(.isHeader)\n", "")), detail)
    combined = _replace_once(info, "                .fixedSize(horizontal: false, vertical: true)\n        }\n    }\n}",
                             "                .fixedSize(horizontal: false, vertical: true)\n        }\n"
                             "        .accessibilityElement(children: .combine)\n    }\n}")
    assert heading_violations(combined, detail)
    legend = ("                .fixedSize(horizontal: false, vertical: true)\n"
              "                .accessibilityAddTraits(.isHeader)\n\n            legendRow(")
    assert heading_violations(_replace_once(info, legend, legend.replace(
        "                .accessibilityAddTraits(.isHeader)\n", "")), detail)


# ── 7.9 The info sheet's 13F facts ────────────────────────────────────────────────
# A 13F is due WITHIN 45 days (Amazon filed Q1 2026 after 35), and it does list some
# non-stock securities (convertible notes, options) — the builder drops those rows.


def info_fact_violations(info_src: str) -> List[str]:
    text = "".join(_strings(info_src))
    out = []
    if re.search(r"at least six weeks|\bdue 45 days\b|only covers U\.S\.-listed stocks", text):
        out.append("a false 13F timing / scope claim")
    if not re.search(r"\b(?:up to|within) 45 days\b", text):
        out.append("the 45 days is not stated as a deadline")
    if "convertible notes" not in text or "options" not in text:
        out.append("the sheet no longer says a 13F lists some securities besides stocks")
    return out


def test_info_sheet_states_the_13f_facts_correctly():
    assert info_fact_violations(_src(INFO)) == []


def test_info_fact_guard_fires():
    src = _src(INFO)
    old = '"A 13F is filed up to 45 days after the quarter ends, so its "'
    assert info_fact_violations(_replace_once(src, old, '"13F filings are due 45 days after the quarter ends, so the most "'))
    assert info_fact_violations(_replace_once(src, '"as convertible notes and options, are left out."',
                                              '"as warrants, are left out."'))


# ── 7.10 Model copy: explainers and the Commitment sentence ────────────────────────


def model_copy_violations(models_src: str) -> List[str]:
    code, strings = scan_swift(models_src)
    out = []
    if any("annual report" in s.lower() for s in strings):
        out.append("a card names 'annual report' (Samsung's stakes are from interim statements)")
    if "Each stake names its source and date." not in strings:
        out.append("the non-U.S. explainer changed")
    explainer = _closure_after(code, "var explainer: String?")
    if not re.search(r"case \.whaleLink:\s*return\s+whaleId\s*!=\s*nil\s*\?", explainer):
        out.append("the profile sentence is not conditioned on a whale id")
    chip = type_body(code, "ClubChip", kind="enum")
    chip_lits = [strings[int(i)] for i in re.findall(r'"__S(\d+)__"', chip)]
    for banned in ("agreed to invest", "holds today", "not shares"):
        if any(banned in s for s in chip_lits):
            out.append(f"a chip sentence claims {banned!r}")
    if not any("not a reported holding" in s for s in chip_lits):
        out.append("the Commitment sentence changed")
    return out


def test_model_copy_is_source_neutral_and_profile_honest():
    assert model_copy_violations(_src(MODELS)) == []


def test_model_copy_guard_fires():
    src = _src(MODELS)
    assert model_copy_violations(_replace_once(src, '"Each stake names its source and date."',
                                               '"Stakes are from its own annual report."'))
    assert model_copy_violations(_replace_once(src, "            return whaleId != nil\n                ? ",
                                               "            return true\n                ? "))
    assert model_copy_violations(_replace_once(
        src, 'return "Commitment: a commitment or right disclosed \\(from), not a reported holding."',
        'return "Commitment: an amount the company has agreed to invest, not shares it holds today."'))


# ── 7.11 The detail and the card render through the model's rules ────────────────


def rendering_rule_violations(detail_src: str, card_src: str, models_src: str) -> List[str]:
    out = []
    code, strings = scan_swift(detail_src)
    detail = type_body(code, "TrillionClubDetailView")
    content = _closure_after(detail, "private func sections(")
    if "if detail.showsThirteenF {" not in content:
        out.append("the 13F half is not gated on a filing being on file")
    filer = _closure_after(detail, "private func thirteenF(")
    if "if detail.showsHistoryLock || !detail.valuePoints.isEmpty {" not in filer \
            or "isLocked: detail.showsHistoryLock" not in filer or re.search(r"detail\.isLocked\b", filer):
        out.append("the value card's lock shows with nothing behind it")
    # Change state reaches the screen only through the model, which empties `changes` after a
    # gap or a first filing: the rows' tags, and the line naming the holdings that left. (The
    # "What changed" card repeated the rows and was removed on 2026-12-18.)
    if "if let gone = detail.noLongerReportedText {" not in _closure_after(detail, "private func holdingsSection("):
        out.append("a holding that left the filing is named nowhere")
    if re.search(r"\bdetail\.changes\b", detail):
        out.append("the detail reads change rows itself instead of through the model's rules")
    holdings = _closure_after(detail, "private func holdingsSection(")
    # The quarter-end date says the list is a weeks-old snapshot (owner, 2026-09-24).
    if "if let asOf = detail.company.holdingsAsOfLine {" not in holdings:
        out.append("the holdings list lost its 'Holdings as of <date>' line")
    if re.search(r"\b(?:holdingsStatLine|filingDatesLine|changeLine|nextDueLine)\b|\bfilingFootnote\b", detail):
        out.append("the detail draws the filing's stat / dates / comparison lines again")
    if any("No share-count changes" in s for s in strings):
        out.append("the detail hard-codes a 'no changes' claim")
    card, card_strings = scan_swift(card_src)
    # The original defect lived INSIDE an interpolation ("+\(company.stakes.count - …) more"),
    # which the scanner lifts out of `code` — so the lifted strings are searched too.
    if re.search(r"stakes\.count\s*-", card) or any(re.search(r"stakes\.count\s*-", t) for t in card_strings):
        out.append("the card counts stakes itself")
    if "Text(company.monogram)" not in card or "name.prefix(" in card + code:
        out.append("a letter tile is not the name's first letter")
    # A local listing ("2222.SR") reaches the logo CDN now, so the atom's placeholder must be
    # the MONOGRAM — its own default, the symbol's first character, is a digit there.
    if not re.search(r"CompanyLogoView\(ticker:\s*symbol,[^)]*fallbackText:\s*company\.monogram\)", card):
        out.append("the card's logo placeholder is not the monogram")
    if "ClubLogoTile(symbol: company.logoSymbol, monogram: company.monogram" not in detail:
        out.append("the header does not draw the company's logo through ClubLogoTile")
    # Twice: a company's own logo and a stake's.
    if _code(models_src).count("logoSymbol: ClubSanitize.logoSymbol(dto.logoSymbol)") != 2:
        out.append("the logo symbol skips the logo sanitiser (a guessed symbol can fetch another logo)")
    return out


def test_views_render_through_the_models_rules():
    assert rendering_rule_violations(_src(DETAIL), _src(CARD), _src(MODELS)) == []


def test_rendering_rule_guard_fires():
    detail, card, models = _src(DETAIL), _src(CARD), _src(MODELS)
    for old, new in [("if detail.showsThirteenF {", "if detail.company.kind == .thirteenF {"),
                     ("if detail.showsHistoryLock || !detail.valuePoints.isEmpty {",
                      "if detail.isLocked || !detail.valuePoints.isEmpty {"),
                     ("if let asOf = detail.company.holdingsAsOfLine {", "if let asOf = Optional<String>.none {"),
                     ("if let gone = detail.noLongerReportedText {", "if let gone = Optional<String>.none {"),
                     ("        holdingsSection(detail)\n",
                      "        holdingsSection(detail)\n        Text(detail.company.changeLine ?? \"\")\n"),
                     ("        holdingsSection(detail)\n",
                      "        holdingsSection(detail)\n        ForEach(detail.changes) { Text($0.name) }\n"),
                     ("ClubLogoTile(symbol: company.logoSymbol, monogram: company.monogram",
                      "ClubLogoTile(symbol: company.detailSymbol, monogram: company.slug")]:
        assert rendering_rule_violations(_replace_once(detail, old, new), card, models), old
    assert rendering_rule_violations(detail, _replace_once(card, "fallbackText: company.monogram)",
                                                           "fallbackText: nil)"), models)
    unsafe = models.replace("logoSymbol: ClubSanitize.logoSymbol(dto.logoSymbol)",
                            "logoSymbol: ClubSanitize.symbol(dto.logoSymbol)", 1)
    assert unsafe != models and rendering_rule_violations(detail, card, unsafe)


# ── 7.12 A stake row says what it is, and where the figure came from ─────────────────
# What must survive any redesign: the kind is always stated (Meta's AMD warrant has no figure —
# without it the row read as a holding of AMD shares), its source and date, its stale note.


def stake_row_violations(row_src: str) -> List[str]:
    row = type_body(_code(row_src), "ClubStakeRow")
    content = _closure_after(row, "private var content: some View")
    out = []
    for text in ("Text(stake.rowName)", "Text(stake.rowKindLine)", "Text(stake.dateLine)"):
        if text not in content:
            out.append(f"the stake row lost {text}")
    stale = re.search(r"if let (\w+) = stake\.staleText \{", content)
    if not stale or f"Text({stale.group(1)})" not in _closure_after(content, stale.group(0)):
        out.append("the stale note is not drawn")
    figure = _closure_after(row, "private func figure(")
    if "if let basis = stake.figureBasis {" not in figure or "else if stake.kind != .commitment {" not in figure:
        out.append("a figure can appear without its basis, or a missing one without a word")
    for gone in ("stake.background", ".chips(onThirteenFCard:", "stake.disclosedValue"):
        if gone in row:
            out.append(f"the stake row draws {gone}")
    body = _closure_after(row, "var body: some View")
    if body.count(".accessibilityLabel(stake.accessibilityText)") != 3:
        out.append("a branch of the stake row has no full VoiceOver sentence")
    return out


def test_a_stake_row_says_what_it_is():
    assert stake_row_violations(_src(STAKE_ROW)) == []


def test_stake_row_guard_fires():
    src = _src(STAKE_ROW)
    for old, new in [
        ("Text(stake.rowName)", "Text(stake.investeeName)"),
        ("Text(stake.rowKindLine)", "Text(stake.figureText ?? \"\")"),
        ("Text(stake.dateLine)", "EmptyView()"),
        ("if let stale = stake.staleText {", "if let stale = Optional<String>.none {"),
        ("if let basis = stake.figureBasis {", "if let basis = Optional<String>.none {"),
    ]:
        assert stake_row_violations(_replace_once(src, old, new)), old


# ══════════════════════════════════════════════════════════════════════════════════════
# 8. 2026-12-18 redesign: "make sure all the holdings show the logo and clickable to open it"
# ══════════════════════════════════════════════════════════════════════════════════════


def _buttons(code: str) -> List[Tuple[int, int]]:
    """(start, end) of each Button, its action and its `label:` closure included."""
    out = []
    for m in re.finditer(r"\bButton\b", code):
        brace = code.find("{", m.end())
        if brace == -1:
            continue
        end = match_brace(code, brace + 1)
        label = re.match(r"\s*label:\s*\{", code[end + 1:])
        if label:
            end = match_brace(code, end + 1 + label.end())
        out.append((m.start(), end))
    return out


def open_and_logo_violations(detail_src: str, row_src: str, stake_src: str, tile_src: str) -> List[str]:
    out = []
    detail = type_body(_code(detail_src), "TrillionClubDetailView")
    position = _closure_after(detail, "private func positionRow(")
    if not re.search(r"if let symbol = position\.symbol \{\s*Button \{\s*openTicker\(symbol, name: position\.name\)", position):
        out.append("a holding with a symbol does not open its stock page")
    if "ClubLogoTile(symbol: isLocked ? nil : ClubSanitize.logoSymbol(position.symbol)" not in _code(row_src):
        out.append("a holding row does not draw its logo (or a locked row fetches one)")
    stake = type_body(_code(stake_src), "ClubStakeRow")
    if "ClubLogoTile(symbol: stake.logoSymbol, monogram: stake.monogram)" not in stake:
        out.append("a stake row does not draw its logo")
    body = _closure_after(stake, "var body: some View")
    if "if let symbol = stake.symbol {" not in body or "onOpenTicker(symbol)" not in body:
        out.append("a listed stake does not open its stock page")
    if "} else if let url = stake.sourceURL {" not in body or body.count("onOpenSource(url)") != 1:
        out.append("a stake's source document cannot be opened")
    if "CompanyLogoView(ticker: symbol, size: size, fallbackText: monogram)" not in _code(tile_src):
        out.append("the logo's placeholder is not the monogram")
    for name, code in (("detail", detail), ("stake row", stake)):
        spans = _buttons(code)
        for a0, a1 in spans:
            if any(a0 < b0 and b1 <= a1 for b0, b1 in spans):
                out.append(f"a Button inside a Button in the {name}")
    return out


def test_every_row_shows_a_logo_and_opens():
    assert open_and_logo_violations(_src(DETAIL), _src(ROW), _src(STAKE_ROW), _src(LOGO_TILE)) == []


def test_open_and_logo_guard_fires():
    detail, row, stake, tile = _src(DETAIL), _src(ROW), _src(STAKE_ROW), _src(LOGO_TILE)
    dead = _replace_once(detail, "openTicker(symbol, name: position.name)", "showInfo = true")
    assert open_and_logo_violations(dead, row, stake, tile)
    fetched = _replace_once(row, "isLocked ? nil : ClubSanitize", "ClubSanitize")
    assert open_and_logo_violations(detail, fetched, stake, tile)
    assert open_and_logo_violations(detail, row, _replace_once(stake, "onOpenTicker(symbol)", "()"), tile)
    nested = _replace_once(stake, "Button { onOpenTicker(symbol) } label: { content }",
                           "Button { onOpenTicker(symbol) } label: { Button { } label: { content } }")
    assert open_and_logo_violations(detail, row, nested, tile)


def test_the_stake_rows_content_holds_no_button():
    """`content` IS a Button's label, so a control inside it would be a Button in a Button."""
    for path, decl in ((STAKE_ROW, "private var content: some View"), (ROW, "private var row: some View")):
        block = _closure_after(_code(_src(path)), decl)
        assert not re.search(r"\bButton\b|\.onTapGesture\b|\bLink\(", block), path.name


def test_locked_rows_are_placeholders_drawn_from_the_count():
    """No withheld holding reaches the device, so the blur must hide invented words only."""
    detail = type_body(_code(_src(DETAIL)), "TrillionClubDetailView")
    locked = _closure_after(detail, "private func lockedHoldingsRow(")
    assert "ClubHoldingRow(position: .lockedPlaceholder(index), isLocked: true)" in locked
    assert "showPaywall = true" in locked and "detail.holdings" not in locked
    row = _closure_after(_code(_src(ROW)), "var body: some View")
    arm = _closure_after(row, "if isLocked")
    assert ".blur(" in arm and ".accessibilityHidden(true)" in arm


# ══════════════════════════════════════════════════════════════════════════════════════
# 9. A list that opens also folds back (owner, 2026-12-18: "i can't turn it back")
# ══════════════════════════════════════════════════════════════════════════════════════


def fold_violations(detail_src: str) -> List[str]:
    out = []
    detail = type_body(_code(detail_src), "TrillionClubDetailView")
    fold = _closure_after(detail, "private func foldRow(")
    if not re.search(r"if isOpen \{\s*openLists\.remove\(list\)\s*foldedList = list\s*\}", fold):
        out.append("an open list cannot be folded back")
    for name, anchor, title in (("holdings", "private func holdingsSection(", ".id(list)"),
                                ("sources", "private func sourcesSection(", ".id(list)"),
                                ("stakes", "private func stakesSection(", ".id(title)")):
        body = _closure_after(detail, anchor)
        if not re.search(r"if folds \{\s*foldRow\(", body):
            out.append(f"the {name} list loses its fold row once open")
        if title not in body:
            out.append(f"the {name} title is not a scroll target")
    if "proxy.scrollTo(list," not in _closure_after(detail, ".onChange(of: foldedList)"):
        out.append("folding a list leaves the reader further down the page")
    return out


def test_every_list_that_opens_folds_back():
    assert fold_violations(_src(DETAIL)) == []
    assert '"Show less"' in DETAIL.read_text(encoding="utf-8")


def test_fold_guard_fires():
    src = _src(DETAIL)
    for old, new in [
        ("openLists.remove(list)", "openLists.insert(list)"),
        ("foldRow(\"See all \\(all.count) holdings\"", "Text(\"See all \\(all.count) holdings\""),
        ("foldRow(\"See all \\(stakes.count) stakes\"", "Text(\"See all \\(stakes.count) stakes\""),
        (".id(title)", ""),
        ("foldRow(\"See all \\(sources.count) sources\"", "Text(\"See all \\(sources.count) sources\""),
        ("proxy.scrollTo(list, anchor: UnitPoint(x: 0, y: 0.16))", "()"),
    ]:
        assert fold_violations(_replace_once(src, old, new)), old


# ══════════════════════════════════════════════════════════════════════════════════════
# 10. Sources (owner, 2026-12-18: rows show just the date; documents are a plain list)
# ══════════════════════════════════════════════════════════════════════════════════════


def source_violations(detail_src: str, stake_src: str, source_src: str) -> List[str]:
    out = []
    detail = type_body(_code(detail_src), "TrillionClubDetailView")
    stake = type_body(_code(stake_src), "ClubStakeRow")
    row = type_body(_code(source_src), "ClubSourceRow")
    # On EVERY card, not only a 13F one: the rows no longer name their document.
    if "sourcesSection(detail.sources)" not in _closure_after(detail, "private func sections("):
        out.append("a screen no longer lists the documents its figures come from")
    if "holdingNotes" in detail:
        out.append("the filing notes are drawn as rows again")
    if "Button { onOpen(source.url) }" not in row:
        out.append("a source cannot be opened")
    if "ClubLogoTile" in row or "CompanyLogoView" in row:
        out.append("a source row draws a logo")
    if "Image(" in stake or ".padding(.trailing" in stake:
        out.append("something beside the amount can push it out of line")
    return out


def test_sources_are_listed_and_amounts_line_up():
    assert source_violations(_src(DETAIL), _src(STAKE_ROW), _src(SOURCE_ROW)) == []


def test_source_guard_fires():
    d, s, r = _src(DETAIL), _src(STAKE_ROW), _src(SOURCE_ROW)
    assert source_violations(_replace_once(d, "sourcesSection(detail.sources)", "EmptyView()"), s, r)
    assert source_violations(d, _replace_once(s, ".padding(AppSpacing.md)", ".padding(.trailing, 0)"), r)
    assert source_violations(d, s, _replace_once(r, "Button { onOpen(source.url) }", "Button { }"))
    assert source_violations(d, s, _replace_once(r, "Text(source.date)", "ClubLogoTile(symbol: nil, monogram: source.date)"))


# ══════════════════════════════════════════════════════════════════════════════════════
# 11. The Home tile: big logo on the brand colour (owner, 2026-12-18: "use the 3")
# ══════════════════════════════════════════════════════════════════════════════════════


def brand_band_violations(card_src: str, brand_src: str) -> List[str]:
    card = type_body(_code(card_src), "TrillionClubCard")
    out = []
    band = _closure_after(card, "private var logoBand: some View")
    if "ClubBrand.color(for: company.slug)" not in band:
        out.append("the band lost the company's brand colour")
    # In an overlay (never the tile's layout) and clipped (it hangs past the band on purpose).
    if ".overlay(alignment: .topTrailing) {" not in band or ".clipped()" not in band:
        out.append("the oversized logo can resize the tile or cover the name")
    if "brand" in _closure_after(card, "private var textBand: some View").lower():
        out.append("text sits on the brand colour")
    # Softened in the one place both screens read (owner: "less vivid").
    if ".mix(with: neutral, by: softening)" not in _closure_after(
            brand_src, "static func color(for slug: String) -> Color"):
        out.append("the brand colours are back at full strength")
    seed = json.loads((BACKEND / "data/trillion_club_seed.json").read_text())
    known = set(re.findall(r'^\s*"([a-z-]+)": Color\(', brand_src, re.M))
    missing = {c["slug"] for c in seed["companies"] if c["published"]} - known
    if missing:
        out.append(f"no brand colour for {sorted(missing)}")
    return out


def test_the_tile_is_a_big_logo_on_its_brand_colour():
    assert brand_band_violations(_src(CARD), _src(BRAND)) == []


def test_brand_band_guard_fires():
    card, brand = _src(CARD), _src(BRAND)
    for old, new in [
        ("ClubBrand.color(for: company.slug)", "ClubBrand.neutral"),
        ("            .clipped()\n", ""),
        (".overlay(alignment: .topTrailing) {", ".background {"),
    ]:
        assert brand_band_violations(_replace_once(card, old, new), brand), old
    assert brand_band_violations(card, _replace_once(brand, ".mix(with: neutral, by: softening)", ""))
    assert brand_band_violations(card, _replace_once(brand, '"samsung": Color(', '"samsungg": Color('))


# ── 11b. The company page's header is the same picture (owner, 2026-12-18: "i pick A") ──


def brand_header_violations(detail_src: str) -> List[str]:
    detail = type_body(_code(detail_src), "TrillionClubDetailView")
    hero = _closure_after(detail, "private func hero(_ detail: TrillionClubDetail) -> some View")
    title = _closure_after(detail, "private func heroTitle(")
    out = []
    if "heroWash(ClubBrand.color(for: company.slug))" not in hero:
        out.append("the header is not the company's brand colour")
    if "AsyncImage" in detail or "imageURL" in detail:
        out.append("the header draws an Emerging Frontiers photo again")
    if "ClubLogoTile(" in title or "CompanyLogoView(" in title:
        out.append("the logo is on the header twice")
    # Stacked in layout, below the floating buttons: white text can never cross a white logo.
    stack = _closure_after(hero, "return VStack(alignment: .leading, spacing: AppSpacing.xs)")
    if not re.match(r"\{?\s*heroLogo\(company\)\s*\.padding\(\.top, topInset \+ Self\.floatingButtonsHeight\)", stack) \
            or stack.count("heroTitle(detail") != 2:
        out.append("the logo can cover the text or the buttons")
    if "{ $0.safeAreaInsets.top } action: { topInset = $0 }" not in detail:
        out.append("the header no longer knows the status bar's height")
    if ".clipped()" not in hero:
        out.append("the logo hangs past the screen")
    return out


def test_the_header_is_the_tiles_picture():
    assert brand_header_violations(_src(DETAIL)) == []


def test_brand_header_guard_fires():
    src = _src(DETAIL)
    for old, new in [
        ("heroWash(ClubBrand.color(for: company.slug))", "AsyncImage(url: company.imageURL)"),
        ("        return VStack(alignment: .leading, spacing: 2) {\n            HStack(spacing: AppSpacing.sm) {\n                Text(company.name)",
         "        return VStack(alignment: .leading, spacing: 2) {\n            HStack(spacing: AppSpacing.sm) {\n"
         "                ClubLogoTile(symbol: company.logoSymbol, monogram: company.monogram)\n                Text(company.name)"),
        ("                .padding(.top, topInset + Self.floatingButtonsHeight)\n", ""),
        ("{ $0.safeAreaInsets.top }", "{ _ in 0 }"),
    ]:
        assert brand_header_violations(_replace_once(src, old, new)), old
