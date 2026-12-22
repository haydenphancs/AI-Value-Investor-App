"""Money Moves + Investor Journey content on iOS: refresh, identity and layout guards.

Comment-stripped, brace-bounded source scans (no XCTest target). Each pins a defect found by the
2026-12-19 Wiser deep check; the failure text says what the user saw.
"""

from __future__ import annotations

import json
import math
import pathlib
import re

_IOS = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_MM_STORE = _IOS / "Services/MoneyMovesContentStore.swift"
_J_STORE = _IOS / "Services/JourneyContentStore.swift"
_LEARN_VM = _IOS / "ViewModels/LearnViewModel.swift"
_LEARN_VIEW = _IOS / "Views/Screens/LearnView.swift"
_JOURNEY = _IOS / "Views/Screens/InvestorJourneyView.swift"
_MM_VIEW = _IOS / "Views/Screens/MoneyMovesDetailView.swift"
_LEVEL = _IOS / "Views/Organisms/InvestorJourneyLevelSection.swift"
_STORY = _IOS / "Views/Organisms/LessonTopicCardView.swift"
_TITLE = _IOS / "Views/Molecules/LessonTitleCard.swift"
_MM_MODELS = _IOS / "Models/MoneyMovesContentModels.swift"


def _code(path: pathlib.Path) -> str:
    """The source without comment lines or trailing comments (`://` inside a URL is kept)."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("//"):
            continue
        out.append(re.sub(r"\s//.*$", "", line))
    return "\n".join(out)


def _block(src: str, decl: str) -> str:
    """The `{ … }` body of the ONE declaration starting with `decl`."""
    assert src.count(decl) == 1, f"expected one `{decl}`, found {src.count(decl)}"
    start = src.index("{", src.index(decl) + len(decl) - (1 if decl.endswith("{") else 0))
    depth = 0
    for i in range(start, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start + 1:i]
    raise AssertionError(f"unbalanced braces after `{decl}`")


def _flat(src: str) -> str:
    return " ".join(src.split())


# ── An empty 200 must not wipe good content ──────────────────────────────────


def test_an_empty_money_moves_answer_keeps_what_is_loaded():
    body = _block(_code(_MM_STORE), "private func loadRemote() async")
    guard = body.index("guard !cards.isEmpty else {")
    stop = body.index("return", guard)
    for name in ("remoteByTitle", "remoteBySlug", "remoteCards", "remoteFeatured"):
        writes = [m.start() for m in re.finditer(rf"\b{name}\s*(?:\[[^\]]*\]\s*)?=(?!=)|\b{name}\.append", body)]
        assert len(writes) == 1 and writes[0] > stop, (
            f"loadRemote writes `{name}` before it knows the answer has articles (or merges into "
            "it): a cold backend's empty 200 wipes the weekly articles, and their cards then open "
            "generated filler text."
        )
    assert "didPrefetch = false" in body[guard:stop], "an empty answer must be retried"
    assert body.index("didPrefetch = true") > stop


def test_the_money_moves_revision_moves_only_after_a_real_swap():
    src = _code(_MM_STORE)
    assert "final class MoneyMovesContentStore: ObservableObject" in src
    assert "@Published private(set) var revision = 0" in src
    assert len(re.findall(r"\brevision\s*\+=", src)) == 1
    body = _block(src, "private func loadRemote() async")
    bump = body.index("revision += 1")
    for name in ("remoteByTitle =", "remoteBySlug =", "remoteCards =", "remoteFeatured ="):
        assert body.index(name) < bump, "a subscriber would re-read the OLD article"
    assert bump < body.index("catch"), "a failed fetch must not bump the revision"


def test_an_empty_journey_answer_keeps_what_is_loaded():
    body = _flat(_block(_code(_J_STORE), "private func loadRemote() async"))
    assert "if !loaded.isEmpty { remoteByTitle = loaded }" in body
    assert "if !uniqueCatalog.isEmpty { remoteCatalog = uniqueCatalog }" in body
    assert len(re.findall(r"\bremoteByTitle\s*=(?!=)", body)) == 1
    assert len(re.findall(r"\bremoteCatalog\s*=(?!=)", body)) == 1
    assert "if !loaded.isEmpty || !uniqueCatalog.isEmpty { revision += 1 }" in body
    assert "didPrefetch = !loaded.isEmpty" in body


def test_a_repeated_lesson_title_is_dropped_from_the_catalog():
    """Lesson rows are identified by title now; two rows with one title give duplicate ids."""
    body = _flat(_block(_code(_J_STORE), "private func loadRemote() async"))
    assert "let uniqueCatalog = ordered.filter { seenTitles.insert($0.title).inserted }" in body
    assert body.index("let ordered = catalog.sorted") < body.index("let uniqueCatalog")


def test_an_article_is_found_by_slug_and_by_a_renamed_title():
    src = _code(_MM_STORE)
    by_slug = _flat(_block(src, "func article(forSlug slug: String) -> MoneyMoveArticle?"))
    assert "guard !slug.isEmpty else { return nil }" in by_slug
    assert "remoteBySlug[slug] ?? bundledBySlug[slug]" in by_slug
    by_title = _flat(_block(src, "func article(forTitle title: String) -> MoneyMoveArticle?"))
    assert "article(forSlug: bundled.slug) ?? bundled" in by_title, (
        "a card or link holding a retired title opens the silent bundled copy again"
    )


# ── Pull to refresh ──────────────────────────────────────────────────────────


def test_pull_to_refresh_reaches_the_network():
    body = _block(_code(_LEARN_VM), "func refresh() async")
    assert "Task.sleep" not in body, "a spinner with no request behind it"
    assert body.count(".forceRefresh()") == 2 and "prefetch()" not in body, (
        "the stores latch after one load, so `prefetch()` sends nothing: a new Friday piece stays "
        "invisible until the app is relaunched"
    )
    for store in ("MoneyMovesContentStore.shared", "JourneyContentStore.shared",
                  "JourneyProgressStore.shared.hydrate()",
                  "MoneyMovesProgressStore.shared.hydrate()", "BookProgressStore.shared.hydrate()",
                  "BookmarkStore.shared.hydrate()"):
        assert store in body
    assert body.index("_ = await (") < body.index("loadMockData()"), "rows rebuilt from the OLD content"


def test_the_wiser_tab_loads_book_progress_like_the_others():
    """Cores finished on another phone reached the Books progress card only through the sign-in
    fan-out: opening the tab, pulling down or switching account never asked (2026-12-21)."""
    view = _code(_LEARN_VIEW)
    for decl in (".task(id: isActiveTab)", ".reloadOnIdentityChange {"):
        body = _block(view, decl)
        assert "guard isActive" in body, decl
        hydrated = body[body.index("guard isActive"):]
        assert hydrated.index("MoneyMovesProgressStore.shared.hydrate()") < hydrated.index(
            "BookProgressStore.shared.hydrate()") < hydrated.index("bookmarks.hydrate()"), decl


# ── One catalog for both journey surfaces ────────────────────────────────────


def test_the_learn_card_reads_the_shared_catalog_and_follows_it():
    src = _code(_LEARN_VM)
    rebuild = _block(src, "private func rebuildJourney()")
    assert "JourneyContentStore.shared.catalogLevels()" in rebuild
    assert "sampleData" not in rebuild, (
        "the Learn card counts the compiled lessons again: a retitled lesson leaves it stuck"
    )
    init = _flat(_block(src, "init() {"))
    assert re.search(r"JourneyContentStore\.shared\.\$revision \.dropFirst\(\) "
                     r"\.receive\(on: RunLoop\.main\) \.sink \{ \[weak self\] _ in self\?\.rebuildJourney\(\) \}", init)
    assert "prefetch" not in init, "a network fetch at cold launch for a hidden tab"
    assert "$revision" not in init.replace("JourneyContentStore.shared.$revision", ""), (
        "LearnViewModel.init must not touch MoneyMovesContentStore: it decodes its bundle"
    )


def test_the_shared_catalog_prefers_the_server_and_keeps_the_declared_order():
    body = _flat(_block(_code(_J_STORE), "func catalogLevels() -> [LevelProgress]"))
    assert "guard !remote.isEmpty else { return InvestorJourneyData.sampleData.levels }" in body
    assert "JourneyLevel.allCases.compactMap" in body
    assert "lessons.isEmpty ? nil : LevelProgress(" in body


def test_the_journey_catalog_is_fetched_only_for_an_active_tab():
    view = _code(_LEARN_VIEW)
    task = _block(view, ".task(id: isActiveTab)")
    assert task.index("guard isActiveTab else { return }") < task.index("viewModel.prefetchJourney()")
    assert view.count("viewModel.prefetchJourney()") == 2
    identity = _block(view, ".reloadOnIdentityChange")
    assert identity.index("guard isActive else { return }") < identity.index("viewModel.prefetchJourney()")


# ── Stable identity in the Journey screen ────────────────────────────────────


def test_journey_sections_and_rows_use_stable_ids():
    src = _code(_JOURNEY)
    ids = re.findall(r"\.id\((\w+)\)|\.id\((\w+)\.(\w+)\)", src)
    props = sorted((b, c) for _, b, c in ids)
    assert props == [("analysisLevel", "level"), ("foundationLevel", "level"),
                     ("masteryLevel", "level"), ("strategiesLevel", "level")], (
        f"a section keyed on LevelProgress.id (a new UUID per rebuild) is recreated: {props}"
    )
    assert "ForEach(levelProgress.lessons, id: \\.title)" in _code(_LEVEL)


def test_resume_lessons_reads_its_target_after_the_delay():
    src = _code(_JOURNEY)
    later = _block(src, "DispatchQueue.main.asyncAfter(deadline: .now() + 0.3)")
    assert later.index("nextLessonLevel") < later.index("proxy.scrollTo(nextLevel, anchor: .top)")
    target = _flat(_block(src, "private var nextLessonLevel: JourneyLevel?"))
    assert target == "viewModel.levels.first { $0.firstIncompleteLessonId != nil }?.level"
    assert "nextLessonLevelId" not in src


# ── Ask Cay AI from a lesson ─────────────────────────────────────────────────


def test_a_lesson_closes_only_after_its_chat_is_seeded():
    src = _code(_JOURNEY)
    body = _block(src, "private func openChatFromLesson(seed: () -> Bool)")
    assert "resetConversation" not in body, (
        "an answer still being written is thrown away: the server saves a turn only at its end")
    seed = body.index("if !seed()")
    assert "return" not in body, "a refused question waits in the chat's input; the chat still opens"
    close = body.index("viewModel.dismissLessonStory()")
    show = body.index("showChat = true")
    assert seed < close < show, (
        "the lesson closes before the chat took the question: with an earlier answer still "
        "running, nothing opens"
    )
    for decl in ("private func handleAskAboutLesson(_ lesson: Lesson)",
                 "private func handleCTANavigation(_ destination: LessonCTADestination, lessonTitle: String?)"):
        handler = _block(src, decl)
        assert "openChatFromLesson {" in handler
        assert "dismissLessonStory" not in handler and "showChat" not in handler
    cta = _block(_block(src, "}) {\n            if let lesson = viewModel.selectedLesson"),
                 "onCTATapped: { destination in")
    assert "dismissLessonStory" not in cta


# ── An open lesson keeps its cards ───────────────────────────────────────────


def test_an_open_lesson_freezes_its_cards_and_never_subscripts_past_them():
    src = _code(_STORY)
    assert "@State private var storyContent: LessonStoryContent" in src
    assert "_storyContent = State(initialValue: storyContent)" in src
    assert not re.search(r"\blet storyContent\b", src)
    subscripts = re.findall(r"\.cards\[(.*?)\]\n", src)
    assert subscripts == ["min(currentIndex, storyContent.totalCards - 1)"], (
        f"a lesson shortened on the server crashes the open one: {subscripts}"
    )


# ── Sample cards only when nothing decoded ───────────────────────────────────


def test_sample_cards_never_join_the_authored_ones():
    for path, decl in ((_LEARN_VM, "private func loadMoneyMoves()"),
                       (_MM_VIEW, "private func loadSampleData()")):
        body = _flat(_block(_code(path), decl))
        assert "authored.isEmpty ? MoneyMove.sampleData : authored" in body, path.name
        assert body.count("sampleData") == 1, (
            f"{path.name}: merging the samples brings a renamed article's old card back"
        )


def test_the_money_moves_screens_resolve_by_slug_and_follow_a_reload():
    tap = _block(_code(_LEARN_VIEW), "private func handleMoneyMoveTap(_ moneyMove: MoneyMove)")
    assert tap.index("article(forSlug: moneyMove.slug)") < tap.index("article(forTitle: moneyMove.title)")
    view = _code(_MM_VIEW)
    assert "@ObservedObject private var contentStore = MoneyMovesContentStore.shared" in view
    assert "loadSampleData()" in _block(view, ".onChange(of: contentStore.revision)"), (
        "after an upgrade the hero still opens the copy whose narration was withheld"
    )


# ── Title card on a small phone ──────────────────────────────────────────────


def _card_heights() -> list[float | None]:
    body = _block(_block(_code(_TITLE), "struct LessonTitleCard: View"), "ViewThatFits(in: .vertical)")
    found = re.findall(r"card\(imageHeight: (\w+)", body)
    return [None if h == "nil" else float(h) for h in found]


def test_the_title_card_gives_up_artwork_before_text():
    card = _block(_code(_TITLE), "struct LessonTitleCard: View")
    heights = _card_heights()
    images = [h for h in heights if h is not None]
    assert images[0] == 180 and images == sorted(images, reverse=True) and len(set(images)) == len(images)
    assert heights[len(images):] == [None, None, None], "the last resorts drop the artwork"
    assert card.count(".fixedSize(horizontal: false, vertical: keepsFullText)") == 2
    assert card.count("keepsFullText: false") == 1
    assert "keepsFullText: Bool = true" in card


def test_every_bundled_lesson_keeps_its_art_on_the_smallest_phone():
    """375x667: the card gets 396pt once the orb is laid out at its own size. A coarse model
    (average glyph widths, erring wide) of the layout, over the 27 shipped title cards."""
    lessons = json.loads((_IOS / "Resources/Journey/journey_lessons.json").read_text())["lessons"]
    available = 336 + 60
    smallest = min(h for h in _card_heights() if h is not None)

    def lines(text: str, width: float, glyph: float) -> int:
        rows, used = 1, 0.0
        for word in text.replace("**", "").split():
            need = len(word) * glyph
            if used and used + glyph * 0.6 + need > width:
                rows, used = rows + 1, need
            else:
                used += need + (glyph * 0.6 if used else 0)
        return rows

    for lesson in lessons:
        card = lesson["cards"][0]
        title = lines(card["headline"], 375 - 40, 17.0)
        text = lines(card["text"], 375 - 48, 9.9)
        height = 40 + 20 + smallest + 20 + title * 42 + 20 + text * 30 + 20 + 8
        assert math.isfinite(height) and height <= available, (
            f"{lesson['title']}: {height:.0f}pt of {available}pt — its art would be dropped"
        )


def test_the_orb_is_laid_out_at_its_own_size():
    body = _flat(_block(_code(_STORY), "private var bottomControlsView: some View"))
    assert ("AIVoiceOrb(isAnimating: voiceManager.isPlaying && !voiceManager.isBuffering, size: Self.orbSize) "
            ".frame(width: Self.orbSize, height: Self.orbSize)") in body, (
        "the orb's 1.6x glow takes 60pt of layout again — the title card's sentence is cut"
    )
    assert ".clipped()" not in body, "the glow is meant to draw outside that frame"


# ── flexibleInt ──────────────────────────────────────────────────────────────


def test_flexible_int_converts_only_through_the_bounded_helpers():
    src = _code(_MM_MODELS)
    flexible = _block(src, "func flexibleInt(forKey key: Key) -> Int?")
    assert re.findall(r"\bInt\(([^)]*)\)", flexible) == ["s"], (
        "flexibleInt converts a Double itself: `\"readTimeMinutes\": 1e30` crashes every open of "
        "the Wiser tab"
    )
    returns = re.findall(r"return ([^\n}]+)", flexible)
    assert [r.strip() for r in returns] == [
        "_boundedInt(i)", "_boundedInt(d)", "_boundedInt(i)", "_boundedInt(d)", "nil"]
    from_double = _block(src, "private func _boundedInt(_ d: Double) -> Int?")
    assert from_double.index("d.isFinite, d.magnitude <= Double(_maxFlexibleInt)") < from_double.index("Int(d.rounded())")
    from_int = _block(src, "private func _boundedInt(_ i: Int) -> Int?")
    assert "(-_maxFlexibleInt ... _maxFlexibleInt).contains(i) ? i : nil" in from_int
    limit = int(re.search(r"let _maxFlexibleInt = ([\d_]+)", src).group(1).replace("_", ""))
    assert 10_000_000 <= limit and limit * 60 < 2 ** 63, "a caller's `minutes * 60` would overflow"
