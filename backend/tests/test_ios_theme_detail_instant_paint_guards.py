"""An Emerging Frontiers theme page paints at frame 0 — hero from the tapped card, skeleton below.

Owner, 2026-12-21: "it took around 2 second to open. improve performance or find a way to make it
feel instantly." Measured in production: the page's `GET /home/themes/{slug}` took 0.87-1.10 s on
every open, and until it answered `ThemeDetailView` showed a bare spinner on an empty page; then an
`AsyncImage` started fetching the 1290×1080 hero on top of that. Pinned here:

  P1. No spinner as the first-load content. ONE scroll view from frame 0 (before the load has even
      started) to the loaded page: `hero(heroFace)` above `if let detail … liveSections(detail) …
      else ThemeDetailSkeleton()`. The error screen stands only when no load is running.
  P2. The hero's face is the live page's once it lands, else the tapped card's seed, else a neutral
      stand-in — the live page always wins.
  P3. The seed is the HERO only: `ThemeDetailSeed` holds a title, subtitle, address, colour and the
      card's bitmap — nothing else — and the screen reads `seed` nowhere but the hero (the plan gate
      is server-side; a seed must never stand in for companies or numbers).
  P4. Home hands the seed over: the carousel passes the card's ALREADY DECODED hero with the tap
      (a read, so its batching is untouched), the target carries it, the cover passes it on.
  P5. The skeleton is inert and reads as ONE "Loading" element to VoiceOver.
  P6. The hero is never an AsyncImage: the card's 720 px bitmap paints at frame 0 (seeded into
      `@State` in `init`), and the full-size photo is decoded by a `DownsampledImageLoader`, keyed
      on the hero's address.
  P7. No gradient flash and no stale photo: a failed full-size load keeps what is shown, a bitmap is
      dropped only when the address changes, and one is drawn only for the hero's CURRENT address.
  P8. The Home card's optional `subtitle` is decoded only if present (an older backend and every
      saved Home snapshot lack it) and reaches the seed; the seed's colour is clamped exactly as the
      live page clamps its hero colour (`.fill`), so nothing changes when the page lands.
  P9. The bar's flag does not outlive the scroll view. The skeleton can be scrolled past the title
      before a first load fails; the error screen then replaces the scroll view, and the one a
      Retry brings back starts at the top. Only a scroll wrote `isPastTitle`, so the opaque bar sat
      over the hero at rest with the hero's title hidden. The error screen resets it on appearing —
      never the scroll view's own `.onAppear`, which fires again when a ticker's cover closes.

Source scans (there is no XCTest target): comments stripped, every check scoped to its
brace-bounded declaration (.claude/rules/testing.md §3), and `MUTATIONS` breaks each property once
and asserts its guard fails WITH the message that names the bug.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"

_FILES = {
    "view": _IOS / "Views/Screens/ThemeDetailView.swift",
    "skeleton": _IOS / "Views/Molecules/ThemeDetailSkeleton.swift",
    "detail_models": _IOS / "Models/ThemeDetailModels.swift",
    "home_models": _IOS / "Models/HomeDashboardModels.swift",
    "repo": _IOS / "Core/Repositories/HomeRepository.swift",
    "section": _IOS / "Views/Organisms/TrendingThemesSection.swift",
    "home": _IOS / "Views/Screens/HomeDashboardView.swift",
}

_VIEW = "struct ThemeDetailView: View"


# ── Scanning helpers ─────────────────────────────────────────────────────────────────

def _strip(src: str) -> str:
    """Drop `/* */` blocks, then `//` and `///` tails, keeping line structure.

    `(?<![:/])` keeps the `//` of a `https://` literal. The fix's own comments name
    `ProgressView`, `AsyncImage`, `ThemeDetailSkeleton` and `seed`, so an un-stripped scan would
    pass (or fail) on prose.
    """
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    return "\n".join(re.sub(r"(?<![:/])//.*$", "", line) for line in src.splitlines())


def _sources() -> dict[str, str]:
    out = {}
    for key, path in _FILES.items():
        if not path.exists():
            pytest.fail(f"expected file is missing: {path}")
        out[key] = _strip(path.read_text(encoding="utf-8"))
    return out


def _block_at(src: str, idx: int) -> str:
    """The brace-balanced block opened by the first `{` at or after `idx`."""
    open_brace = src.find("{", idx)
    assert open_brace != -1, f"no block opens after offset {idx}"
    depth = 0
    for i in range(open_brace, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[open_brace : i + 1]
    raise AssertionError(f"unbalanced braces after offset {idx}")


def _block(src: str, header: str) -> str:
    assert src.count(header) == 1, f"expected exactly one {header!r}, found {src.count(header)}"
    return _block_at(src, src.find(header) + len(header))


def _norm(src: str) -> str:
    """Whitespace-collapsed, so an exact-expression check survives re-wrapping only."""
    return " ".join(src.split())


def _view(s) -> str:
    return _block(s["view"], _VIEW)


def _content(s) -> str:
    return _block(_view(s), "private var content: some View")


# ── P1: no spinner; one page from frame 0 ────────────────────────────────────────────

def _check_first_load_is_the_page_not_a_spinner(s):
    content = _content(s)
    assert "ProgressView" not in content, (
        "a ProgressView is the theme page's first-load content again — the page is blank for the "
        "whole ~1-2 s load"
    )
    assert "Color.clear" not in content, (
        "the content has a blank branch again — frame 0 (before the load starts) paints nothing"
    )
    assert content.count("ScrollView(") == 1, (
        "the first frame and the loaded page are not ONE scroll view — the hero is rebuilt (and "
        "its photo re-drawn) when the page lands"
    )
    flat = _norm(content)
    m = re.search(r"hero\(heroFace\) if let detail = viewModel\.detail \{ liveSections\(detail\) \} "
                  r"else \{ ThemeDetailSkeleton\(\) \}", flat)
    assert m, (
        "the page is no longer `hero(heroFace)` over `liveSections(detail)` / `ThemeDetailSkeleton()` "
        "— the skeleton (or the hero) is missing from the first frame"
    )
    assert _view(s).count("hero(heroFace)") == 1, "more than one hero: the two states drift apart"
    gate = _block(_view(s), "private var firstLoadError: String?")
    assert re.search(r"guard viewModel\.detail == nil, !viewModel\.isLoading else \{ return nil \}", gate), (
        "the error screen can stand while a load runs (a Retry) — or over a page that has a detail"
    )
    assert re.search(r"if let error = firstLoadError \{\s*errorState\(error\)", content), (
        "the first-load error screen is no longer what a failed first load shows"
    )


# ── P2: live page wins, then the card, then the stand-in ─────────────────────────────

def _check_hero_face_prefers_the_live_page(s):
    view = _view(s)
    face = _block(view, "private var heroFace: ThemeHeroFace")
    live = face.find("if let detail = viewModel.detail { return ThemeHeroFace(detail: detail) }")
    seeded = face.find("if let seed { return ThemeHeroFace(seed: seed) }")
    assert seeded != -1, "the hero no longer paints from the tapped card's seed — back to a blank wait"
    assert live != -1 and live < seeded, (
        "the card's seed can outrank the live page's hero — the page would keep the card's words "
        "after its own detail landed"
    )
    assert "return .placeholder" in face, "no neutral stand-in when there is no card"
    assert "init(slug: String, cardMove: ThemeDayMove? = nil, seed: ThemeDetailSeed? = nil)" in view, (
        "`seed` is not an optional, defaulted init argument — previews and other callers break"
    )


# ── P3: the seed is the hero only ────────────────────────────────────────────────────

def _seed_struct(s) -> str:
    return _block(s["detail_models"], "struct ThemeDetailSeed")


def _check_seed_is_the_hero_only(s):
    seed = _seed_struct(s)
    init = _block(seed, "init(theme: TrendingTheme, hero: UIImage?)")
    stored = set(re.findall(r"\b(?:let|var)\s+(\w+)\s*:", seed.replace(init, "")))
    assert stored == {"title", "subtitle", "imageUrl", "accent", "hero"}, (
        f"ThemeDetailSeed carries {sorted(stored)} — a seed is the hero only: companies, numbers "
        "and the plan gate must come from the page's own load"
    )
    view = _view(s)
    rest = view.replace(_block(view, "private var heroFace: ThemeHeroFace"), "")
    # The two places allowed to read it: the init (it seeds the frame-0 bitmap) and `heroFace`.
    init_at = rest.find("init(slug: String,")
    assert init_at != -1, "ThemeDetailView's init moved — re-derive this scan"
    init_block = _block_at(rest, init_at)
    init_end = rest.index(init_block, init_at) + len(init_block)
    rest = rest[:init_at] + rest[init_end:]
    rest = rest.replace("private let seed: ThemeDetailSeed?", "")
    assert not re.search(r"\bseed\b", rest), (
        "the screen reads `seed` outside the hero — a seed must never stand in for the page's "
        "companies, numbers or plan gate"
    )


# ── P4: Home hands the card's hero over with the tap ─────────────────────────────────

def _check_home_hands_the_seed_over(s):
    section = _block(s["section"], "struct TrendingThemesSection: View")
    assert "var onThemeTap: ((TrendingTheme, UIImage?) -> Void)? = nil" in section, (
        "the carousel's tap no longer carries the card's decoded hero"
    )
    column = _block(s["section"], "private func column(startingAt first: Int")
    assert "onThemeTap?(theme, heroImage(for: theme))" in column, (
        "the carousel does not hand the card's own decoded hero to the page — it fetches it again"
    )
    home = _block(s["home"], "struct HomeDashboardView: View")
    assert re.search(r"onThemeTap: \{ theme, hero in\s*themeDetailTarget = ThemeDetailTarget\(\s*"
                     r"slug: theme\.slug, cardMove: theme\.dayMove,\s*"
                     r"seed: ThemeDetailSeed\(theme: theme, hero: hero\)\)", home), (
        "Home's theme tap does not build the page's seed from the tapped card and its hero"
    )
    assert "ThemeDetailView(slug: target.slug, cardMove: target.cardMove, seed: target.seed)" in home, (
        "the theme cover does not pass the seed on — the page opens blank"
    )
    target = _block(s["home"], "private struct ThemeDetailTarget: Identifiable")
    assert "let seed: ThemeDetailSeed?" in target, "the theme target no longer carries the seed"


# ── P5: the skeleton is inert, one VoiceOver element ─────────────────────────────────

def _check_skeleton_is_inert_and_one_element(s):
    sk = _block(s["skeleton"], "struct ThemeDetailSkeleton: View")
    body = _block(sk, "var body: some View")
    for needed, why in ((".shimmer()", "it no longer reads as loading"),
                        (".accessibilityElement(children: .ignore)",
                         "VoiceOver walks every placeholder bar"),
                        ('.accessibilityLabel("Loading")', "VoiceOver hears nothing that says loading")):
        assert needed in body, f"the theme skeleton lost `{needed}`: {why}"
    for banned in ("Button", "onTapGesture", "ProgressView", "ThemeDetail ", "ThemeDetail(",
                   "TrendingTheme", "ThemeConstituent", "viewModel"):
        assert banned not in sk, f"the theme skeleton holds `{banned}` — it must be inert and model-free"
    for card in (".cardSurface()",):
        assert sk.count(card) >= 3, "the skeleton's cards are not card surfaces (move, performance, companies)"


# ── P6: the hero is downsampled, seeded at frame 0, full size in the background ──────

def _check_hero_is_downsampled_and_seeded(s):
    view = _view(s)
    assert "AsyncImage" not in s["view"], (
        "the theme hero is an AsyncImage again — it fetches and decodes the photo after the page's "
        "JSON, behind a gradient, instead of painting the card's bitmap at once"
    )
    init = _block(view, "init(slug: String, cardMove: ThemeDayMove? = nil, seed: ThemeDetailSeed? = nil)")
    flat = _norm(init)
    assert "_heroBitmap = State(initialValue: seededURL == nil ? nil : seed?.hero)" in flat, (
        "the card's decoded bitmap is not on screen at frame 0"
    )
    assert "_heroBitmapURL = State(initialValue: seededURL)" in flat, (
        "the seeded bitmap is not tied to its address"
    )
    assert "@State private var heroLoader = DownsampledImageLoader()" in view, (
        "the full-size hero no longer has the screen's own DownsampledImageLoader"
    )
    load = _block(view, "private func loadFullHero(_ urlString: String?) async")
    assert "await heroLoader.image(at: url, maxPixelSize: Self.heroMaxPixelSize)" in load, (
        "the full-size hero is not decoded through the loader"
    )
    m = re.search(r"static let heroMaxPixelSize: CGFloat = (\d+)\b", view)
    assert m and 1080 <= int(m.group(1)) <= 1290, (
        "the full-size hero is not decoded at the source's size (1290 px wide): too small is soft "
        "across a 3× phone, larger never helps (the decoder never upscales)"
    )
    assert re.search(r"\.task\(id: heroURL\) \{ await loadFullHero\(heroURL\) \}", view), (
        "the full-size load is not keyed on the hero's address — a live page with another picture "
        "would keep the card's"
    )
    url = _block(view, "private var heroURL: String?")
    assert "Self.loadableHeroURL(heroFace.imageUrl)" in url, "the hero's address is not the hero face's"


# ── P7: no gradient flash, no stale photo ────────────────────────────────────────────

def _check_no_flash_and_no_stale_photo(s):
    view = _view(s)
    load = _block(view, "private func loadFullHero(_ urlString: String?) async")
    guard = re.search(r"guard let full, !Task\.isCancelled else \{ return \}", load)
    assign = load.find("heroBitmap = full")
    assert guard and 0 <= guard.start() < assign, (
        "a failed (nil) or superseded full-size load overwrites what is shown — the card's photo "
        "flashes to the gradient, or an old address's photo lands"
    )
    clear_if = re.search(r"if heroBitmapURL != urlString \{\s*heroBitmap = nil\s*heroBitmapURL = nil\s*\}", load)
    assert clear_if, "the shown bitmap is dropped on something other than a NEW address — a flash"
    assert len(re.findall(r"\bheroBitmap = nil\b", view)) == 1, (
        "the hero bitmap is cleared somewhere other than an address change — the gradient flashes"
    )
    background = _block(view, "private func heroBackground(_ face: ThemeHeroFace) -> some View")
    assert re.search(r"if let heroBitmap, let (\w+) = heroBitmapURL, \1 == Self\.loadableHeroURL\(face\.imageUrl\)",
                     background), (
        "a bitmap is drawn whatever its address — the card's photo shows over a live page that "
        "sent another picture (or none)"
    )
    assert "Image(uiImage: heroBitmap)" in background


# ── P8: the subtitle decode and the seed's colour ────────────────────────────────────

def _check_subtitle_is_optional_and_reaches_the_seed(s):
    dto = _block(s["home_models"], "struct TrendingThemeDTO: nonisolated Decodable")
    assert re.search(r"\blet subtitle: String\?", dto), (
        "TrendingThemeDTO.subtitle is not Optional — an older backend (and every saved Home "
        "snapshot) has no such key, and the WHOLE dashboard decode would fail"
    )
    keys = _block(dto, "enum CodingKeys: String, CodingKey")
    assert re.search(r"\bcase subtitle\b", keys), "`subtitle` is not decoded (no CodingKeys case)"
    assert "init(from" not in dto, (
        "TrendingThemeDTO has a hand-written decoder — re-check that `subtitle` is decodeIfPresent"
    )
    model = _block(s["home_models"], "struct TrendingTheme: Identifiable")
    assert "var subtitle: String? = nil" in model, "TrendingTheme.subtitle is not an optional, defaulted field"
    mapping = _block(s["repo"], "private static func mapThemes(")
    assert "subtitle: t.subtitle," in mapping, "the repository drops the card's subtitle"
    seed_init = _block(_seed_struct(s), "init(theme: TrendingTheme, hero: UIImage?)")
    assert "self.subtitle = theme.subtitle ?? \"\"" in seed_init, "the seed does not carry the subtitle"


def _check_seed_colour_matches_the_live_hero(s):
    mapping = _block(s["repo"], "private static func mapThemes(")
    repo = re.search(r"heroAccent: Color\(themedHex: t\.accentHex, role: (\.\w+), fallback: ([\w.]+)\)", mapping)
    page = re.search(r"\baccent: Color\(themedHex: accentHex, role: (\.\w+), fallback: ([\w.]+)\)",
                     _block(s["detail_models"], "func toDisplay() -> ThemeDetail"))
    assert repo and page, "the hero colour clamps moved — re-derive this scan"
    assert repo.groups() == page.groups() == (".fill", "AppColors.primaryFill"), (
        f"the card's hero colour {repo.groups()} is not the page's {page.groups()} — the hero "
        "changes colour the moment the page lands"
    )
    seed_init = _block(_seed_struct(s), "init(theme: TrendingTheme, hero: UIImage?)")
    assert "self.accent = theme.heroAccent" in seed_init, (
        "the seed paints the tile's `.graphic` accent, not the page's `.fill` one"
    )


# ── P9: the bar's flag does not outlive the scroll view ──────────────────────────────

_RESET = re.compile(r"\.onAppear\s*\{\s*isPastTitle = false\s*\}")


def _check_error_screen_resets_the_bar_flag(s):
    content = _content(s)
    assert not re.search(r"\.onAppear\s*\{[^{}]*\bisPastTitle\b", content), (
        "the bar's flag is reset on the scroll view's own appearance — that fires again when a "
        "ticker's cover closes, and drops the bar over a page scrolled past the title"
    )
    error = _block(_view(s), "private func errorState(_ message: String) -> some View")
    assert _RESET.search(error), (
        "the error screen does not reset `isPastTitle` — after a failed first load on a scrolled "
        "skeleton, the opaque bar sits over the hero at rest once Retry brings the page back"
    )


GUARDS: dict[str, Callable[[dict[str, str]], None]] = {
    "first_load_is_the_page": _check_first_load_is_the_page_not_a_spinner,
    "hero_face_order": _check_hero_face_prefers_the_live_page,
    "seed_is_hero_only": _check_seed_is_the_hero_only,
    "home_hands_seed": _check_home_hands_the_seed_over,
    "skeleton_inert": _check_skeleton_is_inert_and_one_element,
    "hero_downsampled": _check_hero_is_downsampled_and_seeded,
    "no_flash_no_stale": _check_no_flash_and_no_stale_photo,
    "subtitle_optional": _check_subtitle_is_optional_and_reaches_the_seed,
    "seed_colour": _check_seed_colour_matches_the_live_hero,
    "error_resets_bar_flag": _check_error_screen_resets_the_bar_flag,
}


@pytest.mark.parametrize("name", sorted(GUARDS))
def test_guard_holds_on_the_real_source(name):
    GUARDS[name](_sources())


# ── Mutations: each guard must fail on the bug it names ──────────────────────────────

def _rm(token: str) -> Callable[[str], str]:
    def mutate(src: str) -> str:
        assert src.count(token) >= 1, f"mutation anchor {token!r} not in source"
        return src.replace(token, "", 1)
    return mutate


def _sub(pattern: str, repl: str, flags: int = re.S) -> Callable[[str], str]:
    def mutate(src: str) -> str:
        out, n = re.subn(pattern, repl, src, count=1, flags=flags)
        assert n == 1, f"mutation pattern {pattern!r} did not match"
        return out
    return mutate


MUTATIONS: list[tuple[str, str, str, Callable[[str], str], str]] = [
    # P1
    ("spinner-is-back", "first_load_is_the_page", "view",
     _sub(r"\} else \{\s*ThemeDetailSkeleton\(\)\s*\}", "} else {\n ProgressView().tint(AppColors.primaryBlue)\n }"),
     "ProgressView is the theme page's first-load content"),
    ("skeleton-gone", "first_load_is_the_page", "view",
     _sub(r"\} else \{\s*ThemeDetailSkeleton\(\)\s*\}", "}"),
     "the skeleton (or the hero) is missing from the first frame"),
    ("blank-branch-is-back", "first_load_is_the_page", "view",
     _sub(r"(if let error = firstLoadError \{\s*errorState\(error\)\s*\})", r"\1 else if viewModel.detail == nil { Color.clear }"),
     "blank branch"),
    ("hero-only-when-loaded", "first_load_is_the_page", "view",
     _sub(r"hero\(heroFace\)\s*if let detail = viewModel\.detail \{\s*liveSections\(detail\)",
          "if let detail = viewModel.detail {\n hero(heroFace)\n liveSections(detail)"),
     "the skeleton (or the hero) is missing from the first frame"),
    ("error-while-retrying", "first_load_is_the_page", "view",
     _sub(r"guard viewModel\.detail == nil, !viewModel\.isLoading else", "guard viewModel.detail == nil else"),
     "the error screen can stand while a load runs"),
    # P2
    ("no-seed-face", "hero_face_order", "view",
     _rm("if let seed { return ThemeHeroFace(seed: seed) }"),
     "no longer paints from the tapped card's seed"),
    ("seed-outranks-live", "hero_face_order", "view",
     _sub(r"(if let detail = viewModel\.detail \{ return ThemeHeroFace\(detail: detail\) \})(\s*)"
          r"(if let seed \{ return ThemeHeroFace\(seed: seed\) \})", r"\3\2\1"),
     "can outrank the live page's hero"),
    ("seed-not-defaulted", "hero_face_order", "view",
     _sub(r"seed: ThemeDetailSeed\? = nil\)", "seed: ThemeDetailSeed?)"),
     "not an optional, defaulted init argument"),
    # P3
    ("seed-carries-companies", "seed_is_hero_only", "detail_models",
     _sub(r"(struct ThemeDetailSeed \{)", r"\1\n    let companies: [ThemeConstituent] = []"),
     "a seed is the hero only"),
    ("seed-drives-the-list", "seed_is_hero_only", "view",
     _sub(r"if detail\.isEmpty \{\s*emptyState", "if detail.isEmpty && seed == nil {\n emptyState"),
     "reads `seed` outside the hero"),
    # P4
    ("tap-drops-the-hero", "home_hands_seed", "section",
     _sub(r"onThemeTap\?\(theme, heroImage\(for: theme\)\)", "onThemeTap?(theme, nil)"),
     "does not hand the card's own decoded hero"),
    ("cover-drops-the-seed", "home_hands_seed", "home",
     _sub(r"cardMove: target\.cardMove, seed: target\.seed\)", "cardMove: target.cardMove, seed: nil)"),
     "does not pass the seed on"),
    ("tap-builds-no-seed", "home_hands_seed", "home",
     _sub(r"seed: ThemeDetailSeed\(theme: theme, hero: hero\)\)", "seed: nil)"),
     "does not build the page's seed"),
    # P5
    ("skeleton-walks-every-bar", "skeleton_inert", "skeleton",
     _rm(".accessibilityElement(children: .ignore)"), "VoiceOver walks every placeholder bar"),
    ("skeleton-not-loading", "skeleton_inert", "skeleton",
     _sub(r'\.accessibilityLabel\("Loading"\)', '.accessibilityLabel("Theme")'),
     "VoiceOver hears nothing that says loading"),
    ("skeleton-tappable", "skeleton_inert", "skeleton",
     _sub(r"(\.shimmer\(\))", r"\1\n        .onTapGesture { }"), "it must be inert"),
    # P6
    ("asyncimage-hero", "hero_downsampled", "view",
     _sub(r"Image\(uiImage: heroBitmap\)", "AsyncImage(url: URL(string: face.imageUrl ?? \"\"))"),
     "the theme hero is an AsyncImage again"),
    ("no-frame0-bitmap", "hero_downsampled", "view",
     _sub(r"seededURL == nil \? nil : seed\?\.hero\)", "nil)"),
     "not on screen at frame 0"),
    ("card-size-full-hero", "hero_downsampled", "view",
     _sub(r"static let heroMaxPixelSize: CGFloat = \d+", "static let heroMaxPixelSize: CGFloat = 720"),
     "not decoded at the source's size"),
    ("full-hero-not-keyed", "hero_downsampled", "view",
     _sub(r"\.task\(id: heroURL\) \{", ".task {"), "not keyed on the hero's address"),
    # P7
    ("failure-overwrites", "no_flash_no_stale", "view",
     _sub(r"guard let full, !Task\.isCancelled else \{ return \}\s*heroBitmap = full",
          "heroBitmap = full"),
     "overwrites what is shown"),
    ("cancel-ignored", "no_flash_no_stale", "view",
     _sub(r"guard let full, !Task\.isCancelled else", "guard let full else"),
     "overwrites what is shown"),
    ("cleared-every-load", "no_flash_no_stale", "view",
     _sub(r"if heroBitmapURL != urlString \{", "if true {"),
     "dropped on something other than a NEW address"),
    ("drawn-whatever-address", "no_flash_no_stale", "view",
     _sub(r", let shownURL = heroBitmapURL, shownURL == Self\.loadableHeroURL\(face\.imageUrl\)", ""),
     "a bitmap is drawn whatever its address"),
    # P8
    ("subtitle-required", "subtitle_optional", "home_models",
     _sub(r"let subtitle: String\?", "let subtitle: String"),
     "the WHOLE dashboard decode would fail"),
    ("subtitle-not-decoded", "subtitle_optional", "home_models",
     _sub(r"\n\s*case subtitle\n", "\n"), "no CodingKeys case"),
    ("subtitle-dropped", "subtitle_optional", "repo",
     _rm("subtitle: t.subtitle,"), "drops the card's subtitle"),
    ("seed-graphic-colour", "seed_colour", "repo",
     _sub(r"heroAccent: Color\(themedHex: t\.accentHex, role: \.fill",
          "heroAccent: Color(themedHex: t.accentHex, role: .graphic"),
     "changes colour the moment the page lands"),
    ("seed-tile-colour", "seed_colour", "detail_models",
     _sub(r"self\.accent = theme\.heroAccent", "self.accent = theme.accent"),
     "not the page's `.fill` one"),
    # P9
    ("bar-flag-survives-the-error", "error_resets_bar_flag", "view",
     _sub(r"\n\s*\.onAppear\s*\{\s*isPastTitle = false\s*\}", ""),
     "the opaque bar sits over the hero at rest"),
    ("bar-flag-reset-on-scroll-view", "error_resets_bar_flag", "view",
     _sub(r"(\.ignoresSafeArea\(edges: \.top\))", r"\1\n            .onAppear { isPastTitle = false }"),
     "fires again when a ticker's cover closes"),
]


@pytest.mark.parametrize("label,guard,key,mutate,message", MUTATIONS, ids=[m[0] for m in MUTATIONS])
def test_every_guard_kills_its_mutation(label, guard, key, mutate, message):
    sources = _sources()
    mutated = dict(sources)
    mutated[key] = mutate(sources[key])
    assert mutated[key] != sources[key], f"mutation {label!r} changed nothing"
    # The guard must fail on THE assertion that names this bug, not trip an unrelated earlier one.
    with pytest.raises(AssertionError, match=re.escape(message)):
        GUARDS[guard](mutated)


def test_every_guard_has_a_mutation():
    """A guard with no mutation is one nobody has seen fail."""
    covered = {row[1] for row in MUTATIONS}
    assert covered == set(GUARDS), f"guards with no mutation: {sorted(set(GUARDS) - covered)}"


def test_the_comment_stripper_actually_strips():
    """The CONTROL: every guarded token, written only in comments, must vanish."""
    prose = (
        "// ProgressView().tint(AppColors.primaryBlue)\n"
        "/// AsyncImage(url: url)  ThemeDetailSkeleton()\n"
        "/* if let seed { return ThemeHeroFace(seed: seed) }\n"
        "   heroBitmap = nil */\n"
        'let url = "https://example.com"  // seed: target.seed\n'
    )
    code = _strip(prose)
    for token in ("ProgressView", "AsyncImage", "ThemeDetailSkeleton", "ThemeHeroFace", "heroBitmap",
                  "target.seed"):
        assert token not in code, f"{token!r} survived the stripper"
    assert "https://example.com" in code, "the stripper ate a URL literal"
    assert len(code.splitlines()) == len(prose.splitlines()), "the stripper must keep line structure"


def test_the_header_comments_name_what_the_scan_strips():
    """Anti-vacuity: the fix's own prose names the banned tokens, so stripping is load-bearing."""
    raw = _FILES["view"].read_text(encoding="utf-8")
    assert "AsyncImage" in raw and "spinner" in raw, "the header no longer explains the fix"
    assert "AsyncImage" not in _strip(raw)
