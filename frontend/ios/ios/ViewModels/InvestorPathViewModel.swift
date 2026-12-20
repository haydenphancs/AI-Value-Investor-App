// note
//  InvestorJourneyViewModel.swift
//  ios
// 
//  ViewModel for The Investor Journey screen - MVVM Architecture
//

import Foundation
import Combine

@MainActor
class InvestorJourneyViewModel: ObservableObject {
    // MARK: - Published Properties
    @Published var journeyData: InvestorJourneyData?
    @Published var studySchedule: StudySchedule = .defaultSchedule
    @Published var quote: InvestorQuote = .buffettQuote
    @Published var isLoading: Bool = false
    @Published var error: String?
    @Published var selectedLesson: Lesson?
    @Published var showLessonStory: Bool = false

    // MARK: - Progress State
    /// Completion is owned by the shared `JourneyProgressStore` (single source of truth shared
    /// with the Learn-tab card). This VM reads it at its explicit rebuild points, plus when the
    /// store changes with no story open (see `init`), so an open lesson story is never disturbed
    /// mid-lesson.
    private var progress: JourneyProgressStore { .shared }
    private var cancellables = Set<AnyCancellable>()

    // MARK: - Computed Properties
    var totalLessonsCompleted: Int {
        journeyData?.totalLessonsCompleted ?? 0
    }

    var totalLessons: Int {
        journeyData?.totalLessons ?? 0
    }

    var levels: [LevelProgress] {
        journeyData?.levels ?? []
    }

    // MARK: - Initialization
    init() {
        loadData()
        // Progress can finish syncing after this screen's last rebuild, which left a returning
        // learner on "0 completed". `receive(on:)` because @Published emits before the new value
        // is stored, and the rebuild reads the store. An open story is skipped: closing it rebuilds.
        JourneyProgressStore.shared.$completedTitles
            .dropFirst()
            .removeDuplicates()
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in
                guard let self, !self.showLessonStory else { return }
                self.rebuildJourney()
            }
            .store(in: &cancellables)
    }

    // MARK: - Data Loading
    func loadData() {
        isLoading = true

        // Build the journey immediately — progress on first paint, no network blocking the
        // screen. Durations are content-derived once the bundled lessons are in; the store
        // decodes those off the main thread, almost always well before this screen opens.
        rebuildJourney()
        isLoading = false

        // Rebuild once the bundled lessons are in (a no-op wait after the first time), then
        // refresh authored content (cards + media URLs) from the backend in the background so
        // it's ready when a lesson is opened; rebuild once it lands in case durations refine.
        Task { [weak self] in
            await JourneyContentStore.shared.bundledContentLoaded()
            self?.rebuildJourney()
            await JourneyContentStore.shared.prefetch()
            self?.rebuildJourney()
        }
    }

    /// Pull to refresh. `forceRefresh`, not `prefetch`, which does nothing once a load succeeded.
    /// No `isLoading`: it draws a full-screen overlay on top of the system's refresh spinner.
    func refresh() async {
        // The progress too: lessons finished on another phone, and a completion whose upload failed.
        async let content: Void = JourneyContentStore.shared.forceRefresh()
        async let completed: Void = JourneyProgressStore.shared.hydrate()
        _ = await (content, completed)
        rebuildJourney()
    }

    // MARK: - Actions
    func selectLesson(_ lesson: Lesson) {
        selectedLesson = lesson
        showLessonStory = true
    }

    /// The lesson to offer when `lesson` is finished: the first one, in the journey's order, that is
    /// neither done nor the one just read. Nil when there is none.
    func nextLessonTitle(after lesson: Lesson) -> String? {
        levels.flatMap(\.lessons).first {
            $0.title != lesson.title && !progress.isCompleted($0.title)
        }?.title
    }

    /// Opens a lesson by title, from the CURRENT levels: `Lesson` values are rebuilt after every lesson.
    func selectLesson(titled title: String) {
        guard let lesson = levels.flatMap(\.lessons).first(where: { $0.title == title }) else { return }
        selectLesson(lesson)
    }

    func dismissLessonStory() {
        showLessonStory = false
        selectedLesson = nil
    }

    /// The story cover's `onDismiss`: every way it closes ends here — its own close button, a
    /// CTA, Ask AI, and a widget or push tap's presentation reset, which only flips
    /// `showLessonStory`. A lesson may have just been completed inside the story, so the grid
    /// and progress are rebuilt here rather than in `dismissLessonStory`, which the reset skips.
    func lessonStoryDidClose() {
        selectedLesson = nil
        rebuildJourney()
    }

    /// Generate story content for a lesson
    func getStoryContent(for lesson: Lesson) -> LessonStoryContent {
        // Find the level containing this lesson
        let levelInfo = findLevelForLesson(lesson)

        // Prefer authored content (bundled cards + pre-recorded AI narration) when available;
        // otherwise fall back to the generated sample cards for not-yet-authored lessons.
        let cards = JourneyContentStore.shared.cards(forLessonTitled: lesson.title)
            ?? generateCardsForLesson(lesson)

        return LessonStoryContent(
            lessonLabel: "LESSON \(levelInfo.lessonIndex + 1): \(lesson.title.uppercased())",
            lessonTitle: lesson.title,
            lessonNumber: levelInfo.lessonIndex + 1,
            totalLessonsInLevel: levelInfo.totalInLevel,
            estimatedMinutes: lesson.durationMinutes,
            cards: cards
        )
    }

    private func findLevelForLesson(_ lesson: Lesson) -> (level: JourneyLevel, lessonIndex: Int, totalInLevel: Int) {
        // Match by title: Lesson.id is regenerated on every rebuild, title is the stable key.
        for levelProgress in levels {
            if let index = levelProgress.lessons.firstIndex(where: { $0.title == lesson.title }) {
                return (levelProgress.level, index, levelProgress.lessons.count)
            }
        }
        return (.foundation, 0, 1)
    }

    private func generateCardsForLesson(_ lesson: Lesson) -> [LessonTopicCard] {
        // Generate appropriate cards based on the lesson
        // This is sample content - in production, this would come from a CMS or backend
        var cards: [LessonTopicCard] = []

        // Title card
        cards.append(.titleCard(
            title: lesson.title,
            subtitle: generateHighlightedSubtitle(from: lesson.description),
            audioText: lesson.description
        ))

        // Add 2-3 content cards based on the lesson
        let contentCards = generateContentCards(for: lesson)
        cards.append(contentsOf: contentCards)

        // Completion card
        cards.append(.completionCard(
            title: "You're ready.",
            subtitle: "You've learned the core idea. Practice with a real stock to reinforce it.",
            ctaDestination: determineCTADestination(for: lesson)
        ))

        return cards
    }

    private func generateHighlightedSubtitle(from description: String) -> [HighlightedTextSegment] {
        // Find a key word to highlight (first word or important term)
        let words = description.split(separator: " ")
        guard let firstWord = words.first else {
            return [.init(description)]
        }

        let rest = description.dropFirst(firstWord.count + 1)
        return [
            .init(String(firstWord), highlighted: true),
            .init(" " + rest)
        ]
    }

    private func generateContentCards(for lesson: Lesson) -> [LessonTopicCard] {
        // Generate content based on lesson title
        // This provides meaningful sample content for each lesson type
        switch lesson.title {
        case "The Quality Compounder":
            return [
                .contentCard(
                    content: [
                        .init("Price is what the "),
                        .init("market", highlighted: true),
                        .init(" asks. Value is what the business is worth. The gap between them is where investing opportunities are found.")
                    ],
                    audioText: "Price is what the market asks. Value is what the business is worth. The gap between them is where investing opportunities are found."
                ),
                .contentCard(
                    content: [
                        .init("Price "),
                        .init("changes", highlighted: true),
                        .init(" with emotion. Value is anchored in fundamentals. Knowing the difference helps you invest, not speculate.")
                    ],
                    audioText: "Price changes with emotion. Value is anchored in fundamentals. Knowing the difference helps you invest, not speculate."
                )
            ]
        case "Compound Interest":
            return [
                .contentCard(
                    content: [
                        .init("Your money "),
                        .init("grows", highlighted: true),
                        .init(" on itself. Interest earns interest, creating a snowball effect over time.")
                    ],
                    audioText: "Your money grows on itself. Interest earns interest, creating a snowball effect over time."
                ),
                .contentCard(
                    content: [
                        .init("Time is your greatest "),
                        .init("ally", highlighted: true),
                        .init(". The earlier you start, the more powerful the compounding effect becomes.")
                    ],
                    audioText: "Time is your greatest ally. The earlier you start, the more powerful the compounding effect becomes."
                )
            ]
        case "Mr. Market":
            return [
                .contentCard(
                    content: [
                        .init("Imagine a "),
                        .init("moody", highlighted: true),
                        .init(" business partner who offers to buy or sell his share every day at different prices.")
                    ],
                    audioText: "Imagine a moody business partner who offers to buy or sell his share every day at different prices."
                ),
                .contentCard(
                    content: [
                        .init("You're not "),
                        .init("obligated", highlighted: true),
                        .init(" to trade with Mr. Market. Only act when the price is in your favor.")
                    ],
                    audioText: "You're not obligated to trade with Mr. Market. Only act when the price is in your favor."
                )
            ]
        default:
            // Generic content for other lessons
            return [
                .contentCard(
                    content: [
                        .init("Understanding this "),
                        .init("concept", highlighted: true),
                        .init(" is essential for making informed investment decisions.")
                    ],
                    audioText: "Understanding this concept is essential for making informed investment decisions."
                ),
                .contentCard(
                    content: [
                        .init("Apply this "),
                        .init("knowledge", highlighted: true),
                        .init(" to analyze real stocks and build your investment skills.")
                    ],
                    audioText: "Apply this knowledge to analyze real stocks and build your investment skills."
                )
            ]
        }
    }

    private func determineCTADestination(for lesson: Lesson) -> LessonCTADestination {
        // Determine appropriate CTA based on lesson content
        switch lesson.title {
        case "Key Statistics", "The Income Statement", "The Balance Sheet", "Cash Flow is King":
            return .analyzeStock
        case "Portfolio Gardening":
            return .viewPortfolio
        default:
            return .analyzeStock
        }
    }

    /// The book the Journey's "want to go deeper?" card offers.
    ///
    /// This replaces a `print()` stub that shipped as a DEAD BUTTON: tapping the card
    /// logged a line in debug and did nothing in release. Presentation lives in the view
    /// (a ViewModel cannot present a cover), so this exposes only the data — and being
    /// one value means the card's label and the chat's seed can no longer disagree.
    let deepDiveBook = JourneyDeepDiveBook(
        title: "The Intelligent Investor",
        author: "Benjamin Graham",
        curriculumOrder: 2
    )

    func updateMorningSessionTime(_ date: Date) {
        studySchedule.morningSessionTime = date
        saveSchedule()
    }

    func updateReviewTime(_ date: Date) {
        studySchedule.reviewTime = date
        saveSchedule()
    }

    func toggleDailyReminder(_ enabled: Bool) {
        studySchedule.dailyReminderEnabled = enabled
        saveSchedule()
    }

    // MARK: - Private Methods
    private func saveSchedule() {
        // Save schedule to persistent storage
        print("Schedule updated: Daily reminder \(studySchedule.dailyReminderEnabled ? "enabled" : "disabled")")
        print("Morning session: \(studySchedule.formattedMorningTime)")
        print("Review time: \(studySchedule.formattedReviewTime)")
    }

    // MARK: - Level Access
    func getLevelProgress(for level: JourneyLevel) -> LevelProgress? {
        levels.first { $0.level == level }
    }

    // MARK: - Progress Tracking

    /// Record that the learner finished the currently-open lesson. Persists immediately so
    /// progress survives restarts; the visible grid + progress refresh on dismiss (so we don't
    /// disturb the lesson view that's still on screen).
    func markSelectedLessonCompleted() {
        guard let title = selectedLesson?.title else { return }
        progress.markCompleted(title)
    }

    // MARK: - Journey Assembly

    private func rebuildJourney() {
        journeyData = buildJourneyData()
    }

    /// Single source of truth for the screen: the static lesson catalog overlaid with real
    /// per-lesson durations (computed from content) and completion status (from persistence).
    /// Exactly one not-yet-completed lesson is flagged `.upNext` — the global next lesson.
    /// The catalog itself, server or bundled, is `JourneyContentStore.catalogLevels()`.
    private func buildJourneyData() -> InvestorJourneyData {
        var assignedUpNext = false
        let completedSet = progress.completedTitles
        let builtLevels: [LevelProgress] = JourneyContentStore.shared.catalogLevels().map { base in
            let lessons: [Lesson] = base.lessons.map { lesson in
                let status: LessonStatus
                if completedSet.contains(lesson.title) {
                    status = .completed
                } else if !assignedUpNext {
                    status = .upNext
                    assignedUpNext = true
                } else {
                    status = .notStarted
                }
                // Content-derived estimate wins; then the catalog's own figure. Floored at 1 so a
                // server row that omits `duration_minutes` renders "1 min" rather than "0 min" —
                // the remote catalog can supply 0, the bundled one never does.
                let minutes = max(
                    1,
                    JourneyContentStore.shared.estimatedMinutes(forLessonTitled: lesson.title)
                        ?? lesson.durationMinutes
                )
                return Lesson(
                    title: lesson.title,
                    description: lesson.description,
                    durationMinutes: minutes,
                    status: status,
                    category: lesson.category
                )
            }
            return LevelProgress(level: base.level, lessons: lessons)
        }
        let completed = builtLevels.reduce(0) { $0 + $1.completedCount }
        let total = builtLevels.reduce(0) { $0 + $1.totalCount }
        return InvestorJourneyData(
            levels: builtLevels,
            totalLessonsCompleted: completed,
            totalLessons: total
        )
    }
}
