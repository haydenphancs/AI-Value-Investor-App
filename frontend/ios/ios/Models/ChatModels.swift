//
//  ChatModels.swift
//  ios
//
//  Data models for the Chat tab in Learn/Wiser section
//

import Foundation
import SwiftUI

// MARK: - Suggestion Chip Type
enum SuggestionChipType {
    case question
    case hashtag
    case ticker

    var textColor: Color {
        switch self {
        case .question: return AppColors.primaryBlue
        case .hashtag: return AppColors.neutral
        case .ticker: return AppColors.bullish
        }
    }

    var backgroundColor: Color {
        switch self {
        case .question: return AppColors.primaryBlue.opacity(0.15)
        case .hashtag: return AppColors.neutral.opacity(0.15)
        case .ticker: return AppColors.bullish.opacity(0.15)
        }
    }

    var borderColor: Color {
        switch self {
        case .question: return AppColors.primaryBlue.opacity(0.3)
        case .hashtag: return AppColors.neutral.opacity(0.3)
        case .ticker: return AppColors.bullish.opacity(0.3)
        }
    }
}

// MARK: - Suggestion Chip
struct SuggestionChip: Identifiable {
    let id = UUID()
    let text: String
    let type: SuggestionChipType

    static func inferType(from text: String) -> SuggestionChipType {
        if text.contains("#") && text.contains("?") {
            return .question
        } else if text.hasPrefix("#") {
            return .hashtag
        } else if text.contains("?") {
            return .question
        } else if text.contains("$") || text.uppercased() == text {
            return .ticker
        }
        return .question
    }
}

// MARK: - Chat Message
struct ChatMessage: Identifiable {
    let id = UUID()
    let content: String
    let isFromUser: Bool
    let timestamp: Date
    let citations: [ChatCitation]?

    init(content: String, isFromUser: Bool, timestamp: Date = Date(), citations: [ChatCitation]? = nil) {
        self.content = content
        self.isFromUser = isFromUser
        self.timestamp = timestamp
        self.citations = citations
    }
}

// MARK: - Chat Citation
struct ChatCitation: Identifiable {
    let id = UUID()
    let source: String
    let title: String
    let url: String?
}

// MARK: - Chat Session
struct ChatSession: Identifiable {
    let id = UUID()
    let title: String
    let previewMessage: String
    let lastMessageAt: Date
    let messageCount: Int

    var timeAgo: String {
        let formatter = RelativeDateTimeFormatter()
        formatter.unitsStyle = .abbreviated
        return formatter.localizedString(for: lastMessageAt, relativeTo: Date())
    }
}

// MARK: - Chat Input Attachment Type
enum ChatAttachmentType: String, CaseIterable {
    case voice = "Voice"
    case image = "Image"

    var iconName: String {
        switch self {
        case .voice: return "mic.fill"
        case .image: return "photo.fill"
        }
    }
}

// MARK: - Chat History Item Type
enum ChatHistoryItemType: String, CaseIterable {
    case book = "BOOK"
    case concept = "CONCEPT"
    case stock = "STOCK"
    case normal = "NORMAL"
    case journey = "JOURNEY"
    case report = "REPORT"
    /// A chat about one portfolio (`ChatContextType.portfolio`; backend session_type PORTFOLIO).
    case portfolio = "PORTFOLIO"

    var displayName: String {
        rawValue
    }

    var textColor: Color {
        switch self {
        case .book: return AppColors.gain // Green
        case .concept: return AppColors.primaryBlue // Blue
        case .stock: return AppColors.gain // Green
        case .normal: return AppColors.textSecondary
        case .journey: return AppColors.caution // Amber
        case .report: return AppColors.loss // Red
        case .portfolio: return AppColors.accentCyan // Cyan (text role)
        }
    }
}

// MARK: - Chat History Item
struct ChatHistoryItem: Identifiable {
    let id = UUID()
    let sessionId: String?  // Backend session UUID for API calls
    let type: ChatHistoryItemType
    let title: String
    let preview: String
    let timestamp: Date
    let isSaved: Bool
    /// What the chat is about, drawn beside the badge: "ORCL", "S&P 500", a book's title
    /// (`ChatSessionDTO.subject`). nil for a general chat.
    let subject: String?
    /// The company, fund or coin behind `subject` ("Oracle Corporation"). Never drawn: the search
    /// reads it, so "Oracle" finds the ORCL chats.
    let subjectName: String?
    /// What people also call it ("google"). Never drawn either.
    let subjectAliases: [String]

    /// Convenience init without sessionId (for sample data)
    init(type: ChatHistoryItemType, title: String, preview: String, timestamp: Date, isSaved: Bool,
         subject: String? = nil) {
        self.sessionId = nil
        self.type = type
        self.title = title
        self.preview = preview
        self.timestamp = timestamp
        self.isSaved = isSaved
        self.subject = subject
        self.subjectName = nil
        self.subjectAliases = []
    }

    /// Full init with sessionId (for real data from backend)
    init(sessionId: String, type: ChatHistoryItemType, title: String, preview: String, timestamp: Date, isSaved: Bool,
         subject: String? = nil, subjectName: String? = nil, subjectAliases: [String] = []) {
        self.sessionId = sessionId
        self.type = type
        self.title = title
        self.preview = preview
        self.timestamp = timestamp
        self.isSaved = isSaved
        self.subject = subject
        self.subjectName = subjectName
        self.subjectAliases = subjectAliases
    }

    /// The chat as a prompt names it, its subject included: two chats can hold the same question
    /// ("What's the market mood?" about ORCL and about ACHR).
    var titleForPrompt: String {
        guard let subject else { return "“\(title)”" }
        return "“\(title)” (\(subject))"
    }

    var timeAgo: String {
        let calendar = Calendar.current
        let now = Date()

        if calendar.isDateInToday(timestamp) {
            let formatter = RelativeDateTimeFormatter()
            formatter.unitsStyle = .abbreviated
            return formatter.localizedString(for: timestamp, relativeTo: now)
        } else if calendar.isDateInYesterday(timestamp) {
            return "1d ago"
        } else {
            let formatter = DateFormatter()
            formatter.dateFormat = "MM/dd/yyyy"
            return formatter.string(from: timestamp)
        }
    }
}

// MARK: - Chat History Section
enum ChatHistorySection: String, CaseIterable {
    case pinned = "PINNED"
    case today = "TODAY"
    case yesterday = "YESTERDAY"
    case older = "OLDER"
}

// MARK: - Chat History Grouped
struct ChatHistoryGroup: Identifiable {
    /// Stable identity = the section (each section appears at most once per list). A fresh UUID would
    /// re-mint identities on every search keystroke, tearing down the list + resetting scroll.
    var id: ChatHistorySection { section }
    let section: ChatHistorySection
    let items: [ChatHistoryItem]
}

// MARK: - Sample Data
extension SuggestionChip {
    static let sampleData: [SuggestionChip] = [
        // Was "Should I buy #AAPL?" — a dead-end chip the app itself offered (E3).
        SuggestionChip(text: "What's the outlook for #AAPL?", type: .question),
        SuggestionChip(text: "#Tech Stocks", type: .hashtag),
        SuggestionChip(text: "#Crypto", type: .hashtag),
        SuggestionChip(text: "What does this chart mean?", type: .question),
        SuggestionChip(text: "Why #TSLA moved?", type: .ticker)
    ]

    /// For an empty chat about a Journey lesson, which the day's market questions have nothing to do with.
    static let forLesson: [SuggestionChip] = [
        SuggestionChip(text: "Explain this lesson in simple terms", type: .question),
        SuggestionChip(text: "Give me a real example", type: .question),
        SuggestionChip(text: "Quiz me on this lesson", type: .question),
    ]

    /// Starter chips for a book chat, derived from that book's own cores.
    ///
    /// `sampleData` above is stock-flavoured ("What's the outlook for #AAPL?"), which is the wrong
    /// question set entirely on a Learn screen — and it was what an empty book chat showed.
    /// Derived from the authored cores rather than a second hand-maintained table, so a book
    /// whose guide changes cannot drift from its own chips.
    ///
    /// Returns [] for an unknown order; the caller falls back to `sampleData`.
    static func forBook(curriculumOrder: Int) -> [SuggestionChip] {
        guard let cores = BookCoreChapter.listsByOrder[curriculumOrder], !cores.isEmpty else {
            return []
        }
        // Three cores spread across the guide (opening / middle / closing) rather than the
        // first three, so the chips sample the whole book instead of its introduction — and
        // so two books never show a similar-looking set. Indices are de-duplicated, because a
        // 1- or 2-core book would otherwise offer the same core twice.
        let picks = NSOrderedSet(array: [0, cores.count / 2, cores.count - 1])
            .compactMap { $0 as? Int }

        // The opener is deliberately the one shared chip: it is the question a reader actually
        // starts with, and its ANSWER is book-specific because the voice and guide behind it are.
        var chips = [SuggestionChip(text: "What's the one big idea?", type: .question)]
        for (offset, index) in picks.enumerated() where index >= 0 && index < cores.count {
            let title = cores[index].title
            // Vary the verb by position so the set reads as a set, not a list of one question:
            // explain the opening and middle ideas, then apply the closing one.
            chips.append(SuggestionChip(
                text: offset == picks.count - 1 && picks.count > 1
                    ? "How do I apply \(title)?"
                    : "Explain: \(title)",
                type: .question
            ))
        }
        return chips
    }
}

/// Which "Ask Cay AI" on the Updates tab opened the chat — it only orders the starter chips.
enum UpdatesChatFocus {
    /// The Insights card (or its detail sheet): what is happening, what it means, and how the
    /// tone of the coverage has moved. The news-tone chart lost its own "Ask about this"
    /// (owner, TestFlight 1.0 (11)), so its question is one of this chat's chips.
    case card
}

extension SuggestionChip {
    /// Starter chips for a chat opened from the Updates tab. Deterministic templates — no
    /// model call — about the feed the user is looking at. `subject` is what the question
    /// calls the feed (`NewsFilterTab.chatQuestionSubject`: "ORCL", "BTC", "the S&P 500");
    /// nil for the Market feed. Every chip is a question the grounded chat
    /// can answer from the card, the headlines, the News Tone card (every window) or its tools.
    /// "Is news on…", not "Is the news on…": with "the Nasdaq Composite" the longer form was
    /// wider than the chip row on a 375-pt iPhone (tests/test_ios_market_subject_name.py).
    static func forUpdates(subject: String?, focus: UpdatesChatFocus) -> [SuggestionChip] {
        let texts: [String]
        if let raw = subject?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty {
            let t = raw
            switch focus {
            case .card:
                texts = ["Why is \(t) moving?",
                         "What does this news mean for \(t)?",
                         "Is news on \(t) getting better or worse?",
                         "What should I watch next for \(t)?"]
            }
        } else {
            switch focus {
            case .card:
                texts = ["What's driving the market today?",
                         "Which sectors are leading and lagging?",
                         "Is market news getting better or worse?",
                         "What should I watch next?"]
            }
        }
        return texts.map { SuggestionChip(text: $0, type: .question) }
    }
}

extension NewsFilterTab {
    /// What an Updates question calls this feed. A stock or a fund keeps its ticker ("ORCL");
    /// a coin is its bare symbol ("BTC", never the stored pair "BTCUSD"); an index or a
    /// commodity is its plain name ("the S&P 500", "gold"), never its data code ("^GSPC",
    /// "GCUSD"), which landed in the user's own question bubble and the chat's history title
    /// (2026-12-22). Read from `scope`, the data key; the chat itself stays grounded on it
    /// (`chatReferenceId`).
    var chatQuestionSubject: String {
        switch assetType?.lowercased() {
        case "index": return MarketSubjectName.indexQuestionSubject(scope)
        case "commodity": return MarketSubjectName.commodityQuestionSubject(scope)
        case "crypto": return CryptoSymbol.bare(scope)
        default: return title
        }
    }
}

extension ChatSession {
    static let sampleData: [ChatSession] = [
        ChatSession(
            title: "Apple Stock Analysis",
            previewMessage: "Based on the current P/E ratio and market conditions...",
            lastMessageAt: Calendar.current.date(byAdding: .hour, value: -2, to: Date())!,
            messageCount: 5
        ),
        ChatSession(
            title: "Understanding P/E Ratios",
            previewMessage: "The P/E ratio is calculated by dividing...",
            lastMessageAt: Calendar.current.date(byAdding: .day, value: -1, to: Date())!,
            messageCount: 8
        ),
        ChatSession(
            title: "Crypto Market Overview",
            previewMessage: "The cryptocurrency market has been volatile...",
            lastMessageAt: Calendar.current.date(byAdding: .day, value: -3, to: Date())!,
            messageCount: 12
        )
    ]
}

extension ChatHistoryItem {
    // Today items
    static let todayItems: [ChatHistoryItem] = [
        ChatHistoryItem(
            type: .book,
            title: "The Psychology of Money",
            preview: "Discussing key insights from Morgan Housel's book about wealth, greed, and...",
            timestamp: Calendar.current.date(byAdding: .hour, value: -2, to: Date())!,
            isSaved: false,
            subject: "The Psychology of Money"
        ),
        ChatHistoryItem(
            type: .concept,
            title: "Compound Interest Explained",
            preview: "Understanding the power of compound interest and how it can exponentially gro...",
            timestamp: Calendar.current.date(byAdding: .hour, value: -4, to: Date())!,
            isSaved: false
        ),
        ChatHistoryItem(
            type: .stock,
            title: "AAPL Stock Analysis",
            preview: "Current price: $182.45 (+2.3%) • Market cap: $2.85T • P/E ratio: 29.4 • Analyzin...",
            timestamp: Calendar.current.date(byAdding: .hour, value: -5, to: Date())!,
            isSaved: false,
            subject: "AAPL"
        )
    ]

    // Yesterday items
    static let yesterdayItems: [ChatHistoryItem] = [
        ChatHistoryItem(
            type: .normal,
            title: "What is a report?",
            preview: "Comprehensive analysis of market trends, sector performance, and economic...",
            timestamp: Calendar.current.date(byAdding: .day, value: -1, to: Date())!,
            isSaved: false
        ),
        ChatHistoryItem(
            type: .journey,
            title: "My Investment Journey",
            preview: "Planning a 10-year investment strategy from beginner to advanced portfolio...",
            timestamp: Calendar.current.date(byAdding: .day, value: -1, to: Date())!,
            isSaved: false
        ),
        ChatHistoryItem(
            type: .normal,
            title: "What is Rich Dad Poor Dad book?",
            preview: "Exploring Robert Kiyosaki's principles on financial education and building wealth...",
            timestamp: Calendar.current.date(byAdding: .day, value: -1, to: Date())!,
            isSaved: false
        ),
        ChatHistoryItem(
            type: .normal,
            title: "TSLA Review",
            preview: "Current price: $248.92 (-1.2%) • Market cap: $789B • Analyzing Tesla's recent...",
            timestamp: Calendar.current.date(byAdding: .day, value: -1, to: Date())!,
            isSaved: false
        )
    ]

    // Older items
    static let olderItems: [ChatHistoryItem] = [
        ChatHistoryItem(
            type: .stock,
            title: "AMZN E-commerce Dominance",
            preview: "Current price: $151.23 (+0.9%) • AWS cloud services and retail expansion...",
            timestamp: Calendar.current.date(from: DateComponents(year: 2025, month: 12, day: 20))!,
            isSaved: false
        ),
        ChatHistoryItem(
            type: .report,
            title: "Global Economic Outlook",
            preview: "Comprehensive analysis of GDP growth, inflation trends, and monetary policy...",
            timestamp: Calendar.current.date(from: DateComponents(year: 2025, month: 12, day: 18))!,
            isSaved: true
        ),
        ChatHistoryItem(
            type: .book,
            title: "The Millionaire Next Door",
            preview: "Research-based insights on wealth accumulation habits and the frugal...",
            timestamp: Calendar.current.date(from: DateComponents(year: 2025, month: 12, day: 18))!,
            isSaved: false
        ),
        ChatHistoryItem(
            type: .journey,
            title: "Debt Elimination Strategy",
            preview: "Systematic approach to becoming debt-free using snowball and avalanche...",
            timestamp: Calendar.current.date(from: DateComponents(year: 2025, month: 11, day: 25))!,
            isSaved: true
        ),
        ChatHistoryItem(
            type: .normal,
            title: "Risk-Adjusted Returns",
            preview: "Understanding Sharpe ratio, beta, and alpha for evaluating investment...",
            timestamp: Calendar.current.date(from: DateComponents(year: 2025, month: 11, day: 23))!,
            isSaved: false
        )
    ]

    static let sampleGroups: [ChatHistoryGroup] = [
        ChatHistoryGroup(section: .today, items: todayItems),
        ChatHistoryGroup(section: .yesterday, items: yesterdayItems),
        ChatHistoryGroup(section: .older, items: olderItems)
    ]
}
