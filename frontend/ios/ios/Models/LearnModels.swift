//
//  LearnModels.swift
//  ios
//
//  Data models for the Learn (Wiser) screen
//

import Foundation
import SwiftUI

// MARK: - Learn Tab
// MARK: - Investor Level
enum InvestorLevel: String, CaseIterable {
    case foundation = "Foundation"
    case analyst = "Analyst"
    case strategist = "Strategist"
    case master = "Master"

    var iconName: String {
        switch self {
        case .foundation: return "graduationcap.fill"
        case .analyst: return "chart.bar.fill"
        case .strategist: return "bolt.fill"
        case .master: return "crown.fill"
        }
    }

    /// The level's hue as TEXT / a glyph, on a card. The shared default.
    var color: Color {
        switch self {
        case .foundation: return AppColors.gain
        case .analyst: return AppColors.primaryBlue
        case .strategist: return AppColors.alertPurple
        case .master: return AppColors.caution
        }
    }

    /// The same level as a SATURATED FILL carrying `AppColors.textOnAccent` ink.
    ///
    /// Split for the reason the palette's FILLS block states: the text-safe tokens lighten
    /// in dark, so the "Resume Lessons" button and the active level badge measured
    /// 2.28:1 (`gain`), 2.24:1 (`primaryBlue`), 2.64:1 (`alertPurple`) and 2.50:1
    /// (`caution`) under their white ink. Same pattern as `iconBackgroundColor` /
    /// `iconFillColor` on `LessonCategory` below.
    var fillColor: Color {
        switch self {
        case .foundation: return AppColors.gainFill
        case .analyst: return AppColors.primaryFill
        case .strategist: return AppColors.alertPurpleFill
        case .master: return AppColors.cautionFill
        }
    }

    /// The ink `fillColor` requires, mirroring that switch CASE FOR CASE.
    /// `gainFill`/`lossFill` are ADAPTIVE (bright in dark) and need near-black
    /// `textOnFill`; the frozen fills need white `textOnAccent`. One ink cannot
    /// serve both — near-black on frozen `primaryFill` is 3.81:1 and white on the
    /// adaptive dark arms is 2.28/2.77.
    var fillInk: Color {
        switch self {
        case .foundation: return AppColors.textOnFill
        case .analyst, .strategist, .master: return AppColors.textOnAccent
        }
    }

    var index: Int {
        switch self {
        case .foundation: return 0
        case .analyst: return 1
        case .strategist: return 2
        case .master: return 3
        }
    }
}

// MARK: - Journey Track
struct JourneyTrack: Identifiable {
    let id = UUID()
    let level: InvestorLevel
    let completedCount: Int
    let totalCount: Int
    let items: [JourneyItem]

    var progress: Double {
        guard totalCount > 0 else { return 0 }
        return Double(completedCount) / Double(totalCount)
    }

    var progressPercentage: Int {
        Int(progress * 100)
    }

    var formattedProgress: String {
        "\(completedCount) of \(totalCount) completed"
    }
}

// MARK: - Journey Item
struct JourneyItem: Identifiable {
    let id = UUID()
    let title: String
    let isCompleted: Bool
    let isActive: Bool
    let stepNumber: Int
}

// MARK: - Next Lesson
struct NextLesson: Identifiable {
    let id = UUID()
    let journeyNumber: Int
    let journeyTitle: String
    let lessonTitle: String
    let lessonDescription: String
    let estimatedMinutes: Int
    let chapterCount: Int
}

// MARK: - Money Move Category
enum MoneyMoveCategory: String, CaseIterable {
    case blueprints = "The Blueprints"
    case valueTraps = "Value Traps"
    case battles = "Battles"
    
    var tagline: String {
        switch self {
        case .blueprints: return "How the winners won."
        case .valueTraps: return "Failures, frauds, and lessons learned."
        case .battles: return "Comparative analysis of giants."
        }
    }
    
    var iconName: String {
        switch self {
        case .blueprints: return "trophy.fill"
        case .valueTraps: return "flame.fill"
        case .battles: return "bolt.horizontal.fill"
        }
    }
    
    var iconBackgroundColor: Color {
        switch self {
        case .blueprints: return AppColors.gain // Green - success
        case .valueTraps: return AppColors.loss // Red - warning
        case .battles: return AppColors.alertPurple // Purple - strategic
        }
    }

    /// The same hue as a SATURATED TILE that `textOnAccent` ink sits on.
    ///
    /// `iconBackgroundColor` above is deliberately the TEXT-safe token (it also reaches
    /// foreground call sites, e.g. TrendingAnalysisDetailView), and the text-safe values
    /// LIGHTEN in dark: white on `gain` #22C55E is 2.28:1, on `loss` #F87171 2.77:1, on
    /// `alertPurple` #C084FC 2.64:1 — all far under the 4.5 floor. The `*Fill` tokens keep
    /// the light value in both modes, giving 5.42 / 5.55; `alertPurpleFill` is frozen at an
    /// independently calibrated 4.65. Pair this with
    /// `AppColors.textOnAccent`, never `.white` or `textPrimary` directly.
    var iconFillColor: Color {
        switch self {
        case .blueprints: return AppColors.gainFill
        case .valueTraps: return AppColors.lossFill
        case .battles: return AppColors.alertPurpleFill
        }
    }

    /// The authored hero-gradient triple for this category (hex, no `#`), used wherever we
    /// need a gradient for an article that carries none of its own — a placeholder card, or
    /// the fallback behind a cover plate that failed to load.
    ///
    /// These exact three triples were duplicated verbatim in `LearnView` and
    /// `MoneyMovesDetailView`, which is the kind of copy that drifts silently: the two are
    /// building the SAME placeholder article and nothing would have failed if one of them
    /// had been edited alone. They stay raw hex rather than tokens because they mirror the
    /// server-authored `heroGradientColors` strings and are consumed by the same code path.
    var gradientColors: [String] {
        switch self {
        case .blueprints: return ["059669", "047857", "064E3B"]
        case .valueTraps: return ["DC2626", "991B1B", "7F1D1D"]
        case .battles:    return ["7C3AED", "5B21B6", "4C1D95"]
        }
    }

    /// The ink `iconFillColor` requires, mirroring that switch CASE FOR CASE.
    /// `gainFill`/`lossFill` are ADAPTIVE (bright in dark) and need near-black
    /// `textOnFill`; the frozen fills need white `textOnAccent`. One ink cannot
    /// serve both — near-black on frozen `primaryFill` is 3.81:1 and white on the
    /// adaptive dark arms is 2.28/2.77.
    var iconFillInk: Color {
        switch self {
        case .blueprints, .valueTraps: return AppColors.textOnFill
        case .battles: return AppColors.textOnAccent
        }
    }
}

// MARK: - Money Move
struct MoneyMove: Identifiable {
    let id = UUID()
    /// Canonical stable id (article slug) — the completion key. Empty for hardcoded samples.
    var slug: String = ""
    /// The featured "deep dive" hero. Shown as the hero card and excluded from category rows.
    var isFeatured: Bool = false
    let title: String
    let subtitle: String
    let category: MoneyMoveCategory
    let estimatedMinutes: Int
    let learnerCount: String
    /// 640x360 cover plate from the public money-moves-images bucket. Defaults to nil so the
    /// `sampleData` placeholders keep compiling and keep their SF Symbol badge.
    var imageUrl: String? = nil
    /// When the article was published. Orders the rows (newest first, on both surfaces) AND is
    /// now RENDERED on the card as "Today" / "Yesterday" / "Wednesday" / "Aug 3".
    ///
    /// ⚠️ Rendering it is why the backend had to start serving the real `published_at`. This
    /// value used to be derived on every decode as `now − publishedDaysAgo` days, which is
    /// order-preserving forever but not a date: the offset is a constant, so an article stayed
    /// permanently "12 days old". `MoneyMoveArticleDTO.resolvedPublishedAt` prefers the served
    /// timestamp and keeps that derivation only as a fallback.
    ///
    /// Defaults to `.distantPast`, which is the honest value for a `sampleData` placeholder: it
    /// has no publication date because it has not been written yet. That sorts those teasers
    /// below every real article, and `MoneyMoveDateFormatting.label` returns nil for it so the
    /// card shows no date rather than "Jan 1, 1". Seven such cards ship today — the sentinel is
    /// load-bearing, not theoretical.
    var createdAt: Date = .distantPast

    var iconName: String {
        category.iconName
    }
    
    var iconBackgroundColor: Color {
        category.iconBackgroundColor
    }

    /// Saturated-tile variant — pair with `AppColors.textOnAccent`. See the category.
    /// Mirrors `iconFillColor` — see `MoneyMoveCategory.iconFillInk`.
    var iconFillInk: Color {
        category.iconFillInk
    }

    var iconFillColor: Color {
        category.iconFillColor
    }
}

// MARK: - Education Book
struct EducationBook: Identifiable {
    let id = UUID()
    let title: String
    let author: String
    let description: String
    let pageCount: Int
    let publishedYear: Int
    let rating: Double
    let isMostRead: Bool

    var formattedRating: String {
        String(format: "%.1f", rating)
    }

    var formattedPages: String {
        "\(pageCount) pages"
    }

    var formattedPublished: String {
        "Published \(publishedYear)"
    }
}

// MARK: - Book Level
enum BookLevel: String, CaseIterable {
    case starter = "Starter"
    case intermediate = "Intermediate"
    case advanced = "Advanced"

    var color: Color {
        switch self {
        case .starter: return AppColors.accentCyan // Cyan
        case .intermediate: return AppColors.alertPurple // Purple
        case .advanced: return AppColors.caution // Amber
        }
    }
}

// MARK: - Book Category Tag
enum BookCategoryTag: String, CaseIterable {
    case mindset = "Mindset"
    case finance = "Finance"
    case strategy = "Strategy"
    case analysis = "Analysis"
    case psychology = "Psychology"
    case investing = "Investing"
    case economics = "Economics"
    case business = "Business"
}

// MARK: - Book Author
struct BookAuthor: Identifiable {
    let id = UUID()
    let name: String
    let title: String
    let bio: String
    let avatarGradientColors: [String]
}

// MARK: - Key Highlight
struct BookKeyHighlight: Identifiable {
    let id = UUID()
    let title: String
    let description: String
    let iconName: String
    let iconColor: String
}

// MARK: - Core Chapter
struct BookCoreChapter: Identifiable {
    let id = UUID()
    let number: Int
    let title: String
    let description: String

    /// Returns the detailed content for this chapter if available
    /// This links to the full CoreChapterContent for the detail view
    func getDetailContent(for book: LibraryBook) -> CoreChapterContent? {
        // Map chapter numbers to their detailed content
        // In a real app, this would fetch from a database or API
        // Real authored content for every book in the library, imported verbatim from
        // documents/books/ (see BooksContent.swift), keyed by curriculumOrder then core number.
        if let coresForBook = CoreChapterContent.booksByOrder[book.curriculumOrder],
           let content = coresForBook[number] {
            return content
        }
        return createGenericContent(for: book)
    }

    /// Creates generic content for chapters without detailed content
    private func createGenericContent(for book: LibraryBook) -> CoreChapterContent {
        CoreChapterContent(
            chapterNumber: number,
            chapterTitle: title,
            bookTitle: book.title,
            bookAuthor: book.author,
            sections: [
                CoreChapterSection(
                    type: .heading,
                    title: nil,
                    content: .text("Overview")
                ),
                CoreChapterSection(
                    type: .paragraph,
                    title: nil,
                    content: .text(description)
                ),
                CoreChapterSection(
                    type: .callout,
                    title: nil,
                    content: .callout(CalloutContent(
                        title: "Coming Soon",
                        text: "Detailed content for this chapter is being developed. Check back soon for the full learning experience.",
                        style: .info
                    ))
                )
            ],
            audioDurationSeconds: 600,
            currentProgress: 0.0
        )
    }
}

// MARK: - Book Discussion/Review
struct BookDiscussion: Identifiable {
    let id = UUID()
    let authorName: String
    let authorAvatarGradient: [String]
    let rating: Int // 1-5 stars
    let content: String
    let postedDate: Date

    var formattedDate: String {
        let formatter = RelativeDateTimeFormatter()
        formatter.unitsStyle = .full
        return formatter.localizedString(for: postedDate, relativeTo: Date())
    }
}

// MARK: - Narrated core lookup
extension LibraryBook {
    /// The catalog book and core a narrated-core route points at, or nil when the catalog does not
    /// know that book or core (the Read button is then hidden rather than opening a blank cover).
    ///
    /// Resolves through `sampleData`, a `static let`, so the returned book is the SAME instance
    /// whose `audioEpisode` is playing: `BookCoreDetailView` matches the playing episode to its
    /// book by id, and a freshly built `LibraryBook` would get a new UUID and lose the read-along.
    static func narratedCore(for route: NarratedCoreRoute) -> (book: LibraryBook, chapter: BookCoreChapter)? {
        guard let book = sampleData.first(where: { $0.curriculumOrder == route.curriculumOrder }),
              let chapter = book.coreChapters.first(where: { $0.number == route.coreNumber })
        else { return nil }
        return (book, chapter)
    }
}

// MARK: - Library Book (For Book Library/Curriculum View)
struct LibraryBook: Identifiable {
    let id = UUID()
    let title: String
    let author: String
    let description: String
    let pageCount: Int
    let publishedYear: Int
    let rating: Double
    let curriculumOrder: Int
    let coverGradientStart: String
    let coverGradientEnd: String

    // Detail view properties
    let level: BookLevel
    let categoryTags: [BookCategoryTag]
    let whyThisBook: String
    let authorDetail: BookAuthor
    let audioDurationSeconds: Int
    let readTimeMinutes: Int
    let viewCount: String
    /// When this guide's text or narration last changed: the "Updated <year>" label. Move it WITH
    /// the content. All ten were hand-typed placeholders (books 6-10 read "Updated 2025" after their
    /// December 2026 rewrite); now the date of the corrected -r3 texts and recordings, 2026-12-20.
    let lastUpdated: Date

    // Core tab content
    let keyHighlights: [BookKeyHighlight]
    let coreChapters: [BookCoreChapter]
    let discussions: [BookDiscussion]

    var formattedRating: String {
        String(format: "%.1f", rating)
    }

    var formattedPages: String {
        "\(pageCount) pages"
    }

    var formattedPublished: String {
        "Published \(publishedYear)"
    }

    /// The library card's "N Core Ideas" — the SAME cores the detail screen counts, so the two
    /// screens can never disagree about the same book.
    ///
    /// This used to be a hand-typed `keyIdeasCount` stored on every book, and every one of the ten
    /// was wrong: they ranged from 3 under to 14 over (The Essays of Warren Buffett advertised
    /// "20 Core Ideas" for a book with 6 cores). The number matched nothing — not the cores, not
    /// `keyHighlights` (always 4) — so it was invented copy that the detail screen then contradicted.
    /// Deriving it is the same fix `chapterCount` below already documents: nothing to hand-edit,
    /// nothing to drift when BooksContent.swift is regenerated.
    var formattedKeyIdeas: String {
        "\(chapterCount) Core Ideas"
    }

    /// Always the count of authored cores — derived from coreChapters so it can never
    /// drift from BooksContent.swift (regenerated from source), and never needs hand-editing.
    var chapterCount: Int { coreChapters.count }

    var formattedChapters: String {
        "\(chapterCount) Cores"
    }

    var formattedAudioDuration: String {
        // Prefer the REAL measured narration length (what the player scrubs) over the word-count
        // estimate — they diverge for every book (e.g. Rich Dad est 17:34 vs real 23:06), so the
        // estimate under the Play button mismatched the actual audio. Mirrors audioEpisode.duration.
        // The player's own clock (`AudioClock`): book 10 (3730 s) used to read "62:10" here and
        // "1:02:10" in the player (2026-12-21).
        AudioClock.label(seconds: bookAudioInfo?.totalSeconds ?? audioDurationSeconds)
    }

    var formattedReadTime: String {
        // The table generated from the shipped text wins: the hand-typed `readTimeMinutes` went
        // stale on every book (book 9 said 43 min for a 24-minute guide).
        let minutes: Int = Self.readMinutesByOrder[curriculumOrder] ?? readTimeMinutes
        return "\(minutes) min"
    }

    var formattedViewCount: String {
        viewCount
    }

    var formattedLastUpdated: String {
        let calendar = Calendar.current
        let year = calendar.component(.year, from: lastUpdated)
        return "Updated \(year)"
    }

    /// Narration audio for this book — one streamed file + per-core start offsets — if generated.
    /// nil => no narration yet (the app falls back to no real audio for this book).
    var bookAudioInfo: BookAudioInfo? { BookAudioInfo.byOrder[curriculumOrder] }

    /// Start offset (seconds) of a core within the single book narration file, if known.
    func coreStartSeconds(_ coreNumber: Int) -> Int? {
        bookAudioInfo?.coreStartSeconds[coreNumber]
    }

    /// Where a core's segment ends: the next core's start, or the end of the narration.
    func coreEndSeconds(_ coreNumber: Int) -> Int? {
        guard let info = bookAudioInfo, info.coreStartSeconds[coreNumber] != nil else { return nil }
        return info.coreStartSeconds[coreNumber + 1] ?? info.totalSeconds
    }

    /// A saved narration place (`AudioManager.savedResumePoint`), when it falls inside this core:
    /// what "Continue Core N" and the core's own play button carry on from. Anywhere else the core
    /// starts at its top, as the label promises.
    func resumePoint(_ saved: TimeInterval?, inCore coreNumber: Int) -> TimeInterval? {
        guard let saved, saved.isFinite,
              let start = coreStartSeconds(coreNumber), let end = coreEndSeconds(coreNumber),
              saved >= TimeInterval(start), saved < TimeInterval(end) else { return nil }
        return saved
    }

    /// Where a core's narration starts: the saved place when it falls inside the core
    /// (`resumePoint(_:inCore:)`), else the core's top. The ONE rule for the core's own Play and
    /// the reader's warm start, so a Lock Screen or headphone Play on the book the reader prepared
    /// starts where that button would (review 2026-12-22).
    func narrationStart(ofCore coreNumber: Int, saved: TimeInterval?) -> TimeInterval {
        resumePoint(saved, inCore: coreNumber) ?? TimeInterval(coreStartSeconds(coreNumber) ?? 0)
    }

    /// The book's episode IDENTITY — no URL. Use this for comparisons, lock affordances and
    /// labels; use `playableAudioEpisode()` to actually start playback.
    ///
    /// `audioUrl` is deliberately nil here. It used to come from `BookAudioInfo`, which baked
    /// the PUBLIC Storage URL of every book into the binary and made the Pro/Max narration
    /// gate cosmetic. The playable URL is now a short-lived signed URL resolved at play time
    /// by `BookAudioURLStore`.
    ///
    /// Safe to compare against a playable episode: `AudioEpisode ==` is `id`-only.
    var audioEpisode: AudioEpisode {
        AudioEpisode(
            id: "book-\(id.uuidString)",
            title: title,
            subtitle: "by \(author)",
            artworkGradientColors: [coverGradientStart, coverGradientEnd],
            artworkIcon: "book.fill",
            duration: TimeInterval(bookAudioInfo?.totalSeconds ?? audioDurationSeconds),
            category: .books,
            authorName: author,
            sourceId: id.uuidString,
            audioUrl: nil,
            // Still keyed off `bookAudioInfo` (durations/offsets), NOT off the URL — this is
            // what lets the player map the playhead onto a core, and it must keep working
            // for a locked user who never gets a URL at all.
            bookCurriculumOrder: bookAudioInfo == nil ? nil : curriculumOrder
        )
    }

    /// Why a book couldn't be turned into a playable episode.
    ///
    /// The distinction is the point: "this book was never narrated" is a fact the UI should
    /// state calmly, while "we couldn't get the URL" is a failure of a user-initiated action
    /// and must be reported (auth.md §6 bans a silent revert). Before this existed both
    /// collapsed into `nil` and the play sites did a bare `return` — the spinner reverted and
    /// the user was told nothing.
    ///
    /// `LocalizedError`, because the play sites report it and `AppError.from` shows an unmapped
    /// error's own description: without one the toast read "(Caydex.LibraryBook.… error 1.)".
    enum PlayableAudioFailure: LocalizedError {
        /// No narration has been produced for this book at all.
        case notNarrated
        /// Narration exists but the signed URL could not be obtained (offline, signing outage,
        /// or the server omitted this book from /learn/books/audio).
        case urlUnavailable
        /// The server refused this account narration (`audio_locked`) although the app still
        /// held a paid plan: a plan that ended since it was read. The play site raises the plan
        /// sheet; `BookAudioURLStore` has already asked for the plan to be re-read.
        case locked
        /// The server holds a different recording of this book than the one this build was made
        /// for (`BookAudioURLStore.revisionMismatch`): it is being updated. No connection fixes
        /// that, so the message must not blame one.
        case notOnServerYet

        var errorDescription: String? {
            switch self {
            case .notNarrated: "This book has no narration yet."
            case .urlUnavailable: "The recording couldn't be loaded. Check your connection and try again."
            case .locked: "Your current plan doesn't include narration."
            case .notOnServerYet: "This book's narration is being updated. Please try again later."
            }
        }
    }

    /// The episode with a playable signed URL attached, fetching one if needed.
    ///
    /// Callers must check `refuseIfLocked` FIRST, so a locked account gets the paywall without
    /// waiting on a network round trip — this method does not distinguish entitlement.
    @MainActor
    func playableAudioEpisode() async throws -> AudioEpisode {
        guard bookAudioInfo != nil else { throw PlayableAudioFailure.notNarrated }
        guard let url = await BookAudioURLStore.shared.url(for: curriculumOrder) else {
            // A plan refusal is not an outage: it gets the plan sheet, never "check your connection".
            if BookAudioURLStore.shared.audioLocked { throw PlayableAudioFailure.locked }
            // Nor is a recording the server is still updating: no connection fixes that.
            if BookAudioURLStore.shared.revisionMismatch.contains(curriculumOrder) {
                throw PlayableAudioFailure.notOnServerYet
            }
            throw PlayableAudioFailure.urlUnavailable
        }
        var episode = audioEpisode
        episode.audioUrl = url
        return episode
    }
}

// MARK: - Community Discussion
struct CommunityDiscussion: Identifiable {
    let id = UUID()
    let authorName: String
    let authorAvatarName: String
    let content: String
    let postedAt: Date
    let replyCount: Int
    let likeCount: Int

    var timeAgo: String {
        let formatter = RelativeDateTimeFormatter()
        formatter.unitsStyle = .abbreviated
        return formatter.localizedString(for: postedAt, relativeTo: Date())
    }

    var formattedReplies: String {
        "\(replyCount) replies"
    }

    var formattedLikes: String {
        "\(likeCount)"
    }
}



// MARK: - Sample Data Extensions
extension JourneyTrack {
    static let sampleBeginner = JourneyTrack(
        level: .foundation,
        completedCount: 1,
        totalCount: 7,
        items: [
            JourneyItem(title: "Compound Interest", isCompleted: true, isActive: false, stepNumber: 1),
            JourneyItem(title: "Stock vs. Business", isCompleted: false, isActive: true, stepNumber: 2),
            JourneyItem(title: "Mr. Market", isCompleted: false, isActive: false, stepNumber: 3),
            JourneyItem(title: "Risk and Reward are Linked", isCompleted: false, isActive: false, stepNumber: 4)
        ]
    )
}

extension NextLesson {
    static let sampleData = NextLesson(
        journeyNumber: 2,
        journeyTitle: "Analyst",
        lessonTitle: "How the System Works",
        lessonDescription: "Understanding market mechanics, analysis financial report and more.",
        estimatedMinutes: 18,
        chapterCount: 7
    )
}

extension MoneyMove {

    static let sampleData: [MoneyMove] = [
        // Mix of categories for visual variety
        MoneyMove(
            title: "How Amazon Built Its Moat",
            subtitle: "The strategy behind unstoppable dominance.",
            category: .blueprints,
            estimatedMinutes: 9,
            learnerCount: ""
        ),
        MoneyMove(
            title: "Netflix vs. Disney+",
            subtitle: "The streaming wars breakdown.",
            category: .battles,
            estimatedMinutes: 14,
            learnerCount: ""
        ),
        MoneyMove(
            title: "Warren Buffett's Early Days",
            subtitle: "The moves that built a fortune.",
            category: .blueprints,
            estimatedMinutes: 8,
            learnerCount: ""
        ),
        MoneyMove(
            title: "Tesla vs. Traditional Auto",
            subtitle: "Innovation meets industry giants.",
            category: .battles,
            estimatedMinutes: 13,
            learnerCount: ""
        ),
        // Placeholder cards (not yet authored). They render generated boilerplate via
        // createArticleFromMove until real content is authored + served. Authored
        // topics from MoneyMovesContentStore take precedence over any same-titled card.
        MoneyMove(
            title: "Apple's Services Revolution",
            subtitle: "How Apple transformed from hardware to ecosystem.",
            category: .blueprints,
            estimatedMinutes: 6,
            learnerCount: ""
        ),
        MoneyMove(
            title: "Costco's Membership Magic",
            subtitle: "The power of customer loyalty economics.",
            category: .blueprints,
            estimatedMinutes: 9,
            learnerCount: ""
        ),
        MoneyMove(
            title: "Visa vs. Mastercard",
            subtitle: "The payment network duopoly.",
            category: .battles,
            estimatedMinutes: 12,
            learnerCount: ""
        ),
        MoneyMove(
            title: "Google vs. Microsoft: AI Wars",
            subtitle: "The battle for AI supremacy.",
            category: .battles,
            estimatedMinutes: 15,
            learnerCount: ""
        ),
    ]
}

extension EducationBook {
    static let sampleData: [EducationBook] = [
        EducationBook(
            title: "The Intelligent Investor",
            author: "Benjamin Graham",
            description: "The Bible of Value Investing, and a book Warren Buffett has long recommended.",
            pageCount: 623,
            publishedYear: 1949,
            rating: 4.8,
            isMostRead: true
        ),
        EducationBook(
            title: "One Up On Wall Street",
            author: "Peter Lynch",
            description: "How to use what you already know to make money in the market.",
            pageCount: 304,
            publishedYear: 1989,
            rating: 4.5,
            isMostRead: false
        ),
        EducationBook(
            title: "Common Stocks and Uncommon Profits",
            author: "Philip Fisher",
            description: "The growth investing masterpiece that influenced Warren Buffett.",
            pageCount: 271,
            publishedYear: 1958,
            rating: 4.7,
            isMostRead: false
        )
    ]
}

extension CommunityDiscussion {
    static let sampleData: [CommunityDiscussion] = [
        CommunityDiscussion(
            authorName: "Sarah Chen",
            authorAvatarName: "avatar_sarah",
            content: "Just finished reading about economic moats. Can someone explain how to identify them in tech companies?",
            postedAt: Calendar.current.date(byAdding: .hour, value: -2, to: Date())!,
            replyCount: 24,
            likeCount: 156
        ),
        CommunityDiscussion(
            authorName: "Marcus Johnson",
            authorAvatarName: "avatar_marcus",
            content: "My portfolio is down 15% this month. Should I hold or sell? Looking for advice from experienced investors.",
            postedAt: Calendar.current.date(byAdding: .hour, value: -5, to: Date())!,
            replyCount: 89,
            likeCount: 203
        )
    ]
}

extension LibraryBook {
    // NOTE: `sampleDiscussions` was removed. It was three invented reviewers
    // ("Michael Chen", "Sarah Johnson", "David Park") with star ratings and dated
    // review text, rendered live on every book detail screen. There is no review
    // feature to source real ones from, so it read as fabricated social proof
    // (App Review 1.1.6 / 2.3.1). `discussions` is now [] for every book, and
    // DiscussionSection is no longer rendered.

    static let sampleData: [LibraryBook] = [
        // Book 1 - Rich Dad Poor Dad - MASTERED
        LibraryBook(
            title: "Rich Dad Poor Dad",
            author: "Robert T. Kiyosaki",
            description: "What the rich teach their kids about money that the poor and middle class do not.",
            pageCount: 336,
            publishedYear: 1997,
            rating: 4.7,
            curriculumOrder: 1,
            coverGradientStart: "7C3AED",
            coverGradientEnd: "4C1D95",
            level: .starter,
            categoryTags: [.mindset, .finance],
            whyThisBook: "Rich Dad Poor Dad is Robert Kiyosaki's best-selling book about the difference in mindset between the poor, middle class, and rich. It advocates the importance of financial literacy, financial independence and building wealth through investing in assets.\n\nThe book is largely based on Kiyosaki's upbringing and education in Hawaii. It highlights the different attitudes toward money, work, and life between his biological father and the father of his best friend.",
            authorDetail: BookAuthor(
                name: "Robert T. Kiyosaki",
                title: "Entrepreneur, Investor & Author",
                bio: "Robert Kiyosaki is an American businessman and author. He founded the Rich Dad Company which provides personal finance and business education through books and videos.",
                avatarGradientColors: ["3B82F6", "1E40AF"]
            ),
            audioDurationSeconds: 1054,   // real measured narration length (17:34) — see BookAudioContent
            readTimeMinutes: 23,          // total read time computed from the authored core content
            viewCount: "",
            lastUpdated: Calendar.current.date(from: DateComponents(year: 2026, month: 12, day: 20))!,
            keyHighlights: [
                BookKeyHighlight(title: "Assets vs. Liabilities", description: "The rich acquire assets. The poor and middle class acquire liabilities that they think are assets.", iconName: "chart.pie.fill", iconColor: "22C55E"),
                BookKeyHighlight(title: "Financial Education", description: "Schools don't teach financial literacy. You must educate yourself about money and investing.", iconName: "book.fill", iconColor: "3B82F6"),
                BookKeyHighlight(title: "Work to Learn", description: "Don't work for money. Work to learn skills that will help you become financially independent.", iconName: "lightbulb.fill", iconColor: "F59E0B"),
                BookKeyHighlight(title: "Take Risks", description: "Playing it safe is actually the riskiest thing you can do. Learn to manage risk and take calculated chances.", iconName: "bolt.fill", iconColor: "8B5CF6")
            ],
            coreChapters: BookCoreChapter.listsByOrder[1] ?? [],
            discussions: []
        ),

        // Book 2 - The Intelligent Investor - MASTERED
        LibraryBook(
            title: "The Intelligent Investor",
            author: "Benjamin Graham",
            description: "The definitive book on value investing. Warren Buffett called it 'by far the best book about investing ever written.'",
            pageCount: 623,
            publishedYear: 1949,
            rating: 4.8,
            curriculumOrder: 2,
            coverGradientStart: "1E3A5F",
            coverGradientEnd: "0F1F35",
            level: .intermediate,
            categoryTags: [.investing, .analysis, .strategy],
            whyThisBook: "The Intelligent Investor is widely considered the bible of value investing. Benjamin Graham's timeless wisdom on how to think about investing has guided generations of the world's most successful investors.\n\nThe book teaches the concept of 'Mr. Market,' margin of safety, and the distinction between investing and speculation. Warren Buffett credits this book for shaping his investment philosophy.",
            authorDetail: BookAuthor(
                name: "Benjamin Graham",
                title: "Father of Value Investing",
                bio: "Benjamin Graham was an influential economist, professor, and professional investor. Known as the 'father of value investing,' he mentored Warren Buffett and developed fundamental analysis techniques still used today.",
                avatarGradientColors: ["1E3A5F", "0F1F35"]
            ),
            audioDurationSeconds: 2640,
            readTimeMinutes: 44,
            viewCount: "",
            lastUpdated: Calendar.current.date(from: DateComponents(year: 2026, month: 12, day: 20))!,
            keyHighlights: [
                BookKeyHighlight(title: "Mr. Market", description: "Think of the market as a moody partner who offers to buy or sell shares daily at different prices.", iconName: "person.fill.questionmark", iconColor: "3B82F6"),
                BookKeyHighlight(title: "Margin of Safety", description: "Always buy at a significant discount to intrinsic value to protect against errors and bad luck.", iconName: "shield.fill", iconColor: "22C55E"),
                BookKeyHighlight(title: "Investor vs Speculator", description: "An investor analyzes fundamentals; a speculator bets on price movements.", iconName: "chart.bar.fill", iconColor: "F59E0B"),
                BookKeyHighlight(title: "Defensive Investing", description: "Build a diversified portfolio that doesn't require constant attention.", iconName: "lock.shield.fill", iconColor: "8B5CF6")
            ],
            coreChapters: BookCoreChapter.listsByOrder[2] ?? [],
            discussions: []
        ),

        // Book 3 - The Psychology of Money
        LibraryBook(
            title: "The Psychology of Money",
            author: "Morgan Housel",
            description: "Timeless lessons on wealth, greed, and happiness. Understanding how emotions drive financial decisions.",
            pageCount: 256,
            publishedYear: 2020,
            rating: 4.9,
            curriculumOrder: 3,
            coverGradientStart: "059669",
            coverGradientEnd: "064E3B",
            level: .starter,
            categoryTags: [.psychology, .mindset, .finance],
            whyThisBook: "Morgan Housel explores the strange ways people think about money and teaches you how to make better sense of one of life's most important topics.\n\nThrough 19 short stories, the book demonstrates that financial success is not about what you know technically but how you behave. It's about soft skills that are often overlooked in financial education.",
            authorDetail: BookAuthor(
                name: "Morgan Housel",
                title: "Partner at Collaborative Fund",
                bio: "Morgan Housel is a partner at Collaborative Fund and a former columnist at The Motley Fool and The Wall Street Journal. He is a two-time winner of the Best in Business Award from the Society of American Business Editors.",
                avatarGradientColors: ["059669", "047857"]
            ),
            audioDurationSeconds: 3660,
            readTimeMinutes: 61,
            viewCount: "",
            lastUpdated: Calendar.current.date(from: DateComponents(year: 2026, month: 12, day: 20))!,
            keyHighlights: [
                BookKeyHighlight(title: "Compounding", description: "The most powerful force in finance. Small gains over long periods create enormous wealth.", iconName: "arrow.up.right", iconColor: "22C55E"),
                BookKeyHighlight(title: "Room for Error", description: "Plan for things going wrong. Survival is the cornerstone of wealth building.", iconName: "exclamationmark.shield.fill", iconColor: "F59E0B"),
                BookKeyHighlight(title: "Wealth is Hidden", description: "True wealth is what you don't see—money not spent on visible luxuries.", iconName: "eye.slash.fill", iconColor: "8B5CF6"),
                BookKeyHighlight(title: "Reasonable > Rational", description: "Being reasonable is more sustainable than being coldly rational with money.", iconName: "heart.fill", iconColor: "EC4899")
            ],
            coreChapters: BookCoreChapter.listsByOrder[3] ?? [],
            discussions: []
        ),

        // Book 4 - One Up On Wall Street
        LibraryBook(
            title: "One Up On Wall Street",
            author: "Peter Lynch",
            description: "How to use what you already know to make money in the market from the legendary Fidelity fund manager.",
            pageCount: 304,
            publishedYear: 1989,
            rating: 4.5,
            curriculumOrder: 4,
            coverGradientStart: "2D4A3E",
            coverGradientEnd: "1A2D25",
            level: .intermediate,
            categoryTags: [.investing, .strategy, .analysis],
            whyThisBook: "Peter Lynch ran the Magellan Fund at Fidelity, achieving an average annual return of 29.2% over 13 years. In this book, he shares his investment approach of finding 'tenbaggers' - stocks that increase tenfold in value.\n\nLynch teaches investors to use their everyday experiences to find investment opportunities, categorizing stocks into six types to help identify the best opportunities.",
            authorDetail: BookAuthor(
                name: "Peter Lynch",
                title: "Legendary Fidelity Fund Manager",
                bio: "Peter Lynch is a legendary American investor, known for achieving an average annual return of 29.2% as manager of the Magellan Fund at Fidelity Investments, making it the best-performing mutual fund in the world.",
                avatarGradientColors: ["2D4A3E", "1A2D25"]
            ),
            audioDurationSeconds: 2640,
            readTimeMinutes: 44,
            viewCount: "",
            lastUpdated: Calendar.current.date(from: DateComponents(year: 2026, month: 12, day: 20))!,
            keyHighlights: [
                BookKeyHighlight(title: "Invest in What You Know", description: "Your personal experiences give you an edge over Wall Street analysts.", iconName: "lightbulb.fill", iconColor: "F59E0B"),
                BookKeyHighlight(title: "Tenbaggers", description: "Look for stocks with the potential to increase 10x in value.", iconName: "arrow.up.circle.fill", iconColor: "22C55E"),
                BookKeyHighlight(title: "Six Stock Categories", description: "Classify stocks as slow growers, stalwarts, fast growers, cyclicals, turnarounds, or asset plays.", iconName: "square.grid.2x2.fill", iconColor: "3B82F6"),
                BookKeyHighlight(title: "Do Your Homework", description: "Research the company's story, financials, and competitive position.", iconName: "doc.text.magnifyingglass", iconColor: "8B5CF6")
            ],
            coreChapters: BookCoreChapter.listsByOrder[4] ?? [],
            discussions: []
        ),

        // Book 5 - Common Stocks and Uncommon Profits
        LibraryBook(
            title: "Common Stocks and Uncommon Profits",
            author: "Philip Fisher",
            description: "The growth investing masterpiece that influenced Warren Buffett's investment philosophy.",
            pageCount: 271,
            publishedYear: 1958,
            rating: 4.7,
            curriculumOrder: 5,
            coverGradientStart: "4A1E1E",
            coverGradientEnd: "2D1212",
            level: .intermediate,
            categoryTags: [.investing, .strategy, .analysis],
            whyThisBook: "Philip Fisher pioneered growth investing and developed the 'scuttlebutt' method of research. This book presents Fisher's 15 points to look for in a common stock.\n\nWarren Buffett describes himself as '85% Graham and 15% Fisher,' highlighting the profound impact this book had on his transition from pure value investing to quality-focused investing.",
            authorDetail: BookAuthor(
                name: "Philip Fisher",
                title: "Pioneer of Growth Investing",
                bio: "Philip Fisher was an American stock investor known for his investment philosophy, detailed in his book 'Common Stocks and Uncommon Profits.' He pioneered the growth investing strategy and influenced Warren Buffett.",
                avatarGradientColors: ["4A1E1E", "2D1212"]
            ),
            audioDurationSeconds: 1320,
            readTimeMinutes: 22,
            viewCount: "",
            lastUpdated: Calendar.current.date(from: DateComponents(year: 2026, month: 12, day: 20))!,
            keyHighlights: [
                BookKeyHighlight(title: "Scuttlebutt Method", description: "Research by talking to customers, suppliers, competitors, and employees.", iconName: "bubble.left.and.bubble.right.fill", iconColor: "3B82F6"),
                BookKeyHighlight(title: "15 Points", description: "A checklist of qualities to evaluate before investing in a company.", iconName: "checklist", iconColor: "22C55E"),
                BookKeyHighlight(title: "Hold for Long Term", description: "Buy great companies and hold them for years or decades.", iconName: "clock.fill", iconColor: "F59E0B"),
                BookKeyHighlight(title: "Management Quality", description: "The caliber of management is crucial to long-term success.", iconName: "person.3.fill", iconColor: "8B5CF6")
            ],
            coreChapters: BookCoreChapter.listsByOrder[5] ?? [],
            discussions: []
        ),

        // Book 6 - The Little Book of Common Sense Investing
        LibraryBook(
            title: "The Little Book of Common Sense Investing",
            author: "John C. Bogle",
            description: "The only way to guarantee your fair share of stock market returns. The case for index funds.",
            pageCount: 304,
            publishedYear: 2007,
            rating: 4.6,
            curriculumOrder: 6,
            coverGradientStart: "1E40AF",
            coverGradientEnd: "1E3A8A",
            level: .starter,
            categoryTags: [.investing, .strategy],
            whyThisBook: "John Bogle, founder of Vanguard, revolutionized investing by creating the first index fund. This book makes the case for passive investing and demonstrates why most active managers fail to beat the market.\n\nThe book teaches the importance of low costs, broad diversification, and staying the course through market volatility.",
            authorDetail: BookAuthor(
                name: "John C. Bogle",
                title: "Founder of Vanguard Group",
                bio: "John Clifton Bogle was the founder and chief executive of The Vanguard Group. He is credited with creating the first index fund and was a driving force behind the growth of passive investing.",
                avatarGradientColors: ["1E40AF", "1E3A8A"]
            ),
            audioDurationSeconds: 3180,
            readTimeMinutes: 53,
            viewCount: "",
            lastUpdated: Calendar.current.date(from: DateComponents(year: 2026, month: 12, day: 20))!,
            keyHighlights: [
                BookKeyHighlight(title: "Index Funds Win", description: "Most active managers underperform the market over time.", iconName: "chart.line.uptrend.xyaxis", iconColor: "22C55E"),
                BookKeyHighlight(title: "Costs Matter", description: "Every dollar paid in fees is a dollar less in returns.", iconName: "dollarsign.circle.fill", iconColor: "F59E0B"),
                BookKeyHighlight(title: "Stay the Course", description: "Time in the market beats timing the market.", iconName: "clock.arrow.circlepath", iconColor: "3B82F6"),
                BookKeyHighlight(title: "Simple is Best", description: "A total market index fund is all most investors need.", iconName: AppSymbols.ai, iconColor: "8B5CF6")
            ],
            coreChapters: BookCoreChapter.listsByOrder[6] ?? [],
            discussions: []
        ),

        // Book 7 - A Random Walk Down Wall Street
        LibraryBook(
            title: "A Random Walk Down Wall Street",
            author: "Burton Malkiel",
            description: "The time-tested strategy for successful investing. Understanding market efficiency.",
            pageCount: 432,
            publishedYear: 1973,
            rating: 4.4,
            curriculumOrder: 7,
            coverGradientStart: "7C2D12",
            coverGradientEnd: "451A03",
            level: .intermediate,
            categoryTags: [.economics, .investing, .analysis],
            whyThisBook: "Burton Malkiel's classic introduces the efficient market hypothesis and challenges the notion that expert stock pickers can consistently beat the market.\n\nThe book covers both fundamental and technical analysis, exploring their limitations, and makes the case for a diversified, low-cost investment strategy.",
            authorDetail: BookAuthor(
                name: "Burton Malkiel",
                title: "Professor at Princeton University",
                bio: "Burton Gordon Malkiel is an American economist and writer, most known for his classic finance book A Random Walk Down Wall Street. He is a proponent of the efficient market hypothesis.",
                avatarGradientColors: ["7C2D12", "451A03"]
            ),
            audioDurationSeconds: 2160,
            readTimeMinutes: 36,
            viewCount: "",
            lastUpdated: Calendar.current.date(from: DateComponents(year: 2026, month: 12, day: 20))!,
            keyHighlights: [
                BookKeyHighlight(title: "Efficient Markets", description: "Stock prices reflect all available information, making consistent outperformance difficult.", iconName: "equal.circle.fill", iconColor: "3B82F6"),
                BookKeyHighlight(title: "Random Walk", description: "Short-term price movements are unpredictable and follow a random pattern.", iconName: "shuffle", iconColor: "F59E0B"),
                BookKeyHighlight(title: "Diversification", description: "Don't put all your eggs in one basket; spread risk across assets.", iconName: "square.grid.3x3.fill", iconColor: "22C55E"),
                BookKeyHighlight(title: "Buy and Hold", description: "Time in the market beats timing the market.", iconName: "hand.raised.fill", iconColor: "8B5CF6")
            ],
            coreChapters: BookCoreChapter.listsByOrder[7] ?? [],
            discussions: []
        ),

        // Book 8 - The Essays of Warren Buffett
        LibraryBook(
            title: "The Essays of Warren Buffett",
            author: "Warren Buffett & Lawrence Cunningham",
            description: "Lessons for corporate America. Wisdom from the Oracle of Omaha's annual letters.",
            pageCount: 368,
            publishedYear: 1997,
            rating: 4.8,
            curriculumOrder: 8,
            coverGradientStart: "B45309",
            coverGradientEnd: "78350F",
            level: .advanced,
            categoryTags: [.investing, .business, .strategy],
            whyThisBook: "This collection compiles Warren Buffett's annual shareholder letters into a coherent philosophy of investing and business management.\n\nThe essays cover corporate governance, finance, investing, and common stock, providing direct insight into the mind of the world's most successful investor.",
            authorDetail: BookAuthor(
                name: "Warren Buffett",
                title: "Chairman, Berkshire Hathaway",
                bio: "Warren Edward Buffett is an American business magnate, investor, and philanthropist. Known as the 'Oracle of Omaha,' he is one of the most successful investors in history and consistently ranks among the world's wealthiest people.",
                avatarGradientColors: ["B45309", "78350F"]
            ),
            audioDurationSeconds: 1260,
            readTimeMinutes: 21,
            viewCount: "",
            lastUpdated: Calendar.current.date(from: DateComponents(year: 2026, month: 12, day: 20))!,
            keyHighlights: [
                BookKeyHighlight(title: "Circle of Competence", description: "Stay within areas you truly understand.", iconName: "circle.dashed", iconColor: "3B82F6"),
                BookKeyHighlight(title: "Economic Moats", description: "Invest in businesses with durable competitive advantages.", iconName: "shield.checkered", iconColor: "22C55E"),
                BookKeyHighlight(title: "Owner Earnings", description: "Focus on cash flow available to shareholders after maintenance capex.", iconName: "banknote.fill", iconColor: "F59E0B"),
                BookKeyHighlight(title: "Long-term Focus", description: "Our favorite holding period is forever.", iconName: "infinity", iconColor: "8B5CF6")
            ],
            coreChapters: BookCoreChapter.listsByOrder[8] ?? [],
            discussions: []
        ),

        // Book 9 - The Little Book that Still Beats the Market (replaces Security Analysis)
        LibraryBook(
            title: "The Little Book that Still Beats the Market",
            author: "Joel Greenblatt",
            description: "The 'Magic Formula' — a simple, systematic way to buy good companies at bargain prices.",
            pageCount: 176,
            publishedYear: 2010,
            rating: 4.5,
            curriculumOrder: 9,
            coverGradientStart: "10B981",
            coverGradientEnd: "065F46",
            level: .intermediate,
            categoryTags: [.investing, .strategy, .finance],
            whyThisBook: "Joel Greenblatt distills value investing into a two-factor 'Magic Formula': buy above-average companies (high return on capital) at below-average prices (high earnings yield), and hold them systematically.\n\nThe book argues the edge isn't secret — it's behavioral. The formula underperforms often enough that most investors abandon it, which is exactly why it keeps working for those who don't.",
            authorDetail: BookAuthor(
                name: "Joel Greenblatt",
                title: "Founder, Gotham Capital · Columbia Professor",
                bio: "Joel Greenblatt is an American investor, hedge-fund manager, and Columbia Business School professor. At Gotham Capital he compounded capital at roughly 40% annually for two decades, and he popularized the 'Magic Formula' approach to value investing.",
                avatarGradientColors: ["10B981", "065F46"]
            ),
            audioDurationSeconds: 2580,
            readTimeMinutes: 43,
            viewCount: "",
            lastUpdated: Calendar.current.date(from: DateComponents(year: 2026, month: 12, day: 20))!,
            keyHighlights: [
                BookKeyHighlight(title: "The Magic Formula", description: "Rank stocks by earnings yield and return on capital, then buy the best.", iconName: "function", iconColor: "22C55E"),
                BookKeyHighlight(title: "Earnings Yield", description: "Buy companies cheap relative to the profits they actually generate.", iconName: "percent", iconColor: "3B82F6"),
                BookKeyHighlight(title: "Return on Capital", description: "Favor businesses that earn high returns on the capital they deploy.", iconName: "chart.line.uptrend.xyaxis", iconColor: "F59E0B"),
                BookKeyHighlight(title: "Discipline Over Emotion", description: "The formula works over years precisely because most can't stick with it.", iconName: "brain.head.profile", iconColor: "8B5CF6")
            ],
            coreChapters: BookCoreChapter.listsByOrder[9] ?? [],
            discussions: []
        ),

        // Book 10 - The Most Important Thing
        LibraryBook(
            title: "The Most Important Thing",
            author: "Howard Marks",
            description: "Uncommon sense for the thoughtful investor. Legendary Oaktree Capital insights.",
            pageCount: 200,
            publishedYear: 2011,
            rating: 4.7,
            curriculumOrder: 10,
            coverGradientStart: "581C87",
            coverGradientEnd: "3B0764",
            level: .advanced,
            categoryTags: [.investing, .psychology, .strategy],
            whyThisBook: "Howard Marks distills 40 years of investment wisdom into the essential principles that separate successful investors from the rest.\n\nThe book covers second-level thinking, understanding market cycles, managing risk, and the importance of contrarian thinking in achieving superior returns.",
            authorDetail: BookAuthor(
                name: "Howard Marks",
                title: "Co-Chairman, Oaktree Capital",
                bio: "Howard Stanley Marks is an American investor and writer. He is the co-founder and co-chairman of Oaktree Capital Management, the largest investor in distressed securities worldwide.",
                avatarGradientColors: ["581C87", "3B0764"]
            ),
            audioDurationSeconds: 3720,
            readTimeMinutes: 62,
            viewCount: "",
            lastUpdated: Calendar.current.date(from: DateComponents(year: 2026, month: 12, day: 20))!,
            keyHighlights: [
                BookKeyHighlight(title: "Second-Level Thinking", description: "Go beyond the obvious to find insights others miss.", iconName: "brain.head.profile", iconColor: "8B5CF6"),
                BookKeyHighlight(title: "Understanding Risk", description: "Risk means more things can happen than will happen.", iconName: "exclamationmark.triangle.fill", iconColor: "F59E0B"),
                BookKeyHighlight(title: "Market Cycles", description: "Markets swing between euphoria and despair; position accordingly.", iconName: "waveform.path", iconColor: "3B82F6"),
                BookKeyHighlight(title: "Contrarian Thinking", description: "The best opportunities come from disagreeing with consensus.", iconName: "arrow.left.arrow.right", iconColor: "22C55E")
            ],
            coreChapters: BookCoreChapter.listsByOrder[10] ?? [],
            discussions: []
        )
    ]
}

// MARK: - Study-guide grounding
//
// What the "Ask the Agent" chat is grounded ON. The agent must answer from CAYDEX'S OWN
// STUDY GUIDE, not from a model's recollection of the published book: our guides are our
// own writing about the ideas (Terms of Use §8), and reproducing an author's expression is
// the one exposure a disclaimer cannot cure.
//
// ⚠️ SIZE IS A CORRECTNESS CONSTRAINT, NOT A NICETY. The backend rejects a `context` over
// CHAT_MESSAGE_HARD_MAX (8,000) with a Pydantic 422, whose body is FastAPI's default shape
// rather than the {error_code, ...} envelope iOS decodes — so an oversized digest surfaces
// as an unmapped error, not a handled one. The authored core text is 19k–58k characters per
// book, i.e. 2.4x–7.2x the cap, so the full text can never be sent; and truncating it would
// leave the model confident about the first quarter of a book and blind to the rest, which
// is worse than not grounding at all. We send the OUTLINE instead — every core's title plus
// its one-line description, which is where the actual claim lives.

/// Which slice of a book's guide to ground a chat on.
enum BookGroundingMode {
    /// Whole-book: the reader tapped "Ask the Agent" on a card, with no core selected.
    case overview
    /// A specific core is on screen — ground on its full text, plus the outline as a map so
    /// "how does this connect to core 9?" still works.
    case passage(CoreChapterContent)
}

extension LibraryBook {

    /// Build the grounding text sent as the chat's `context`.
    ///
    /// `maxChars` defaults to half the server cap deliberately: the client enforces the
    /// budget itself rather than relying on server-side truncation, so the shape of what
    /// gets dropped is a decision made here rather than a cut mid-sentence made there.
    func studyGuideContext(_ mode: BookGroundingMode = .overview, maxChars: Int = 4000) -> String {
        let cores = BookCoreChapter.listsByOrder[curriculumOrder] ?? coreChapters

        // A `.passage` chat carries the whole core on screen, so it has its own, larger budget.
        let budget: Int = {
            if case .passage = mode { return max(maxChars, CoreChapterContent.groundingContextBudget) }
            return maxChars
        }()

        // Deliberately says "reference notes", not "Caydex study guide": the agent reads this
        // and used to echo the label back in every reply. Attribution belongs in the grounding
        // chip and the source pill, not in the prose. The second sentence still has to say
        // these are NOT the book's text, or the model assumes it is holding the real thing.
        let header = "Reference notes on the ideas in \"\(title)\" by \(author) — "
            + "\(cores.count) sections. These are original commentary, NOT the book's text."

        // Never dropped: it is what makes the model admit a gap instead of inventing one,
        // and what keeps it discussing our guide rather than reciting the book.
        let trailer = "Answer from these notes without naming or referring to them. If they do "
            + "not cover something, say so briefly and answer from the method generally rather "
            + "than quoting the book."

        func outline(withDescriptions: Bool, limit: Int) -> String {
            let shown = cores.prefix(limit)
            let lines = shown.map { core -> String in
                withDescriptions && !core.description.isEmpty
                    ? "\(core.number). \(core.title) — \(core.description)"
                    : "\(core.number). \(core.title)"
            }
            let omitted = cores.count - shown.count
            let tail = omitted > 0 ? "\n(\(omitted) further cores not shown)" : ""
            return "Core outline:\n" + lines.joined(separator: "\n") + tail
        }

        let passageBlock: String? = {
            if case .passage(let core) = mode {
                return "The reader is on this core now:\n" + core.plainTextForGrounding()
            }
            return nil
        }()

        let why: String? = {
            guard case .overview = mode, !whyThisBook.isEmpty else { return nil }
            return "Why this book: " + whyThisBook.prefix(320)
        }()

        let highlights: String? = {
            guard case .overview = mode, !keyHighlights.isEmpty else { return nil }
            let items = keyHighlights.prefix(4).map { "\($0.title): \($0.description)" }
            return "Key ideas: " + items.joined(separator: " · ")
        }()

        // Degradation ladder, most expendable first. A `.passage` chat already carries the
        // core's full text, so its outline is titles-only from the start — the outline is a
        // map there, not the content.
        let inPassage = passageBlock != nil
        let ladder: [(Bool, Bool, Int)] = [   // (includeExtras, outlineDescriptions, coreLimit)
            (true,  !inPassage, cores.count),
            (true,  false,      cores.count),
            (false, false,      cores.count),
            (false, false,      max(1, cores.count / 2)),
        ]

        var rendered = ""
        for (includeExtras, withDescriptions, limit) in ladder {
            let parts: [String?] = [
                header,
                includeExtras ? why : nil,
                includeExtras ? highlights : nil,
                passageBlock,
                outline(withDescriptions: withDescriptions, limit: limit),
                trailer,
            ]
            rendered = parts.compactMap { $0 }.joined(separator: "\n\n")
            if rendered.count <= budget { return rendered }
        }

        // Everything expendable is gone and it is still over budget: cut the outline, never
        // the header or the trailer, and say that we did.
        let floor = [header, passageBlock, trailer].compactMap { $0 }.joined(separator: "\n\n")
        guard rendered.count > budget else { return rendered }
        return String(floor.prefix(budget))
    }
}
