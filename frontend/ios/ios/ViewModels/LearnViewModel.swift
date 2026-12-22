//
//  LearnViewModel.swift
//  ios
//
//  ViewModel for Learn (Wiser) screen - MVVM Architecture
//

import Foundation
import Combine

@MainActor
class LearnViewModel: ObservableObject {
    // MARK: - Published Properties
    @Published var currentLevel: InvestorLevel = .foundation
    /// Levels with every lesson done, in any order.
    @Published private(set) var completedLevels: Set<InvestorLevel> = []
    /// The journey's lesson count once ALL are done, else nil. A lesson added later clears it.
    @Published private(set) var finishedJourneyLessons: Int?
    @Published var journeyTrack: JourneyTrack?
    @Published var nextLesson: NextLesson?
    @Published var moneyMoves: [MoneyMove] = []
    @Published var books: [EducationBook] = []
    @Published var discussions: [CommunityDiscussion] = []
    // NOTE: no `creditBalance` here on purpose. This used to be hardcoded to
    // `47 credits, renews Jan 1 2025` — a fabricated balance shown to every user
    // that contradicted the real one on Research and Profile. The Learn screen renders
    // no balance at all now; the surfaces that do (Research, Account, Buy Credits) read
    // `AppState.user.credits`, the single source.
    @Published var isLoading: Bool = false
    @Published var error: String?
    @Published var searchText: String = ""

    private var cancellables = Set<AnyCancellable>()
    /// Latched by the tab's first activation (`loadContentIfNeeded`), so the rows load once.
    private var hasStartedContentLoad = false

    // MARK: - Initialization
    init() {
        // NO `loadMockData()` here. `ContentView` mounts all five tabs at cold launch, so a load
        // in `init` filled the Money Moves and Books rows of a HIDDEN Wiser tab, and their
        // `AsyncImage` covers went to the network in the launch window, around the tab's
        // `.task(id: isActiveTab)` gate (Sentry CAYDEX-APPLE-IOS-T, 1.04 (17): a 2-2.8 s
        // "App Hang Non Fully Blocked" at a cold launch from a tapped push). The rows now load
        // on the tab's first activation — `LearnContentView` calls `loadContentIfNeeded()`.

        // The journey card is derived from the shared completion store and rebuilt whenever a
        // lesson is finished anywhere (e.g. inside the full-screen journey), so the two surfaces
        // always agree. Build once now for an instant, correct first paint.
        rebuildJourney()
        JourneyProgressStore.shared.$completedTitles
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in self?.rebuildJourney() }
            .store(in: &cancellables)
        // ...and whenever the server's lesson catalog lands, which can differ from the compiled one.
        // `receive(on:)` as above: `@Published` emits before the new value is stored.
        JourneyContentStore.shared.$revision
            .dropFirst()
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in self?.rebuildJourney() }
            .store(in: &cancellables)
        // The Journey store decodes its bundled lessons off the main thread, so the build above
        // can predate them (no content-derived minutes yet). Rebuild once they are in.
        Task { [weak self] in
            await JourneyContentStore.shared.bundledContentLoaded()
            self?.rebuildJourney()
        }

        // NOTE: there is deliberately no `MoneyMovesProgressStore.$completed` subscription here.
        // It used to re-sort the row on completion, back when completed moves slid to the end.
        // The row is ordered purely by date now (the section is labelled "Most Recent"), so
        // that sink would be an identity function that still republishes `@Published moneyMoves`
        // — forcing a full LearnView body pass and 16 card bodies on every completion, for no
        // visible change. `MoneyMoveCard` observes the store itself, so its checkmark still
        // updates live.
    }

    // MARK: - Data Loading

    /// Load the Money Moves / Books / Discussions rows the FIRST time the tab is shown, and never
    /// again on a later activation (a pull-to-refresh still reloads through `refresh()`). Called
    /// from `LearnContentView`'s `.task(id: isActiveTab)` after its `guard isActiveTab`, which
    /// also covers Wiser being the first tab shown at launch.
    func loadContentIfNeeded() {
        guard !hasStartedContentLoad else { return }
        hasStartedContentLoad = true
        loadMockData()
    }

    func loadMockData() {
        // No artificial delay and no loading scrim. The old 300 ms "simulated network delay"
        // ran on a hidden tab at launch; now that this runs on the tab's first activation it
        // would flash `LoadingOverlay` over a screen the user just opened.
        // Journey progress is NOT loaded here — it's derived live from the shared completion
        // store via rebuildJourney() (see init).
        Task { [weak self] in
            // The store decodes its bundled catalog off the main thread; wait for it so the row's
            // first paint is the authored cards, not only the sample placeholders.
            await MoneyMovesContentStore.shared.bundledContentLoaded()
            guard let self else { return }
            self.loadMoneyMoves()
            self.loadBooks()
            self.loadDiscussions()
            self.isLoading = false
        }
    }

    /// Pull-to-refresh. `forceRefresh`, not `prefetch`: the stores latch after their first load, so
    /// a prefetch here sent nothing and a newly published piece never appeared before a relaunch.
    /// No `isLoading`: the system's refresh spinner is already on screen.
    func refresh() async {
        let moneyMovesStore = MoneyMovesContentStore.shared
        let journeyStore = JourneyContentStore.shared
        async let moneyMovesContent: Void = moneyMovesStore.forceRefresh()
        async let journeyContent: Void = journeyStore.forceRefresh()
        _ = await (moneyMovesContent, journeyContent)
        loadMockData()
        rebuildJourney()
        await JourneyProgressStore.shared.hydrate()
        await MoneyMovesProgressStore.shared.hydrate()
        // The Books progress card is on this screen too: pulling down must bring in cores
        // finished on another device (2026-12-21), as it does for the other two kinds.
        await BookProgressStore.shared.hydrate()
        await BookmarkStore.shared.hydrate()
    }

    /// Upgrade the Money Moves row to fresh backend content. First paint is the bundled catalog
    /// (see `loadMockData`), then this swaps in /learn/money-moves. Safe to call
    /// repeatedly — the store prefetches once per session. Mirrors MoneyMovesDetailView.
    func prefetchMoneyMoves() async {
        await MoneyMovesContentStore.shared.prefetch()
        loadMoneyMoves()
    }

    /// Fetch the server's lesson catalog for the journey card (once per session, in the store).
    /// The `$revision` subscription in `init` rebuilds the card when it lands.
    func prefetchJourney() async {
        await JourneyContentStore.shared.prefetch()
    }

    // MARK: - Journey Progress (shared with the full-screen journey)

    /// Rebuild the Learn-tab journey card from the shared completion store over the lesson
    /// catalog (`JourneyContentStore.catalogLevels()`: the server's, else the compiled one). The
    /// card tracks the *current level* — the one holding the global next-incomplete lesson — so
    /// its lit badge advances Foundation → Analyst → … as levels finish. Mirrors the full-screen
    /// journey so both always agree.
    private func rebuildJourney() {
        let completed = JourneyProgressStore.shared.completedTitles
        let levels = JourneyContentStore.shared.catalogLevels()

        // Current level = first level with an unfinished lesson; if all done, the final level.
        let activeLevel = levels.first { level in
            level.lessons.contains { !completed.contains($0.title) }
        } ?? levels.last

        guard let active = activeLevel else {
            journeyTrack = nil
            nextLesson = nil
            return
        }

        currentLevel = investorLevel(for: active.level)
        completedLevels = Set(levels.filter { level in
            !level.lessons.isEmpty && level.lessons.allSatisfy { completed.contains($0.title) }
        }.map { investorLevel(for: $0.level) })
        let allLessons = levels.flatMap(\.lessons)
        finishedJourneyLessons = allLessons.allSatisfy { completed.contains($0.title) } ? allLessons.count : nil

        // The first unfinished lesson in the active level is the global next lesson.
        let next = active.lessons.first { !completed.contains($0.title) }

        let items: [JourneyItem] = active.lessons.enumerated().map { index, lesson in
            JourneyItem(
                title: lesson.title,
                isCompleted: completed.contains(lesson.title),
                isActive: lesson.title == next?.title,
                stepNumber: index + 1
            )
        }

        journeyTrack = JourneyTrack(
            level: currentLevel,
            completedCount: active.lessons.filter { completed.contains($0.title) }.count,
            totalCount: active.lessons.count,
            items: items
        )

        // Next-lesson detail (kept in sync even though this screen doesn't render it today).
        if let next {
            nextLesson = NextLesson(
                journeyNumber: active.level.rawValue,
                journeyTitle: active.level.title,
                lessonTitle: next.title,
                lessonDescription: next.description,
                estimatedMinutes: JourneyContentStore.shared.estimatedMinutes(forLessonTitled: next.title)
                    ?? next.durationMinutes,
                chapterCount: active.lessons.count
            )
        } else {
            nextLesson = nil
        }
    }

    /// Map the full-journey level enum onto the Learn-tab's level enum.
    private func investorLevel(for level: JourneyLevel) -> InvestorLevel {
        switch level {
        case .foundation: return .foundation
        case .analysis:   return .analyst
        case .strategies: return .strategist
        case .mastery:    return .master
        }
    }

    // MARK: - Private Loaders
    private func loadMoneyMoves() {
        // Authored catalog (backend → bundled, via MoneyMovesContentStore). Adding an article
        // server-side makes its card appear here with no app update. The sample cards stand in
        // ONLY when nothing decoded at all: filling them in by title brought a renamed article's
        // old card back beside the new one. Mirrors MoneyMovesDetailView.
        let authored = MoneyMovesContentStore.shared.cards()
        let cards = authored.isEmpty ? MoneyMove.sampleData : authored
        moneyMoves = Self.newestFirst(cards)
    }

    /// Newest first, full stop — the ONE sorter, shared with `MoneyMovesDetailView`.
    ///
    /// This used to be `sortedIncompleteFirst`: unread moves on the left, completed ones at the
    /// end, newest-first nested inside each group. That was dropped when the section was
    /// labelled "Most Recent", because the two keys disagreed the moment a reader finished the
    /// newest article — it slid to the tail of a row that claims to be ordered by recency.
    ///
    /// The cost is real and worth naming: finishing an article no longer moves it, so the
    /// checkmark is now the only completion feedback in the row.
    ///
    /// `sorted(by:)` is not stable in Swift, so the date comparison falls back to the title to
    /// keep a deterministic order among same-day articles rather than letting them shuffle
    /// between renders.
    static func newestFirst(_ cards: [MoneyMove]) -> [MoneyMove] {
        cards.sorted {
            $0.createdAt == $1.createdAt ? $0.title < $1.title : $0.createdAt > $1.createdAt
        }
    }

    private func loadBooks() {
        books = EducationBook.sampleData
    }

    private func loadDiscussions() {
        discussions = CommunityDiscussion.sampleData
    }


    // MARK: - Actions
    func continueJourney() {
        print("Continue journey tapped")
    }

    func startLesson(_ lesson: NextLesson) {
        print("Start lesson: \(lesson.lessonTitle)")
    }

    func openMoneyMove(_ moneyMove: MoneyMove) {
        print("Open money move: \(moneyMove.title)")
    }

    func openBook(_ book: EducationBook) {
        print("Open book: \(book.title)")
    }

    func openDiscussion(_ discussion: CommunityDiscussion) {
        print("Open discussion by: \(discussion.authorName)")
    }

}
