//
//  InvestorJourneyModels.swift
//  ios
//
//  Data models for The Investor Journey screen
//

import Foundation
import SwiftUI

// MARK: - Lesson Status
enum LessonStatus: String, CaseIterable {
    case completed = "Completed"
    case upNext = "Up Next"
    case notStarted = "Not Started"

    var color: Color {
        switch self {
        case .completed: return AppColors.bullish
        case .upNext: return AppColors.primaryBlue
        case .notStarted: return AppColors.textMuted
        }
    }
}

// MARK: - Lesson Category
enum LessonCategory {
    case standard
    case crypto

    var badgeText: String? {
        switch self {
        case .crypto: return "Crypto"
        case .standard: return nil
        }
    }

    var badgeColor: Color {
        return AppColors.caution
    }
}

// MARK: - Lesson
/// The book offered by the Journey's "want to go deeper?" card.
///
/// A named type rather than a tuple so the card's label and the chat seed read from one
/// value — those were two separate hardcoded strings, behind a button that did nothing.
struct JourneyDeepDiveBook {
    let title: String
    let author: String
    /// Identifies the book to the backend (its `LibraryBook.curriculumOrder`), so the chat
    /// grounds on the right study guide and gets the right method voice. Carried here for
    /// the same reason the title is: one value, so the card and the chat cannot disagree.
    let curriculumOrder: Int
}


struct Lesson: Identifiable {
    let id = UUID()
    let title: String
    let description: String
    let durationMinutes: Int
    let status: LessonStatus
    let category: LessonCategory

    var formattedDuration: String {
        "\(durationMinutes) min"
    }

    init(
        title: String,
        description: String,
        durationMinutes: Int,
        status: LessonStatus = .notStarted,
        category: LessonCategory = .standard
    ) {
        self.title = title
        self.description = description
        self.durationMinutes = durationMinutes
        self.status = status
        self.category = category
    }
}

// MARK: - Journey Level
enum JourneyLevel: Int, CaseIterable {
    case foundation = 1
    case analysis = 2
    case strategies = 3
    case mastery = 4

    var title: String {
        switch self {
        case .foundation: return "Foundation"
        case .analysis: return "Analysis"
        case .strategies: return "Strategies"
        case .mastery: return "Mastery"
        }
    }

    var tagline: String {
        switch self {
        case .foundation: return "Your financial fortress starts here"
        case .analysis: return "The rules Wall Street plays by"
        case .strategies: return "The playbooks that built empires"
        case .mastery: return "Think like legendary investors"
        }
    }

    var iconName: String {
        switch self {
        case .foundation: return "🌱"
        case .analysis: return "📊"
        case .strategies: return "⚡"
        case .mastery: return "👑"
        }
    }

    var color: Color {
        switch self {
        case .foundation: return AppColors.bullish
        case .analysis: return AppColors.primaryBlue
        case .strategies: return AppColors.alertPurple
        case .mastery: return AppColors.neutral
        }
    }
}

// MARK: - Level Progress
struct LevelProgress: Identifiable {
    /// New on every rebuild, like `Lesson.id`: never a scroll target or a `ForEach` identity.
    /// `level` and `Lesson.title` are the stable keys.
    let id = UUID()
    let level: JourneyLevel
    let lessons: [Lesson]

    var completedCount: Int {
        lessons.filter { $0.status == .completed }.count
    }

    var totalCount: Int {
        lessons.count
    }

    var progress: Double {
        guard totalCount > 0 else { return 0 }
        return Double(completedCount) / Double(totalCount)
    }

    var formattedProgress: String {
        "\(completedCount)/\(totalCount)"
    }

    var isUnlocked: Bool {
        // Level is unlocked if it's Foundation, or previous level has some progress
        level == .foundation || completedCount > 0
    }

    var firstIncompleteLessonId: UUID? {
        lessons.first(where: { $0.status != .completed })?.id
    }
}

// MARK: - Investor Journey Data
struct InvestorJourneyData {
    let levels: [LevelProgress]
    let totalLessonsCompleted: Int
    let totalLessons: Int

    var overallProgress: Double {
        guard totalLessons > 0 else { return 0 }
        return Double(totalLessonsCompleted) / Double(totalLessons)
    }

    var formattedOverallProgress: String {
        "\(totalLessonsCompleted)/\(totalLessons) Lessons Completed"
    }
}

// MARK: - Study Schedule
struct StudySchedule {
    var dailyReminderEnabled: Bool
    var morningSessionTime: Date
    var reviewTime: Date

    var formattedMorningTime: String {
        let formatter = DateFormatter()
        formatter.dateFormat = "h:mm a"
        return formatter.string(from: morningSessionTime)
    }

    var formattedReviewTime: String {
        let formatter = DateFormatter()
        formatter.dateFormat = "h:mm a"
        return formatter.string(from: reviewTime)
    }
}

// `struct InvestorQuote` lives in InvestorQuoteModels.swift (it gained a source/year for the
// brand cover's weekly quote); `.buffettQuote` below still backs the Journey card.

// MARK: - Sample Data
extension InvestorJourneyData {
    static let sampleData: InvestorJourneyData = {
        let foundationLessons = [
            Lesson(
                title: "Compound Interest",
                description: "See how earning returns on your returns makes savings snowball over time.",
                durationMinutes: 3,
                status: .completed
            ),
            Lesson(
                title: "Stock vs. Business",
                description: "Learn to think like an owner, not a trader. The fundamental shift.",
                durationMinutes: 4,
                status: .upNext
            ),
            Lesson(
                title: "Mr. Market",
                description: "How the market works. Meet the moody partner who offers to buy or sell every day.",
                durationMinutes: 5,
                status: .notStarted
            ),
            Lesson(
                title: "Risk and Reward are Linked",
                description: "Two sides of the same coin. Understanding how they trade off is the first step to smarter investing.",
                durationMinutes: 4,
                status: .notStarted
            ),
            Lesson(
                title: "Bitcoin: Digital Gold?",
                description: "Understanding the \"Store of Value\" thesis. Why scarcity (21 million coins) matters in a world of printing money.",
                durationMinutes: 4,
                status: .notStarted,
                category: .crypto
            ),
            Lesson(
                title: "ETFs 101",
                description: "What an ETF is, why people use them, and what they can't do.",
                durationMinutes: 3,
                status: .notStarted
            ),
            Lesson(
                title: "The Inflation Thief",
                description: "How your money loses value while sitting still, and what to do.",
                durationMinutes: 3,
                status: .notStarted
            )
        ]

        let analysisLessons = [
            Lesson(
                title: "Key Statistics",
                description: "The numbers that matter most when evaluating any company.",
                durationMinutes: 5,
                status: .notStarted
            ),
            Lesson(
                title: "The Income Statement",
                description: "Reading the story of profitability and growth over time.",
                durationMinutes: 8,
                status: .notStarted
            ),
            Lesson(
                title: "The Balance Sheet",
                description: "Understanding assets, liabilities, and what the company owns.",
                durationMinutes: 6,
                status: .notStarted
            ),
            Lesson(
                title: "Cash Flow is King",
                description: "Why cash is king and profits can lie. Follow the money.",
                durationMinutes: 5,
                status: .notStarted
            ),
            Lesson(
                title: "Economic Moats",
                description: "Identifying the competitive advantages that protect great businesses.",
                durationMinutes: 4,
                status: .notStarted
            ),
            Lesson(
                title: "Tokenomics 101",
                description: "The \"Central Bank\" of a crypto project. Who holds the tokens? Are they printing more tomorrow (inflation)?",
                durationMinutes: 4,
                status: .notStarted,
                category: .crypto
            ),
            Lesson(
                title: "Red Flags",
                description: "Warning signs: Insider selling, frequent accounting changes, or missed earnings.",
                durationMinutes: 4,
                status: .notStarted
            )
        ]

        let strategiesLessons = [
            Lesson(
                title: "The Quality Compounder",
                description: "Buy wonderful businesses at a fair price, then let time do the work.",
                durationMinutes: 7,
                status: .notStarted
            ),
            Lesson(
                title: "The Everyday Growth Hunter",
                description: "Invest in what you know: spotting winners in everyday life.",
                durationMinutes: 6,
                status: .notStarted
            ),
            Lesson(
                title: "The Disruption Seeker",
                description: "Disruptive innovation investing and exponential growth thinking.",
                durationMinutes: 5,
                status: .notStarted
            ),
            Lesson(
                title: "Whale Watching",
                description: "Following institutional investors and learning from their moves.",
                durationMinutes: 4,
                status: .notStarted
            ),
            Lesson(
                title: "Portfolio Gardening",
                description: "Cultivating your investments: when to water, prune, or uproot, and when more holdings stop helping.",
                durationMinutes: 5,
                status: .notStarted
            ),
            Lesson(
                title: "The Power of Discipline",
                description: "Keeps your plan on track when emotions push you off it.",
                durationMinutes: 5,
                status: .notStarted
            ),
            Lesson(
                title: "Common Investing Mistakes",
                description: "Even smart investors make mistakes. Learning the common ones helps you avoid costly decisions before they happen.",
                durationMinutes: 5,
                status: .notStarted
            )
        ]

        let masteryLessons = [
            Lesson(
                title: "The FOMO Cycle",
                description: "Recognizing and breaking free from emotion-driven investing patterns.",
                durationMinutes: 6,
                status: .notStarted
            ),
            Lesson(
                title: "Second-Order Thinking",
                description: "Everyone asks \"What happens next?\" Masters ask \"And then what?\"",
                durationMinutes: 4,
                status: .notStarted
            ),
            Lesson(
                title: "Risk vs. Uncertainty",
                description: "Understanding the crucial difference and managing both effectively.",
                durationMinutes: 5,
                status: .notStarted
            ),
            Lesson(
                title: "The Art of Selling",
                description: "When and how to exit positions without emotion clouding judgment.",
                durationMinutes: 4,
                status: .notStarted
            ),
            Lesson(
                title: "Inversion Thinking",
                description: "A thinking tool that solves problems backwards.",
                durationMinutes: 5,
                status: .notStarted
            ),
            Lesson(
                title: "AI and Beyond",
                description: "AI is changing how trades are made and investments are chosen, redefining the future of the markets.",
                durationMinutes: 5,
                status: .notStarted
            )
        ]

        let levels = [
            LevelProgress(level: .foundation, lessons: foundationLessons),
            LevelProgress(level: .analysis, lessons: analysisLessons),
            LevelProgress(level: .strategies, lessons: strategiesLessons),
            LevelProgress(level: .mastery, lessons: masteryLessons)
        ]

        let totalCompleted = levels.reduce(0) { $0 + $1.completedCount }
        let totalLessons = levels.reduce(0) { $0 + $1.totalCount }

        return InvestorJourneyData(
            levels: levels,
            totalLessonsCompleted: totalCompleted,
            totalLessons: totalLessons
        )
    }()
}

extension StudySchedule {
    static let defaultSchedule: StudySchedule = {
        let calendar = Calendar.current
        var morningComponents = DateComponents()
        morningComponents.hour = 9
        morningComponents.minute = 0
        let morningTime = calendar.date(from: morningComponents) ?? Date()

        var eveningComponents = DateComponents()
        eveningComponents.hour = 20
        eveningComponents.minute = 0
        let eveningTime = calendar.date(from: eveningComponents) ?? Date()

        return StudySchedule(
            dailyReminderEnabled: true,
            morningSessionTime: morningTime,
            reviewTime: eveningTime
        )
    }()
}

extension InvestorQuote {
    /// Verbatim from the 1991 Berkshire Hathaway letter ("Marketable Common Stocks") — the
    /// same entry as week 34 of `weekly_investor_quotes.json`. It replaced a popular line that
    /// appears in no Buffett letter or primary source; `test_learn_content_misattributions.py`
    /// keeps this card and that entry in step.
    static let buffettQuote = InvestorQuote(
        text: "Our stay-put behavior reflects our view that the stock market serves as a relocation center at which money is moved from the active to the patient.",
        author: "Warren Buffett",
        source: "Berkshire Hathaway shareholder letter",
        year: 1991
    )
}

// MARK: - Lesson Topic Card Models

/// Represents a text segment that can be highlighted in a different color
struct HighlightedTextSegment: Identifiable {
    let id = UUID()
    let text: String
    let isHighlighted: Bool

    init(_ text: String, highlighted: Bool = false) {
        self.text = text
        self.isHighlighted = highlighted
    }
}

/// Type of content card in a lesson story
enum LessonCardType {
    case title       // First card with big title and subtitle
    case content     // Middle cards with image and text
    case completion  // Final card with checkmark and CTA
}

/// Represents a single card/page in a lesson story
struct LessonTopicCard: Identifiable {
    let id = UUID()
    let cardType: LessonCardType

    // Title card properties
    var title: String?
    var subtitleSegments: [HighlightedTextSegment]?

    // Content card properties
    var imageName: String?  // Optional image asset name
    var contentSegments: [HighlightedTextSegment]?

    // Completion card properties
    var completionTitle: String?
    var completionSubtitle: String?
    var ctaButtonTitle: String?
    var ctaDestination: LessonCTADestination?

    // Common properties
    var audioText: String?  // Text for AI voice to read
    var audioClip: String?  // Optional pre-recorded narration resource name (bundled .m4a). When set, played instead of on-device TTS.
    /// Per-word read-along timings (forced-aligned, clip-relative seconds). readAlongWords[i]
    /// corresponds to the i-th whitespace word of `audioText`, so the narration's current word can
    /// be highlighted accurately. nil => fall back to the character-fraction estimate.
    var readAlongWords: [ReadAlongWord]?
}

/// Destination for the CTA button on completion card
enum LessonCTADestination {
    case analyzeStock
    case viewPortfolio
    case readArticle(String)
    case watchVideo(String)
    case practiceQuiz
    case custom(String)

    var defaultTitle: String {
        switch self {
        case .analyzeStock: return "Analyze a Stock"
        case .viewPortfolio: return "View Portfolio"
        case .readArticle: return "Read Article"
        case .watchVideo: return "Watch Video"
        case .practiceQuiz: return "Take Quiz"
        case .custom(let title): return title
        }
    }
}

/// Full lesson story content
struct LessonStoryContent: Identifiable {
    let id = UUID()
    let lessonLabel: String      // e.g., "LESSON 1: THE BUFFETT WAY"
    /// The lesson's title as written, the key `JourneyContentStore` files its narration under.
    let lessonTitle: String?
    let lessonNumber: Int
    let totalLessonsInLevel: Int
    let estimatedMinutes: Int
    let cards: [LessonTopicCard]

    var totalCards: Int { cards.count }

    /// Explicit init that makes `cards` NON-EMPTY BY CONSTRUCTION.
    ///
    /// `LessonTopicCardView` subscripts `storyContent.cards`, clamped to the LAST card. That
    /// is safe only while every producer happens to return at least one card — an invariant held
    /// by hand, in two other files (`JourneyContentStore.cards(forLessonTitled:)` returns `nil`
    /// rather than `[]`, and `InvestorPathViewModel.generateCardsForLesson` always emits a title
    /// card). Either could regress, and the symptom is an index-out-of-range CRASH the moment a
    /// lesson opens, on content that is served from Supabase and therefore changeable without an
    /// app update.
    ///
    /// Enforcing it here instead removes the crash for every present and future caller, and needs
    /// no change to the view. Signature is identical to the memberwise init this replaces (`id` was
    /// already excluded from it, being a `let` with an initial value), so existing call sites and
    /// previews compile unchanged.
    init(
        lessonLabel: String,
        lessonTitle: String? = nil,
        lessonNumber: Int,
        totalLessonsInLevel: Int,
        estimatedMinutes: Int,
        cards: [LessonTopicCard]
    ) {
        self.lessonLabel = lessonLabel
        self.lessonTitle = lessonTitle
        self.lessonNumber = lessonNumber
        self.totalLessonsInLevel = totalLessonsInLevel
        self.estimatedMinutes = estimatedMinutes
        if cards.isEmpty {
            print("⚠️ [LessonStoryContent] '\(lessonLabel)' built with ZERO cards — substituting a placeholder to avoid an out-of-range crash in LessonTopicCardView. Check the lessons row / card decode for this lesson.")
            self.cards = [Self.emptyContentPlaceholderCard]
        } else {
            self.cards = cards
        }
    }

    /// Shown only when a lesson genuinely arrives with no cards. Honest about the failure rather
    /// than pretending to be content — it must never read as a real, authored lesson.
    private static var emptyContentPlaceholderCard: LessonTopicCard {
        .titleCard(
            title: "Lesson unavailable",
            subtitle: [HighlightedTextSegment("This lesson couldn't be loaded. Please try again later.")]
        )
    }
}

// MARK: - Lesson Topic Card Builders

extension LessonTopicCard {
    /// Create a title card. `imageName` reserves a hero-image slot (first card); `audioClip` plays pre-recorded narration.
    static func titleCard(
        title: String,
        subtitle: [HighlightedTextSegment],
        audioText: String? = nil,
        audioClip: String? = nil,
        imageName: String? = nil,
        readAlongWords: [ReadAlongWord]? = nil
    ) -> LessonTopicCard {
        LessonTopicCard(
            cardType: .title,
            title: title,
            subtitleSegments: subtitle,
            imageName: imageName,
            audioText: audioText,
            audioClip: audioClip,
            readAlongWords: readAlongWords
        )
    }

    /// Create a content card with optional image
    static func contentCard(
        imageName: String? = nil,
        content: [HighlightedTextSegment],
        audioText: String? = nil,
        audioClip: String? = nil,
        readAlongWords: [ReadAlongWord]? = nil
    ) -> LessonTopicCard {
        LessonTopicCard(
            cardType: .content,
            imageName: imageName,
            contentSegments: content,
            audioText: audioText,
            audioClip: audioClip,
            readAlongWords: readAlongWords
        )
    }

    /// Create a completion card. `imageName` reserves an image slot (last card).
    static func completionCard(
        title: String = "You're ready.",
        subtitle: String = "You've learned the core idea. Practice with a real stock to reinforce it.",
        ctaTitle: String? = nil,
        ctaDestination: LessonCTADestination = .analyzeStock,
        imageName: String? = nil
    ) -> LessonTopicCard {
        LessonTopicCard(
            cardType: .completion,
            imageName: imageName,
            completionTitle: title,
            completionSubtitle: subtitle,
            ctaButtonTitle: ctaTitle ?? ctaDestination.defaultTitle,
            ctaDestination: ctaDestination
        )
    }
}

// MARK: - Sample Lesson Story Data

extension LessonStoryContent {
    /// Sample "The Buffett Way" lesson content
    static let buffettWaySample = LessonStoryContent(
        lessonLabel: "LESSON 1: THE BUFFETT WAY",
        lessonNumber: 1,
        totalLessonsInLevel: 7,
        estimatedMinutes: 2,
        cards: [
            // Card 1: Title
            .titleCard(
                title: "Buying Dollar Bills for 50 Cents",
                subtitle: [
                    .init("Why Warren Buffett never pays retail price.")
                ],
                audioText: "Why Warren Buffett never pays retail price."
            ),

            // Card 2: Content about price vs value
            .contentCard(
                imageName: nil, // Placeholder for image
                content: [
                    .init("Price is what the market asks. Value is what the business is worth. The gap between them is where investing opportunities are found.")
                ],
                audioText: "Price is what the market asks. Value is what the business is worth. The gap between them is where investing opportunities are found."
            ),

            // Card 3: Content about emotion vs fundamentals
            .contentCard(
                imageName: nil, // Placeholder for image
                content: [
                    .init("Price changes with emotion. Value is anchored in fundamentals. Knowing the difference helps you invest, not speculate.")
                ],
                audioText: "Price changes with emotion. Value is anchored in fundamentals. Knowing the difference helps you invest, not speculate."
            ),

            // Card 4: Completion
            .completionCard(
                title: "You're ready.",
                subtitle: "You've learned the core idea. Practice with a real stock to reinforce it.",
                ctaDestination: .analyzeStock
            )
        ]
    )
}
