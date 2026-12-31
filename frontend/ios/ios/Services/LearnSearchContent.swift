//
//  LearnSearchContent.swift
//  ios
//
//  What Wiser's search can find: the lessons, Money Moves, books and cores this phone can open
//  right now, from the same stores that open them. A new article or lesson from the server is
//  found with no app update.
//

import Foundation

@MainActor
enum LearnSearchContent {
    static func entries() -> [LearnSearchEntry] {
        var entries: [LearnSearchEntry] = lessons()
        entries += moneyMoves()
        entries += bookGuides()
        entries += cores()
        return entries
    }

    private static func lessons() -> [LearnSearchEntry] {
        let store = JourneyContentStore.shared
        var entries: [LearnSearchEntry] = []
        for level in store.catalogLevels() {
            for lesson in level.lessons {
                // nil for a lesson whose cards are not on this phone: it would open stand-in text.
                guard let minutes = store.estimatedMinutes(forLessonTitled: lesson.title) else { continue }
                let hit = LearnSearchHit(
                    target: .lesson(title: lesson.title),
                    title: lesson.title,
                    detail: "\(level.level.title) · \(minutes) min",
                    symbol: "graduationcap.fill"
                )
                // With its badge, so that "crypto" finds every lesson that carries it.
                var texts: [String] = [lesson.description, lesson.category.badgeText ?? ""]
                if lesson.category == .crypto { texts.append("cryptocurrency") }
                for card in store.cards(forLessonTitled: lesson.title) ?? [] {
                    texts += [card.title, card.audioText, card.completionTitle, card.completionSubtitle]
                        .compactMap { $0 }
                }
                entries.append(LearnSearchEntry(hit: hit, otherText: texts.joined(separator: " ")))
            }
        }
        return entries
    }

    /// Newest first, like both Money Moves lists.
    private static func moneyMoves() -> [LearnSearchEntry] {
        let store = MoneyMovesContentStore.shared
        var entries: [LearnSearchEntry] = []
        for move in LearnViewModel.newestFirst(store.cards()) {
            // Only what opens: a card without its article would lead nowhere.
            guard let article = store.article(forSlug: move.slug) else { continue }
            let category = move.category.rawValue
            let minutes = move.estimatedMinutes
            let hit = LearnSearchHit(
                target: .moneyMove(slug: move.slug),
                title: move.title,
                detail: minutes > 0 ? "\(category) · \(minutes) min" : category,
                symbol: move.category.iconName
            )
            // The card and the article have a subtitle each, and its headings say what is in it.
            let headings: [String] = article.keyHighlights.map(\.title) + article.sections.map(\.title)
            let texts: [String] = [move.subtitle, category, article.subtitle] + headings
            entries.append(LearnSearchEntry(hit: hit, otherText: texts.joined(separator: " ")))
        }
        return entries
    }

    /// `sampleData` is the real library in spite of its name: ten books, each with its cores.
    private static func bookGuides() -> [LearnSearchEntry] {
        var entries: [LearnSearchEntry] = []
        for book in LibraryBook.sampleData {
            let highlights = book.keyHighlights.map(\.title).joined(separator: " ")
            let hit = LearnSearchHit(
                target: .book(curriculumOrder: book.curriculumOrder),
                title: book.title,
                detail: book.author,
                symbol: "book.closed.fill"
            )
            let otherText = "\(book.author) \(book.description) \(highlights)"
            entries.append(LearnSearchEntry(hit: hit, otherText: otherText))
        }
        return entries
    }

    private static func cores() -> [LearnSearchEntry] {
        var entries: [LearnSearchEntry] = []
        for book in LibraryBook.sampleData {
            for core in book.coreChapters {
                let hit = LearnSearchHit(
                    target: .core(curriculumOrder: book.curriculumOrder, number: core.number),
                    title: core.title,
                    detail: "Core \(core.number) · \(book.title)",
                    symbol: "book.fill"
                )
                entries.append(LearnSearchEntry(hit: hit, otherText: withoutCutWord(core.description)))
            }
        }
        return entries
    }

    /// Most descriptions of a core break off inside a word ("the same s…"). That word is left out:
    /// the letters left of it would answer for a word of their own ("s&p"). One that ends at a sign
    /// ("faster chips,…") is whole.
    private static func withoutCutWord(_ text: String) -> String {
        guard text.hasSuffix("…"), text.dropLast().last?.isPunctuation == false else { return text }
        return text.split(separator: " ").dropLast().joined(separator: " ")
    }
}
