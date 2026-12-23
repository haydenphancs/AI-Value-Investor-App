//
//  TickerNewsModels.swift
//  ios
//
//  Data models for the Ticker Detail News tab
//

import Foundation
import SwiftUI

// MARK: - Ticker News Article
struct TickerNewsArticle: Identifiable {
    let id = UUID()
    let apiId: String          // Backend article ID (for enrichment requests)
    let headline: String
    let source: NewsSource
    /// Optional: nil ⇒ NO badge until the article has been AI-enriched. Matches
    /// the Updates `NewsArticle.sentiment` contract so the SAME shared cache row
    /// renders identically on both screens (previously this was non-optional and
    /// defaulted to `.neutral`, showing a confident badge no model produced).
    var sentiment: NewsSentiment?
    let publishedAt: Date
    let thumbnailName: String?
    let imageURL: URL?
    let relatedTickers: [String]
    var summaryBullets: [String]
    let articleURL: URL?
    var aiProcessed: Bool
    /// The NON-stock related symbols the server could classify (`related_ticker_types`), keyed
    /// by upper-cased symbol, valued with a class `MarketTickerType.resolve` trusts ("etf",
    /// "crypto", "commodity", "index") — built only by `NewsTickerChip.routableTypes(_:)`. A
    /// symbol not in it is unknown and routes as before. Empty from an older backend.
    var relatedTickerTypes: [String: String] = [:]

    /// The card's relative time, by calendar day in the phone's own calendar and zone.
    var timeAgo: String {
        TickerNewsTimeLabel.label(for: publishedAt)
    }

    var hasSummary: Bool {
        !summaryBullets.isEmpty
    }
}

// MARK: - Relative Time Label

/// The detail News card's time label, counted in CALENDAR days rather than 24-hour blocks.
///
/// It used to divide the elapsed seconds: a story from 20:00 two days back read "Yesterday" at
/// 09:00, and anything older than a week printed "Dec 19" with no year, so a thin ticker's
/// year-old story read as two days old. Now: minutes, then hours while it is still the same
/// day; "Yesterday" for the calendar day before; "Nd ago" under a week of calendar days; then
/// the date, with the year whenever it is not this year. The formatters are built once.
enum TickerNewsTimeLabel {
    static func label(
        for date: Date,
        now: Date = Date(),
        calendar: Calendar = .autoupdatingCurrent
    ) -> String {
        let interval = now.timeIntervalSince(date)
        // A server clock slightly ahead of the phone is "Just now", never a negative age.
        guard interval >= 60 else { return "Just now" }
        // Under an hour reads in minutes even across midnight: a five-minute-old story is not
        // "Yesterday".
        if interval < 3600 { return "\(Int(interval / 60))m ago" }
        if calendar.isDate(date, inSameDayAs: now) { return "\(Int(interval / 3600))h ago" }
        let days = calendar.dateComponents(
            [.day], from: calendar.startOfDay(for: date), to: calendar.startOfDay(for: now)
        ).day ?? 0
        if days <= 1 { return "Yesterday" }
        if days < 7 { return "\(days)d ago" }
        let sameYear = calendar.component(.year, from: date) == calendar.component(.year, from: now)
        return (sameYear ? dayFormatter : dayYearFormatter).string(from: date)
    }

    private static let dayFormatter = makeFormatter(template: "MMMd")
    private static let dayYearFormatter = makeFormatter(template: "MMMdyyyy")

    private static func makeFormatter(template: String) -> DateFormatter {
        let f = DateFormatter()
        f.locale = .autoupdatingCurrent
        f.calendar = .autoupdatingCurrent
        f.timeZone = .autoupdatingCurrent
        f.setLocalizedDateFormatFromTemplate(template)
        return f
    }
}

// MARK: - Sample Data
extension TickerNewsArticle {
    static func sampleDataForTicker(_ symbol: String) -> [TickerNewsArticle] {
        let now = Date()

        return [
            TickerNewsArticle(
                apiId: "sample_1",
                headline: "Apple announces record-breaking Q4 earnings, exceeds analyst...",
                source: NewsSource(name: "Bloomberg", iconName: "icon_bloomberg"),
                sentiment: .positive,
                publishedAt: now.addingTimeInterval(-2 * 3600), // 2h ago
                thumbnailName: nil,
                imageURL: nil,
                relatedTickers: [symbol, "MSFT"],
                summaryBullets: [],
                articleURL: URL(string: "https://bloomberg.com/news/apple-q4"),
                aiProcessed: true
            ),
            TickerNewsArticle(
                apiId: "sample_2",
                headline: "Apple releases iOS 18.2 beta with new AI features for developers",
                source: NewsSource(name: "TechCrunch", iconName: "icon_techcrunch"),
                sentiment: .neutral,
                publishedAt: now.addingTimeInterval(-4 * 3600), // 4h ago
                thumbnailName: nil,
                imageURL: nil,
                relatedTickers: [symbol],
                summaryBullets: [],
                articleURL: URL(string: "https://techcrunch.com/apple-ios-18-2"),
                aiProcessed: true
            ),
            TickerNewsArticle(
                apiId: "sample_3",
                headline: "Apple Vision Pro demand surges in international markets ahead of launch",
                source: NewsSource(name: "Reuters", iconName: "icon_reuters"),
                sentiment: .positive,
                publishedAt: now.addingTimeInterval(-6 * 3600), // 6h ago
                thumbnailName: nil,
                imageURL: nil,
                relatedTickers: [symbol, "META"],
                summaryBullets: [],
                articleURL: URL(string: "https://reuters.com/apple-vision-pro"),
                aiProcessed: true
            ),
            TickerNewsArticle(
                apiId: "sample_4",
                headline: "Apple faces regulatory scrutiny over App Store policies in European Union",
                source: NewsSource(name: "Financial Times", iconName: "icon_ft"),
                sentiment: .negative,
                publishedAt: now.addingTimeInterval(-8 * 3600), // 8h ago
                thumbnailName: nil,
                imageURL: nil,
                relatedTickers: [symbol, "GOOGL"],
                summaryBullets: [
                    "High Pre-Orders Abroad: Apple is seeing unusually strong pre-order numbers in Europe and Asia, indicating strong international interest before the official launch.",
                    "Supply Chain Scaling: Apple is ramping up production and logistics overseas to meet anticipated demand and prevent stock shortages.",
                    "Premium Market Appeal: Early excitement suggests that Apple's Vision Pro is resonating with tech enthusiasts and luxury consumers globally."
                ],
                articleURL: URL(string: "https://ft.com/apple-eu-regulation"),
                aiProcessed: true
            ),
            TickerNewsArticle(
                apiId: "sample_5",
                headline: "Apple suppliers report strong orders for upcoming iPhone 16 production",
                source: NewsSource(name: "The Wall Street Journal", iconName: "icon_wsj"),
                sentiment: .positive,
                publishedAt: now.addingTimeInterval(-24 * 3600), // Yesterday
                thumbnailName: nil,
                imageURL: nil,
                relatedTickers: [symbol],
                summaryBullets: [],
                articleURL: URL(string: "https://wsj.com/apple-iphone-16"),
                aiProcessed: true
            )
        ]
    }
}

// MARK: - News Source Brand Color Extension
extension NewsSource {
    var brandColorHex: String {
        switch name.lowercased() {
        case "bloomberg":
            return "2800D7" // Purple
        case "techcrunch":
            return "0A9E25" // Green
        case "reuters":
            return "FF6600" // Orange
        case "financial times", "ft":
            return "FCD0A1" // Salmon/Peach
        case "the wall street journal", "wsj", "wall street journal":
            return "0274B6" // Blue
        case "cnbc":
            return "6366F1" // Indigo
        case "marketwatch":
            return "00AC4E" // Green
        case "zacks":
            return "0066CC" // Blue
        default:
            return "3B82F6" // Default blue
        }
    }
}
