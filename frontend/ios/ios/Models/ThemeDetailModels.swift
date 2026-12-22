//
//  ThemeDetailModels.swift
//  ios
//
//  Models for the Emerging Frontiers theme detail screen — decoded from
//  `GET /api/v1/home/themes/{slug}` and mapped to display-ready models so the
//  view stays dumb. Co-located DTO + UI model per the codebase convention.
//
//  The DTOs carry RAW numbers (explicit snake_case CodingKeys — the APIClient
//  decoder does NOT convertFromSnakeCase); `toDisplay()` formats price / percent
//  / market cap and picks the green/red sign here.
//

import SwiftUI

// MARK: - Wire DTOs

/// One constituent company as served by the backend (raw numbers).
struct ThemeConstituentDTO: nonisolated Decodable {
    let ticker: String
    let companyName: String?
    let price: Double?
    let changePercent: Double?
    let marketCap: Double?
    /// "pure_play" | "diversified" from the monthly review; nil when not reviewed.
    let role: String?
    /// Joined (or came back) in the latest monthly review.
    let isNew: Bool?

    enum CodingKeys: String, CodingKey {
        case ticker, price, role
        case companyName = "company_name"
        case changePercent = "change_percent"
        case marketCap = "market_cap"
        case isNew = "is_new"
    }

    func toDisplay() -> ThemeConstituent {
        ThemeConstituent(
            ticker: ticker,
            name: CompanyNameFormatter.clean((companyName?.isEmpty == false) ? companyName! : ticker),
            priceText: ThemeDetailFormat.price(price),
            changeText: changePercent.map { String(format: "%+.2f%%", $0) } ?? "",
            isPositive: (changePercent ?? 0) >= 0,
            marketCapText: ThemeDetailFormat.marketCap(marketCap),
            roleLabel: ThemeDetailFormat.roleLabel(role),
            isNew: isNew ?? false
        )
    }
}

// Monthly review + daily insights (backend migration 174). Every field is Optional: an
// older backend, an un-migrated database or a theme not reviewed yet simply omits them,
// and the screen then renders exactly as it did before they existed.

/// One change from the latest monthly review ("What changed this month").
struct ThemeChangeDTO: nonisolated Decodable {
    let ticker: String
    let companyName: String?
    let action: String          // "added" | "returned" | "removed"
    let reason: String?

    enum CodingKeys: String, CodingKey {
        case ticker, action, reason
        case companyName = "company_name"
    }
}

struct ThemePeriodReturnDTO: nonisolated Decodable {
    let period: String          // "1M" | "YTD" | "1Y"
    let theme: Double?          // fraction: 0.042 = +4.2%
    let benchmark: Double?
}

struct ThemePerformanceDTO: nonisolated Decodable {
    let asOf: String?
    let benchmarkLabel: String?
    let periods: [ThemePeriodReturnDTO]?
    let themeSeries: [Double]?
    let benchmarkSeries: [Double]?
    /// ISO dates of the series' first, middle and last point; absent on an older backend.
    let chartDates: [String]?

    enum CodingKeys: String, CodingKey {
        case periods
        case asOf = "as_of"
        case benchmarkLabel = "benchmark_label"
        case themeSeries = "theme_series"
        case benchmarkSeries = "benchmark_series"
        case chartDates = "chart_dates"
    }
}

struct ThemeInsightDTO: nonisolated Decodable {
    let asOf: String?
    let headline: String?
    let summary: String?
    let tickers: [String]?

    enum CodingKeys: String, CodingKey {
        case headline, summary, tickers
        case asOf = "as_of"
    }
}

struct ThemeNewsItemDTO: nonisolated Decodable {
    let title: String
    let source: String?
    let url: String?
    let publishedAt: String?
    let ticker: String?

    enum CodingKeys: String, CodingKey {
        case title, source, url, ticker
        case publishedAt = "published_at"
    }
}

/// The full theme drill-down payload.
struct ThemeDetailDTO: nonisolated Decodable {
    let slug: String
    let title: String
    let subtitle: String?
    let imageUrl: String?
    let accentHex: String
    let constituents: [ThemeConstituentDTO]
    /// The theme's average day change and its trading day; absent on an older backend.
    let changePercent: Double?
    let changeDate: String?
    let updatedOn: String?
    let changes: [ThemeChangeDTO]?
    let performance: ThemePerformanceDTO?
    let insight: ThemeInsightDTO?
    let news: [ThemeNewsItemDTO]?
    // Plan gate (2026-10-04). The SERVER decides it: a Free caller is sent only the first
    // companies plus COUNTS of what was withheld, never the withheld companies themselves.
    // All Optional — an older backend omits them and the screen renders as it always did.
    let isLocked: Bool?
    let tierRequired: String?
    let lockedConstituentsCount: Int?
    let lockedChangesCount: Int?

    enum CodingKeys: String, CodingKey {
        case slug, title, subtitle, constituents, changes, performance, insight, news
        case imageUrl = "image_url"
        case accentHex = "accent_hex"
        case changePercent = "change_percent"
        case changeDate = "change_date"
        case updatedOn = "updated_on"
        case isLocked = "is_locked"
        case tierRequired = "tier_required"
        case lockedConstituentsCount = "locked_constituents_count"
        case lockedChangesCount = "locked_changes_count"
    }

    func toDisplay() -> ThemeDetail {
        // Hoisted with explicit types to keep the initializer below cheap to type-check.
        let locked: Bool = isLocked ?? false
        let lockedCompanies: Int = ThemeDetail.lockedRowCount(lockedConstituentsCount)
        let lockedChanges: Int = Swift.max(0, lockedChangesCount ?? 0)
        let move: String = ThemeDayChange.text(changePercent)
        let dayMove: ThemeDayMove? = move.isEmpty ? nil
            : ThemeDayMove(text: move, day: changeDate,
                           isPositive: ThemeDayChange.readsNonNegative(changePercent))
        // A withheld company may be the biggest mover, and this list must not stand in for the
        // whole one: with any row withheld, the page names no mover at all.
        let rows: [(ticker: String, change: Double?)] = lockedCompanies > 0 ? []
            : constituents.map { (ticker: $0.ticker, change: $0.changePercent) }
        let movers = ThemeMovers(rows)
        return ThemeDetail(
            slug: slug,
            title: title,
            subtitle: subtitle ?? "",
            imageUrl: imageUrl,
            // `.fill`: this is the hero surface when the image fails to load, and it
            // carries `textOnAccent` title/subtitle ink. Deliberately a DIFFERENT role
            // from the same theme's accent on the Home grid tile
            // (`HomeRepository.TrendingTheme.accent`, which stays `.graphic`) — that tile
            // carries no ink of its own, so it has no white-on-it floor to clear. Do not
            // "unify" them.
            accent: Color(themedHex: accentHex, role: .fill, fallback: AppColors.primaryFill),
            companies: constituents.map { $0.toDisplay() },
            // The same hex as a chart STROKE: `.graphic` (3:1 on the card). The `.fill`
            // accent is darkened for white ink and never measured against the card — on the
            // dark card it drew the theme's line weaker than the S&P line beside it.
            chartAccent: Color(themedHex: accentHex, role: .graphic, fallback: AppColors.primaryGraphic),
            reviewedOn: ThemeReviewDate.parse(updatedOn),
            changes: (changes ?? []).compactMap { ThemeChange(dto: $0) },
            performance: performance.flatMap { ThemePerformance(dto: $0) },
            insight: insight.flatMap { ThemeInsight(dto: $0) },
            news: (news ?? []).compactMap { ThemeNewsItem(dto: $0) },
            isLocked: locked,
            lockedCompanyCount: lockedCompanies,
            lockedChangeCount: lockedChanges,
            dayMove: dayMove,
            movers: movers
        )
    }
}

// MARK: - Display models

/// One row in the theme's "Companies" list (display-ready strings).
struct ThemeConstituent: Identifiable {
    let id = UUID()
    let ticker: String
    let name: String
    let priceText: String       // "$233.45" or "" when unavailable
    let changeText: String      // "+2.10%" or "" (nil change → hidden)
    let isPositive: Bool
    let marketCapText: String   // "3.5T Cap" or ""
    /// "Pure play" / "Diversified"; nil hides the tag.
    var roleLabel: String? = nil
    var isNew: Bool = false
}

extension ThemeConstituent {
    /// Stand-in text for ONE blurred row the caller's plan withholds. Not a company: the
    /// server never sends a withheld company to a locked caller, so these rows are drawn from
    /// `ThemeDetail.lockedCompanyCount` alone. The words are generic on purpose — if the blur
    /// ever failed to apply, a row would read "Hidden company", never a real name or a price
    /// that could pass for one. Varied lengths only so the blurred rows look like a list.
    static func lockedPlaceholder(_ index: Int) -> ThemeConstituent {
        let names = ["Hidden company name", "Hidden company", "Company in this theme",
                     "Another hidden company", "Theme company"]
        let tickers = ["XXXX", "XXX", "XXXXX", "XXXX", "XX"]
        let slot = ((index % names.count) + names.count) % names.count
        return ThemeConstituent(
            ticker: tickers[slot],
            name: names[slot],
            priceText: "$00.00",
            changeText: "+0.00%",
            isPositive: true,
            marketCapText: ""
        )
    }
}

/// One line of "What changed this month".
struct ThemeChange: Identifiable {
    enum Kind { case added, returned, removed }
    let id = UUID()
    let ticker: String
    let name: String
    let kind: Kind
    let reason: String

    init?(dto: ThemeChangeDTO) {
        switch dto.action {
        case "added": kind = .added
        case "returned": kind = .returned
        case "removed": kind = .removed
        default: return nil          // an action this build does not know → not shown
        }
        ticker = dto.ticker
        let raw = dto.companyName ?? ""
        name = raw.isEmpty ? dto.ticker : CompanyNameFormatter.clean(raw)
        reason = (dto.reason ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// "NVIDIA · NVDA", or the ticker alone when no name came with it (a delisted stock).
    var title: String { name == ticker ? ticker : "\(name) · \(ticker)" }

    var label: String {
        switch kind {
        case .added: return "Added"
        case .returned: return "Back"
        case .removed: return "Removed"
        }
    }
}

struct ThemePeriodReturn: Identifiable {
    let id = UUID()
    let period: String
    let themeText: String       // "+4.2%" or "—"
    let benchmarkText: String
    let themeIsPositive: Bool
    let hasTheme: Bool
}

struct ThemePerformance {
    let asOf: Date?
    let benchmarkLabel: String
    let periods: [ThemePeriodReturn]
    let themeSeries: [Double]
    let benchmarkSeries: [Double]
    /// The three labels under the chart (left, middle, right), or none.
    let chartLabels: [String]

    init?(dto: ThemePerformanceDTO) {
        let periods = (dto.periods ?? []).map { p in
            ThemePeriodReturn(
                period: p.period,
                themeText: ThemeDetailFormat.fractionPercent(p.theme),
                benchmarkText: ThemeDetailFormat.fractionPercent(p.benchmark),
                themeIsPositive: ThemeDetailFormat.readsNonNegative(p.theme),
                hasTheme: p.theme.map { $0.isFinite } ?? false
            )
        }
        // Nothing measurable → no card at all (never a row of dashes).
        guard periods.contains(where: { $0.hasTheme }) else { return nil }
        self.asOf = ThemeReviewDate.parse(dto.asOf)
        self.benchmarkLabel = (dto.benchmarkLabel?.isEmpty == false) ? dto.benchmarkLabel! : "S&P 500 ETF"
        self.periods = periods
        self.themeSeries = ThemeTrend.points(dto.themeSeries)
        self.benchmarkSeries = ThemeTrend.points(dto.benchmarkSeries)
        // A dropped point would shift the line under its labels, so then there are none.
        let complete: Bool = themeSeries.count == (dto.themeSeries ?? []).count
        let hasFullYear: Bool = periods.contains { $0.period == "1Y" && $0.hasTheme }
        let dates: [String]? = dto.chartDates ?? Self.yearDates(endingOn: dto.asOf, hasFullYear: hasFullYear)
        self.chartLabels = complete ? Self.labels(dates) : []
    }

    /// The chart's dates when the server does not send them (a backend older than this build):
    /// a year back, half a year back and the last session. Only when the 1-year return exists:
    /// without it the line may start later than a year ago, and a label would be wrong.
    static func yearDates(endingOn asOf: String?, hasFullYear: Bool) -> [String]? {
        guard hasFullYear, let end = ThemeReviewDate.parse(asOf) else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC") ?? .gmt
        let dates: [Date] = [-12, -6, 0].compactMap { calendar.date(byAdding: .month, value: $0, to: end) }
        return dates.map { ThemeReviewDate.iso($0) }
    }

    /// Three ISO dates → "Dec 2025", "Jun 2026", "Dec 2026"; a chart too short for three
    /// different months is labelled by day ("Nov 3"). Anything else → no labels.
    static func labels(_ dates: [String]?) -> [String] {
        let parsed: [Date] = (dates ?? []).compactMap { ThemeReviewDate.parse($0) }
        guard parsed.count == 3, dates?.count == 3 else { return [] }
        let months: [String] = parsed.map { ThemeReviewDate.monthYear($0) }
        return Set(months).count == 3 ? months : parsed.map { ThemeReviewDate.short($0) }
    }
}

struct ThemeInsight {
    let asOf: Date?
    let headline: String
    let summary: String
    let tickers: [String]

    init?(dto: ThemeInsightDTO) {
        let summary = (dto.summary ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !summary.isEmpty else { return nil }
        self.asOf = ThemeReviewDate.parse(dto.asOf)
        self.headline = (dto.headline ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        self.summary = summary
        self.tickers = (dto.tickers ?? []).filter { !$0.isEmpty }
    }

    /// Always the past tense with its day: the note is written once, after a close, so during
    /// the next session "Why it's moving" presented yesterday's reason as today's.
    var title: String {
        guard let asOf else { return "Why it moved" }
        return "Why it moved on \(ThemeReviewDate.short(asOf))"
    }

    /// The day change this note explains: only a number about the note's own day. During the
    /// next session the number stands on the "What's moving today" card instead.
    func explained(_ move: ThemeDayMove?) -> ThemeDayMove? {
        guard let move, let asOf, ThemeReviewDate.parse(move.day) == asOf else { return nil }
        return move
    }
}

/// The session's biggest moves in the list — plain prices, no AI. Shown above the note while
/// the numbers are about a newer day than the note is.
struct ThemeMovers {
    struct Mover: Identifiable {
        let ticker: String
        let change: Double
        var id: String { ticker }
        /// Printed exactly like the company's own row.
        var text: String { ThemeDayChange.text(change) }
    }

    let gains: [Mover]
    let drops: [Mover]
    var isEmpty: Bool { gains.isEmpty && drops.isEmpty }

    static let perSide = 2

    /// The largest moves each way, by the printed number; a flat or unpriced stock is neither.
    init(_ rows: [(ticker: String, change: Double?)]) {
        var movers: [Mover] = []
        for row in rows {
            guard let change = row.change, change.isFinite, !row.ticker.isEmpty else { continue }
            movers.append(Mover(ticker: row.ticker, change: (change * 100).rounded() / 100))
        }
        let up = movers.filter { $0.change > 0 }
            .sorted { $0.change == $1.change ? $0.ticker < $1.ticker : $0.change > $1.change }
        let down = movers.filter { $0.change < 0 }
            .sorted { $0.change == $1.change ? $0.ticker < $1.ticker : $0.change < $1.change }
        gains = Array(up.prefix(Self.perSide))
        drops = Array(down.prefix(Self.perSide))
    }

    /// The numbers are about a newer day than the note (or there is no dated note). An unknown
    /// day shows nothing: the card could not say which day it is about.
    static func isNews(day: String?, note: Date?) -> Bool {
        guard let day = ThemeReviewDate.parse(day) else { return false }
        guard let note else { return true }
        return day > note
    }

    /// "What's moving today" while the market is open, "What moved today" once it has closed,
    /// "What moved on Dec 18" for an earlier day.
    static func title(day: String?, now: Date, isOpen: Bool) -> String {
        guard let date = ThemeReviewDate.parse(day) else { return "What moved" }
        if ThemeDayChange.isToday(day, now: now) {
            return isOpen ? "What's moving today" : "What moved today"
        }
        return "What moved on \(ThemeReviewDate.short(date))"
    }
}

struct ThemeNewsItem: Identifiable {
    let id = UUID()
    let title: String
    let source: String
    let url: URL?
    let publishedAt: Date?

    init?(dto: ThemeNewsItemDTO) {
        let title = dto.title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !title.isEmpty else { return nil }
        self.title = title
        self.source = dto.source ?? ""
        self.url = dto.url.flatMap { URL(string: $0) }.flatMap { ["http", "https"].contains($0.scheme?.lowercased() ?? "") ? $0 : nil }
        self.publishedAt = dto.publishedAt.flatMap { ThemeDetailFormat.timestamp($0) }
    }
}

/// Everything the theme detail screen renders.
struct ThemeDetail {
    let slug: String
    let title: String
    let subtitle: String
    let imageUrl: String?
    let accent: Color
    let companies: [ThemeConstituent]
    var chartAccent: Color = AppColors.primaryGraphic
    var reviewedOn: Date? = nil
    var changes: [ThemeChange] = []
    var performance: ThemePerformance? = nil
    var insight: ThemeInsight? = nil
    var news: [ThemeNewsItem] = []
    /// The caller's plan is hiding part of this theme (Free). Informational only — the rows
    /// and the lock are keyed off the COUNTS below, so a theme of five or fewer shows no lock.
    var isLocked: Bool = false
    /// Companies the server withheld: one blurred stand-in row each, after `companies`.
    var lockedCompanyCount: Int = 0
    /// "What changed this month" rows withheld (they named a withheld company).
    var lockedChangeCount: Int = 0
    /// The theme's day change, from the same quotes as the rows; nil when the server sent none.
    var dayMove: ThemeDayMove? = nil
    /// The biggest moves among the rows; empty when any company is withheld.
    var movers = ThemeMovers([])

    /// Nothing at all to list — neither a company nor a locked stand-in.
    var isEmpty: Bool { companies.isEmpty && lockedCompanyCount == 0 }

    /// The monthly-review card has something honest to say.
    var showsChangesCard: Bool { reviewedOn != nil || !changes.isEmpty || lockedChangeCount > 0 }

    /// A theme holds at most a few dozen stocks; a count far beyond that is a corrupted value,
    /// not a list, and must not lay out thousands of blurred rows.
    static let maxLockedRows = 60

    /// The wire's withheld count, clamped to `0...maxLockedRows` (nil → 0).
    static func lockedRowCount(_ raw: Int?) -> Int {
        let value: Int = raw ?? 0
        if value <= 0 { return 0 }
        return value < maxLockedRows ? value : maxLockedRows
    }
}

/// What the tapped Home card already holds about its theme, so the page paints its hero —
/// picture, title, subtitle — at frame 0 instead of after `GET /home/themes/{slug}` (~1-2 s).
///
/// HERO ONLY. Companies, numbers, news and the plan gate always come from the page's own load:
/// nothing below the hero is ever drawn from a seed.
struct ThemeDetailSeed {
    let title: String
    let subtitle: String
    let imageUrl: String?
    /// The page's hero colour (`.fill` role), the one the live page lands with.
    let accent: Color
    /// The card's already decoded 720 px photo of `imageUrl`; nil while the card was still
    /// loading it, or when it failed. The page shows it at once and swaps the full-size one in.
    let hero: UIImage?

    init(theme: TrendingTheme, hero: UIImage?) {
        self.title = theme.title
        self.subtitle = theme.subtitle ?? ""
        self.imageUrl = theme.imageUrl
        self.accent = theme.heroAccent
        self.hero = hero
    }
}

// MARK: - Formatting

enum ThemeDetailFormat {
    /// Grouped price with two decimals, e.g. `6952.4 → "$6,952.40"`. Empty when
    /// missing / non-positive / non-finite.
    static func price(_ p: Double?) -> String {
        guard let p, p.isFinite, p > 0 else { return "" }
        let n = _priceFormatter.string(from: NSNumber(value: p)) ?? String(format: "%.2f", p)
        return "$" + n
    }

    /// Market cap abbreviated M / B / T with one decimal + " Cap", matching the
    /// scanners: `3.1e12 → "3.1T Cap"`, `4.52e10 → "45.2B Cap"`, `2.6e8 → "260.0M Cap"`.
    static func marketCap(_ cap: Double?) -> String {
        guard let cap, cap.isFinite, cap > 0 else { return "" }
        // Each step starts where the smaller unit would print "1000.0".
        if cap >= 999_950_000_000 { return String(format: "%.1fT Cap", cap / 1_000_000_000_000) }
        if cap >= 999_950_000 { return String(format: "%.1fB Cap", cap / 1_000_000_000) }
        return String(format: "%.1fM Cap", cap / 1_000_000)
    }

    /// A server FRACTION as a signed percent: `0.0421 → "+4.2%"`; nil / non-finite → "—".
    static func fractionPercent(_ value: Double?) -> String {
        guard let value, value.isFinite else { return "—" }
        let pct = value * 100
        let rounded = (pct * 10).rounded() / 10
        return String(format: "%+.1f%%", rounded == 0 ? 0 : rounded)
    }

    /// Whether a fraction READS as non-negative at the precision `fractionPercent` prints:
    /// -0.0004 prints "+0.0%", and colouring that as a loss put a plus sign in red.
    static func readsNonNegative(_ value: Double?) -> Bool {
        guard let value, value.isFinite else { return true }
        return (value * 1000).rounded() / 10 >= 0
    }

    static func roleLabel(_ role: String?) -> String? {
        switch role {
        case "pure_play": return "Pure play"
        case "diversified": return "Diversified"
        default: return nil
        }
    }

    /// ISO-8601 with or without fractional seconds / a zone; a date-only value too.
    static func timestamp(_ raw: String) -> Date? {
        if let d = _iso.date(from: raw) { return d }
        if let d = _isoFractional.date(from: raw) { return d }
        return ThemeReviewDate.parse(raw)
    }

    private static let _iso: ISO8601DateFormatter = ISO8601DateFormatter()
    private static let _isoFractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    private static let _priceFormatter: NumberFormatter = {
        let f = NumberFormatter()
        f.numberStyle = .decimal
        f.minimumFractionDigits = 2
        f.maximumFractionDigits = 2
        return f
    }()
}
