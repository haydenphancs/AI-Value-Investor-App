"""The Emerging Frontiers carousel: a plain strip with a start and an end.

Owner, 2026-12-20: "for horizontal scrolling, i don't want to scroll forever" — this replaces
his 2026-09-23 endless loop, and the arithmetic and silent jumps behind it are gone.

Pinned by comment-stripped, brace-bounded scans: the traps that froze Home before
(`.scrollPosition`, lazy stacks, GeometryReader) and the loop's machinery stay out, every theme
is drawn once, and the hero loader fetches and decodes each image ONCE, display-sized, with a
failure never cached. `ImageDownsampler` is EXECUTED with `xcrun swift -` (no XCTest target).
Every scan was mutation-tested by hand (`.claude/rules/testing.md` §3).
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
IOS = BACKEND.parent / "frontend/ios/ios"
DOWNSAMPLER = IOS / "Core/Utilities/ImageDownsampler.swift"
LOADER = IOS / "Core/Services/DownsampledImageLoader.swift"
SECTION = IOS / "Views/Organisms/TrendingThemesSection.swift"
TILE = IOS / "Views/Molecules/TrendingThemeTile.swift"


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    out = []
    for line in src.splitlines():
        if line.lstrip().startswith("//"):
            continue
        m = re.search(r"\s//", line)
        if m and line[: m.start()].count('"') % 2 == 0:
            line = line[: m.start()]
        out.append(line)
    return "\n".join(out)


def _code(path: Path) -> str:
    assert path.exists(), f"{path} is missing — every assertion below would be vacuous"
    return _strip_comments(path.read_text())


def _block_after(src: str, anchor: str) -> str:
    at = src.find(anchor)
    assert at >= 0, f"`{anchor}` not found — this scan has drifted"
    open_at = src.index("{", at)
    depth = 0
    for i in range(open_at, len(src)):
        if src[i] == "{":
            depth += 1
        elif src[i] == "}":
            depth -= 1
            if depth == 0:
                return src[open_at : i + 1]
    pytest.fail(f"unbalanced braces after `{anchor}`")


# ── A. The downsampler, executed ───────────────────────────────────────────────────────

HARNESS = r"""
import Foundation
import ImageIO
import UniformTypeIdentifiers

var failures = 0
func check<T: Equatable>(_ name: String, _ got: T, _ expect: T) {
    if got == expect { print("ok|\(name)") }
    else { failures += 1; print("FAIL|\(name)|got=\(got)|expect=\(expect)") }
}
// ImageDownsampler: display-sized, orientation kept, never upscaled, junk rejected.
func encoded(_ w: Int, _ h: Int, _ type: UTType) -> Data {
    let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0,
                        space: CGColorSpaceCreateDeviceRGB(),
                        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    ctx.setFillColor(CGColor(red: 0.2, green: 0.4, blue: 0.8, alpha: 1))
    ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))
    let out = NSMutableData()
    let dest = CGImageDestinationCreateWithData(out, type.identifier as CFString, 1, nil)!
    CGImageDestinationAddImage(dest, ctx.makeImage()!, nil)
    CGImageDestinationFinalize(dest)
    return out as Data
}
let hero = encoded(1290, 1080, .jpeg)
let small = ImageDownsampler.downsample(hero, maxPixelSize: 720)
check("ds_width", small?.width, 720)
check("ds_height_keeps_aspect", (602...604).contains(small?.height ?? 0), true)
let portrait = ImageDownsampler.downsample(encoded(1080, 1290, .png), maxPixelSize: 720)
check("ds_portrait_long_side", portrait?.height, 720)
check("ds_never_upscales", ImageDownsampler.downsample(hero, maxPixelSize: 5000)?.width, 1290)
check("ds_empty", ImageDownsampler.downsample(Data(), maxPixelSize: 720) == nil, true)
check("ds_garbage", ImageDownsampler.downsample(Data("<html>404</html>".utf8), maxPixelSize: 720) == nil, true)
check("ds_nan_size", ImageDownsampler.downsample(hero, maxPixelSize: .nan) == nil, true)
check("ds_subpixel_size", ImageDownsampler.downsample(hero, maxPixelSize: 0.5) == nil, true)
check("ds_infinite_size", ImageDownsampler.downsample(hero, maxPixelSize: .infinity) == nil, true)

print("DONE|\(failures)")
"""


@pytest.fixture(scope="module")
def swift_output() -> str:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable — Swift cannot be executed on this host")
    source = DOWNSAMPLER.read_text() + "\n" + HARNESS
    try:
        proc = subprocess.run(["xcrun", "swift", "-"], input=source,
                              text=True, capture_output=True, timeout=240)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    if "DONE|" not in proc.stdout:
        pytest.fail("the Swift harness did not complete — a helper probably stopped compiling "
                    f"standalone (a SwiftUI/UIKit import?)\nstdout:\n{proc.stdout[-3000:]}\n"
                    f"stderr:\n{proc.stderr[-3000:]}")
    return proc.stdout


def test_every_downsample_case(swift_output: str):
    failures = [l for l in swift_output.splitlines() if l.startswith("FAIL|")]
    assert not failures, "\n  ".join(failures)


def test_the_harness_actually_asserted_something(swift_output: str):
    oks = {l.split("|", 1)[1] for l in swift_output.splitlines() if l.startswith("ok|")}
    assert len(oks) >= 9, f"only {len(oks)} checks ran"
    for required in ("ds_width", "ds_never_upscales", "ds_garbage", "ds_nan_size"):
        assert required in oks, required


def test_the_downsampler_is_standalone():
    raw = DOWNSAMPLER.read_text()
    code = _strip_comments(raw)
    assert "import SwiftUI" not in code and "import UIKit" not in code
    assert re.search(r"\bnonisolated enum \w+", code), "helper must be a nonisolated enum"
    assert "xcrun swift" in raw, "the header no longer explains why the file is UI-free (anti-vacuity)"


# ── B. The section ────────────────────────────────────────────────────────────────────

def _section() -> str:
    return _block_after(_code(SECTION), "struct TrendingThemesSection: View")


def test_the_strip_ends():
    """Each theme once, in order, from a start to an end."""
    section = _section()
    assert "ForEach(Array(stride(from: 0, to: themes.count, by: 2)), id: \\.self)" in section
    column = _block_after(_code(SECTION), "private func column(startingAt first: Int")
    assert "ForEach(first..<min(first + 2, themes.count), id: \\.self)" in column
    assert "ForEach(themes)" not in section, (
        "TrendingTheme.id is a fresh UUID every Home refresh: every tile would be rebuilt")
    for path in IOS.rglob("*.swift"):
        assert "ThemeCarouselLoop" not in _strip_comments(path.read_text()), path


def test_no_banned_scroll_or_layout_machinery():
    section = _section()
    for banned in (".scrollPosition(", "ScrollPosition(", "ScrollViewReader", "scrollTo(",
                   "onScrollPhaseChange", "onScrollGeometryChange",
                   "LazyHStack", "LazyVStack", "LazyHGrid",
                   "LazyVGrid", "GeometryReader", "TimelineView", "repeatForever", "withAnimation",
                   "AsyncImage", "Timer"):
        assert banned not in section, (
            f"`{banned}` is in TrendingThemesSection. .scrollPosition writes state during layout "
            "(froze Home); lazy stacks re-walk on resize (froze Home); GeometryReader stops "
            "updating when culled; a programmatic scroll is how the strip looped; and an "
            "AsyncImage per tile decodes a full-size hero.")


def test_paging_and_bleed_are_kept():
    section = _section()
    for needed in ("ScrollView(.horizontal", ".scrollTargetLayout()",
                   ".scrollTargetBehavior(.viewAligned)",
                   ".contentMargins(.horizontal, AppSpacing.lg, for: .scrollContent)",
                   ".containerRelativeFrame(.horizontal)"):
        assert needed in section, needed


# ── C. Shared hero images ─────────────────────────────────────────────────────────────

def test_every_hero_is_decoded_once_and_display_sized():
    code = _code(SECTION)
    column = _block_after(code, "private func column(startingAt first: Int")
    assert "hero: .shared(heroImage(for: theme))" in column
    load = _block_after(code, "private func loadHeroes() async")
    assert "DownsampledImageLoader.shared.image(at: url, maxPixelSize: maxPixelSize)" in load
    assert "heroes[$0.absoluteString] == nil" in load, "already-loaded heroes must not refetch"
    assert ".task(id: heroKey)" in code
    # A failed hero retries on the next Home refresh (the per-refresh theme id joins the key
    # only while an image is missing); a complete set keeps a stable key.
    key = _block_after(code, "private var heroKey: String")
    assert "let complete = urls.allSatisfy { heroes[$0.absoluteString] != nil }" in key
    assert 'return complete ? base : base + "#" + (themes.first.map { $0.id.uuidString } ?? "")' in key


def test_heroes_are_published_in_batches_not_per_arrival():
    """Sentry CAYDEX-APPLE-IOS-T (1.04 (17), a 2-2.8 s non-fully-blocked hang at cold launch):
    `loadHeroes` wrote `heroes[key]` once per arrival, and every write re-renders the whole
    strip — 8 heroes, 8 full passes. Arrivals are now batched: published on a short
    tick and once when the last load ends, so a slow or failed hero holds the others back by
    at most one tick."""
    code = _code(SECTION)
    load = _block_after(code, "private func loadHeroes() async")
    assert not re.search(r"\bheroes\s*\[[^\]]*\]\s*=(?!=)", load), (
        "loadHeroes writes `heroes[key]` per arrival again — one full carousel pass per image")
    assert not re.search(r"\bheroes\s*=(?!=)", load) and "heroes.merge" not in load, (
        "loadHeroes writes `heroes` directly instead of through publishHeroes")

    publish = _block_after(code, "private func publishHeroes(_ arrived: inout [String: UIImage])")
    assert "guard !arrived.isEmpty else { return }" in publish, (
        "an empty tick would still write `heroes` and re-render the strip")
    assert "heroes.merge(arrived)" in publish and "arrived.removeAll()" in publish

    loop_at = load.find("for await event in group")
    loop = _block_after(load, "for await event in group")
    after_loop = load[loop_at + load[loop_at:].find(loop) + len(loop):]
    assert "publishHeroes(&arrived)" in loop, (
        "nothing is published until EVERY load ends — one slow hero would hold back the rest")
    assert "publishHeroes(&arrived)" in after_loop, (
        "the last batch is never published after the loop")
    # Inside the loop, ONLY the tick publishes. A `publishHeroes` in the load branch is the
    # per-arrival write again, merely routed through the helper (found by mutation, review
    # 2026-12-03: every other assertion here stayed green with it).
    arrival = _block_after(loop, "if let loaded = event")
    assert "publishHeroes" not in arrival, (
        "a load's arrival publishes `heroes` itself — one full carousel pass per image again")
    assert loop.count("publishHeroes(") == 1, (
        "the loop publishes from more than the tick branch")
    cancel, stop = loop.find("group.cancelAll()"), loop.find("break")
    assert "if outstanding == 0" in loop and 0 <= cancel < stop, (
        "the group no longer cancels its pending tick when the last load ends — the final "
        "batch would wait out the tick")
    rearm = "group.addTask { await Self.flushTick(after: flushInterval) }"
    assert load.count(rearm) == 2, "the flush tick is not armed once and re-armed on each tick"
    assert 0 <= loop.find("if !Task.isCancelled") < loop.find(rearm), (
        "a cancelled load re-arms a tick that returns at once — a busy loop")

    tick = _block_after(code, "nonisolated private static func flushTick(after interval: Duration)")
    assert "Task.sleep(for: interval)" in tick and "return nil" in tick
    interval = re.search(r"heroFlushInterval: Duration = \.milliseconds\((\d+)\)", code)
    assert interval and 0 < int(interval.group(1)) <= 150, (
        "the coalescing window is gone or longer than 150 ms — arrived heroes would wait visibly")


def test_the_tile_draws_a_shared_hero_without_its_own_loader():
    tile = _code(TILE)
    image = _block_after(tile, "@ViewBuilder private var themeImage: some View")
    shared = image[: image.find("} else if let s = theme.imageUrl")]
    assert "if case .shared(let image) = hero" in shared
    assert "Image(uiImage: image)" in shared and "accentFallback" in shared
    assert "AsyncImage" not in shared, "a shared hero must not start its own fetch"
    assert "case remote" in tile and "case shared(UIImage?)" in tile
    assert "var hero: ThemeHeroSource = .remote" in tile


def test_the_loader_dedups_decodes_off_actor_and_never_caches_a_failure():
    loader = _block_after(_code(LOADER), "actor DownsampledImageLoader")
    fetch = _block_after(loader, "func image(at url: URL, maxPixelSize: CGFloat) async -> UIImage?")
    assert "if let running = inflight[key]" in fetch, "concurrent loads must share one request"
    assert "Task.detached" in fetch, "the decode must not serialise behind the actor"
    assert "ImageDownsampler.downsample(data, maxPixelSize: maxPixelSize)" in fetch
    cache_write = fetch[fetch.find("inflight[key] = nil"):]
    assert "if let result {" in cache_write and "cache[key] = result" in cache_write, (
        "a failed load must not be cached — the next load has to retry")
    assert "try?" not in loader, "a swallowed error leaves no trace of why a hero is missing"
    assert fetch.count("Self.log.") >= 3, "every failure path must log"


def test_comment_stripping_is_real():
    raw = SECTION.read_text()
    assert "scrollPosition" in raw, "the header no longer explains the .scrollPosition ban"
    assert "scrollPosition" not in _strip_comments(raw)


# ── E. Theme detail fixes from the 2026-09-23 review ─────────────────────────────────

DETAIL_MODELS = IOS / "Models/ThemeDetailModels.swift"
DETAIL_VIEW = IOS / "Views/Screens/ThemeDetailView.swift"
CHANGES_CARD = IOS / "Views/Molecules/ThemeChangesCard.swift"
COMPANY_ROW = IOS / "Views/Molecules/ThemeCompanyRow.swift"


def _swift_func(src: str, anchor: str) -> str:
    """The whole `static func …` declaration, signature and braces included."""
    at = src.find(anchor)
    assert at >= 0, f"`{anchor}` not found — this scan has drifted"
    body = _block_after(src[at:], anchor)
    return src[at: at + src[at:].find(body)] + body


def test_the_sign_colour_follows_the_printed_number():
    """-0.0004 prints "+0.0%": colouring it by the raw value put a plus sign in red.
    `readsNonNegative` and `fractionPercent` are executed together here."""
    code = _code(DETAIL_MODELS)
    assert "themeIsPositive: ThemeDetailFormat.readsNonNegative(p.theme)" in code
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable")
    funcs = (_swift_func(code, "static func fractionPercent(_ value: Double?)") + "\n"
             + _swift_func(code, "static func readsNonNegative(_ value: Double?)"))
    harness = ("import Foundation\nenum F {\n" + funcs + "\n}\nvar bad = 0\n"
               "for v in [-0.0004, -0.00049, -0.0005, -0.0001, 0.0, 0.0004, -0.0421, 0.0421, "
               "-1e-12, .nan, .infinity] {\n"
               "  let text = F.fractionPercent(v)\n"
               "  let positive = F.readsNonNegative(v)\n"
               "  if text != \"—\" && (text.hasPrefix(\"+\") != positive) { bad += 1; print(\"BAD|\\(v)|\\(text)|\\(positive)\") }\n"
               "}\nprint(\"DONE|\\(bad)|\\(F.fractionPercent(-0.0004))|\\(F.readsNonNegative(-0.0004))\")\n")
    proc = subprocess.run(["xcrun", "swift", "-"], input=harness, text=True,
                          capture_output=True, timeout=240)
    assert "DONE|0|+0.0%|true" in proc.stdout, proc.stdout + proc.stderr[-1500:]


def test_the_performance_chart_uses_the_graphic_accent():
    models, view = _code(DETAIL_MODELS), _code(DETAIL_VIEW)
    assert "chartAccent: Color(themedHex: accentHex, role: .graphic, fallback: AppColors.primaryGraphic)" in models
    assert "ThemePerformanceCard(performance: performance, accent: detail.chartAccent," in view


def test_change_and_new_badges_keep_text_contrast():
    """11pt text on its own tint: 0.14 measured 4.25:1 in light mode, 0.08 is 4.63:1."""
    card, row = _code(CHANGES_CARD), _code(COMPANY_ROW)
    assert ".background(Capsule().fill(tint(change.kind).opacity(0.08)))" in card
    assert ".background(Capsule().fill(AppColors.primaryBlue.opacity(0.08)))" in row
    assert "opacity(0.14)" not in card and "opacity(0.14)" not in row


def test_no_changes_copy_claims_only_what_the_rules_guarantee():
    card = _code(CHANGES_CARD)
    assert "closely tied" not in card
    assert "Reviewed — no changes this month." in card


def test_the_loader_rejects_an_unusable_size_before_converting_it():
    loader = _code(LOADER)
    fn = _block_after(loader, "func image(at url: URL, maxPixelSize: CGFloat) async -> UIImage?")
    guard_at = fn.find("guard maxPixelSize.isFinite, maxPixelSize >= 1 else")
    assert 0 <= guard_at < fn.find("Int(maxPixelSize"), "Int(CGFloat.nan) traps"
