//
//  LearnSearchIndex.swift
//  ios
//
//  Finds Wiser's lessons, Money Moves, books and cores by the words of their titles and texts.
//  What goes in comes from `LearnSearchContent`.
//
//  ⚠️ FOUNDATION ONLY. There is no XCTest target, so
//  `backend/tests/test_ios_app_check_2026_12_28_wiser_search_rules.py` pipes this file into
//  `xcrun swift -` and executes it.
//

import Foundation

/// The lists on the search page, in the order they are shown.
enum LearnSearchGroup: CaseIterable {
    case lessons
    case moneyMoves
    case books
    case cores

    var title: String {
        switch self {
        case .lessons: return "Lessons"
        case .moneyMoves: return "Money Moves"
        case .books: return "Book Guides"
        case .cores: return "Cores"
        }
    }
}

/// What a row opens.
enum LearnSearchTarget: Hashable {
    case lesson(title: String)
    case moneyMove(slug: String)
    case book(curriculumOrder: Int)
    case core(curriculumOrder: Int, number: Int)

    var group: LearnSearchGroup {
        switch self {
        case .lesson: return .lessons
        case .moneyMove: return .moneyMoves
        case .book: return .books
        case .core: return .cores
        }
    }
}

struct LearnSearchHit: Identifiable, Equatable {
    let target: LearnSearchTarget
    let title: String
    let detail: String
    /// The row's SF Symbol.
    let symbol: String

    var id: LearnSearchTarget { target }
}

struct LearnSearchEntry {
    let hit: LearnSearchHit
    /// Words that find the entry besides its title. Not shown in the row.
    let otherText: String
}

struct LearnSearchIndex {
    private struct Row {
        let hit: LearnSearchHit
        let titleWords: Set<String>
        let allWords: Set<String>
    }

    /// One letter would list almost everything.
    static let minimumLetters = 2

    private var rows: [Row] = []

    init(entries: [LearnSearchEntry] = []) {
        var listed = Set<LearnSearchTarget>()
        for entry in entries {
            let titleWords = Self.pageWords(in: entry.hit.title)
            // A row without a title says nothing, and a page is listed once.
            guard !titleWords.isEmpty, listed.insert(entry.hit.target).inserted else { continue }
            let allWords = titleWords.union(Self.pageWords(in: entry.otherText))
            rows.append(Row(hit: entry.hit, titleWords: titleWords, allWords: allWords))
        }
    }

    /// Everything that has each typed word. A title that has them all comes before a page that only
    /// mentions them; within both, the order the entries came in.
    func hits(for text: String) -> [LearnSearchHit] {
        // "sp500" and "s&p500" are typed for "sp 500" and "s&p 500".
        let apart = text.replacingOccurrences(
            of: #"([A-Za-z])(\d{3})"#, with: "$1 $2", options: .regularExpression
        )
        let all = Self.words(in: apart)
        let telling = all.filter { !Self.smallWords.contains($0) }
        let typed = telling.isEmpty ? all : telling
        let letters = typed.reduce(0) { $0 + $1.count }
        guard letters >= Self.minimumLetters else { return [] }

        // The letter behind the sign of "p/e" or "at&t" is a word, not the start of one.
        let endsInPair = text.range(of: #"\b\w{1,2}[&/]\w\W*$"#, options: .regularExpression) != nil
        // Two letters start a word on almost every page: in a text they have to be the word.
        let isShort = letters == Self.minimumLetters
        // Most titles have a "the". Alone, or half typed, it finds none of them.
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
    }

    /// Each typed word is on the page as it is, as the start of a word ("compou"), or with its
    /// ending off ("whales").
    private static func matches(_ typed: [String], in words: Set<String>, lastIsWhole: Bool) -> Bool {
        for (position, word) in typed.enumerated() where !words.contains(word) {
            // One or two letters before another word ("s&p 500", "ai stocks") are a word of their
            // own. As the start of one they would fit almost every page.
            let isWhole = position < typed.count - 1 ? word.count <= 2 : lastIsWhole
            guard !isWhole else { return false }
            let found = words.contains { $0.hasPrefix(word) }
                || withoutEnding(word).contains { words.contains($0) }
            guard found else { return false }
        }
        return true
    }

    /// What a plural or a longer form may stand for: "whale" for "whales", "trade" for "trading".
    /// These endings and no others: "costco" is no "cost", "openai" is no "open".
    private static func withoutEnding(_ word: String) -> [String] {
        endings.compactMap { ending -> String? in
            guard word.hasSuffix(ending.typed) else { return nil }
            let stem = word.dropLast(ending.typed.count)
            // "etfs" and "taxes" are plurals too. "news" is not more than one "new", nor "notes" of "not".
            let isShortPlural = stem.count == 3 && word != "news"
                && (ending.typed == "s" || (ending.typed == "es" && stem.hasSuffix("x")))
            guard stem.count >= 4 || isShortPlural else { return nil }
            return String(stem) + ending.page
        }
    }

    private static let endings: [(typed: String, page: String)] = [
        ("s", ""), ("es", ""), ("ies", "y"), ("ed", ""), ("d", ""), ("ing", ""), ("ing", "e"), ("ly", "")
    ]

    /// Words that name no topic. They count only while nothing else is typed, and then only in
    /// titles: "how" finds How Amazon Built Its Moat.
    private static let smallWords: Set<String> = [
        "a", "an", "and", "are", "at", "by", "can", "do", "does", "for", "how", "i", "if", "in", "is",
        "it", "mean", "my", "of", "on", "or", "should", "that", "the", "to", "vs", "what", "whats",
        "when", "why", "with", "work", "you", "your",
        // The rest of a question. Not "learn" or "where": a heading of a book needs each of them.
        "about", "define", "definition", "did", "explain", "explained", "happen", "happened",
        "importance", "important", "me", "meaning", "means", "read", "reading", "tell", "understand",
        "understanding", "was", "were", "who", "whos", "works"
    ]

    /// The words of a page, with "pe" for its "P/E" and "sp" for its "S&P": people type them so.
    private static func pageWords(in text: String) -> Set<String> {
        let joined = text.replacingOccurrences(
            of: #"\b([A-Za-z]{1,2})[&/]([A-Za-z]{1,2})\b"#, with: "$1$2", options: .regularExpression
        )
        let own = Set(words(in: text))
        return joined == text ? own : own.union(words(in: joined))
    }

    /// The words of a text in lower case and without accents. Apostrophes are dropped, not split
    /// at, so "buffett's" finds the title whichever apostrophe the keyboard sends.
    static func words(in text: String) -> [String] {
        let joined = text.filter { !apostrophes.contains($0) }
        let folded = joined.folding(
            options: [.caseInsensitive, .diacriticInsensitive, .widthInsensitive],
            locale: nil   // the phone's language would turn "I" into another letter in Turkish
        )
        return folded
            .split { !$0.isLetter && !$0.isNumber }
            .map(String.init)
    }

    private static let apostrophes: Set<Character> = ["'", "’", "‘", "ʼ", "`", "´"]
}

// MARK: - Sample Data
extension LearnSearchHit {
    static let sampleData: [LearnSearchHit] = [
        LearnSearchHit(target: .lesson(title: "Economic Moats"), title: "Economic Moats",
                       detail: "Analysis · 3 min", symbol: "graduationcap.fill"),
        LearnSearchHit(target: .moneyMove(slug: "how-amazon-built-its-moat"),
                       title: "How Amazon Built Its Moat",
                       detail: "The Blueprints · 6 min", symbol: "trophy.fill"),
        LearnSearchHit(target: .book(curriculumOrder: 8), title: "The Essays of Warren Buffett",
                       detail: "Warren Buffett & Lawrence Cunningham", symbol: "book.closed.fill"),
        LearnSearchHit(target: .core(curriculumOrder: 8, number: 3),
                       title: "Determining the Strength of the Moat",
                       detail: "Core 3 · The Essays of Warren Buffett", symbol: "book.fill")
    ]
}
