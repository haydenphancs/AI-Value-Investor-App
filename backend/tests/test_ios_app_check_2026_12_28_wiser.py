"""The Wiser points of the whole-app check (2026-12-27), app half.

W1  A book page keeps a bar with Back, save and share once its cover has scrolled away. The bar's
    offset came through a GeometryReader and a PreferenceKey, and on this page it stopped arriving.
W2  A swipe from the left edge closes the twelve screens that hide the system's bar and had no swipe,
    and the row under the finger does not open as well.
W3  Wiser's search finds Wiser's own lessons, Money Moves, books and cores, on the phone, above the
    companies: by their titles, by what a lesson says and by the headings of an article. Every other
    door to the search stays company-only. A narration started from a result plays on when its page
    closes.
W4  A locked book's button says "Listen with Pro", like an article's, but not before the plan has been
    read. Its lock is centered.

Source scans, because there is no XCTest target: comments are blanked by a scanner that knows strings,
declarations are bounded by their braces, and each guard has a mutation behind it (in memory only: other
sessions read these files). The matching rule runs for real in
`test_ios_app_check_2026_12_28_wiser_search_rules.py`; here its text is held.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_VIEWS = _IOS / "Views"
_PATHS = {
    "swipe": _VIEWS / "Modifiers/BackSwipe.swift",
    "book": _VIEWS / "Screens/BookDetailView.swift",
    "reader": _VIEWS / "Screens/BookCoreDetailView.swift",
    "library": _VIEWS / "Screens/BookLibraryView.swift",
    "journey": _VIEWS / "Screens/InvestorJourneyView.swift",
    "moves": _VIEWS / "Screens/MoneyMovesDetailView.swift",
    "article": _VIEWS / "Screens/MoneyMoveArticleDetailView.swift",
    "theme": _VIEWS / "Screens/ThemeDetailView.swift",
    "trillion": _VIEWS / "Screens/TrillionClubDetailView.swift",
    "signal": _VIEWS / "Screens/SignalTickerDetailView.swift",
    "whale": _VIEWS / "Screens/WhaleProfileView.swift",
    "trades": _VIEWS / "Screens/TradeGroupDetailView.swift",
    "report": _VIEWS / "Screens/TickerReportView.swift",
    "learn": _VIEWS / "Screens/LearnView.swift",
    "search": _VIEWS / "Screens/SearchView.swift",
    "companies": _VIEWS / "Organisms/SearchResultsSection.swift",
    "section": _VIEWS / "Organisms/SearchLearnSection.swift",
    "row": _VIEWS / "Molecules/SearchLearnRow.swift",
    "play": _VIEWS / "Atoms/PlayAudioButton.swift",
    "model": _IOS / "ViewModels/SearchViewModel.swift",
    "path": _IOS / "ViewModels/InvestorPathViewModel.swift",
    "index": _IOS / "Services/LearnSearchIndex.swift",
    "content": _IOS / "Services/LearnSearchContent.swift",
    "entitlement": _IOS / "Core/Services/LearnAudioEntitlement.swift",
    "cards": _IOS / "Services/JourneyContentStore.swift",
    "articles": _IOS / "Models/MoneyMovesContentModels.swift",
    "kinds": _IOS / "Models/LearnModels.swift",
    "badge": _IOS / "Models/InvestorPathModels.swift",
}
_Sources = dict[str, str]


def _sources() -> _Sources:
    for path in _PATHS.values():
        assert path.is_file(), f"{path} moved: update this guard, do not delete it"
    return {key: path.read_text(encoding="utf-8") for key, path in _PATHS.items()}


# ── A scanner that knows strings from code ───────────────────────────────────


def _scan(src: str) -> tuple[str, str]:
    """(text, mask), both as long as `src`: comments blanked in both, strings blanked in the mask too.
    So a brace, a `//` or a word inside a string is never read as code."""
    text, mask = list(src), list(src)

    def blank(start: int, end: int, *targets: list[str]) -> None:
        for k in range(start, end):
            if src[k] != "\n":
                for target in targets:
                    target[k] = " "

    def end_of_string(i: int) -> int:
        quote = '"""' if src.startswith('"""', i) else '"'
        i += len(quote)
        while not src.startswith(quote, i):
            assert i < len(src) and (len(quote) == 3 or src[i] != "\n"), "a string that never ends"
            if src.startswith("\\(", i):   # an interpolation holds code, and more strings
                depth, i = 1, i + 2
                while depth:
                    if src[i] == '"':
                        i = end_of_string(i)
                        continue
                    depth += (src[i] == "(") - (src[i] == ")")
                    i += 1
            else:
                i += 2 if src[i] == "\\" else 1
        return i + len(quote)

    i = 0
    while i < len(src):
        if src.startswith("//", i):
            end = src.find("\n", i)
            end = len(src) if end < 0 else end
            blank(i, end, text, mask)
        elif src.startswith("/*", i):
            end = src.index("*/", i) + 2
            blank(i, end, text, mask)
        elif src[i] == '"':
            end = end_of_string(i)
            blank(i + 1, end - 1, mask)
        else:
            end = i + 1
        i = end
    return "".join(text), "".join(mask)


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


@dataclass(frozen=True)
class _Swift:
    text: str
    mask: str

    def _span(self, header: str) -> tuple[int, int]:
        assert self.text.count(header) == 1, (
            f"`{header}` occurs {self.text.count(header)}x: re-derive this scan")
        start = self.mask.index("{", self.text.index(header) + len(header) - header.endswith("{"))
        depth = 0
        for i in range(start, len(self.mask)):
            depth += (self.mask[i] == "{") - (self.mask[i] == "}")
            if depth == 0:
                return start, i + 1
        raise AssertionError(f"unbalanced braces after `{header}`")

    def block(self, header: str) -> "_Swift":
        """The braces that follow the ONE occurrence of `header`."""
        start, end = self._span(header)
        return _Swift(self.text[start:end], self.mask[start:end])

    def after(self, header: str) -> str:
        """What follows those braces, on one line: the modifiers on that view."""
        return _flat(self.text[self._span(header)[1]:])

    def depth(self, part: str) -> int:
        """How many braces are open where `part` first stands."""
        before = self.mask[:self.text.index(part)]
        return before.count("{") - before.count("}")

    @property
    def flat(self) -> str:
        return _flat(self.text)


def _swift(src: str) -> _Swift:
    """The shipped code: no comments, no previews."""
    text, mask = _scan(src.split("\n#Preview")[0])
    return _Swift(text, mask)


def _in_order(flat: str, *parts: str) -> None:
    at = -1
    for part in parts:
        found = flat.find(part, at + 1)
        assert found >= 0, f"missing, or out of order: `{part}`"
        at = found


def _one(flat: str, part: str, why: str) -> None:
    assert flat.count(part) == 1, f"{why} (`{part}` occurs {flat.count(part)}x)"


def test_the_scanner_knows_a_string_from_code():
    code = _swift('func f() { // } not here\n    let a = "https://x.y { \\(g("}") + "\\"") /* no */"\n'
                  '    /* } */ let b = """\n    } "quoted"\n    """\n}.after(1)\n#Preview { f() }\n')
    body = code.block("func f()")
    assert "https://x.y" in body.text and "not here" not in body.text and "https" not in body.mask
    assert body.mask.endswith("}") and code.after("func f()") == ".after(1)"
    assert code.depth("let b") == 1 and code.depth(".after") == 0


# ── W1. The bar stays ────────────────────────────────────────────────────────

_NO_PREFERENCE = "a scroll offset through a PreferenceKey stops arriving in these pages"


def _w1_the_book_page_reads_the_scroll_view(src: _Sources) -> None:
    page = _swift(src["book"])
    assert "PreferenceKey" not in page.mask and "coordinateSpace(" not in page.mask, _NO_PREFERENCE
    body = page.block("struct BookDetailView: View").block("var body: some View")
    # Straight on the scroll view: on the stack around it there is no scroll geometry to read.
    assert body.after("ScrollView(showsIndicators: false)").startswith(
        ".onScrollGeometryChange(for: CGFloat.self) { geometry in Self.headerOffset(geometry) } "
        "action: { _, offset in scrollOffset = offset }"), "the page no longer learns how far it is scrolled"

    offset = page.block("private static func headerOffset(_ geometry: ScrollGeometry) -> CGFloat")
    assert offset.flat == ("{ let scrolled = geometry.contentOffset.y + geometry.contentInsets.top "
                           "return min(max(scrolled, 0), headerFadeEnd) }"), (
        "the offset has to count from the top of the page (its inset included), never go below it "
        "while the page is pulled down, and be held exactly where the bar is solid")


def _w1_the_bar_is_solid_before_the_covers_buttons_leave(src: _Sources) -> None:
    page = _swift(src["book"])
    points = {name: float(value) for name, value in
              re.findall(r"static let headerFade(Start|End): CGFloat = ([\d.]+)", page.text)}
    # The cover's own buttons are 44 points high under a small gap: gone at about 52.
    assert 0 < points["Start"] < points["End"] <= 52, points
    _in_order(page.block("private var headerOpacity: Double").flat,
              "if scrollOffset < Self.headerFadeStart { return 0 }",
              "if scrollOffset >= Self.headerFadeEnd { return 1 }")
    body = page.block("struct BookDetailView: View").block("var body: some View").flat
    _in_order(body, "BookDetailMiniHeader( opacity: headerOpacity,", "onBackTapped: { dismiss() }",
              ".opacity(headerOpacity)", ".allowsHitTesting(headerOpacity > 0)")


def _w1_the_reader_reads_the_scroll_view(src: _Sources) -> None:
    page = _swift(src["reader"])
    assert "PreferenceKey" not in page.mask and "coordinateSpace(" not in page.mask, _NO_PREFERENCE
    body = page.block("struct BookCoreDetailView: View").block("var body: some View")
    # Not held at the fade's end, as on the book page: reports are dropped while a core change
    # settles, and a held value would never be reported again.
    assert body.after("ScrollView(showsIndicators: false)").startswith(
        ".onScrollGeometryChange(for: CGFloat.self) { geometry in "
        "geometry.contentOffset.y + geometry.contentInsets.top } "
        "action: { _, offset in handleScrollChange(newOffset: offset) }"), "the reader's bar"


def _vertical_preferences(code: _Swift) -> list[str]:
    """`.preference(` calls that send a view's height on the screen."""
    found = []
    for call in re.finditer(r"\.preference\(", code.mask):
        depth, end = 1, call.end()
        while depth:
            depth += (code.mask[end] == "(") - (code.mask[end] == ")")
            end += 1
        sent = _flat(code.text[call.end():end - 1])
        if "frame(in:" in sent and re.search(r"\.(origin\.y|minY|midY|maxY)\b", sent):
            found.append(sent)
    return found


def test_w1_no_page_sends_its_scroll_through_a_preference():
    for path in sorted(_VIEWS.rglob("*.swift")):
        src = path.read_text(encoding="utf-8")
        if ".preference(" in src:
            assert _vertical_preferences(_swift(src)) == [], f"{path.name}: {_NO_PREFERENCE}"
    # The old book page, as it was.
    assert _vertical_preferences(_swift(
        'Color.clear.preference(key: K.self, value: -proxy.frame(in: .named("page")).origin.y)'))


# ── W2. The swipe back ───────────────────────────────────────────────────────

_STANDARD = ".backSwipe { dismiss() }"
_NARROW = ".backSwipe(edgeWidth: BackSwipe.narrowEdgeWidth) { dismiss() }"
_PLAYER = ".globalAudioOverlay("
#: Page → its struct, its swipe, the modifier it stands beside, and what has to come after it. The
#: player and the book's last card are drawn over the page: a swipe on them is not one on the page.
#: Narrow = a row on the page scrolls sideways, and starts inside the standard zone.
_SWIPES: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    "book": ("BookDetailView", _STANDARD, ".navigationBarHidden(true)", (_PLAYER,)),
    "reader": ("BookCoreDetailView", ".backSwipe { handleCloseTapped() }", ".navigationBarHidden(true)",
               (".overlay { bookFinaleOverlay }", _PLAYER)),
    "library": ("BookLibraryView", _STANDARD, ".navigationBarHidden(true)", ()),
    "journey": ("InvestorJourneyView", _NARROW, ".navigationBarHidden(true)", (".aiChatCover(",)),
    "moves": ("MoneyMovesDetailView", _NARROW, ".navigationBarHidden(true)", ()),
    "article": ("MoneyMoveArticleDetailView", _NARROW.replace("dismiss", "handleBackTapped"),
                ".navigationBarHidden(true)", (_PLAYER,)),
    "theme": ("ThemeDetailView", _STANDARD, ".navigationBarHidden(true)", (_PLAYER,)),
    "trillion": ("TrillionClubDetailView", _STANDARD, ".navigationBarHidden(true)", (_PLAYER,)),
    "signal": ("SignalTickerDetailView", _STANDARD, ".navigationBarBackButtonHidden(true)", (_PLAYER,)),
    "whale": ("WhaleProfileView", _STANDARD, ".navigationBarBackButtonHidden(true)", ()),
    "trades": ("TradeGroupDetailView", _NARROW, ".navigationBarBackButtonHidden(true)", ()),
    "report": ("TickerReportView", _NARROW.replace("dismiss", "leaveReport"),
               ".navigationBarHidden(true)", (_PLAYER,)),
}


def _w2_twelve_pages_close_by_a_swipe(src: _Sources) -> None:
    for key, (name, swipe, neighbour, later) in _SWIPES.items():
        page = _swift(src[key]).block(f"struct {name}: View").block("var body: some View")
        assert page.text.count(".backSwipe") == 1 == page.text.count(swipe), (
            f"{name}: hiding the bar turns the system's swipe off, so this page needs `{swipe}`")
        assert page.depth(swipe) == page.depth(neighbour), f"{name}: the swipe is not on the page itself"
        for part in later:
            assert page.text.index(swipe) < page.text.index(part), (
                f"{name}: `{part}` is drawn over the page, so the swipe goes before it")


def _w2_the_swipe_does_what_back_does(src: _Sources) -> None:
    report = _swift(src["report"])
    _one(report.flat, "onBack: leaveReport,", "a report closed by a swipe counts as read, like by the arrow")
    steps = report.block("private func leaveReport()").flat
    assert "wasRead(" in steps and steps.endswith("dismiss() }")

    reader = _swift(src["reader"])
    assert reader.block("private func handleCloseTapped()").flat == "{ dismiss() }"
    assert "navigateToPreviousCore()" in reader.block("private func handleBackTapped()").flat, (
        "the reader's arrow only closes now: its swipe may use it")
    assert _swift(src["article"]).block("private func handleBackTapped()").flat == "{ dismiss() }"


def _w2_the_row_under_the_finger_lets_go(src: _Sources) -> None:
    swipe = _swift(src["swipe"]).block("struct BackSwipe: ViewModifier")
    # A gesture state goes back by itself, also when the system takes the touch: a plain @State
    # would leave the page disabled for good.
    _one(swipe.flat, "@GestureState private var isSwipingBack = false", "who puts the page back on")
    body = swipe.block("func body(content: Content) -> some View")
    assert body.flat.startswith("{ content .disabled(isSwipingBack) .simultaneousGesture( DragGesture("), (
        "the page under the finger keeps its press, and the row opens as the page closes")
    assert body.block(".updating($isSwipingBack)").flat == (
        "{ value, swiping, _ in if readsAsBackSwipe(value) { swiping = true } }"), (
        "it is only ever set: a swipe that turns downwards must not give the touch back to the row")


def _w2_only_a_back_swipe_counts(src: _Sources) -> None:
    code = _swift(src["swipe"])
    swipe = code.block("struct BackSwipe: ViewModifier")
    widths = dict(re.findall(r"static let (\w+)EdgeWidth: CGFloat = (\d+)", swipe.text))
    assert widths == {"standard": "44", "narrow": "24"}
    _one(code.flat, "edgeWidth: CGFloat = BackSwipe.standardEdgeWidth,", "the width a plain call gets")

    # The same tests, in the same order, whether the row is let go of or the page is closed.
    assert swipe.block("private func readsAsBackSwipe(_ value: DragGesture.Value) -> Bool").flat == (
        "{ guard !Self.playerCoversThePage else { return false } "
        "guard value.startLocation.x <= edgeWidth else { return false } "
        "if let region = chartTouchRegion?.frame, region.contains(value.startLocation) { return false } "
        "return value.translation.width > abs(value.translation.height) * Self.axisRatio }")
    assert swipe.block(".onEnded").flat == (
        "{ value in guard !Self.playerCoversThePage else { return } "
        "guard value.startLocation.x <= edgeWidth else { return } "
        "if let region = chartTouchRegion?.frame, region.contains(value.startLocation) { return } "
        "guard value.translation.width > Self.commitDistance else { return } "
        "guard abs(value.translation.width) > abs(value.translation.height) * Self.axisRatio else { return } "
        "onBack() }")
    assert swipe.block("private static var playerCoversThePage: Bool").flat == (
        "{ AudioManager.shared.showFullScreenPlayer }")


#: Screens that hide the bar and need no swipe. Each reason is checked below.
_NO_SWIPE = {
    "HomeDashboardView.swift": "a tab's first page: there is nothing to go back to",
    "UpdatesView.swift": "a tab's first page: there is nothing to go back to",
    "LearnView.swift": "a tab's first page: there is nothing to go back to",
    "TechnicalAnalysisDetailView.swift": "a sheet: it is pulled down",
    "UpgradesDowngradesSection.swift": "a sheet: it is pulled down",
    "TrendingAnalysisDetailView.swift": "nothing opens it: its list is drawn in no screen",
}


def _hides_the_bar(code: _Swift) -> bool:
    return re.search(r"\.navigationBar(BackButton)?Hidden\(true\)", code.mask) is not None


def test_w2_every_page_without_a_bar_has_a_way_back():
    without = set()
    for path in sorted(_VIEWS.rglob("*.swift")):
        src = path.read_text(encoding="utf-8")
        if "Hidden(true)" not in src:
            continue
        code = _swift(src)
        if _hides_the_bar(code) and ".backSwipe" not in code.mask:
            without.add(path.name)
    assert without == set(_NO_SWIPE), (
        "a screen that hides the bar turns the system's swipe back off: add `.backSwipe { … }`, or say "
        "above why it needs none")


def test_w2_the_exceptions_are_what_they_say():
    code = {path: _swift(path.read_text(encoding="utf-8"))
            for path in _VIEWS.parent.rglob("*.swift")
            if re.search(r"TechnicalAnalysisDetailView\(|UpgradesDowngradesView\(|TrendingAnalysesSection\(",
                         path.read_text(encoding="utf-8"))}
    sheets = 0
    for path, swift in code.items():
        assert "TrendingAnalysesSection(" not in swift.mask, (
            f"{path.name} draws the trending list: its page needs a swipe back now")
        for name in ("TechnicalAnalysisDetailView(", "UpgradesDowngradesView("):
            for use in re.finditer(re.escape(name), swift.mask):
                opened = re.findall(r"\.(sheet|fullScreenCover|navigationDestination)\(", swift.mask[:use.start()])
                assert opened and opened[-1] == "sheet", f"{path.name}: `{name}` is no sheet, so it needs a swipe"
                sheets += 1
    assert sheets == 5, f"{sheets} sheets found: re-derive this scan"


# ── W3. Wiser's search ───────────────────────────────────────────────────────


def test_w3_only_wiser_searches_its_own_content():
    doors = {}
    for path in _IOS.rglob("*.swift"):
        src = path.read_text(encoding="utf-8")
        if path == _PATHS["search"] or "SearchView(" not in src:
            continue
        code = _swift(src)
        for call in re.finditer(r"(?<!\w)SearchView\(([^)]*)\)", code.mask):
            doors.setdefault(path.name, []).append(code.text[call.start(1):call.end(1)])
    wiser = doors.pop("LearnView.swift")
    assert len(wiser) == 1 and wiser[0].startswith("searchesLearn: true, "), wiser
    assert set(doors) >= {"HomeDashboardView.swift", "UpdatesView.swift"}, doors
    assert all(call == "" for calls in doors.values() for call in calls), (
        f"another door searches Wiser's content too: {doors}")


def _w3_the_other_doors_are_unchanged(src: _Sources) -> None:
    model, search = _swift(src["model"]), _swift(src["search"])
    _one(search.flat, "init(searchesLearn: Bool = false, onLessonPicked: ((String) -> Void)? = nil)",
         "a plain SearchView() is company-only")
    init = model.block("init(")
    _one(init.flat, "if searchesLearn { matchLearnContent() }", "Wiser's rows on every door")
    _in_order(model.block("func loadLearnContent() async").flat, "guard searchesLearn else { return }",
              "JourneyContentStore.shared.bundledContentLoaded()",
              "MoneyMovesContentStore.shared.bundledContentLoaded()", "rebuildLearnIndex()")
    assert "LearnSearch" not in init.text


def _w3_matching_waits_for_nothing_and_is_not_in_a_body(src: _Sources) -> None:
    model = _swift(src["model"])
    match, build = model.block("private func matchLearnContent()"), model.block("private func rebuildLearnIndex()")
    assert match.flat.startswith(
        "{ $searchText .removeDuplicates() .sink { [weak self] text in guard let self else { return } "
        "self.learnHits = self.learnIndex.hits(for: text) }"), "a debounce here, and the rows wait"
    assert "debounce" not in match.mask and "Task" not in match.mask
    _in_order(match.flat, "JourneyContentStore.shared.$revision.dropFirst()",
              ".merge(with: MoneyMovesContentStore.shared.$revision.dropFirst())", "self?.rebuildLearnIndex()")
    assert build.flat == (
        "{ learnIndex = LearnSearchIndex(entries: LearnSearchContent.entries()) "
        'learnFindsAnsweredQuery = !learnIndex.hits(for: answeredQuery ?? "").isEmpty '
        "learnHits = learnIndex.hits(for: searchText) }")

    # Every keystroke, and every new article or lesson. Nowhere else, a view least of all.
    assert model.mask.count(".hits(for:") == 4 and model.mask.count("LearnSearchContent.entries()") == 1
    for key in ("search", "section", "row", "companies"):
        assert not re.search(r"LearnSearchIndex|LearnSearchContent|\.hits\(for:", _swift(src[key]).mask), key


def _w3_wisers_rows_come_first_and_stay(src: _Sources) -> None:
    search = _swift(src["search"])
    body = search.block("struct SearchView: View").block("var body: some View").flat
    _in_order(body, "} else { if !viewModel.learnHits.isEmpty { SearchLearnSection( hits: viewModel.learnHits,",
              "if viewModel.showsCompanyResults { SearchResultsSection( items: viewModel.results,",
              "isBelowLearn: viewModel.searchesLearn,")
    # The full-page overlay takes every tap: with rows already up, a line below them says it instead.
    _one(body, "if viewModel.isLoading && viewModel.learnHits.isEmpty { LoadingOverlay() }",
         "a slow company search covers Wiser's own rows")
    _one(body, "if viewModel.isLoading && viewModel.results.isEmpty && !viewModel.learnHits.isEmpty { ProgressView()",
         "nothing says that the companies are still coming")
    _one(body, ".task { await viewModel.loadLearnContent() }", "the search opens with nothing to find")

    # A company search that failed or came back empty never takes Wiser's rows away.
    model = _swift(src["model"])
    assert "learn" not in model.block("private func performSearchAsync() async").text.lower()
    assert len(re.findall(r"\blearnHits = ", model.mask)) == 2


def _shows_companies(src: _Sources, nothing: str | None, now: bool, then: bool) -> bool:
    """`showsCompanyResults`, worked out: `nothing` = the text nothing was found for, `now` / `then` =
    Wiser has rows for the text typed now / for that one."""
    rule = _swift(src["model"]).block("var showsCompanyResults: Bool").flat.strip("{} ")
    names = {"nothingFoundFor == nil": repr(nothing is None), "learnHits.isEmpty": repr(not now),
             "learnFindsAnsweredQuery": repr(then), "||": " or ", "&&": " and ", "!": " not "}
    for swift, python in names.items():
        rule = rule.replace(swift, python)
    assert re.fullmatch(r"(True|False|or|and|not|[() ])+", rule), f"re-derive this scan: {rule}"
    return eval(rule)   # noqa: S307 — nothing but True, False, or, and, not and parentheses


def _w3_nothing_found_speaks_for_the_whole_screen(src: _Sources) -> None:
    # Company rows, or a search still on its way: that part is drawn.
    assert all(_shows_companies(src, None, now, then) for now in (True, False) for then in (True, False))
    assert _shows_companies(src, "zzqqx", now=False, then=False), "nothing anywhere, and nothing says so"
    assert not _shows_companies(src, "moat", now=True, then=True), "“Nothing found” under four rows about moats"
    # "moat" had rows. One letter later there are none, and the line still names "moat".
    assert not _shows_companies(src, "moat", now=False, then=True)
    # The other way round: "zzm" had none, and "moat" has some.
    assert not _shows_companies(src, "zzm", now=True, then=False)
    _in_order(_swift(src["model"]).block("private func matchLearnContent()").flat, "$answeredQuery",
              'self.learnFindsAnsweredQuery = !self.learnIndex.hits(for: query ?? "").isEmpty')


def _w3_only_real_pages_are_listed(src: _Sources) -> None:
    content = _swift(src["content"])
    assert content.block("static func entries() -> [LearnSearchEntry]").flat == (
        "{ var entries: [LearnSearchEntry] = lessons() entries += moneyMoves() entries += bookGuides() "
        "entries += cores() return entries }")
    lessons = content.block("private static func lessons() -> [LearnSearchEntry]").flat
    _in_order(lessons, "JourneyContentStore.shared", "store.catalogLevels()",
              "guard let minutes = store.estimatedMinutes(forLessonTitled: lesson.title) else { continue }",
              "LearnSearchHit(")
    moves = content.block("private static func moneyMoves() -> [LearnSearchEntry]").flat
    _in_order(moves, "MoneyMovesContentStore.shared", "LearnViewModel.newestFirst(store.cards())",
              "guard let article = store.article(forSlug: move.slug) else { continue }", "LearnSearchHit(")
    # The books' `sampleData` is the real library. Everything else of that name is made up.
    made_up = [m for m in re.findall(r"(\w+)\.(?:sampleData|mock\w*)", content.mask) if m != "LibraryBook"]
    assert not made_up, f"placeholder pages in the search: {made_up}"
    # Read from the stores that open the pages, so there is nothing of its own to decode.
    for key in ("content", "index", "section", "row"):
        assert not re.search(r"Decodable|Codable|JSONDecoder|APIClient", _swift(src[key]).mask), key


def _w3_a_row_names_the_page_it_opens(src: _Sources) -> None:
    content = _swift(src["content"])
    core = "for core in book.coreChapters { let hit = LearnSearchHit( "
    for function, opens in (
        ("lessons", "let hit = LearnSearchHit( target: .lesson(title: lesson.title), title: lesson.title, "),
        ("moneyMoves", "let hit = LearnSearchHit( target: .moneyMove(slug: move.slug), title: move.title, "),
        ("bookGuides", "for book in LibraryBook.sampleData { "),
        ("bookGuides", "let hit = LearnSearchHit( target: .book(curriculumOrder: book.curriculumOrder), "
                       "title: book.title, "),
        ("cores", "for book in LibraryBook.sampleData { " + core
                  + "target: .core(curriculumOrder: book.curriculumOrder, number: core.number), title: core.title, "),
    ):
        code = content.block(f"private static func {function}() -> [LearnSearchEntry]").flat
        _one(code, opens, "a row that leads to another page than the one it names")
        assert code.count("LearnSearchHit(") == 1, function
    groups = _swift(src["index"]).block("var group: LearnSearchGroup").flat
    assert groups == ("{ switch self { case .lesson: return .lessons case .moneyMove: return .moneyMoves "
                      "case .book: return .books case .core: return .cores } }")


def _w3_what_finds_a_page(src: _Sources) -> None:
    """The words beside its title: all that a lesson says, what an article and a book are about."""
    content = _swift(src["content"])
    lessons = content.block("private static func lessons() -> [LearnSearchEntry]").flat
    _one(lessons, 'var texts: [String] = [lesson.description, lesson.category.badgeText ?? ""] '
         'if lesson.category == .crypto { texts.append("cryptocurrency") } '
         "for card in store.cards(forLessonTitled: lesson.title) ?? [] { "
         "texts += [card.title, card.audioText, card.completionTitle, card.completionSubtitle] .compactMap { $0 } } "
         'entries.append(LearnSearchEntry(hit: hit, otherText: texts.joined(separator: " ")))',
         "“debt” is in no title, and three lessons speak of it")
    moves = content.block("private static func moneyMoves() -> [LearnSearchEntry]").flat
    _one(moves, "let headings: [String] = article.keyHighlights.map(\\.title) + article.sections.map(\\.title) "
         "let texts: [String] = [move.subtitle, category, article.subtitle] + headings "
         'entries.append(LearnSearchEntry(hit: hit, otherText: texts.joined(separator: " ")))',
         "what an article is about")
    books = content.block("private static func bookGuides() -> [LearnSearchEntry]").flat
    _in_order(books, 'let highlights = book.keyHighlights.map(\\.title).joined(separator: " ")',
              'let otherText = "\\(book.author) \\(book.description) \\(highlights)" '
              "entries.append(LearnSearchEntry(hit: hit, otherText: otherText))")
    cores = content.block("private static func cores() -> [LearnSearchEntry]").flat
    _one(cores, "entries.append(LearnSearchEntry(hit: hit, otherText: withoutCutWord(core.description)))",
         "“the same s…” answers for “s&p”")
    assert content.block("private static func withoutCutWord(_ text: String) -> String").flat == (
        '{ guard text.hasSuffix("…"), text.dropLast().last?.isPunctuation == false else { return text } '
        'return text.split(separator: " ").dropLast().joined(separator: " ") }')
    # It is built on the main thread, from what the stores hold already.
    assert not re.search(r"\b(async|await|Task|URLSession|Data)\b|[pP]refetch|[rR]efresh", content.mask), (
        "the list of pages waits for something")


#: The search, as text: an ordinary run compiles no Swift. Whoever changes one of these runs
#: `test_ios_app_check_2026_12_28_wiser_search_rules.py` with CAYDEX_SWIFT_HARNESS=1 (main session only),
#: and only then copies the new text here.
_RULE = {
    "init(entries: [LearnSearchEntry] = [])": r"""{
        var listed = Set<LearnSearchTarget>()
        for entry in entries {
            let titleWords = Self.pageWords(in: entry.hit.title)
            guard !titleWords.isEmpty, listed.insert(entry.hit.target).inserted else { continue }
            let allWords = titleWords.union(Self.pageWords(in: entry.otherText))
            rows.append(Row(hit: entry.hit, titleWords: titleWords, allWords: allWords))
        }
    }""",
    "func hits(for text: String) -> [LearnSearchHit]": r"""{
        let apart = text.replacingOccurrences(
            of: #"([A-Za-z])(\d{3})"#, with: "$1 $2", options: .regularExpression
        )
        let all = Self.words(in: apart)
        let telling = all.filter { !Self.smallWords.contains($0) }
        let typed = telling.isEmpty ? all : telling
        let letters = typed.reduce(0) { $0 + $1.count }
        guard letters >= Self.minimumLetters else { return [] }
        let endsInPair = text.range(of: #"\b\w{1,2}[&/]\w\W*$"#, options: .regularExpression) != nil
        let isShort = letters == Self.minimumLetters
        let isThe = typed.allSatisfy { "the".hasPrefix($0) }
        var named: [LearnSearchHit] = []
        var mentioned: [LearnSearchHit] = []
        for row in rows {
            let titleWords = isThe ? row.titleWords.subtracting(["the"]) : row.titleWords
            if Self.matches(typed, in: titleWords, lastIsWhole: endsInPair) {
                named.append(row.hit)
            } else if !telling.isEmpty,
                      Self.matches(typed, in: row.allWords, lastIsWhole: endsInPair || isShort) {
                mentioned.append(row.hit)
            }
        }
        return named + mentioned
    }""",
    "private static func matches(_ typed: [String], in words: Set<String>, lastIsWhole: Bool) -> Bool": r"""{
        for (position, word) in typed.enumerated() where !words.contains(word) {
            let isWhole = position < typed.count - 1 ? word.count <= 2 : lastIsWhole
            guard !isWhole else { return false }
            let found = words.contains { $0.hasPrefix(word) }
                || withoutEnding(word).contains { words.contains($0) }
            guard found else { return false }
        }
        return true
    }""",
    "private static func withoutEnding(_ word: String) -> [String]": r"""{
        endings.compactMap { ending -> String? in
            guard word.hasSuffix(ending.typed) else { return nil }
            let stem = word.dropLast(ending.typed.count)
            let isShortPlural = stem.count == 3 && word != "news"
                && (ending.typed == "s" || (ending.typed == "es" && stem.hasSuffix("x")))
            guard stem.count >= 4 || isShortPlural else { return nil }
            return String(stem) + ending.page
        }
    }""",
    "private static func pageWords(in text: String) -> Set<String>": r"""{
        let joined = text.replacingOccurrences(
            of: #"\b([A-Za-z]{1,2})[&/]([A-Za-z]{1,2})\b"#, with: "$1$2", options: .regularExpression
        )
        let own = Set(words(in: text))
        return joined == text ? own : own.union(words(in: joined))
    }""",
    "static func words(in text: String) -> [String]": r"""{
        let joined = text.filter { !apostrophes.contains($0) }
        let folded = joined.folding(
            options: [.caseInsensitive, .diacriticInsensitive, .widthInsensitive],
            locale: nil
        )
        return folded
            .split { !$0.isLetter && !$0.isNumber }
            .map(String.init)
    }""",
}
_RULE_LISTS = (
    """static let minimumLetters = 2""",
    """private static let endings: [(typed: String, page: String)] = [
        ("s", ""), ("es", ""), ("ies", "y"), ("ed", ""), ("d", ""), ("ing", ""), ("ing", "e"), ("ly", "")
    ]""",
    """private static let smallWords: Set<String> = [
        "a", "an", "and", "are", "at", "by", "can", "do", "does", "for", "how", "i", "if", "in", "is",
        "it", "mean", "my", "of", "on", "or", "should", "that", "the", "to", "vs", "what", "whats",
        "when", "why", "with", "work", "you", "your",
        "about", "define", "definition", "did", "explain", "explained", "happen", "happened",
        "importance", "important", "me", "meaning", "means", "read", "reading", "tell", "understand",
        "understanding", "was", "were", "who", "whos", "works"
    ]""",
    """private static let apostrophes: Set<Character> = ["'", "’", "‘", "ʼ", "`", "´"]""",
)


def _w3_the_rule_is_the_one_that_was_run(src: _Sources) -> None:
    index = _swift(src["index"]).block("struct LearnSearchIndex {")
    for header, text in _RULE.items():
        assert index.block(header).flat == _flat(text), (
            f"`{header}` is not the text that was run: run the search rules, then copy it to _RULE")
    for text in _RULE_LISTS:
        _one(index.flat, _flat(text), "a list of the rule is not the one that was run")


def _w3_the_run_is_fed_like_the_app(src: _Sources) -> None:
    """`…_search_rules.py` makes its pages from the files in the app, with a copy of these few lines."""
    store = _swift(src["cards"])
    card = store.block("private func makeCard(title lessonTitle: String,").flat
    _in_order(card, 'case "title": return .titleCard( title: headline ?? "",', "audioText: Self.spoken(from: text),",
              'case "completion": return .completionCard( title: headline ?? "You\'re ready.", '
              "subtitle: Self.spoken(from: text),", "default: return .contentCard(",
              "audioText: Self.spoken(from: text),")
    assert store.block("static func spoken(from markup: String) -> String").flat == (
        '{ markup.replacingOccurrences(of: "**", with: "") }')
    articles = _swift(src["articles"])
    _one(articles.block("func toCard() -> MoneyMove").flat, "subtitle: cardSubtitle ?? subtitle,", "a card's line")
    article = articles.block("func toArticle(trustAudioFlag: Bool = false) -> MoneyMoveArticle").flat
    _in_order(article, " subtitle: subtitle,", "keyHighlights: keyHighlights.map { $0.toHighlight() },",
              "sections: sections.map { $0.toSection() },")
    kinds = _swift(src["kinds"]).block("enum MoneyMoveCategory: String, CaseIterable")
    assert dict(re.findall(r'case (\w+) = "([^"]+)"', kinds.text)) == {
        "blueprints": "The Blueprints", "valueTraps": "Value Traps", "battles": "Battles"}
    _one(_swift(src["badge"]).block("var badgeText: String?").flat, 'case .crypto: return "Crypto"', "the badge")


def _w3_the_player_stays_on_the_search(src: _Sources) -> None:
    """The root's player is behind this cover, so a narration went on with nothing to stop it."""
    page = _swift(src["search"]).block("struct SearchView: View")
    _one(page.flat, "@State private var playerToken = UUID().uuidString", "a token that outlives a redraw")
    body = page.block("var body: some View")
    player = ".globalAudioOverlay(token: playerToken, showBottomMiniPlayer: true)"
    assert body.text.count(_PLAYER) == 1 == body.text.count(player), "one player, with its bar at the bottom"
    # After the one swipe, as on every other page: a swipe on the player is not one on the page.
    assert body.text.count(".backSwipe") == 1
    _in_order(body.flat, ".navigationBarHidden(true)", ".backSwipe { handleBackTapped() }", player,
              ".task { await viewModel.prefetchTrending() }", ".fullScreenCover(")
    assert body.depth(player) == body.depth(".backSwipe") == 1, "the player is not on the page itself"


def _w3_every_row_opens_its_page(src: _Sources) -> None:
    search, model = _swift(src["search"]), _swift(src["model"])
    assert model.block("func openLearnHit(_ hit: LearnSearchHit)").flat == (
        "{ switch hit.target { case .lesson: break "
        "case .moneyMove(let slug): openedArticle = MoneyMovesContentStore.shared.article(forSlug: slug) "
        "case .book(let order): openedBook = LibraryBook.sampleData.first { $0.curriculumOrder == order } "
        "case .core(let order, let number): "
        "openedCore = NarratedCoreRoute(curriculumOrder: order, coreNumber: number) } }")

    # The search is a cover: `isPresented` inside another cover silently presents nothing.
    assert "isPresented" not in search.mask
    covers = search.block("private struct SearchLearnCovers: ViewModifier")
    same = (".environmentObject(AudioManager.shared) .environment(appState) .environment(\\.appState, appState) }")
    for state, page in (("openedArticle", "article in MoneyMoveArticleDetailView(article: article)"),
                        ("openedBook", "book in BookDetailView(book: book)")):
        assert covers.block(f".fullScreenCover(item: $viewModel.{state})").flat == f"{{ {page} {same}"
    _one(covers.flat, ".narratedCoreReader(item: $viewModel.openedCore)", "a core opens nothing")
    _one(search.flat, ".modifier(SearchLearnCovers(viewModel: viewModel))", "no Money Move, book or core opens")


def _w3_a_lesson_opens_once_on_the_journey(src: _Sources) -> None:
    # The search closes first, then the Journey page opens the lesson: its card is an
    # `isPresented` cover, which would not come up inside the search.
    assert _swift(src["search"]).block("private func handleLearnTapped(_ hit: LearnSearchHit)").flat == (
        "{ if case .lesson(let title) = hit.target { onLessonPicked?(title) dismiss() } "
        "else { viewModel.openLearnHit(hit) } }")
    learn = _swift(src["learn"]).block("struct LearnContentView: View")
    _one(learn.flat, ".fullScreenCover(isPresented: $showSearch, onDismiss: openSearchedLesson) { "
         "SearchView(searchesLearn: true, onLessonPicked: { searchedLesson = $0 })", "a lesson leads nowhere")
    assert learn.block("private func openSearchedLesson()").flat == (
        "{ guard let title = searchedLesson else { return } searchedLesson = nil lessonToOpen = title "
        "shouldScrollToNextLesson = false showingInvestorJourney = true }")
    _one(learn.flat, "InvestorJourneyView(scrollToNextLesson: shouldScrollToNextLesson, openLesson: lessonToOpen)",
         "the page is not told which lesson")
    # Opened any other way, it must not open the lesson of an earlier search.
    for other in ("handleSeeAllJourney", "handleContinueJourney"):
        assert learn.block(f"private func {other}()").flat.startswith("{ lessonToOpen = nil "), other
    # A widget or push tap closes the search as well, and wants its own screen.
    _in_order(learn.block(".onPresentationReset").flat, "searchedLesson = nil", "showSearch = false")

    journey = _swift(src["journey"]).block("struct InvestorJourneyView: View")
    _one(journey.flat, "_requestedLesson = State(initialValue: openLesson)", "the lesson is not taken over")
    _one(journey.flat, ".task { await openRequestedLesson() }", "nothing opens the lesson")
    assert journey.block("private func openRequestedLesson() async").flat == (
        "{ guard requestedLesson != nil else { return } try? await Task.sleep(for: .seconds(0.6)) "
        "guard !Task.isCancelled, let title = requestedLesson else { return } requestedLesson = nil "
        "guard !viewModel.showLessonStory, !showChat else { return } viewModel.selectLesson(titled: title) }"), (
        "cleared before it opens, or closing the lesson could open it again")
    assert "requestedLesson = nil" in journey.block(".onPresentationReset").flat
    # A title the server has dropped since leaves the learner on the Journey page.
    _one(_swift(src["path"]).block("func selectLesson(titled title: String)").flat,
         "first(where: { $0.title == title }) else { return }", "an unknown title")


def _w3_a_wiser_row_is_no_ticker_search(src: _Sources) -> None:
    """Recent Searches and "Trending searches" are lists of tickers."""
    model = _swift(src["model"])
    for code in (model.block("func openLearnHit(_ hit: LearnSearchHit)"),
                 _swift(src["search"]).block("private func handleLearnTapped(_ hit: LearnSearchHit)")):
        assert not re.search(r"history|trending|recordPick|\brecord\(", code.mask)


def _w3_the_words_on_the_screen(src: _Sources) -> None:
    index, section, companies = _swift(src["index"]), _swift(src["section"]), _swift(src["companies"])
    group = index.block("enum LearnSearchGroup: CaseIterable")
    assert re.findall(r"^\s*case (\w+)$", group.text, re.M) == ["lessons", "moneyMoves", "books", "cores"]
    assert re.findall(r'return "([^"]+)"', group.text) == ["Lessons", "Money Moves", "Book Guides", "Cores"]
    content = _swift(src["content"]).flat
    for line in ('detail: "\\(level.level.title) · \\(minutes) min"',
                 'detail: minutes > 0 ? "\\(category) · \\(minutes) min" : category',
                 "detail: book.author", 'detail: "Core \\(core.number) · \\(book.title)"'):
        _one(content, line, "a row's second line")
    # The company search returns funds and coins too, so "Companies" alone would be untrue.
    _one(companies.flat, 'Text(isBelowLearn ? "Companies, Funds & Coins" : "Results")', "the heading")
    _one(companies.flat, 'Text(isBelowLearn ? "Try a topic, a book or the name of a company." '
         ': "Try the name or ticker of a company, fund or coin.")', "the hint names what the search can find")
    _one(companies.flat, "var isBelowLearn = false", "the other doors keep their words")
    _one(section.flat, 'Text(isOpen ? "Show less" : "Show all \\(count)")', "the fold")


def _w3_a_long_list_folds(src: _Sources) -> None:
    section = _swift(src["section"])
    assert re.search(r"foldedCount = 5\b", section.mask)
    _in_order(section.block("private func list(of found: [LearnSearchHit], in group: LearnSearchGroup) -> some View").flat,
              "let folds = found.count > Self.foldedCount + 1", "let isOpen = openGroups.contains(group)",
              "let shown = folds && !isOpen ? Array(found.prefix(Self.foldedCount)) : found",
              "ForEach(shown)", "if folds { foldButton(group, count: found.count, isOpen: isOpen) }")
    _one(section.flat, ".onChange(of: searchText) { openGroups = [] }", "a new word opens with 97 rows")
    button = section.block("private func foldButton(").flat
    _one(button, ".frame(maxWidth: .infinity, minHeight: 44)", "a finger's height")
    _one(button, '.accessibilityLabel(isOpen ? "Show fewer \\(group.title)" : "Show all \\(count) \\(group.title)")',
         "“Show all 23” of what, for someone who cannot see the heading")


def _w3_the_rule_stays_executable(src: _Sources) -> None:
    """`xcrun swift` runs the two files alone: one more import and the search is tested no more."""
    for key in ("index", "content"):
        assert re.findall(r"^import (\w+)", _swift(src[key]).text, re.M) == ["Foundation"], key


# ── W4. Listen with Pro ──────────────────────────────────────────────────────


def _w4_a_locked_book_offers_the_plan_first(src: _Sources) -> None:
    row = _swift(src["book"]).block("private struct BookDetailListenRow: View")
    # The tap opens the plan sheet whatever was read before. It said "Continue Core 2" beside a lock.
    assert row.block("private var buttonLabel: String").flat.startswith(
        '{ if entitlement.offersPlan(for: bookAudioEpisode) { return "Listen with Pro" } else if showsPause {')
    # The same words as on an article.
    article = _swift(src["play"]).block("struct LargePlayButton: View").flat
    _one(article, 'Text(entitlement.offersPlan(for: episode) ? "Listen with Pro" :', "an article's button")


def _w4_the_buttons_learn_the_plan(src: _Sources) -> None:
    """On a Free account nothing else changes when the plan has been read: it was locked before."""
    entitlement = _swift(src["entitlement"]).block("final class LearnAudioEntitlement: ObservableObject")
    _one(entitlement.flat, "@Published private(set) var tierIsKnown = false", "the buttons are not told")
    # Before the early return, which a Free account takes. Every profile read ends here: not each a redraw.
    assert entitlement.block("func update(tier: UserTier)").flat.startswith(
        "{ if !tierIsKnown { tierIsKnown = true } let unlocked = (tier == .pro || tier == .premium) "
        "guard unlocked != isUnlocked else { return } isUnlocked = unlocked ")
    assert entitlement.block("func lockForEndedSession()").flat == "{ update(tier: .free) tierIsKnown = false }", (
        "the next account would be offered a plan before its own has been read")
    for key, struct in (("book", "private struct BookDetailListenRow: View"), ("play", "struct LargePlayButton: View")):
        _one(_swift(src[key]).block(struct).flat,
             "@ObservedObject private var entitlement = LearnAudioEntitlement.shared", f"{struct} does not watch")


def _w4_no_padlock_before_the_plan_is_known(src: _Sources) -> None:
    """Until then everybody's narration is locked, and a Pro reader on a slow start saw a padlock and
    heard "needs a plan upgrade"."""
    entitlement = _swift(src["entitlement"]).block("final class LearnAudioEntitlement: ObservableObject")
    assert entitlement.block("func offersPlan(for episode: AudioEpisode) -> Bool").flat == (
        "{ tierIsKnown && isLocked(episode) }")
    # What plays does not wait for it: an unknown plan hears nothing.
    assert entitlement.block("func refuseIfLocked(_ episode: AudioEpisode) -> Bool").flat.startswith(
        "{ guard isLocked(episode) else { return false } guard tierIsKnown else { AppActions.shared.requestSignIn(")
    small = _swift(src["play"]).block("struct PlayAudioButton: View").flat
    _one(small, "private var offersPlan: Bool { entitlement.offersPlan(for: episode) }", "the small button")
    _one(small, 'Image(systemName: offersPlan ? "lock.fill" :', "the small button's padlock")
    core = _swift(src["reader"]).text
    _one(_flat(core), 'Image(systemName: entitlement.offersPlan(for: bookEpisode) ? "lock.circle.fill" :', "a core's padlock")
    _one(_flat(core), 'if entitlement.offersPlan(for: bookEpisode) { return "Play this core, needs a plan upgrade" }',
         "what VoiceOver says for it")


def test_w4_no_view_draws_the_lock_by_itself():
    """`isLocked` is for what plays. On a screen it names a plan nobody has read yet."""
    asks = {path.name for path in _VIEWS.rglob("*.swift")
            if re.search(r"(?:entitlement|LearnAudioEntitlement\.shared)\.(?:isLocked|tierIsKnown)\b",
                         _swift(path.read_text(encoding="utf-8")).mask)}
    assert not asks


def test_w4_no_other_button_offers_the_plan():
    """A third one needs the same condition, and a place in the guard above."""
    words, offers = '"Listen with Pro"', set()
    for path in _IOS.rglob("*.swift"):
        src = path.read_text(encoding="utf-8")
        if words in src and words in _swift(src).text:
            offers.add(path.name)
    assert offers == {"BookDetailView.swift", "PlayAudioButton.swift"}


def _w4_a_lock_is_centered(src: _Sources) -> None:
    for key, struct, episode in (("book", "private struct BookDetailListenRow: View", "bookAudioEpisode"),
                                 ("play", "struct LargePlayButton: View", "episode")):
        button = _swift(src[key]).block(struct).flat
        locked = f"entitlement.offersPlan(for: {episode})"
        # The two points to the right center the play triangle, and only that.
        _in_order(button, f'Image(systemName: {locked} ? "lock.fill" : (showsPause ? "pause.fill" : "play.fill"))',
                  f".offset(x: showsPause || {locked} ? 0 : 2)")
        assert button.count(".offset(x:") == 1, struct


# ── The guards, and a mistake for each ───────────────────────────────────────

_GUARDS = [value for name, value in list(globals().items()) if re.match(r"_w\d_", name)]


@pytest.mark.parametrize("guard", _GUARDS, ids=lambda guard: guard.__name__.strip("_"))
def test_wiser(guard):
    guard(_sources())


_NARROW_LINE = "        .backSwipe(edgeWidth: BackSwipe.narrowEdgeWidth) { dismiss() }\n"
_MUTATIONS = [
    # W1
    ("held-short-of-the-fade", "book", "return min(max(scrolled, 0), headerFadeEnd)",
     "return min(max(scrolled, 0), 40)", _w1_the_book_page_reads_the_scroll_view),
    ("pulled-down-below-zero", "book", "return min(max(scrolled, 0), headerFadeEnd)",
     "return min(scrolled, headerFadeEnd)", _w1_the_book_page_reads_the_scroll_view),
    ("no-inset", "book", "geometry.contentOffset.y + geometry.contentInsets.top", "geometry.contentOffset.y",
     _w1_the_book_page_reads_the_scroll_view),
    ("offset-dropped", "book", "                scrollOffset = offset\n", "",
     _w1_the_book_page_reads_the_scroll_view),
    ("a-bar-that-comes-late", "book", "headerFadeEnd: CGFloat = 50", "headerFadeEnd: CGFloat = 90",
     _w1_the_bar_is_solid_before_the_covers_buttons_leave),
    ("a-bar-that-takes-no-tap", "book", ".allowsHitTesting(headerOpacity > 0)", ".allowsHitTesting(false)",
     _w1_the_bar_is_solid_before_the_covers_buttons_leave),
    ("reader-held", "reader", "                geometry.contentOffset.y + geometry.contentInsets.top\n",
     "                min(max(geometry.contentOffset.y + geometry.contentInsets.top, 0), 50)\n",
     _w1_the_reader_reads_the_scroll_view),
    ("reader-past-the-pin", "reader", "                handleScrollChange(newOffset: offset)\n",
     "                scrollOffset = offset\n", _w1_the_reader_reads_the_scroll_view),
    # W2, one per page
    ("no-swipe-book", "book", "        .backSwipe { dismiss() }\n", "", _w2_twelve_pages_close_by_a_swipe),
    ("reader-goes-back-a-core", "reader", ".backSwipe { handleCloseTapped() }",
     ".backSwipe { handleBackTapped() }", _w2_twelve_pages_close_by_a_swipe),
    ("reader-swipe-over-the-last-card", "reader",
     "        .overlay { bookFinaleOverlay }\n", "        .overlay { bookFinaleOverlay }.backSwipe { handleCloseTapped() }\n",
     _w2_twelve_pages_close_by_a_swipe),
    ("no-swipe-library", "library", "        .backSwipe { dismiss() }\n", "", _w2_twelve_pages_close_by_a_swipe),
    ("wide-swipe-journey", "journey", _NARROW_LINE, "        .backSwipe { dismiss() }\n",
     _w2_twelve_pages_close_by_a_swipe),
    ("wide-swipe-moves", "moves", _NARROW_LINE, "        .backSwipe { dismiss() }\n",
     _w2_twelve_pages_close_by_a_swipe),
    ("wide-swipe-article", "article", ".backSwipe(edgeWidth: BackSwipe.narrowEdgeWidth) {", ".backSwipe {",
     _w2_twelve_pages_close_by_a_swipe),
    ("no-swipe-theme", "theme", "        .backSwipe { dismiss() }\n", "", _w2_twelve_pages_close_by_a_swipe),
    ("no-swipe-trillion", "trillion", "            .backSwipe { dismiss() }\n", "",
     _w2_twelve_pages_close_by_a_swipe),
    ("no-swipe-signal", "signal", "        .backSwipe { dismiss() }\n", "", _w2_twelve_pages_close_by_a_swipe),
    ("no-swipe-whale", "whale", "        .backSwipe { dismiss() }\n", "", _w2_twelve_pages_close_by_a_swipe),
    ("wide-swipe-trades", "trades", _NARROW_LINE, "        .backSwipe { dismiss() }\n",
     _w2_twelve_pages_close_by_a_swipe),
    ("wide-swipe-report", "report", ".backSwipe(edgeWidth: BackSwipe.narrowEdgeWidth) {", ".backSwipe {",
     _w2_twelve_pages_close_by_a_swipe),
    ("a-read-report-forgotten", "report", "{ leaveReport() }", "{ dismiss() }",
     _w2_twelve_pages_close_by_a_swipe),
    ("the-arrow-counts-no-read", "report", "onBack: leaveReport,", "onBack: { dismiss() },",
     _w2_the_swipe_does_what_back_does),
    ("the-row-opens-too", "swipe", "            .disabled(isSwipingBack)\n", "",
     _w2_the_row_under_the_finger_lets_go),
    ("a-page-left-disabled", "swipe", "@GestureState private var isSwipingBack", "@State private var isSwipingBack",
     _w2_the_row_under_the_finger_lets_go),
    ("handed-back-mid-swipe", "swipe", "if readsAsBackSwipe(value) { swiping = true }",
     "swiping = readsAsBackSwipe(value)", _w2_the_row_under_the_finger_lets_go),
    ("a-scroll-disables-the-page", "swipe",
     "return value.translation.width > abs(value.translation.height) * Self.axisRatio", "return true",
     _w2_only_a_back_swipe_counts),
    ("a-swipe-from-the-middle", "swipe", "        guard value.startLocation.x <= edgeWidth else { return false }\n",
     "", _w2_only_a_back_swipe_counts),
    ("a-chart-pan-cut-off", "swipe",
     "        if let region = chartTouchRegion?.frame, region.contains(value.startLocation) { return false }\n", "",
     _w2_only_a_back_swipe_counts),
    ("the-players-slider-closes-the-page", "swipe",
     "                        guard !Self.playerCoversThePage else { return }\n", "", _w2_only_a_back_swipe_counts),
    ("the-players-slider-cut-off", "swipe", "        guard !Self.playerCoversThePage else { return false }\n", "",
     _w2_only_a_back_swipe_counts),
    ("narrow-no-more", "swipe", "narrowEdgeWidth: CGFloat = 24", "narrowEdgeWidth: CGFloat = 44",
     _w2_only_a_back_swipe_counts),
    # W3
    ("every-door-searches-wiser", "search", "init(searchesLearn: Bool = false,", "init(searchesLearn: Bool = true,",
     _w3_the_other_doors_are_unchanged),
    ("matching-on-every-door", "model", "        if searchesLearn { matchLearnContent() }\n",
     "        matchLearnContent()\n", _w3_the_other_doors_are_unchanged),
    ("rows-wait-for-a-pause", "model", "        $searchText\n            .removeDuplicates()\n",
     "        $searchText\n            .debounce(for: .milliseconds(300), scheduler: RunLoop.main)\n"
     "            .removeDuplicates()\n", _w3_matching_waits_for_nothing_and_is_not_in_a_body),
    ("a-new-article-not-found", "model",
     "            .merge(with: MoneyMovesContentStore.shared.$revision.dropFirst())\n", "",
     _w3_matching_waits_for_nothing_and_is_not_in_a_body),
    ("matched-in-the-body", "search", "hits: viewModel.learnHits,",
     "hits: LearnSearchIndex(entries: LearnSearchContent.entries()).hits(for: trimmedQuery),",
     _w3_matching_waits_for_nothing_and_is_not_in_a_body),
    ("rows-behind-the-spinner", "search", "if viewModel.isLoading && viewModel.learnHits.isEmpty {",
     "if viewModel.isLoading {", _w3_wisers_rows_come_first_and_stay),
    ("nothing-to-find", "search", "        .task { await viewModel.loadLearnContent() }\n", "",
     _w3_wisers_rows_come_first_and_stay),
    ("a-failed-search-clears-wiser", "model", "            results = []\n            answeredQuery = nil\n",
     "            results = []\n            learnHits = []\n            answeredQuery = nil\n",
     _w3_wisers_rows_come_first_and_stay),
    ("nothing-found-under-rows", "model",
     "nothingFoundFor == nil || (learnHits.isEmpty && !learnFindsAnsweredQuery)", "true",
     _w3_nothing_found_speaks_for_the_whole_screen),
    ("nothing-found-one-letter-later", "model",
     "nothingFoundFor == nil || (learnHits.isEmpty && !learnFindsAnsweredQuery)",
     "nothingFoundFor == nil || learnHits.isEmpty", _w3_nothing_found_speaks_for_the_whole_screen),
    ("a-stand-in-lesson", "content",
     "                guard let minutes = store.estimatedMinutes(forLessonTitled: lesson.title) else { continue }\n",
     "                let minutes = lesson.durationMinutes\n", _w3_only_real_pages_are_listed),
    ("a-card-that-opens-nothing", "content",
     "guard let article = store.article(forSlug: move.slug) else { continue }",
     "guard let article = store.article(forSlug: move.slug) ?? store.featuredArticle() else { continue }",
     _w3_only_real_pages_are_listed),
    ("made-up-articles", "content", "LearnViewModel.newestFirst(store.cards())",
     "LearnViewModel.newestFirst(store.cards() + MoneyMove.sampleData)", _w3_only_real_pages_are_listed),
    ("cores-left-out", "content", "        entries += cores()\n", "", _w3_only_real_pages_are_listed),
    ("the-next-book", "content", ".book(curriculumOrder: book.curriculumOrder)",
     ".book(curriculumOrder: book.curriculumOrder + 1)", _w3_a_row_names_the_page_it_opens),
    ("the-next-core", "content", "number: core.number)", "number: core.number + 1)",
     _w3_a_row_names_the_page_it_opens),
    ("no-such-article", "content", ".moneyMove(slug: move.slug)", ".moneyMove(slug: move.title)",
     _w3_a_row_names_the_page_it_opens),
    ("no-such-lesson", "content", ".lesson(title: lesson.title)", ".lesson(title: lesson.description)",
     _w3_a_row_names_the_page_it_opens),
    ("a-core-named-like-its-book", "content", "                    title: core.title,\n",
     "                    title: book.title,\n", _w3_a_row_names_the_page_it_opens),
    ("the-first-core-only", "content", "for core in book.coreChapters {", "for core in book.coreChapters.prefix(1) {",
     _w3_a_row_names_the_page_it_opens),
    ("books-under-cores", "index", "case .book: return .books", "case .book: return .cores",
     _w3_a_row_names_the_page_it_opens),
    ("a-lesson-by-its-line-only", "content", "card.title, card.audioText, card.completionTitle,",
     "card.title, card.completionTitle,", _w3_what_finds_a_page),
    ("an-article-by-its-line-only", "content", "[move.subtitle, category, article.subtitle] + headings",
     "[move.subtitle, category]", _w3_what_finds_a_page),
    ("crypto-in-one-word-only", "content",
     '                if lesson.category == .crypto { texts.append("cryptocurrency") }\n', "", _w3_what_finds_a_page),
    ("a-book-without-its-author", "content", '"\\(book.author) \\(book.description) \\(highlights)"',
     '"\\(book.description) \\(highlights)"', _w3_what_finds_a_page),
    ("the-cut-word-counts", "content", "withoutCutWord(core.description)", "core.description", _w3_what_finds_a_page),
    ("a-whole-last-word-dropped", "content", ", text.dropLast().last?.isPunctuation == false else", " else",
     _w3_what_finds_a_page),
    ("a-search-that-asks-the-server", "content", "        let store = MoneyMovesContentStore.shared\n",
     "        let store = MoneyMovesContentStore.shared\n        Task { await store.prefetch() }\n",
     _w3_what_finds_a_page),
    ("no-page-is-stored", "index",
     "            rows.append(Row(hit: entry.hit, titleWords: titleWords, allWords: allWords))\n",
     "            _ = allWords\n", _w3_the_rule_is_the_one_that_was_run),
    ("no-word-is-read", "index", "        return folded\n            .split { !$0.isLetter && !$0.isNumber }\n"
     "            .map(String.init)\n", "        return []\n", _w3_the_rule_is_the_one_that_was_run),
    ("another-type", "index", "struct LearnSearchIndex {", "struct LearnSearchTable {",
     _w3_the_rule_is_the_one_that_was_run),
    ("mentions-first", "index", "return named + mentioned", "return mentioned + named",
     _w3_the_rule_is_the_one_that_was_run),
    ("whales-find-no-whale", "index", "                || withoutEnding(word).contains { words.contains($0) }\n", "",
     _w3_the_rule_is_the_one_that_was_run),
    ("news-is-new", "index", 'stem.count == 3 && word != "news"', "stem.count == 3",
     _w3_the_rule_is_the_one_that_was_run),
    ("notes-is-not", "index", '(ending.typed == "es" && stem.hasSuffix("x"))', 'ending.typed == "es"',
     _w3_the_rule_is_the_one_that_was_run),
    ("pe-is-no-p-e", "index", "own.union(words(in: joined))", "own", _w3_the_rule_is_the_one_that_was_run),
    ("trading-is-no-trade", "index", '("ing", "e"), ', "", _w3_the_rule_is_the_one_that_was_run),
    ("what-is-a-moat-finds-nothing", "index", '"to", "vs", "what", "whats",', '"to", "vs", "whats",',
     _w3_the_rule_is_the_one_that_was_run),
    ("one-letter-is-enough", "index", "minimumLetters = 2", "minimumLetters = 1",
     _w3_the_rule_is_the_one_that_was_run),
    ("a-curly-apostrophe", "index", '["\'", "’", "‘",', '["\'", "‘",', _w3_the_rule_is_the_one_that_was_run),
    ("the-long-line-on-a-card", "articles", "subtitle: cardSubtitle ?? subtitle,", "subtitle: subtitle,",
     _w3_the_run_is_fed_like_the_app),
    ("another-name-for-battles", "kinds", 'case battles = "Battles"', 'case battles = "Duels"',
     _w3_the_run_is_fed_like_the_app),
    ("another-badge", "badge", 'case .crypto: return "Crypto"', 'case .crypto: return "Digital"',
     _w3_the_run_is_fed_like_the_app),
    ("marks-in-the-words", "cards", 'markup.replacingOccurrences(of: "**", with: "")', "markup",
     _w3_the_run_is_fed_like_the_app),
    ("no-player-on-the-search", "search",
     "        .globalAudioOverlay(token: playerToken, showBottomMiniPlayer: true)\n", "",
     _w3_the_player_stays_on_the_search),
    ("a-player-without-its-bar", "search", "showBottomMiniPlayer: true", "showBottomMiniPlayer: false",
     _w3_the_player_stays_on_the_search),
    ("a-player-of-every-redraw", "search", "@State private var playerToken = UUID().uuidString",
     "private var playerToken: String { UUID().uuidString }", _w3_the_player_stays_on_the_search),
    ("a-swipe-on-the-player-closes-the-search", "search",
     "        .task { await viewModel.prefetchTrending() }\n",
     "        .backSwipe { handleBackTapped() }\n        .task { await viewModel.prefetchTrending() }\n",
     _w3_the_player_stays_on_the_search),
    ("covers-left-out", "search", "        .modifier(SearchLearnCovers(viewModel: viewModel))\n", "",
     _w3_every_row_opens_its_page),
    ("book-without-its-player", "search",
     "                BookDetailView(book: book)\n                    .environmentObject(AudioManager.shared)\n",
     "                BookDetailView(book: book)\n", _w3_every_row_opens_its_page),
    ("lesson-inside-the-search", "search", "            onLessonPicked?(title)\n            dismiss()\n",
     "            viewModel.openLearnHit(hit)\n", _w3_a_lesson_opens_once_on_the_journey),
    ("lesson-lost-on-closing", "learn", "isPresented: $showSearch, onDismiss: openSearchedLesson",
     "isPresented: $showSearch", _w3_a_lesson_opens_once_on_the_journey),
    ("old-lesson-on-see-all", "learn",
     "    private func handleSeeAllJourney() {\n        lessonToOpen = nil\n",
     "    private func handleSeeAllJourney() {\n", _w3_a_lesson_opens_once_on_the_journey),
    ("lesson-over-a-push", "learn",
     "            searchedLesson = nil   // or closing the search would open the lesson\n", "",
     _w3_a_lesson_opens_once_on_the_journey),
    ("lesson-opens-again", "journey",
     "        guard !Task.isCancelled, let title = requestedLesson else { return }\n        requestedLesson = nil\n",
     "        guard !Task.isCancelled, let title = requestedLesson else { return }\n",
     _w3_a_lesson_opens_once_on_the_journey),
    ("lesson-over-a-push-on-the-journey", "journey",
     "            requestedLesson = nil\n            showChat = false\n", "            showChat = false\n",
     _w3_a_lesson_opens_once_on_the_journey),
    ("a-book-in-recent-searches", "model",
     "            openedBook = LibraryBook.sampleData.first { $0.curriculumOrder == order }\n",
     "            openedBook = LibraryBook.sampleData.first { $0.curriculumOrder == order }\n"
     '            history.record(ticker: hit.title, name: hit.title, rawType: "stock")\n',
     _w3_a_wiser_row_is_no_ticker_search),
    ("a-fund-is-no-company", "companies", '"Companies, Funds & Coins"', '"Companies"', _w3_the_words_on_the_screen),
    ("all-97-at-once", "section", "        .onChange(of: searchText) { openGroups = [] }\n", "",
     _w3_a_long_list_folds),
    ("one-row-behind-a-button", "section", "found.count > Self.foldedCount + 1", "found.count > Self.foldedCount",
     _w3_a_long_list_folds),
    ("a-rule-nobody-runs", "index", "import Foundation\n", "import Foundation\nimport SwiftUI\n",
     _w3_the_rule_stays_executable),
    ("a-list-nobody-runs", "content", "import Foundation\n", "import Foundation\nimport SwiftUI\n",
     _w3_the_rule_stays_executable),
    # W4
    ("continue-beside-a-lock", "book",
     "        if entitlement.offersPlan(for: bookAudioEpisode) {\n"
     '            return "Listen with Pro"\n        } else if showsPause {\n',
     "        if showsPause {\n", _w4_a_locked_book_offers_the_plan_first),
    ("a-book-offers-pro-to-pro", "book", "if entitlement.offersPlan(for: bookAudioEpisode) {",
     "if entitlement.isLocked(bookAudioEpisode) {", _w4_a_locked_book_offers_the_plan_first),
    ("an-article-offers-pro-to-pro", "play", "Text(entitlement.offersPlan(for: episode)",
     "Text(entitlement.isLocked(episode)", _w4_a_locked_book_offers_the_plan_first),
    ("everybody-is-offered-the-plan", "entitlement", "        tierIsKnown && isLocked(episode)\n",
     "        isLocked(episode)\n", _w4_no_padlock_before_the_plan_is_known),
    ("a-core-offers-pro-to-pro", "reader", "Image(systemName: entitlement.offersPlan(for: bookEpisode)",
     "Image(systemName: entitlement.isLocked(bookEpisode)", _w4_no_padlock_before_the_plan_is_known),
    ("voiceover-offers-pro-to-pro", "reader", "if entitlement.offersPlan(for: bookEpisode) { return",
     "if entitlement.isLocked(bookEpisode) { return", _w4_no_padlock_before_the_plan_is_known),
    ("a-small-padlock-for-pro", "play", "{ entitlement.offersPlan(for: episode) }", "{ entitlement.isLocked(episode) }",
     _w4_no_padlock_before_the_plan_is_known),
    ("nobody-is-told-the-plan-is-known", "entitlement", "@Published private(set) var tierIsKnown",
     "private(set) var tierIsKnown", _w4_the_buttons_learn_the_plan),
    ("a-redraw-with-every-profile", "entitlement", "if !tierIsKnown { tierIsKnown = true }", "tierIsKnown = true",
     _w4_the_buttons_learn_the_plan),
    ("free-is-never-known", "entitlement",
     "        if !tierIsKnown { tierIsKnown = true }   // every profile read ends here\n"
     "        let unlocked = (tier == .pro || tier == .premium)\n"
     "        guard unlocked != isUnlocked else { return }\n",
     "        let unlocked = (tier == .pro || tier == .premium)\n"
     "        guard unlocked != isUnlocked else { return }\n"
     "        if !tierIsKnown { tierIsKnown = true }\n", _w4_the_buttons_learn_the_plan),
    ("the-next-account-is-known", "entitlement", "        update(tier: .free)\n        tierIsKnown = false\n",
     "        update(tier: .free)\n", _w4_the_buttons_learn_the_plan),
    ("book-lock-off-center", "book", ".offset(x: showsPause || entitlement.offersPlan(for: bookAudioEpisode) ? 0 : 2)",
     ".offset(x: showsPause ? 0 : 2)", _w4_a_lock_is_centered),
    ("article-lock-off-center", "play", ".offset(x: showsPause || entitlement.offersPlan(for: episode) ? 0 : 2)",
     ".offset(x: showsPause ? 0 : 2)", _w4_a_lock_is_centered),
]


@pytest.mark.parametrize("key,old,new,guard", [m[1:] for m in _MUTATIONS], ids=[m[0] for m in _MUTATIONS])
def test_each_mutation_is_killed(key, old, new, guard):
    sources = _sources()
    assert sources[key].count(old) == 1, (
        f"`{old[:60]!r}` occurs {sources[key].count(old)}x in {_PATHS[key].name}: re-derive this mutation")
    guard(sources)
    sources[key] = sources[key].replace(old, new, 1)
    with pytest.raises(AssertionError):
        guard(sources)


def test_every_guard_has_a_mutation():
    assert {mutation[4] for mutation in _MUTATIONS} == set(_GUARDS) and len(_GUARDS) >= 24


@pytest.mark.parametrize("name,old,new,sweep", [
    ("BookLibraryView.swift", ".backSwipe { dismiss() }", "", test_w2_every_page_without_a_bar_has_a_way_back),
    ("LearnView.swift", "SearchView(searchesLearn: true, onLessonPicked: { searchedLesson = $0 })", "SearchView()",
     test_w3_only_wiser_searches_its_own_content),
    ("HomeDashboardView.swift", "SearchView()", "SearchView(searchesLearn: true)",
     test_w3_only_wiser_searches_its_own_content),
    ("CryptoDetailView.swift", ".sheet(isPresented: $showTechnicalAnalysisDetail)",
     ".fullScreenCover(isPresented: $showTechnicalAnalysisDetail)", test_w2_the_exceptions_are_what_they_say),
    ("MoneyMovesDetailView.swift", ".navigationBarHidden(true)", '.navigationBarHidden(true).help("Listen with Pro")',
     test_w4_no_other_button_offers_the_plan),
    ("PlayAudioButton.swift", "{ entitlement.offersPlan(for: episode) }", "{ entitlement.isLocked(episode) }",
     test_w4_no_view_draws_the_lock_by_itself),
], ids=["a-page-loses-its-swipe", "wiser-searches-companies-only", "home-searches-wiser", "a-sheet-becomes-a-page",
        "a-third-offer", "a-lock-of-its-own"])
def test_each_sweep_notices(monkeypatch, name, old, new, sweep):
    """The sweeps read the whole app from disk, so their mistakes are planted in the reading."""
    real = Path.read_text
    assert real(next(_VIEWS.rglob(name)), encoding="utf-8").count(old) == 1, f"re-derive: {old}"
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (
        real(self, *a, **k).replace(old, new) if self.name == name else real(self, *a, **k)))
    with pytest.raises(AssertionError):
        sweep()
