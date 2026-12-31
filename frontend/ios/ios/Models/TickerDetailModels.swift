//
//  TickerDetailModels.swift
//  ios
//
//  Data models for the Ticker Detail screen
//

import Foundation
import SwiftUI

// MARK: - Cached Formatters (avoid re-creating expensive formatters on every access)
private enum TickerDetailFormatters {
    /// "Oct 28": the NEW YORK date of a market close, for the closed badge
    /// (`MarketStatus.closeLine`) beside the server's New York clock and EDT/EST. In the
    /// phone's zone a 4:00 PM ET close read as the next day in Tokyo: a date and a clock that
    /// never met. Gregorian, so the day is the market's own on a Buddhist- or Japanese-calendar
    /// phone; the device locale, like its neighbours', keeps the month in the reader's language.
    static let marketCloseDateFormatter: DateFormatter = {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.timeZone = TimeZone(identifier: "America/New_York")
        f.dateFormat = "MMM d"
        return f
    }()

    /// "4:00 PM": a market close's New York clock in the backend's own wording
    /// (`market_status_fields` writes "%-I:%M %p"). POSIX, so neither the phone's language nor
    /// its 24-Hour Time setting rewrites it ("16:00" beside the server's "4:00 PM" elsewhere).
    static let marketCloseClockFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.calendar = Calendar(identifier: .gregorian)
        f.timeZone = TimeZone(identifier: "America/New_York")
        f.dateFormat = "h:mm a"
        return f
    }()

    static let slashDateFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "MM/dd/yyyy"
        return f
    }()

    /// "January 25, 2027": the next earnings day. 2026-12-21 (EARN-IOS-2): POSIX + Gregorian,
    /// so a Buddhist-calendar phone no longer reads "2570" and a Japanese-calendar one a
    /// two-digit era year; the DEVICE zone, set explicitly, because `EarningsDTO.toDisplayModel`
    /// parses the "yyyy-MM-dd" in the device zone too (never UTC on one side only).
    static let longDateFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.calendar = Calendar(identifier: .gregorian)
        f.timeZone = .autoupdatingCurrent
        f.dateFormat = "MMMM d, yyyy"
        return f
    }()

    static let decimalFormatter: NumberFormatter = {
        let f = NumberFormatter()
        f.numberStyle = .decimal
        f.groupingSeparator = ","
        return f
    }()

    static let largePercentFormatter: NumberFormatter = {
        let f = NumberFormatter()
        f.numberStyle = .decimal
        f.maximumFractionDigits = 0
        f.groupingSeparator = ","
        return f
    }()
}

// MARK: - Ticker Detail Tab
enum TickerDetailTab: String, CaseIterable {
    case overview = "Overview"
    case news = "News"
    case analysis = "Analysis"
    case financials = "Financials"
    case holders = "Holders"
}

// MARK: - Financials Sections
/// The six Financials-tab sections, in the order the tab draws them. The view model tracks
/// which have settled (`settledFinancialsSections`) so each card's slot shows a skeleton
/// until ITS fetch answers, never until the slowest of the six does.
enum FinancialsSection: CaseIterable, Sendable {
    case earnings, growth, revenueBreakdown, profitPower, healthCheck, signalOfConfidence

    /// The name the tab's retry notice uses ("Couldn't load Growth, Health Check.").
    var displayName: String {
        switch self {
        case .earnings: return "Earnings"
        case .growth: return "Growth"
        case .revenueBreakdown: return "Revenue Breakdown"
        case .profitPower: return "Profit Power"
        case .healthCheck: return "Health Check"
        case .signalOfConfidence: return "Signal of Confidence"
        }
    }
}

// MARK: - Chart Time Range
enum ChartTimeRange: String, CaseIterable {
    case oneDay = "1D"
    case oneWeek = "1W"
    case threeMonths = "3M"
    case sixMonths = "6M"
    case oneYear = "1Y"
    /// Crypto only — see `ChartAssetContext.allowedRanges`.
    ///
    /// ⚠️ `ChartTimeRange` is ONE enum shared by all five detail screens, so adding a
    /// case here puts a 2Y pill on the equity, ETF, index and commodity pickers too —
    /// and their backends reject "2Y" with a 400. `allowedRanges` is what keeps this
    /// case off those screens; the two must never be changed apart.
    case twoYears = "2Y"
    case fiveYears = "5Y"
    case all = "ALL"

    var displayName: String { rawValue }

    /// The valid intervals for this time range
    var allowedIntervals: [ChartInterval] {
        switch self {
        case .oneDay:       return [.oneMin, .fiveMin, .fifteenMin, .thirtyMin, .oneHour]
        case .oneWeek:      return [.fiveMin, .fifteenMin, .thirtyMin, .oneHour]
        case .threeMonths:  return [.daily, .weekly]
        case .sixMonths:    return [.daily, .weekly]
        case .oneYear:      return [.daily, .weekly, .monthly]
        case .twoYears:     return [.daily, .weekly, .monthly]
        case .fiveYears:    return [.weekly, .monthly]
        case .all:          return [.weekly, .monthly]
        }
    }

    /// The default interval when switching to this time range
    var defaultInterval: ChartInterval {
        switch self {
        case .oneDay:       return .fiveMin
        case .oneWeek:      return .oneHour
        case .threeMonths:  return .daily
        case .sixMonths:    return .daily
        case .oneYear:      return .daily
        case .twoYears:     return .daily
        case .fiveYears:    return .weekly
        case .all:          return .monthly
        }
    }

    /// Number of evenly-spaced x-axis labels to show
    var xAxisLabelCount: Int {
        switch self {
        case .oneDay:       return 4
        case .oneWeek:      return 5
        case .threeMonths:  return 4
        case .sixMonths:    return 4
        case .oneYear:      return 4
        case .twoYears:     return 5
        case .fiveYears:    return 5
        case .all:          return 4
        }
    }

    /// Format a date string for the crosshair tooltip. An intraday bar's clock is New York's and
    /// the chip says so: a reader in Denver took "10:30 AM" for their own clock. A daily bar is
    /// a trading day, with no clock to label.
    func formatDateForCrosshair(_ dateString: String) -> String {
        guard let date = ChartDateFormatters.parseDate(dateString) else { return dateString }
        let isIntraday = ChartDateFormatters.isIntraday(dateString)
        if isIntraday {
            return ChartDateFormatters.fullDateTime.string(from: date) + " ET"   // "Mar 7, 2025 10:30 AM ET"
        }
        switch self {
        case .oneDay:
            return ChartDateFormatters.fullDate.string(from: date)           // "Mar 7, 2025"
        case .oneWeek:
            return ChartDateFormatters.weekdayFull.string(from: date)        // "Monday, Mar 7"
        case .threeMonths, .sixMonths:
            return ChartDateFormatters.fullDate.string(from: date)           // "Mar 7, 2025"
        case .oneYear, .twoYears, .fiveYears, .all:
            return ChartDateFormatters.fullDate.string(from: date)           // "Mar 7, 2025"
        }
    }

    /// The crosshair label for a bar of `interval`. A weekly or monthly bar is a BUCKET dated
    /// by its last session (`backend chart_helper._aggregate_prices`), and the chip beside it
    /// prints the bucket's open-to-close move and total volume — so it names the period
    /// ("Wk of Dec 14, 2026", "Dec 2026"), never one trading day (2026-12-21 deep check,
    /// VIEW-4). Every other interval reads as `formatDateForCrosshair(_:)`.
    func formatDateForCrosshair(_ dateString: String, interval: ChartInterval?) -> String {
        guard interval == .weekly || interval == .monthly,
              !ChartDateFormatters.isIntraday(dateString),
              let date = ChartDateFormatters.parseDate(dateString) else {
            return formatDateForCrosshair(dateString)
        }
        if interval == .monthly {
            return ChartDateFormatters.monthYearFull.string(from: date)      // "Dec 2026"
        }
        // The week's Monday: Calendar weekdays run Sunday = 1 ... Saturday = 7.
        let calendar = ChartDateFormatters.marketCalendar
        let weekday = calendar.component(.weekday, from: date)
        let monday = calendar.date(byAdding: .day, value: -((weekday + 5) % 7), to: date) ?? date
        return "Wk of " + ChartDateFormatters.fullDate.string(from: monday)  // "Wk of Dec 14, 2026"
    }
}

// MARK: - Chart Date Formatters (cached, thread-safe)

/// Every chart date is MARKET time: parsed and formatted in New York's zone, on the Gregorian
/// calendar (owner, 2026-10-29: market times in ET). An intraday bar is a New York wall clock,
/// so its axis tick and its crosshair read the exchange's clock; in the phone's zone a Denver
/// 1D axis ran 7:30 AM - 2:00 PM. A daily bar is a New York trading DAY, parsed at New York
/// midnight and formatted in the same zone, so it keeps its date on every phone: parsed in one
/// zone and formatted in another, a date-only bar prints the day before.
enum ChartDateFormatters {
    /// America/New_York, the zone the backend stamps intraday bars in.
    static let marketTimeZone: TimeZone = TimeZone(identifier: "America/New_York") ?? .current

    /// The calendar the label RULES judge in ("this year", "this week"): the formatters' own
    /// zone, so the rule that picks a format and the date it prints agree.
    static let marketCalendar: Calendar = {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = marketTimeZone
        return calendar
    }()

    static let inputFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd"
        f.locale = Locale(identifier: "en_US_POSIX")
        f.calendar = Calendar(identifier: .gregorian)
        f.timeZone = marketTimeZone
        return f
    }()

    static let inputDateTimeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd HH:mm:ss"
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = marketTimeZone
        return f
    }()

    /// A DISPLAY formatter in market time: the device's locale, so month and weekday names stay
    /// in the reader's language, on the Gregorian calendar in New York's zone.
    private static func marketFormatter(_ pattern: String) -> DateFormatter {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.timeZone = marketTimeZone
        f.dateFormat = pattern
        return f
    }

    static let weekdayFull: DateFormatter = marketFormatter("EEEE, MMM d")   // "Monday, Mar 7"
    static let dayMonth: DateFormatter = marketFormatter("MMM d")            // "Jan 15"
    static let monthYear: DateFormatter = marketFormatter("MMM ''yy")        // "Mar '25"
    static let year: DateFormatter = marketFormatter("yyyy")                 // "2025"
    static let fullDate: DateFormatter = marketFormatter("MMM d, yyyy")      // "Mar 7, 2025"
    static let monthYearFull: DateFormatter = marketFormatter("MMM yyyy")    // "Mar 2025"
    static let timeOnly: DateFormatter = marketFormatter("h:mm a")           // "10:30 AM"

    /// "Mon 10 AM" on a 12-hour phone, "Mon 13:00" on a 24-hour one — never a fixed format.
    ///
    /// This was `dateFormat = "EEE h a"`. With Settings › General › Date & Time › 24-Hour Time
    /// ON, iOS rewrites a fixed `h … a` pattern to `HH` and drops the AM/PM, so the 1W axis
    /// printed "Mon 07 · Tue 13 · Thu 12" — read as DATES, out of order (TestFlight 1.0 (9),
    /// AVGO screenshot). A localized template follows the user's 12/24-hour choice, and the
    /// 24-hour form keeps its minutes so "13:00" can only be a time. Market time like the rest.
    static let weekdayTime: DateFormatter = {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.timeZone = marketTimeZone
        let hourPattern = DateFormatter.dateFormat(fromTemplate: "j", options: 0, locale: f.locale) ?? "h a"
        f.setLocalizedDateFormatFromTemplate(hourPattern.contains("a") ? "EEEj" : "EEEjmm")
        return f
    }()

    static let fullDateTime: DateFormatter = marketFormatter("MMM d, yyyy h:mm a")   // "Mar 7, 2025 10:30 AM"

    /// Parse both "yyyy-MM-dd" and "yyyy-MM-dd HH:mm:ss" date strings.
    ///
    /// Routed by LENGTH: trying the date-only formatter first made every intraday string pay
    /// one guaranteed-failed parse before the real one.
    static func parseDate(_ string: String) -> Date? {
        if isIntraday(string) {
            return inputDateTimeFormatter.date(from: string) ?? inputFormatter.date(from: string)
        }
        return inputFormatter.date(from: string) ?? inputDateTimeFormatter.date(from: string)
    }

    /// Check if a date string contains a time component (intraday data)
    static func isIntraday(_ string: String) -> Bool {
        string.count > 10 // "yyyy-MM-dd HH:mm:ss" is longer than "yyyy-MM-dd"
    }
}

// MARK: - Market Status
enum MarketStatus {
    case open
    /// `date` is the close INSTANT; `time` and `timezone` are its New York clock and label, as the
    /// backend's `market_status_fields` sends them ("4:00 PM", "EDT").
    case closed(date: Date, time: String, timezone: String)
    case preMarket
    case afterHours

    var displayText: String {
        switch self {
        case .open:
            return "Market Open"
        case .closed(let date, let time, let timezone):
            return "Market Closed  \(Self.closeLine(date: date, time: time, timezone: timezone))"
        case .preMarket:
            return "Pre-Market"
        case .afterHours:
            return "After Hours"
        }
    }

    /// "Oct 28, 4:00 PM EDT": the close's New York DATE beside its New York clock and label. The
    /// one line both readers print (`displayText`, `MarketStatusBadge`), so neither can put the
    /// phone's date next to the market's clock.
    static func closeLine(date: Date, time: String, timezone: String) -> String {
        "\(closeDay(date)), \(time) \(timezone)"
    }

    /// "Oct 28": a close's New York date on its own, for a closed line printed from outside this
    /// file (`CommodityMarketStatus.displayText`).
    static func closeDay(_ date: Date) -> String {
        TickerDetailFormatters.marketCloseDateFormatter.string(from: date)
    }

    /// "4:00 PM", or "1:00 PM" on a half-day: a close's own New York clock, worded as the backend
    /// words it. The clock of every closed line built on the phone, and of a server close that
    /// arrived without one (never a fixed "4:00 PM" beside a 1:00 PM close).
    static func closeClock(_ date: Date) -> String {
        TickerDetailFormatters.marketCloseClockFormatter.string(from: date)
    }

    /// The closed line for the last real close before `instant`: that close, its New York clock
    /// ("4:00 PM", or "1:00 PM" on a half-day) and the true label of THAT instant. The one
    /// fallback for every screen whose server named no readable close (`determineMarketStatus`,
    /// the stock, ETF and index mappings), so none stamps "now" or puts a half-day at 4:00 PM.
    static func lastRegularClosed(before instant: Date) -> MarketStatus {
        let close: Date = MarketHoursUtil.lastRegularClose(before: instant)
        let newYork: TimeZone = TimeZone(identifier: "America/New_York")!
        return .closed(
            date: close,
            time: closeClock(close),
            // The label of THAT instant. Never `abbreviation(for:)`: it can follow the device's
            // locale ("GMT-4"), not the market's own EDT/EST.
            timezone: newYork.isDaylightSavingTime(for: close) ? "EDT" : "EST"
        )
    }
}

// MARK: - Header Money
/// The detail headers' dollar figures, in ONE rule: the stock, ETF, index and commodity
/// headers, the crypto header from $1 up, and the after-hours line under them
/// (`ExtendedHoursMove`). 2026-12-21 deep check:
///
/// - en-US style whatever the phone's region: "$5,123.40". The big price was ungrouped
///   printf ("$5123.40") while the after-hours line under it followed the phone's locale
///   ("5.130,00 $" on a German phone) — two number styles in one header.
/// - Built from `String(format:)`, which never localizes, with the grouping put in by hand:
///   no `NumberFormatter`, so it is pure and callable from any isolation.
/// - The change and its percent are each signed from their RAW value, so the two agree with
///   each other and with the arrow (`priceChange >= 0`) whenever the feed's two do. Signed
///   from the rounded value, a day where only ONE of them rounds to zero read
///   "-20.00 (+0.00%)" under a red ▼ (BRK-A at $700,000 down $20). IEEE -0.0 still reads
///   "+". A line where BOTH print zero asserts no direction and is drawn "+0.00 (+0.00%)"
///   (`changeLine`).
nonisolated enum HeaderMoney {
    /// 4 places below $1, 2 from $1 up: a sub-dollar listing keeps its cents' meaning
    /// ("$0.3062", "+0.0045"), where 2 places printed a $0.0045 move as "+0.00". By magnitude,
    /// so a negative print (WTI, April 2020) still gets 2.
    static func places(forPrice price: Double) -> Int {
        price.isFinite && Swift.abs(price) < 1 ? 4 : 2
    }

    /// "$5,123.40" / "$0.3062" / "-$37.63"; "—" for a non-finite value, never "$nan".
    static func price(_ value: Double, places: Int) -> String {
        guard value.isFinite else { return "—" }
        let shown = rounded(value, places: places)
        return (shown < 0 ? "-$" : "$") + digits(Swift.abs(shown), places: places)
    }

    /// "+1,234.56" / "-0.0045" / "-0.00" / "+0.00"; "—" for a non-finite value. The sign is
    /// the RAW value's (IEEE -0.0 is not below zero, so it reads "+"): a $40 stock down
    /// $0.004 (-0.01%) reads "-0.00 (-0.01%)", never "+0.00" beside a minus percent.
    static func signed(_ value: Double, places: Int) -> String {
        guard value.isFinite else { return "—" }
        let shown = rounded(value, places: places)
        return (value < 0 ? "-" : "+") + digits(Swift.abs(shown), places: places)
    }

    /// "(+1.33%)" / "(-0.64%)" / "(-0.00%)": the header's percent, signed like `signed`.
    static func changePercent(_ value: Double) -> String {
        "(\(signed(value, places: 2))%)"
    }

    /// The day-change line a header draws: "change percent". A line that reads flat
    /// (`readsFlat`) asserts no direction, so it carries no minus either: a loss under half a
    /// cent with a percent under half a basis point is drawn "+0.00 (+0.00%)", never
    /// "-0.00 (-0.00%)". Every digit of a flat line is a zero, so each "-" is a sign.
    static func changeLine(change: String, percent: String) -> String {
        let line = "\(change) \(percent)"
        guard readsFlat(change: change, percent: percent) else { return line }
        return line.replacingOccurrences(of: "-", with: "+")
    }

    /// `value` at `places` decimals, IEEE -0.0 collapsed to 0.
    static func rounded(_ value: Double, places: Int) -> Double {
        var scale = 1.0
        for _ in 0..<max(places, 0) { scale *= 10 }
        let scaled = (value * scale).rounded()
        guard scaled.isFinite else { return value }
        let shown = scaled / scale
        return shown == 0 ? 0 : shown
    }

    /// True when a header's day change reads as zero at the precision it is SHOWN: every digit
    /// of "+0.00 (+0.00%)" is a zero. Such a day asserts no direction — no arrow, neutral ink,
    /// no flash — as the after-hours line under it treats a flat move
    /// (`ExtendedHoursMove.direction`). Read from the text because the header receives text,
    /// and that is exactly the precision the reader sees. A text with no digit at all (the
    /// unknown "—") is not a flat day: `changeKnown` speaks for it.
    static func readsFlat(change: String, percent: String) -> Bool {
        let text = change + percent
        return text.contains { "0123456789".contains($0) }
            && !text.contains { "123456789".contains($0) }
    }

    /// "1234567.891" at 2 places → "1,234,567.89". A non-negative, finite magnitude only.
    private static func digits(_ magnitude: Double, places: Int) -> String {
        let plain = String(format: "%.\(max(places, 0))f", magnitude)
        let parts = plain.split(separator: ".", maxSplits: 1, omittingEmptySubsequences: false)
        let integer = Array(parts[0])
        var grouped = ""
        for (i, ch) in integer.enumerated() {
            if i > 0 && (integer.count - i) % 3 == 0 { grouped.append(",") }
            grouped.append(ch)
        }
        guard parts.count > 1 else { return grouped }
        return grouped + "." + String(parts[1])
    }
}

// MARK: - Key Statistic
struct KeyStatistic: Identifiable {
    let id = UUID()
    let label: String
    let value: String
    let isHighlighted: Bool
    let colorState: String?

    init(label: String, value: String, isHighlighted: Bool = false, colorState: String? = nil) {
        self.label = label
        self.value = value
        self.isHighlighted = isHighlighted
        self.colorState = colorState
    }
}

// MARK: - Key Statistics Group (for card grouping)
struct KeyStatisticsGroup: Identifiable {
    let id = UUID()
    let statistics: [KeyStatistic]
}

// MARK: - Performance Period
struct PerformancePeriod: Identifiable {
    let id = UUID()
    let label: String
    let changePercent: Double
    let vsMarketPercent: Double?
    let benchmarkLabel: String
    let spReturnPercent: Double?
    /// True when this period was painted from the on-device ticker snapshot
    /// (`TickerDetailSnapshot.blankingQuoteFields`): a return measured to a price that is no
    /// longer live is never shown as live — "—", no sign, no tint, until the live overview.
    var valueWithheld: Bool = false

    init(label: String, changePercent: Double, vsMarketPercent: Double? = nil, benchmarkLabel: String = "S&P", spReturnPercent: Double? = nil) {
        self.label = label
        self.changePercent = changePercent
        self.vsMarketPercent = vsMarketPercent
        self.benchmarkLabel = benchmarkLabel
        self.spReturnPercent = spReturnPercent
    }

    /// `changePercent` at the 2 places the tile prints, IEEE -0.0 collapsed. The sign, the
    /// colour and the text all read it: a -0.004% window (the backend's `round(x, 2)` sends
    /// it as -0.0) printed "+-0.00%" in green.
    private var shownChange: Double {
        Self.atDisplayPrecision(changePercent, scale: 100)
    }

    var isPositive: Bool {
        shownChange >= 0
    }

    var formattedChange: String {
        guard !valueWithheld else { return "—" }
        let sign = shownChange >= 0 ? "+" : ""
        return "\(sign)\(Self.formatLargePercent(shownChange, defaultFormat: "%.2f"))%"
    }

    var formattedVsMarket: String? {
        guard !valueWithheld else { return nil }
        // Prefer actual S&P return when available, fall back to vs_market delta. Both at the
        // one place shown, so a -0.04% S&P month reads "S&P: +0.0%", never "S&P: -0.0%".
        if let raw = spReturnPercent {
            let spReturn = Self.atDisplayPrecision(raw, scale: 10)
            let sign = spReturn >= 0 ? "+" : ""
            return "\(benchmarkLabel): \(sign)\(Self.formatLargePercent(spReturn, defaultFormat: "%.1f"))%"
        }
        guard let raw = vsMarketPercent else { return nil }
        let vs = Self.atDisplayPrecision(raw, scale: 10)
        let sign = vs >= 0 ? "+" : ""
        return "\(benchmarkLabel): \(sign)\(Self.formatLargePercent(vs, defaultFormat: "%.1f"))%"
    }

    /// `value` rounded to 1/`scale` (100 = two places), IEEE -0.0 collapsed to 0.
    private static func atDisplayPrecision(_ value: Double, scale: Double) -> Double {
        (value * scale).rounded() / scale + 0.0
    }

    /// Formats large percentages cleanly: 1,000%+ drops decimals and adds commas
    private static func formatLargePercent(_ value: Double, defaultFormat: String) -> String {
        if abs(value) >= 1000 {
            return TickerDetailFormatters.largePercentFormatter.string(from: NSNumber(value: value)) ?? String(format: "%.0f", value)
        }
        return String(format: defaultFormat, value)
    }

    var isBeatingMarket: Bool {
        (vsMarketPercent ?? 0) >= 0
    }
}

// MARK: - Snapshot Rating Level
enum SnapshotRatingLevel: Int, CaseIterable {
    case unavailable = 0
    case poor = 1
    case weak = 2
    case average = 3
    case strong = 4
    case excellent = 5

    var displayName: String {
        switch self {
        case .unavailable: return "--"
        case .excellent: return "High"
        case .strong: return "Solid"
        case .average: return "Moderate"
        case .weak: return "Soft"
        case .poor: return "Low"
        }
    }

    var starCount: Int { rawValue }

    var color: Color {
        switch self {
        case .unavailable: return AppColors.textMuted
        case .excellent, .strong: return AppColors.bullish
        case .average: return AppColors.neutral
        case .weak, .poor: return AppColors.bearish
        }
    }

    var hasStroke: Bool {
        self == .excellent || self == .poor
    }

    var isAvailable: Bool {
        self != .unavailable
    }
}

// MARK: - Snapshot Category
enum SnapshotCategory: String {
    case profitability = "Profitability"
    case growth = "Growth"
    case price = "Price"
    case financialHealth = "Financial Health"
    case insidersOwnership = "Insiders & Ownership"

    var iconName: String {
        switch self {
        case .profitability: return "chart.pie.fill"
        case .growth: return "chart.line.uptrend.xyaxis"
        case .price: return "dollarsign.circle.fill"
        case .financialHealth: return "cross.case.fill"
        case .insidersOwnership: return "person.2.fill"
        }
    }
}

// MARK: - Snapshot Metric
struct SnapshotMetric: Identifiable {
    var id: String { name }
    let name: String
    let value: String
    /// "industry" | "sector": the peer group whose median `name` prints, e.g.
    /// "P/E (1.30x sector avg 22.4)". nil = no peer comparison, or a backend that predates
    /// the field — the name is then shown exactly as sent.
    var peerLevel: String? = nil

    /// The name as shown. The wire keeps the words "sector avg" whatever the level, because
    /// shipped builds strip "(… sector …)" from report labels by that word; an INDUSTRY
    /// median is renamed here, at display time, so the card never calls it a sector's.
    var displayName: String { Self.peerWording(name, peerLevel: peerLevel) }

    /// "sector avg" / "sector average" / "vs sector" → the industry wording, only when
    /// `peerLevel` is "industry". Any other level (sector, nil, an unknown future value)
    /// keeps the name byte-identical.
    static func peerWording(_ name: String, peerLevel: String?) -> String {
        guard peerLevel == "industry" else { return name }
        return name
            .replacingOccurrences(of: #"\bsector (avg|average)\b"#, with: "industry $1",
                                  options: .regularExpression)
            .replacingOccurrences(of: #"\bvs sector\b"#, with: "vs industry",
                                  options: .regularExpression)
    }
}

// MARK: - Snapshot Item
struct SnapshotItem: Identifiable {
    var id: String { category.rawValue }
    let category: SnapshotCategory
    let rating: SnapshotRatingLevel
    let metrics: [SnapshotMetric]
    let fullReportAvailable: Bool
    /// Only the valuation (`.price`) snapshot carries a DCF; see `DcfEstimate`.
    var dcf: DcfEstimate? = nil
    /// The Caydex Fair Value Estimate — when present it replaces FMP's `dcf` row.
    var caydexEstimate: CaydexFairValue? = nil
    /// True only when there is no `caydexEstimate` because the backend could not compute
    /// it for a transient reason (`caydex_estimate_unavailable`) — the Analysis tab then
    /// says "temporarily unavailable" instead of drawing nothing.
    var caydexEstimateUnavailable: Bool = false
    /// True only when there is no `caydexEstimate` because this account's plan does not
    /// include it (`caydex_estimate_locked`): the server withheld it, and the Analysis tab's
    /// Valuation card shows a lock that opens the plans (owner, 2026-10-25: "lock caydex fair
    /// value estimate for free accounts, it should show for Pro and Max only").
    var caydexEstimateLocked: Bool = false
    /// The lowest plan that unlocks it, as the server names it ("pro"). Informational; the
    /// lock's copy does not read it.
    var caydexEstimateTierRequired: String? = nil
    /// When this snapshot's DATA was built (`computed_at`): the upstream build's time for
    /// Financial Health, Growth and Ownership (2026-12-21), the card's own build time for the
    /// others. nil = not sent (an older backend) or unreadable: the Snapshots header then
    /// shows no date rather than today's.
    var computedAt: Date? = nil

    init(category: SnapshotCategory, rating: SnapshotRatingLevel, metrics: [SnapshotMetric], fullReportAvailable: Bool = true, dcf: DcfEstimate? = nil, caydexEstimate: CaydexFairValue? = nil, caydexEstimateUnavailable: Bool = false, caydexEstimateLocked: Bool = false, caydexEstimateTierRequired: String? = nil, computedAt: Date? = nil) {
        self.category = category
        self.rating = rating
        self.metrics = metrics
        self.fullReportAvailable = fullReportAvailable
        self.dcf = dcf
        self.caydexEstimate = caydexEstimate
        self.caydexEstimateUnavailable = caydexEstimateUnavailable
        self.caydexEstimateLocked = caydexEstimateLocked
        self.caydexEstimateTierRequired = caydexEstimateTierRequired
        self.computedAt = computedAt
    }

    /// Before this, a stamp is a placeholder (an epoch-0 default), not a build time.
    static let earliestPlausibleComputedAt = Date(timeIntervalSince1970: 1_577_836_800)  // 2020-01-01Z

    /// The backend's `computed_at`. Python's `isoformat()` carries up to six fractional
    /// digits and `.withFractionalSeconds` parses them (measured, see `CreditHistoryModels`);
    /// a whole-second stamp needs the plain formatter. Empty, unparseable or implausible → nil.
    static func parseComputedAt(_ raw: String?) -> Date? {
        guard let raw = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else { return nil }
        guard let date = isoFractional.date(from: raw) ?? isoPlain.date(from: raw) else { return nil }
        return date >= earliestPlausibleComputedAt ? date : nil
    }

    private static let isoFractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    private static let isoPlain: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()
}

// MARK: - DCF estimate (Valuation Meter)

/// FMP's discounted-cash-flow value: an INTRINSIC-VALUE estimate as of `asOf` — the
/// present value of projected free cash flow at a generic cost of capital — never a
/// price forecast. It is a mechanical single-stage model on trailing cash flow, so it
/// reads far below price on fast growers (AAPL −59%, TER −87% on 2026-09-17); the card
/// labels it as a model value and adds a caveat past `caveatThresholdPercent`.
///
/// The gap is computed HERE against the live header price, never on the wire: the
/// snapshot is cached for 24h server-side while the price is live.
struct DcfEstimate: Equatable {
    enum Status: String {
        case ok
        case negativeCashFlow = "negative_cash_flow"
        case unavailable
    }

    let status: Status
    let value: Double?
    let asOf: String?

    /// Beyond this absolute gap the row explains WHY the model disagrees so much.
    static let caveatThresholdPercent: Double = 50.0

    init(status: Status, value: Double?, asOf: String?) {
        self.status = status
        self.value = value
        self.asOf = asOf
    }

    init?(dto: DcfEstimateDTO) {
        // An unrecognised status (a future backend) is NO row, not a blank one — the
        // section would otherwise draw an orphan divider for it.
        guard let status = Status(rawValue: dto.status), status != .unavailable else { return nil }
        // A value that is not a positive finite number is not a value.
        let value = dto.value.flatMap { ($0.isFinite && $0 > 0) ? $0 : nil }
        if status == .ok && value == nil { return nil }
        self.init(status: status, value: value, asOf: dto.asOf)
    }

    /// Percent gap of the model value versus `price` (positive = model above price).
    /// `nil` unless both are positive finite numbers — never a fabricated 0%.
    func gapPercent(versus price: Double?) -> Double? {
        guard let value, let price, price.isFinite, price > 0, value.isFinite else { return nil }
        return (value - price) / price * 100
    }

    var formattedValue: String? {
        value.map { String(format: "$%.2f", $0) }
    }

    /// "59% below price" / "6% above price" / "in line with price".
    func formattedGap(versus price: Double?) -> String? {
        guard let gap = gapPercent(versus: price) else { return nil }
        let magnitude = Int(abs(gap).rounded())
        if magnitude == 0 { return "in line with price" }
        return "\(magnitude)% \(gap < 0 ? "below" : "above") price"
    }

    func needsCaveat(versus price: Double?) -> Bool {
        guard let gap = gapPercent(versus: price) else { return false }
        return abs(gap) > Self.caveatThresholdPercent
    }
}

// MARK: - Sector & Industry Info
struct SectorIndustryInfo {
    let sector: String
    let industry: String
    let sectorPerformance: Double
    let industryRank: String
    /// False when the backend had no matching sector row: `sectorPerformance` is then
    /// the 0.0 wire placeholder, and rendering it as "+0.00%" in green was a fabricated
    /// flat day. Defaults true for the callers that build it from measured data.
    var sectorPerformanceKnown: Bool = true

    var formattedPerformance: String {
        guard sectorPerformanceKnown else { return "—" }
        let sign = sectorPerformance >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.2f", sectorPerformance))%"
    }

    var performanceColor: Color {
        guard sectorPerformanceKnown else { return AppColors.textSecondary }
        return sectorPerformance >= 0 ? AppColors.bullish : AppColors.bearish
    }
}

// MARK: - Company Profile
struct CompanyProfile {
    let description: String
    let ceo: String
    /// The listing's IPO date (FMP `ipoDate`, raw "yyyy-MM-dd"), NOT a founding year: FMP's
    /// profile carries none, and a de-SPAC listing carries the SPAC's IPO date. The name is
    /// the wire key's (`founded`), kept for shipped builds; Cay AI calls it "IPO Date".
    let founded: String
    let employees: Int
    let headquarters: String
    let website: String
    let sector: String
    let industry: String
    let sectorPerformance: Double
    var sectorPerformanceKnown: Bool = true

    var formattedEmployees: String {
        // A missing head count arrives as 0 (the backend's `_safe_int` default for a null
        // `fullTimeEmployees`, and the fallback path's `?? 0`): "—", never "Employees 0" as a
        // fact. Cay AI drops the same 0 as a placeholder (`chat_service._profile_employees`).
        guard employees > 0 else { return "—" }
        return TickerDetailFormatters.decimalFormatter.string(from: NSNumber(value: employees)) ?? "\(employees)"
    }

    var formattedSectorPerformance: String {
        guard sectorPerformanceKnown else { return "—" }
        let sign = sectorPerformance >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.2f", sectorPerformance))%"
    }

    var sectorPerformanceColor: Color {
        guard sectorPerformanceKnown else { return AppColors.textSecondary }
        return sectorPerformance >= 0 ? AppColors.bullish : AppColors.bearish
    }
}

// MARK: - Related Ticker
struct RelatedTicker: Identifiable {
    let id = UUID()
    let symbol: String
    let name: String
    let price: Double
    let changePercent: Double
    /// True when this card is painted from the on-device ticker snapshot
    /// (`TickerDetailSnapshot.blankingQuoteFields`): `price` and `changePercent` are an old
    /// quote, so both render "—" in muted ink until the live overview answers. Defaulted so
    /// every existing memberwise call still compiles.
    var quoteWithheld: Bool = false

    /// `changePercent` at the one place the card prints, IEEE -0.0 collapsed. The sign, the
    /// colour and the text all read it: a -0.04% peer printed a red "-0.0%" beside a +0.04%
    /// peer's green "+0.0%" — the same number in two colours. Same rule as `UpdatesModels`.
    private var roundedChange: Double {
        (changePercent * 10).rounded() / 10 + 0.0
    }

    var isPositive: Bool {
        roundedChange >= 0
    }

    /// The price-level ladder: 2 places from $1 up (byte-identical to the old "$%.2f" for every
    /// stock, ETF and commodity rail), 6 or 10 below with trailing zeros trimmed. The crypto
    /// rails carry unrounded coin prices, and "$%.2f" printed SHIB, PEPE, BONK and FLOKI as
    /// "$0.00" on eight coin screens.
    var formattedPrice: String {
        guard !quoteWithheld else { return "—" }
        return price.asPriceLevelCurrency
    }

    var formattedChange: String {
        guard !quoteWithheld else { return "—" }
        let sign = roundedChange >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.1f", roundedChange))%"
    }
}

// MARK: - Ticker Detail Data
struct TickerDetailData: Identifiable {
    let id = UUID()
    let symbol: String
    let companyName: String
    var currentPrice: Double
    var priceChange: Double
    var priceChangePercent: Double
    /// `false` = the backend had no day change for this listing (`change_known`), so
    /// `priceChange` / `priceChangePercent` are the 0.0 wire placeholder, not a flat day.
    /// Same rule as `TickerCoreData` / `ETFDetailData`: never a direction, never a sign,
    /// "—" for the text. The equity screen was the fifth asset class and the only one that
    /// still painted the placeholder as "▲ +0.00 (+0.00%)" in green. `var` because a later
    /// live tick that DOES carry a change flips it back to true.
    var changeKnown: Bool = true
    /// `var` so a live tick can heal a badge the last fetch left stale — see
    /// `MarketHoursUtil.liveSessionStatus`.
    var marketStatus: MarketStatus
    var chartPricePoints: [StockPricePoint]
    let keyStatistics: [KeyStatistic]
    let keyStatisticsGroups: [KeyStatisticsGroup]
    let performancePeriods: [PerformancePeriod]
    let snapshots: [SnapshotItem]
    let sectorIndustry: SectorIndustryInfo
    let companyProfile: CompanyProfile
    let relatedTickers: [RelatedTicker]
    let benchmarkSummary: PerformanceBenchmarkSummary?
    /// Set only when the backend confirmed this listing is delisted (`DelistedListing`):
    /// `currentPrice` is then its LAST CLOSE, labelled as such, and the screen neither polls
    /// nor refreshes the chart. `var` so a 15 s poll whose quote reports the delisting can set
    /// it on a screen that opened before the backend knew. Trailing + defaulted so every
    /// existing memberwise call (the samples, the store screenshots) still compiles.
    var delisting: DelistedListing? = nil

    var chartData: [Double] {
        chartPricePoints.map { $0.close }
    }

    var isPositive: Bool {
        changeKnown && priceChange >= 0
    }

    /// The chart tint when the day change is unknown: derived from the series itself
    /// (first vs last close), as the ETF and crypto screens do — never from the placeholder.
    var chartIsPositive: Bool {
        if changeKnown { return isPositive }
        guard let first = chartPricePoints.first?.close, let last = chartPricePoints.last?.close,
              first.isFinite, last.isFinite else { return true }
        return last >= first
    }

    /// `HeaderMoney`, the one header rule: en-US grouping, 4 places below $1. The places come
    /// from the PRICE for the change too, so a $0.30 listing up $0.0045 reads "+0.0045", not
    /// "+0.00 (+1.52%)" above an after-hours line printed at 4 places.
    var formattedPrice: String {
        HeaderMoney.price(currentPrice, places: HeaderMoney.places(forPrice: currentPrice))
    }

    var formattedChange: String {
        guard changeKnown else { return "—" }
        return HeaderMoney.signed(priceChange, places: HeaderMoney.places(forPrice: currentPrice))
    }

    var formattedChangePercent: String {
        guard changeKnown else { return "" }
        return HeaderMoney.changePercent(priceChangePercent)
    }
}

// MARK: - AI Suggestion for Ticker
struct TickerAISuggestion: Identifiable {
    let id = UUID()
    let text: String

    static let defaultSuggestions: [TickerAISuggestion] = [
        TickerAISuggestion(text: "What's the P/E ratio?"),
        TickerAISuggestion(text: "Why does it move?"),
        // Was "Should I buy?" — the one question the advice boundary declines, offered by
        // the app itself (TestFlight 2026-09-16, E3). Outlook is answerable as scenarios.
        TickerAISuggestion(text: "What's the outlook?"),
        TickerAISuggestion(text: "Is revenue growing?")
    ]
}

// MARK: - Sample Data
extension TickerDetailData {
    static let sampleApple = TickerDetailData(
        symbol: "AAPL",
        companyName: "Apple Inc.",
        currentPrice: 178.42,
        priceChange: 2.34,
        priceChangePercent: 1.33,
        marketStatus: .closed(
            // A real close: Wednesday Dec 18, 2024 at 4:00 PM in New York (EST), the badge's zone.
            date: Calendar(identifier: .gregorian).date(from: DateComponents(
                timeZone: TimeZone(identifier: "America/New_York"), year: 2024, month: 12, day: 18, hour: 16))!,
            time: "4:00 PM",
            timezone: "EST"
        ),
        chartPricePoints: [
            StockPricePoint(date: "2024-12-01", close: 165, open: 163, high: 166, low: 162, volume: 45_000_000),
            StockPricePoint(date: "2024-12-02", close: 168, open: 165, high: 169, low: 164, volume: 48_000_000),
            StockPricePoint(date: "2024-12-03", close: 170, open: 168, high: 171, low: 167, volume: 50_000_000),
            StockPricePoint(date: "2024-12-04", close: 172, open: 170, high: 173, low: 169, volume: 47_000_000),
            StockPricePoint(date: "2024-12-05", close: 169, open: 172, high: 173, low: 168, volume: 52_000_000),
            StockPricePoint(date: "2024-12-06", close: 174, open: 169, high: 175, low: 168, volume: 55_000_000),
            StockPricePoint(date: "2024-12-09", close: 171, open: 174, high: 175, low: 170, volume: 46_000_000),
            StockPricePoint(date: "2024-12-10", close: 175, open: 171, high: 176, low: 170, volume: 49_000_000),
            StockPricePoint(date: "2024-12-11", close: 173, open: 175, high: 176, low: 172, volume: 44_000_000),
            StockPricePoint(date: "2024-12-12", close: 178, open: 173, high: 179, low: 172, volume: 58_000_000),
            StockPricePoint(date: "2024-12-13", close: 176, open: 178, high: 179, low: 175, volume: 42_000_000),
            StockPricePoint(date: "2024-12-14", close: 180, open: 176, high: 181, low: 175, volume: 60_000_000),
            StockPricePoint(date: "2024-12-15", close: 177, open: 180, high: 181, low: 176, volume: 43_000_000),
            StockPricePoint(date: "2024-12-16", close: 182, open: 177, high: 183, low: 176, volume: 56_000_000),
            StockPricePoint(date: "2024-12-17", close: 178, open: 182, high: 183, low: 177, volume: 51_000_000),
        ],
        keyStatistics: KeyStatistic.sampleData,
        keyStatisticsGroups: KeyStatisticsGroup.sampleData,
        performancePeriods: PerformancePeriod.sampleData,
        snapshots: SnapshotItem.sampleData,
        sectorIndustry: SectorIndustryInfo(
            sector: "Technology",
            industry: "Consumer Electronics",
            sectorPerformance: 2.87,
            industryRank: "#1 of 42"
        ),
        companyProfile: CompanyProfile(
            description: "Apple Inc. designs, manufactures, and markets smartphones, personal computers, tablets, wearables, and accessories worldwide. The company offers iPhone, Mac, iPad, and Wearables, Home and Accessories products.",
            ceo: "Tim Cook",
            // The IPO date, raw ISO as FMP sends it — `founded` is the wire key's old name.
            founded: "1980-12-12",
            employees: 161000,
            headquarters: "Cupertino, CA",
            website: "www.apple.com",
            sector: "Technology",
            industry: "Consumer Electronics",
            sectorPerformance: 12.45
        ),
        relatedTickers: RelatedTicker.sampleData,
        benchmarkSummary: PerformanceBenchmarkSummary(
            avgAnnualReturn: 28.6, spBenchmark: 10.5,
            returnBasis: "price", basisNote: "Price change only. Excludes dividends."
        )
    )
}

extension KeyStatistic {
    static let sampleData: [KeyStatistic] = [
        KeyStatistic(label: "Open", value: "262.36"),
        KeyStatistic(label: "P/E (TTM)", value: "35.15"),
        KeyStatistic(label: "P/S", value: "52.57"),
        KeyStatistic(label: "Short % of Float", value: "0.83%", isHighlighted: true),
        KeyStatistic(label: "Previous Close", value: "267.26"),
        KeyStatistic(label: "P/E (FWD)", value: "31.84"),
        KeyStatistic(label: "P/S", value: "9.31"),
        KeyStatistic(label: "Shares Outstanding", value: "15.638"),
        KeyStatistic(label: "Volume", value: "39.43M"),
        KeyStatistic(label: "EPS (TTM)", value: "7.47"),
        KeyStatistic(label: "BVPS", value: "4.991"),
        KeyStatistic(label: "Float", value: "15.61B"),
        KeyStatistic(label: "Avg. Volume (3M)", value: "45.23M"),
        KeyStatistic(label: "Dividends", value: "1.04 (0.39%)"),
        KeyStatistic(label: "Beta", value: "1.09"),
        KeyStatistic(label: "% Held by Insiders", value: "1.69%"),
        KeyStatistic(label: "Market Cap", value: "3.89T"),
        KeyStatistic(label: "Ex-Dividend Date", value: "11/10/2025"),
        KeyStatistic(label: "Next Earnings", value: "1/29"),
        KeyStatistic(label: "% Held Inst.", value: "64.28%")
    ]
}

extension KeyStatisticsGroup {
    static let sampleData: [KeyStatisticsGroup] = [
        // Column 1: Price & Volume
        KeyStatisticsGroup(statistics: [
            KeyStatistic(label: "Open", value: "262.36"),
            KeyStatistic(label: "Previous Close", value: "267.26"),
            KeyStatistic(label: "Volume", value: "39.43M"),
            KeyStatistic(label: "Avg. Volume (3M)", value: "45.23M"),
            KeyStatistic(label: "Market Cap", value: "3.89T")
        ]),
        // Column 2: Valuation Ratios
        KeyStatisticsGroup(statistics: [
            KeyStatistic(label: "P/E (TTM)", value: "35.15"),
            KeyStatistic(label: "P/E (FWD)", value: "31.84"),
            KeyStatistic(label: "EPS (TTM)", value: "7.47"),
            KeyStatistic(label: "Dividends", value: "1.04 (0.39%)"),
            KeyStatistic(label: "Ex-Dividend Date", value: "11/10/2025")
        ]),
        // Column 3: Per Share Data
        KeyStatisticsGroup(statistics: [
            KeyStatistic(label: "P/B", value: "52.57"),
            KeyStatistic(label: "P/S", value: "9.31"),
            KeyStatistic(label: "BVPS", value: "4.991"),
            KeyStatistic(label: "Beta", value: "1.09"),
            KeyStatistic(label: "Next Earnings", value: "1/29")
        ]),
        // Column 4: Ownership & Float
        KeyStatisticsGroup(statistics: [
            KeyStatistic(label: "Short % of Float", value: "0.83%", isHighlighted: true),
            KeyStatistic(label: "Shares Outstanding", value: "15.63B"),
            KeyStatistic(label: "Float", value: "15.61B"),
            KeyStatistic(label: "% Held by Insiders", value: "1.69%"),
            KeyStatistic(label: "% Held Inst.", value: "64.28%")
        ])
    ]
}

extension PerformancePeriod {
    static let sampleData: [PerformancePeriod] = [
        PerformancePeriod(label: "1 Month", changePercent: 8.42, vsMarketPercent: 6.3),
        PerformancePeriod(label: "YTD", changePercent: 42.89, vsMarketPercent: 38.3),
        PerformancePeriod(label: "1 Year", changePercent: 38.24, vsMarketPercent: 16.1),
        PerformancePeriod(label: "3 Years", changePercent: 52.18, vsMarketPercent: 13.5),
        PerformancePeriod(label: "5 Years", changePercent: 287.45, vsMarketPercent: 205.0),
        PerformancePeriod(label: "10 Years", changePercent: 842.31, vsMarketPercent: 649.9)
    ]
}

extension SnapshotItem {
    static let sampleData: [SnapshotItem] = [
        SnapshotItem(
            category: .profitability,
            rating: .excellent,
            metrics: [
                SnapshotMetric(name: "Operating Margin", value: "30.7%"),
                SnapshotMetric(name: "Net Margin", value: "25.3%"),
                SnapshotMetric(name: "Return on Equity (ROE)", value: "147.2%"),
                SnapshotMetric(name: "Return on Assets (ROA)", value: "27.0%")
            ]
        ),
        SnapshotItem(
            category: .growth,
            rating: .average,
            metrics: [
                SnapshotMetric(name: "Revenue Growth (YoY)", value: "-2.8%"),
                SnapshotMetric(name: "EPS Growth", value: "+16.2%"),
                SnapshotMetric(name: "Free Cash Flow Growth (YoY)", value: "+8.9%"),
                SnapshotMetric(name: "Operating Income Growth", value: "+11.4%")
            ]
        ),
        SnapshotItem(
            category: .price,
            rating: .strong,
            metrics: [
                SnapshotMetric(name: "P/E (1.30x sector average 27.04)", value: "35.15"),
                SnapshotMetric(name: "P/S (1.32x sector average 7.19)", value: "9.48"),
                SnapshotMetric(name: "P/FCF (1.0x sector average 25.00)", value: "25.01"),
                SnapshotMetric(name: "EV/EBITDA (1.33x the sector average 18)", value: "24.03")
            ]
        ),
        SnapshotItem(
            category: .financialHealth,
            rating: .poor,
            metrics: [
                SnapshotMetric(name: "Altman Z-Score", value: "4.8"),
                SnapshotMetric(name: "Interest Coverage", value: "43.7x"),
                SnapshotMetric(name: "Cash to Debt", value: "0.38"),
                SnapshotMetric(name: "Free Cash Flow Margin", value: "25.8%"),
                SnapshotMetric(name: "Asset Turnover", value: "1.12")
            ]
        ),
        SnapshotItem(
            category: .insidersOwnership,
            rating: .weak,
            metrics: [
                SnapshotMetric(name: "Institutional Ownership", value: "61.0%"),
                SnapshotMetric(name: "Insider Sold (6M shares)", value: "$2.4M"),
                SnapshotMetric(name: "Top 10 Holders", value: "42.6%"),
                SnapshotMetric(name: "Institutional Activity", value: "-3.2%")
            ]
        )
    ]
}

extension RelatedTicker {
    static let sampleData: [RelatedTicker] = [
        RelatedTicker(symbol: "MSFT", name: "Microsoft", price: 421.32, changePercent: 1.8),
        RelatedTicker(symbol: "GOOGL", name: "Alphabet", price: 178.69, changePercent: 2.1),
        RelatedTicker(symbol: "AMZN", name: "Amazon", price: 186.43, changePercent: -0.4),
        RelatedTicker(symbol: "TSLA", name: "Tesla", price: 252.18, changePercent: 3.2),
        RelatedTicker(symbol: "META", name: "Meta", price: 512.76, changePercent: 1.8),
        RelatedTicker(symbol: "NVDA", name: "NVIDIA", price: 489.32, changePercent: 4.7)
    ]
}

// MARK: - Analysis Tab Models

// MARK: - Analyst Consensus
enum AnalystConsensus: String, CaseIterable {
    case strongBuy = "STRONG BUY"
    case buy = "BUY"
    case hold = "HOLD"
    case sell = "SELL"
    case strongSell = "STRONG SELL"

    var color: Color {
        switch self {
        case .strongBuy, .buy:
            return AppColors.bullish
        case .hold:
            return AppColors.neutral
        case .sell, .strongSell:
            return AppColors.bearish
        }
    }
}

// MARK: - Analyst Rating Distribution
struct AnalystRatingDistribution: Identifiable {
    let id = UUID()
    let label: String
    let count: Int
    let color: Color

    var formattedCount: String {
        "\(count)"
    }
}

extension AnalystRatingDistribution {
    static let sampleData: [AnalystRatingDistribution] = [
        AnalystRatingDistribution(label: "Strong Buy", count: 18, color: AppColors.bullish),
        AnalystRatingDistribution(label: "Buy", count: 14, color: AppColors.gain),
        AnalystRatingDistribution(label: "Hold", count: 6, color: AppColors.neutral),
        AnalystRatingDistribution(label: "Sell", count: 2, color: AppColors.bearish),
        AnalystRatingDistribution(label: "Strong Sell", count: 0, color: AppColors.loss)
    ]
}

// MARK: - Analyst Price Target
struct AnalystPriceTarget {
    let lowPrice: Double
    let averagePrice: Double
    let highPrice: Double
    let currentPrice: Double
    /// True when painted from the on-device ticker snapshot: `currentPrice` is then an old
    /// quote, so the "Current" marker is not drawn and its text is "—" until the live answer.
    var currentPriceWithheld: Bool = false

    var formattedLow: String {
        String(format: "$%.2f", lowPrice)
    }

    var formattedAverage: String {
        String(format: "%.2f", averagePrice)
    }

    var formattedHigh: String {
        String(format: "$%.2f", highPrice)
    }

    var formattedCurrent: String {
        guard !currentPriceWithheld else { return "—" }
        return String(format: "%.2f", currentPrice)
    }

    var upsidePercent: Double {
        guard currentPrice != 0 else { return 0 }  // avoid /0 -> NaN/Inf
        return ((averagePrice - currentPrice) / currentPrice) * 100
    }

    var formattedUpside: String {
        guard !currentPriceWithheld else { return "—" }
        let sign = upsidePercent >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.1f", upsidePercent))% upside"
    }

    // Clamped to [0, 1]: when the live price is below the analysts' low or above
    // their high, the raw fraction goes out of range and the marker renders off
    // the bar. Clamp keeps it pinned to the ends.
    var currentPricePosition: Double {
        guard highPrice > lowPrice else { return 0.5 }
        return min(max((currentPrice - lowPrice) / (highPrice - lowPrice), 0), 1)
    }

    var averagePricePosition: Double {
        guard highPrice > lowPrice else { return 0.5 }
        return min(max((averagePrice - lowPrice) / (highPrice - lowPrice), 0), 1)
    }
}

extension AnalystPriceTarget {
    static let sampleData = AnalystPriceTarget(
        lowPrice: 165.00,
        averagePrice: 212.60,
        highPrice: 250.00,
        currentPrice: 178.42
    )
}

// MARK: - Analyst Momentum Period
enum AnalystMomentumPeriod: String, CaseIterable {
    case sixMonths = "6M"
    case oneYear = "1Y"
}

// MARK: - Analyst Momentum Month Data
struct AnalystMomentumMonth: Identifiable {
    let id = UUID()
    let month: String
    let positiveCount: Int
    let negativeCount: Int

    var netValue: Int {
        positiveCount - negativeCount
    }

    var isPositive: Bool {
        netValue >= 0
    }
}

extension AnalystMomentumMonth {
    static let sampleData: [AnalystMomentumMonth] = [
        AnalystMomentumMonth(month: "Jul", positiveCount: 5, negativeCount: 2),
        AnalystMomentumMonth(month: "Aug", positiveCount: 7, negativeCount: 1),
        AnalystMomentumMonth(month: "Sep", positiveCount: 4, negativeCount: 3),
        AnalystMomentumMonth(month: "Oct", positiveCount: 2, negativeCount: 5),
        AnalystMomentumMonth(month: "Nov", positiveCount: 6, negativeCount: 2),
        AnalystMomentumMonth(month: "Dec", positiveCount: 3, negativeCount: 4)
    ]
}

// MARK: - Analyst Actions Summary
struct AnalystActionsSummary {
    let upgrades: Int
    let maintains: Int
    let downgrades: Int
}

extension AnalystActionsSummary {
    static let sampleData = AnalystActionsSummary(
        upgrades: 9,
        maintains: 8,
        downgrades: 2
    )
}

// MARK: - Analyst Action Type
enum AnalystActionType: String, CaseIterable {
    case upgrade = "UPGRADE"
    case downgrade = "DOWNGRADE"
    case maintain = "MAINTAIN"
    case initiated = "INITIATED"
    case reiterated = "REITERATED"

    var color: Color {
        switch self {
        case .upgrade:
            return AppColors.bullish
        case .downgrade:
            return AppColors.bearish
        case .maintain, .initiated, .reiterated:
            return AppColors.textSecondary
        }
    }

    var borderColor: Color {
        switch self {
        case .upgrade:
            return AppColors.bullish
        case .downgrade:
            return AppColors.bearish
        case .maintain, .initiated, .reiterated:
            return AppColors.textMuted
        }
    }

    var hasColoredBadge: Bool {
        switch self {
        case .upgrade, .downgrade:
            return true
        case .maintain, .initiated, .reiterated:
            return false
        }
    }
}

// MARK: - Analyst Rating Type
enum AnalystRatingType: String, CaseIterable {
    case strongBuy = "Strong buy"
    case buy = "Buy"
    case overweight = "Overweight"
    case equalWeight = "Equal-Weight"
    case neutral = "Neutral"
    case underperform = "Underperform"
    case sell = "Sell"
    case strongSell = "Strong Sell"

    var isPositive: Bool {
        switch self {
        case .strongBuy, .buy, .overweight:
            return true
        case .equalWeight, .neutral:
            return false
        case .underperform, .sell, .strongSell:
            return false
        }
    }

    var color: Color {
        switch self {
        case .strongBuy, .buy, .overweight:
            return AppColors.bullish
        case .equalWeight, .neutral:
            return AppColors.textSecondary
        case .underperform, .sell, .strongSell:
            return AppColors.bearish
        }
    }
}

// MARK: - Analyst Action (Individual upgrade/downgrade entry)
struct AnalystAction: Identifiable {
    let id = UUID()
    let firmName: String
    let actionType: AnalystActionType
    let date: Date
    let previousRating: AnalystRatingType?
    /// `nil` when the backend's grade string maps to none of the known categories.
    ///
    /// ⚠️ This used to be non-Optional with a `?? .neutral` at the mapping site, which
    /// INVENTED an opinion. `_build_actions` emits `newGrade or "N/A"`, and FMP also ships
    /// labels neither backend table recognises ("mixed", "top pick", "average",
    /// "mkt perform"). Every one of them rendered as "→ Neutral" and, through
    /// `groundingLines`, was fed to a credit-charged Cay AI turn as a real rating. The
    /// backend explicitly refuses that fold — `classify_grade` returns
    /// `RATING_CATEGORY_UNKNOWN` so an unreadable opinion never reaches the distribution —
    /// and the actions list was walking straight past its own policy.
    let newRating: AnalystRatingType?
    /// What the backend actually said, so an unmapped grade can still be SHOWN verbatim
    /// rather than hidden or recoloured. Displaying the firm's own word is honest;
    /// restating it as "Neutral" is not.
    let newRatingLabel: String
    let previousPriceTarget: Double?
    let newPriceTarget: Double?

    /// `newRatingLabel` defaults to the mapped rating's own wording, so the ~10 preview
    /// literals below (which build from known enum cases) need no change. Only the
    /// repository, which holds the backend's raw string, passes it explicitly.
    init(
        firmName: String,
        actionType: AnalystActionType,
        date: Date,
        previousRating: AnalystRatingType?,
        newRating: AnalystRatingType?,
        newRatingLabel: String? = nil,
        previousPriceTarget: Double?,
        newPriceTarget: Double?
    ) {
        self.firmName = firmName
        self.actionType = actionType
        self.date = date
        self.previousRating = previousRating
        self.newRating = newRating
        self.newRatingLabel = newRatingLabel ?? newRating?.rawValue ?? "—"
        self.previousPriceTarget = previousPriceTarget
        self.newPriceTarget = newPriceTarget
    }

    var formattedDate: String {
        TickerDetailFormatters.slashDateFormatter.string(from: date)
    }

    var formattedPreviousPrice: String? {
        guard let price = previousPriceTarget else { return nil }
        return String(format: "$%.0f", price)
    }

    var formattedNewPrice: String? {
        guard let price = newPriceTarget else { return nil }
        return String(format: "$%.0f", price)
    }

    var priceChangeColor: Color {
        guard let previous = previousPriceTarget, let new = newPriceTarget else {
            return AppColors.textSecondary
        }
        if new > previous {
            return AppColors.bullish
        } else if new < previous {
            return AppColors.bearish
        }
        return AppColors.textSecondary
    }
}

extension AnalystAction {
    static let sampleData: [AnalystAction] = [
        AnalystAction(
            firmName: "Morgan Stanley",
            actionType: .upgrade,
            date: Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 12))!,
            previousRating: .equalWeight,
            newRating: .overweight,
            previousPriceTarget: 325,
            newPriceTarget: 320
        ),
        AnalystAction(
            firmName: "JP Morgan",
            actionType: .upgrade,
            date: Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 11))!,
            previousRating: .equalWeight,
            newRating: .overweight,
            previousPriceTarget: 340,
            newPriceTarget: 330
        ),
        AnalystAction(
            firmName: "Goldman Sachs",
            actionType: .maintain,
            date: Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 11))!,
            previousRating: .buy,
            newRating: .buy,
            previousPriceTarget: 325,
            newPriceTarget: 325
        ),
        AnalystAction(
            firmName: "BMO Capital Markets",
            actionType: .maintain,
            date: Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 8))!,
            previousRating: .buy,
            newRating: .buy,
            previousPriceTarget: 280,
            newPriceTarget: 290
        ),
        AnalystAction(
            firmName: "Barclays",
            actionType: .maintain,
            date: Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 7))!,
            previousRating: .buy,
            newRating: .buy,
            previousPriceTarget: 350,
            newPriceTarget: 325
        ),
        AnalystAction(
            firmName: "Piper Sandler",
            actionType: .initiated,
            date: Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 3))!,
            previousRating: nil,
            newRating: .buy,
            previousPriceTarget: nil,
            newPriceTarget: 350
        ),
        AnalystAction(
            firmName: "Goldman Sachs",
            actionType: .reiterated,
            date: Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 3))!,
            previousRating: .buy,
            newRating: .buy,
            previousPriceTarget: nil,
            newPriceTarget: 325
        ),
        AnalystAction(
            firmName: "Wedbush Securities",
            actionType: .upgrade,
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 12, day: 14))!,
            previousRating: .buy,
            newRating: .strongBuy,
            previousPriceTarget: 370,
            newPriceTarget: 370
        ),
        AnalystAction(
            firmName: "Morgan Stanley",
            actionType: .downgrade,
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 11, day: 4))!,
            previousRating: .neutral,
            newRating: .underperform,
            previousPriceTarget: 350,
            newPriceTarget: 325
        ),
        AnalystAction(
            firmName: "Scotiabank",
            actionType: .downgrade,
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 11, day: 1))!,
            previousRating: .neutral,
            newRating: .sell,
            previousPriceTarget: 190,
            newPriceTarget: 190
        )
    ]
}

// MARK: - Analyst Ratings Data (Combined)
struct AnalystRatingsData {
    /// False when no analyst covers this ticker at all.
    ///
    /// Without it the card could not tell "the street is neutral" from "nobody has an
    /// opinion": FMP returns `[]` for both /grades and /price-target-consensus on a real
    /// listing like AACT, and the zero-defaults rendered as a confident **HOLD** with a
    /// $0.00 low / $0.00 average / $0.00 high target. Defaults true so nothing changes
    /// for a covered stock or an older backend.
    var hasCoverage: Bool = true
    /// False when the analyst data source is outside our FMP licence. Distinct from
    /// `hasCoverage` on purpose — see the DTO. The section is HIDDEN for this, not rendered
    /// as an empty state, because "no analyst covers Apple" is a false claim while "we no
    /// longer license analyst data" is simply not the user's business.
    var sectionAvailable: Bool = true
    let totalAnalysts: Int
    let updatedDate: Date?
    let consensus: AnalystConsensus
    let targetPrice: Double
    let targetUpside: Double
    let distributions: [AnalystRatingDistribution]
    /// `var` only so the snapshot paint can withhold its current price (`currentPriceWithheld`).
    var priceTarget: AnalystPriceTarget
    let momentumData: [AnalystMomentumMonth]
    let netPositive: Int
    let netNegative: Int
    let actionsSummary: AnalystActionsSummary
    let actions: [AnalystAction]
    /// True when painted from the on-device ticker snapshot: the upside is measured from an
    /// old quote, so it reads "—" and the price-target bar draws no "Current" marker until
    /// the live answer (`TickerDetailSnapshot.blankingQuoteFields`).
    var quoteFieldsWithheld: Bool = false

    var formattedTargetPrice: String {
        String(format: "$%.2f", targetPrice)
    }

    var formattedUpside: String {
        guard !quoteFieldsWithheld else { return "—" }
        let sign = targetUpside >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.1f", targetUpside))% upside"
    }

    var formattedUpdatedDate: String {
        guard let updatedDate else { return "" }
        return TickerDetailFormatters.slashDateFormatter.string(from: updatedDate)
    }

    /// The analyst facts Cay AI may be told, or **nil when there are none to tell**.
    ///
    /// ⚠️ THIS EXISTS SO A CALLER CANNOT FORGET THE CHECK. `TickerDetailViewModel.analysisContext`
    /// used to spell these lines out itself and gate on nothing but `if let ar = analystRatingsData`
    /// — which is always non-nil. Since `grades` / `price-target-consensus` went outside the FMP
    /// licence, every ticker resolves to `HOLD, 0 analysts, $0/$0/$0`, so the chat context read:
    ///
    ///     "Analyst Consensus: HOLD (0 analysts). Price Target: Low $0, Avg $0, High $0.
    ///      Target Upside: +0.0% upside. Ratings: Strong Buy: 0, Buy: 0, ..."
    ///
    /// and the model stated Wall Street's consensus on Apple was HOLD with a $0 target — on a
    /// credit-charged turn. The card had already been taught to check `sectionAvailable`; the AI
    /// had not. Rendering here means a future consumer gets nil instead of zeros for free.
    ///
    /// Both flags matter and neither implies the other: `sectionAvailable == false` means we are
    /// not licensed to ask, `hasCoverage == false` means we asked and nobody covers the ticker.
    /// For grounding a model they are the same instruction — say nothing.
    /// True when the entitled Street-estimates dataset produced something worth rendering.
    ///
    /// ⚠️ Deliberately SEPARATE from `sectionAvailable`, and it must stay that way. The
    /// section-available flag is what makes `TickerAnalysisContent` render `EmptyView()`;
    /// it guards the ratings fields (`consensus`, `priceTarget`), which are all zero
    /// defaults now that `grades` and `price-target-consensus` are outside the FMP licence.
    /// Reusing it to mean "we have estimates" would render a confident HOLD at a $0.00
    /// target — the exact bug that flag exists to stop.
    var estimatesAvailable: Bool = false

    /// Forward Street estimates, oldest period first. Empty unless `estimatesAvailable`.
    var estimates: [AnalystEstimatePeriod] = []

    /// The forward periods only — what a "what the Street expects" card should show.
    /// A closed fiscal year's estimate is history, not a forecast.
    var forwardEstimates: [AnalystEstimatePeriod] { estimates.filter(\.isForward) }

    var groundingLines: [String]? {
        guard sectionAvailable, hasCoverage else { return nil }

        var lines = [
            "Analyst Consensus: \(consensus.rawValue) (\(totalAnalysts) analysts)",
            "Price Target: Low $\(String(format: "%.0f", priceTarget.lowPrice)), "
                + "Avg $\(String(format: "%.0f", priceTarget.averagePrice)), "
                + "High $\(String(format: "%.0f", priceTarget.highPrice))",
            "Ratings: " + distributions.map { "\($0.label): \($0.count)" }
                .joined(separator: ", "),
        ]
        // The upside is measured from a quote: never grounded while that quote is withheld
        // (painted from the on-device snapshot), never as "—".
        if !quoteFieldsWithheld {
            lines.insert("Target Upside: \(formattedUpside)", at: 2)
        }

        let recentActions = actions.prefix(3)
        if !recentActions.isEmpty {
            lines.append(
                "Recent: " + recentActions
                    // compactMap, not map: an action whose grade did not map is OMITTED
                    // from the AI grounding rather than asserted as "Neutral", mirroring
                    // the backend's `RATING_CATEGORY_UNKNOWN`.
                    .compactMap { action in
                        guard let rating = action.newRating else { return nil }
                        return "\(action.firmName) \(action.actionType.rawValue) to \(rating.rawValue)"
                    }
                    .joined(separator: "; ")
            )
        }
        return lines
    }
}

/// Street low/avg/high for one forecast line item.
///
/// Optional throughout: the backend sends `null`, never `0.0`, for a number it does not
/// have. A `$0.0` forecast rendered next to a real analyst count reads as a measurement.
struct AnalystEstimateRange {
    let low: Double?
    let avg: Double?
    let high: Double?

    var hasValue: Bool { low != nil || avg != nil || high != nil }
}

/// One fiscal period of Street estimates (FMP `analyst-estimates`, an entitled dataset).
///
/// Carries NO rating, NO price target and NO upgrade history — those come from the
/// unlicensed `grades` / `price-target-consensus` pair. Nothing here may be presented as a
/// consensus recommendation.
struct AnalystEstimatePeriod: Identifiable {
    let fiscalPeriod: String
    let date: String
    let isForward: Bool
    let revenue: AnalystEstimateRange
    let eps: AnalystEstimateRange
    /// Contributing analysts, kept SEPARATE per line item.
    ///
    /// ⚠️ These used to be collapsed to `max(eps, revenue)` at the repository boundary, and
    /// that walked straight around the `_MIN_ESTIMATE_ANALYSTS = 2` floor the backend
    /// applies: AMC's measured shape is `revenue=2, eps=1`, which survives the gate on the
    /// revenue count and was then rendered as "2 analysts" over an EPS column backed by a
    /// SINGLE desk. The floor exists precisely so one desk is never called "the Street".
    let revenueAnalysts: Int
    let epsAnalysts: Int

    /// The deeper of the two — safe for a heading that covers both columns, never for a
    /// per-column label.
    var analystCount: Int { max(revenueAnalysts, epsAnalysts) }

    var id: String { fiscalPeriod + date }

    /// ⚠️ Was a private billions-only formatter, and it fabricated zeros. `String(format:
    /// "$%.1fB", v / 1e9)` renders a real $42M revenue forecast as **"$0.0B"** — beside a
    /// live analyst count, so it reads as a measurement — and squashes $80M and $149M both
    /// to "$0.1B", a 25–50% error band. `CompactNumberFormat` tiers T/B/M/K and exists
    /// because eight such private copies had already grown across the view layer.
    /// "Jan 2027" — the fiscal period END, which the payload states directly. Preferred
    /// over an invented "FY2027": fiscal-year NAMING is company-specific (Target names a
    /// year by when it begins, Walmart by when it ends), so any single rule mislabels half
    /// the market under a column headed "Fiscal year".
    var periodEndLabel: String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"
        guard let d = f.date(from: date) else { return fiscalPeriod }
        let out = DateFormatter()
        out.locale = Locale(identifier: "en_US_POSIX")
        out.dateFormat = "MMM yyyy"
        return out.string(from: d)
    }

    var formattedRevenue: String {
        guard let v = revenue.avg else { return "—" }
        return "$" + CompactNumberFormat.string(v)
    }

    /// Per-column analyst counts, or nil where a column is below the "Street" floor.
    /// "29 analysts", or "rev 21 · eps 19" when the two columns disagree, or "" when both
    /// are below the floor. Never a single number standing in for both.
    var analystSummary: String {
        if revenueAnalysts == epsAnalysts {
            return revenueAnalysts >= 2 ? "\(revenueAnalysts) analysts" : ""
        }
        var parts: [String] = []
        if let r = revenueAnalystsLabel { parts.append("rev \(r)") }
        if let e = epsAnalystsLabel { parts.append("eps \(e)") }
        return parts.joined(separator: " · ")
    }

    var revenueAnalystsLabel: String? {
        revenueAnalysts >= 2 ? "\(revenueAnalysts)" : nil
    }
    var epsAnalystsLabel: String? {
        epsAnalysts >= 2 ? "\(epsAnalysts)" : nil
    }

    var formattedEPS: String {
        guard let v = eps.avg else { return "—" }
        return String(format: "$%.2f", v)
    }
}

extension AnalystRatingsData {
    static let sampleData = AnalystRatingsData(
        totalAnalysts: 40,
        updatedDate: Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 5))!,
        consensus: .strongBuy,
        targetPrice: 212.60,
        targetUpside: 17.2,
        distributions: AnalystRatingDistribution.sampleData,
        priceTarget: AnalystPriceTarget.sampleData,
        momentumData: AnalystMomentumMonth.sampleData,
        netPositive: 17,
        netNegative: 7,
        actionsSummary: AnalystActionsSummary.sampleData,
        actions: AnalystAction.sampleData
    )
}

// MARK: - Sentiment Timeframe
enum SentimentTimeframe: String, CaseIterable {
    case last24h = "Last 24H"
    case last7d = "Last 7D"
}

// MARK: - Market Mood Level
enum MarketMoodLevel: String {
    case bullish = "Bullish"
    case neutral = "Neutral"
    case bearish = "Bearish"

    var color: Color {
        switch self {
        case .bearish:
            return AppColors.bearish  // 0-30: Red (negative sentiment)
        case .neutral:
            return AppColors.growthSectorGray  // 31-70: Grey zone
        case .bullish:
            return AppColors.bullish  // 71-100: Green (positive sentiment)
        }
    }

    static func fromScore(_ score: Int) -> MarketMoodLevel {
        switch score {
        case 0...30:
            return .bearish  // Low scores (0-30) = Bearish (left side of gauge)
        case 31...70:
            return .neutral  // Middle scores (31-70) = Neutral
        default:  // 71-100
            return .bullish  // High scores (71-100) = Bullish (right side of gauge)
        }
    }
}


// MARK: - Sentiment Analysis Data
struct SentimentAnalysisData {
    // 24h data
    let moodScore: Int // 0-100
    let last24hMood: MarketMoodLevel
    let socialMentions: Double
    let socialMentionsChange: Double
    let newsArticles: Int
    let newsArticlesChange: Double
    let newsBullish: Int
    let newsBearish: Int
    let newsNeutral: Int
    // 7d data
    let moodScore7d: Int // 0-100
    let last7dMood: MarketMoodLevel
    let socialMentions7d: Double
    let socialMentionsChange7d: Double
    let newsArticles7d: Int
    let newsArticlesChange7d: Double
    let newsBullish7d: Int
    let newsBearish7d: Int
    let newsNeutral7d: Int
    // Social data availability
    let socialDataAvailable: Bool
    // Per-window: was the count LOOKED UP? `socialMentions*` travel as plain Doubles, so a
    // failed lookup still arrives as 0.0 — these say whether that 0.0 was measured. Every
    // reader below (value, change, colour) has a neutral state for false.
    let socialMentionsKnown: Bool
    let socialMentions7dKnown: Bool
    /// Was the news arm MEASURED? `false` = the feed failed, so the ▲/=/▼ counts are an
    /// outage's zeros, not a quiet week. Both news readers render "—" for it (the
    /// old "N/A" over ▲0 =0 ▼0 asserted a quiet week the app never checked).
    var newsKnown: Bool = true

    // MARK: - Timeframe-aware accessors

    func socialKnown(for timeframe: SentimentTimeframe) -> Bool {
        timeframe == .last24h ? socialMentionsKnown : socialMentions7dKnown
    }

    /// "Not tracked on Reddit" is a claim about BOTH windows (the backend computes
    /// `social_data_available` as `count_24h > 0 || count_7d > 0`), so it may only be
    /// stated when both were measured. A measured-zero 24 h beside an unknown 7 d used to
    /// reach it because the gate checked only the SELECTED window (F19-8).
    var socialBothWindowsKnown: Bool { socialMentionsKnown && socialMentions7dKnown }

    func score(for timeframe: SentimentTimeframe) -> Int {
        timeframe == .last24h ? moodScore : moodScore7d
    }

    func mood(for timeframe: SentimentTimeframe) -> MarketMoodLevel {
        timeframe == .last24h ? last24hMood : last7dMood
    }

    func formattedSocialMentions(for timeframe: SentimentTimeframe) -> String {
        guard socialKnown(for: timeframe) else { return "—" }
        let value = timeframe == .last24h ? socialMentions : socialMentions7d
        if value >= 1000 {
            return String(format: "%.1fK", value / 1000)
        }
        return String(format: "%.0f", value)
    }

    func formattedSocialChange(for timeframe: SentimentTimeframe) -> String {
        guard socialKnown(for: timeframe) else { return "Reddit data unavailable" }
        let change = timeframe == .last24h ? socialMentionsChange : socialMentionsChange7d
        let sign = change >= 0 ? "+" : ""
        let period = timeframe == .last24h ? "today" : "this week"
        return "\(sign)\(String(format: "%.0f", change))% \(period)"
    }

    func formattedNewsArticles(for timeframe: SentimentTimeframe) -> String {
        guard newsKnown else { return "—" }
        let bullish = timeframe == .last24h ? newsBullish : newsBullish7d
        let bearish = timeframe == .last24h ? newsBearish : newsBearish7d
        let neutral = timeframe == .last24h ? newsNeutral : newsNeutral7d
        let total = bullish + neutral + bearish
        if total == 0 { return "N/A" }

        // An exact tie has no lean. A 2/2/2 split used to fall through `>=` below and
        // print "33% Positive" (TestFlight, build 1.0 (8)). Integer compare, checked
        // AFTER the zero guard so 0/0/0 stays "N/A", and before the Mixed band so a
        // 0/5/0 or 2/1/2 split reads as balanced rather than as a 40% lean.
        if bullish == bearish {
            return "Balanced"
        }

        let bullishRatio = Double(bullish) / Double(total)
        let bearishRatio = Double(bearish) / Double(total)

        // Neither bullish nor bearish dominates → "Mixed"
        if bullishRatio < 0.30 && bearishRatio < 0.30 {
            return "Mixed"
        }
        if bullishRatio > bearishRatio {
            return "\(Int(round(bullishRatio * 100)))% Positive"
        } else {
            return "\(Int(round(bearishRatio * 100)))% Negative"
        }
    }

    func formattedNewsChange(for timeframe: SentimentTimeframe) -> String {
        guard newsKnown else { return "News feed unavailable" }
        let bullish = timeframe == .last24h ? newsBullish : newsBullish7d
        let bearish = timeframe == .last24h ? newsBearish : newsBearish7d
        let neutral = timeframe == .last24h ? newsNeutral : newsNeutral7d
        return "▲\(bullish)   =\(neutral)   ▼\(bearish)"
    }

    func socialChangeColor(for timeframe: SentimentTimeframe) -> Color {
        guard socialKnown(for: timeframe) else { return AppColors.textMuted }
        let change = timeframe == .last24h ? socialMentionsChange : socialMentionsChange7d
        return change >= 0 ? AppColors.bullish : AppColors.bearish
    }

    func newsChangeColor(for timeframe: SentimentTimeframe) -> Color {
        return AppColors.textMuted
    }
}

extension SentimentAnalysisData {
    static let sampleData = SentimentAnalysisData(
        moodScore: 24,
        last24hMood: .bearish,
        socialMentions: 1200,
        socialMentionsChange: 24,
        newsArticles: 47,
        newsArticlesChange: 18,
        newsBullish: 32,
        newsBearish: 8,
        newsNeutral: 7,
        moodScore7d: 55,
        last7dMood: .neutral,
        socialMentions7d: 12400,
        socialMentionsChange7d: 15,
        newsArticles7d: 847,
        newsArticlesChange7d: 12,
        newsBullish7d: 420,
        newsBearish7d: 180,
        newsNeutral7d: 247,
        socialDataAvailable: true,
        socialMentionsKnown: true,
        socialMentions7dKnown: true
    )
}

// MARK: - Technical Signal
nonisolated enum TechnicalSignal: String, CaseIterable, Codable {
    case strongSell = "Strong Sell"
    case sell = "Sell"
    case hold = "Hold"
    case buy = "Buy"
    case strongBuy = "Strong Buy"

    /// What the meter prints. The wire value for the middle band is "Hold", but the
    /// 1–5 step row under the gauge has always said "Neutral" — the same state read
    /// two ways on one card. Decoding keeps the raw value; display uses this.
    var displayName: String {
        switch self {
        case .hold: return "Neutral"
        default: return rawValue
        }
    }

    @MainActor var color: Color {
        switch self {
        case .strongSell:
            return AppColors.loss  // Dark red
        case .sell:
            return AppColors.bearish     // Red
        case .hold:
            return AppColors.caution  // Yellow
        case .buy:
            return AppColors.gain  // Light green
        case .strongBuy:
            return AppColors.bullish     // Green
        }
    }

    var gaugePosition: Double {
        switch self {
        case .strongSell: return 0.1
        case .sell: return 0.3
        case .hold: return 0.5
        case .buy: return 0.7
        case .strongBuy: return 0.9
        }
    }
}

// MARK: - Technical Indicator Result
struct TechnicalIndicatorResult: nonisolated Codable {
    let signal: TechnicalSignal
    let matchingIndicators: Int
    let totalIndicators: Int

    enum CodingKeys: String, CodingKey {
        case signal
        case matchingIndicators = "matching_indicators"
        case totalIndicators = "total_indicators"
    }

    /// The badge under "Daily Signal" / "Weekly Signal".
    ///
    /// ⚠️ `matchingIndicators` means "agreeing with the verdict", and on a HOLD the verdict
    /// has no direction — so the backend sends the NEUTRAL count there. Printed as "N of M
    /// indicators" that reads as "only N of M agree": DOGE's weekly was 5 buy, 5 sell and
    /// 1 neutral — a dead heat — and the badge said "1 of 11 indicators", which looks like
    /// a broken number rather than a tie. A Hold now says what actually happened.
    var formattedCount: String {
        // A frame with nothing computable (a days-old listing) is "0 of 0" on the wire —
        // an honest number that reads as a bug. Name the reason instead.
        guard totalIndicators > 0 else { return "Not enough history" }
        guard signal == .hold else {
            return "\(matchingIndicators) of \(totalIndicators) indicators"
        }
        // A Hold is either "most readings are neutral" or "buys and sells cancel". Only
        // the neutral count is on the wire, so the majority test tells the two apart.
        return matchingIndicators * 2 >= totalIndicators
            ? "\(matchingIndicators) of \(totalIndicators) neutral"
            : "Mixed · \(totalIndicators) indicators"
    }
}

// MARK: - Technical Analysis Data
struct TechnicalAnalysisData {
    let dailySignal: TechnicalIndicatorResult
    let weeklySignal: TechnicalIndicatorResult
    let overallSignal: TechnicalSignal
    let gaugeValue: Double // 0.0 to 1.0

    var gaugeLevel: Int {
        switch gaugeValue {
        case 0..<0.2: return 1
        case 0.2..<0.4: return 2
        case 0.4..<0.6: return 3
        case 0.6..<0.8: return 4
        default: return 5
        }
    }
}

extension TechnicalAnalysisData {
    static let sampleData = TechnicalAnalysisData(
        dailySignal: TechnicalIndicatorResult(
            signal: .buy,
            matchingIndicators: 12,
            totalIndicators: 18
        ),
        weeklySignal: TechnicalIndicatorResult(
            signal: .strongBuy,
            matchingIndicators: 14,
            totalIndicators: 18
        ),
        overallSignal: .buy,
        gaugeValue: 0.72
    )
}

// MARK: - Combined Analysis Data
struct TickerAnalysisData {
    let analystRatings: AnalystRatingsData
    let sentimentAnalysis: SentimentAnalysisData
    let technicalAnalysis: TechnicalAnalysisData
}

extension TickerAnalysisData {
    static let sampleData = TickerAnalysisData(
        analystRatings: AnalystRatingsData.sampleData,
        sentimentAnalysis: SentimentAnalysisData.sampleData,
        technicalAnalysis: TechnicalAnalysisData.sampleData
    )
}

// MARK: - Technical Analysis Detail Models

// MARK: - Indicator Signal
enum IndicatorSignal: String {
    case buy = "Buy"
    case sell = "Sell"
    case neutral = "Neutral"

    var color: Color {
        switch self {
        case .buy: return AppColors.bullish
        case .sell: return AppColors.bearish
        case .neutral: return AppColors.textSecondary
        }
    }

    var arrowIcon: String? {
        switch self {
        case .buy: return "arrow.up"
        case .sell: return "arrow.down"
        case .neutral: return nil
        }
    }
}

// MARK: - Indicator Summary (Buy/Neutral/Sell counts)
struct IndicatorSummary {
    let buyCount: Int
    let neutralCount: Int
    let sellCount: Int

    var totalCount: Int {
        buyCount + neutralCount + sellCount
    }
}

// MARK: - Moving Average Indicator
struct MovingAverageIndicator: Identifiable {
    let id = UUID()
    let name: String
    let value: Double?
    let signal: IndicatorSignal

    /// "—" when the indicator could not be computed.
    ///
    /// ⚠️ This used to be a non-Optional `Double` defaulted to 0 at the DTO boundary
    /// (`value ?? 0`), so a null arrived as the price level "0.00". That is not a rare
    /// edge: the Weekly tab resamples ~600 calendar days to ~86 weekly bars, so
    /// SMA(100), SMA(200), EMA(100) and EMA(200) are null for EVERY ticker and all four
    /// rendered as "0.00" moving-average price levels. An unknown number is None, never
    /// 0 — the same rule the backend follows by sending null in the first place.
    var formattedValue: String {
        guard let value, value.isFinite else { return "—" }
        // A moving average IS a price: `%.2f` printed DOGE's ten MAs as "0.10" ten times.
        return value.asPriceLevel
    }
}

extension MovingAverageIndicator {
    static let sampleData: [MovingAverageIndicator] = [
        MovingAverageIndicator(name: "MA(5)", value: 172.34, signal: .buy),
        MovingAverageIndicator(name: "MA(10)", value: 170.89, signal: .buy),
        MovingAverageIndicator(name: "MA(20)", value: 168.45, signal: .sell),
        MovingAverageIndicator(name: "MA(50)", value: 175.23, signal: .buy),
        MovingAverageIndicator(name: "MA(100)", value: 171.67, signal: .buy),
        MovingAverageIndicator(name: "MA(200)", value: 169.12, signal: .buy),
        MovingAverageIndicator(name: "EMA(5)", value: 173.89, signal: .buy),
        MovingAverageIndicator(name: "EMA(10)", value: 172.34, signal: .buy),
        MovingAverageIndicator(name: "EMA(20)", value: 179.56, signal: .neutral),
        MovingAverageIndicator(name: "EMA(50)", value: 180.12, signal: .neutral)
    ]

    static let sampleSummary = IndicatorSummary(buyCount: 8, neutralCount: 2, sellCount: 1)
}

// MARK: - Oscillator Indicator
struct OscillatorIndicator: Identifiable {
    let id = UUID()
    let name: String
    let value: Double?
    let signal: IndicatorSignal

    /// "—" when the indicator could not be computed.
    ///
    /// ⚠️ This used to be a non-Optional `Double` defaulted to 0 at the DTO boundary
    /// (`value ?? 0`), so a null arrived as the price level "0.00". That is not a rare
    /// edge: the Weekly tab resamples ~600 calendar days to ~86 weekly bars, so
    /// SMA(100), SMA(200), EMA(100) and EMA(200) are null for EVERY ticker and all four
    /// rendered as "0.00" moving-average price levels. An unknown number is None, never
    /// 0 — the same rule the backend follows by sending null in the first place.
    var formattedValue: String {
        guard let value, value.isFinite else { return "—" }
        // Bounded oscillators (RSI, Stoch, StochRSI, ADX, CCI, Williams %R) are ≥ 1 in
        // practice and keep 2 dp; ATR and MACD are PRICE-scale and would otherwise read
        // "0.00" on a sub-dollar coin.
        return value.asPriceLevel
    }
}

extension OscillatorIndicator {
    static let sampleData: [OscillatorIndicator] = [
        OscillatorIndicator(name: "RSI(14)", value: 58.34, signal: .neutral),
        OscillatorIndicator(name: "Stoch(9,6)", value: 42.67, signal: .buy),
        OscillatorIndicator(name: "StochRSI", value: 38.92, signal: .buy),
        OscillatorIndicator(name: "MACD(12,26)", value: 1.23, signal: .buy),
        OscillatorIndicator(name: "ADX(14)", value: 28.45, signal: .neutral),
        OscillatorIndicator(name: "Williams %R", value: -35.67, signal: .neutral),
        OscillatorIndicator(name: "CCI(14)", value: 45.23, signal: .buy),
        OscillatorIndicator(name: "ATR(14)", value: 3.89, signal: .neutral)
    ]

    static let sampleSummary = IndicatorSummary(buyCount: 4, neutralCount: 4, sellCount: 0)
}

// MARK: - Pivot Point Level
struct PivotPointLevel: Identifiable {
    let id = UUID()
    let name: String
    let value: Double
    let levelType: PivotLevelType

    /// Magnitude-aware: the backend already sends a sub-dollar asset's levels with 6 or 10
    /// decimals, and `%.2f` collapsed DOGE's seven pivots into four values. See `asPriceLevel`.
    var formattedValue: String {
        value.asPriceLevel
    }

    /// NOTE: no "R"/"S" prefix is added here, deliberately. An audit flagged this as
    /// colour-only, but `name` already carries "R1"/"Pivot"/"S2" and `PivotPointRow`
    /// renders it immediately left of the value — so the direction is in text already
    /// and a prefix would read "R R1 180.67". Checked, not assumed.
    var valueColor: Color {
        levelType.color
    }
}

enum PivotLevelType {
    case resistance
    case pivot
    case support

    var color: Color {
        switch self {
        case .resistance: return AppColors.bullish
        case .pivot: return AppColors.textPrimary
        case .support: return AppColors.bearish
        }
    }

}

// MARK: - Pivot Points Data
struct PivotPointsData {
    let method: String
    let levels: [PivotPointLevel]
}

extension PivotPointsData {
    static let sampleData = PivotPointsData(
        method: "Classic Method",
        levels: [
            PivotPointLevel(name: "R3", value: 184.56, levelType: .resistance),
            PivotPointLevel(name: "R2", value: 182.34, levelType: .resistance),
            PivotPointLevel(name: "R1", value: 180.67, levelType: .resistance),
            PivotPointLevel(name: "Pivot", value: 178.42, levelType: .pivot),
            PivotPointLevel(name: "S1", value: 176.23, levelType: .support),
            PivotPointLevel(name: "S2", value: 174.89, levelType: .support),
            PivotPointLevel(name: "S3", value: 172.45, levelType: .support)
        ]
    )
}

// MARK: - Volume Analysis Data
struct VolumeAnalysisData {
    let currentVolume: Double
    let currentVolumeChange: Double
    let avgVolume30d: Double
    let volumeTrend: VolumeTrend
    let obv: Double
    let moneyFlowIndex: Double
    /// False when the price source carries no intraday high/low (CoinGecko crypto
    /// history is close+volume only), so MFI could not be computed. The wire field
    /// is a non-Optional Double that shipped builds decode, so the honest signal is
    /// this companion flag — the UI must hide the row, not print the placeholder.
    var moneyFlowIndexKnown: Bool = true

    var formattedCurrentVolume: String {
        formatVolume(currentVolume)
    }

    /// "+12% vs prior day": the latest daily bar's volume against the bar BEFORE it
    /// (backend `technical_analysis_service._compute_volume_analysis`, `vol_change`
    /// over `df_daily`), not against the 30-day average shown beside it, so the
    /// comparator is named. Its only caller is the Volume Analysis "Current Volume"
    /// card's subtitle.
    var formattedVolumeChange: String {
        let sign = currentVolumeChange >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.0f", currentVolumeChange))% vs prior day"
    }

    var volumeChangeColor: Color {
        currentVolumeChange >= 0 ? AppColors.bullish : AppColors.bearish
    }

    var formattedAvgVolume: String {
        formatVolume(avgVolume30d)
    }

    var formattedOBV: String {
        let sign = obv >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.2f", obv))"
    }

    var obvColor: Color {
        obv >= 0 ? AppColors.bullish : AppColors.bearish
    }

    var formattedMFI: String {
        String(format: "%.2f", moneyFlowIndex)
    }

    private func formatVolume(_ volume: Double) -> String {
        if volume >= 1_000_000 {
            return String(format: "%.1fM", volume / 1_000_000)
        } else if volume >= 1_000 {
            return String(format: "%.1fK", volume / 1_000)
        }
        return String(format: "%.0f", volume)
    }
}

enum VolumeTrend: String {
    case increasing = "Increasing"
    case decreasing = "Decreasing"
    case stable = "Stable"

    var color: Color {
        switch self {
        case .increasing: return AppColors.bullish
        case .decreasing: return AppColors.bearish
        case .stable: return AppColors.textSecondary
        }
    }

    var icon: String {
        switch self {
        case .increasing: return "arrow.up"
        case .decreasing: return "arrow.down"
        case .stable: return "minus"
        }
    }
}

extension VolumeAnalysisData {
    static let sampleData = VolumeAnalysisData(
        currentVolume: 52_800_000,
        currentVolumeChange: 23,
        avgVolume30d: 42_900_000,
        volumeTrend: .increasing,
        obv: 2.48,
        moneyFlowIndex: 64.23
    )
}

// MARK: - Fibonacci Level
struct FibonacciLevel: Identifiable {
    let id = UUID()
    let percentage: String
    let value: Double
    let isKey: Bool // High, Low markers

    var formattedValue: String {
        value.asPriceLevel
    }
}

// MARK: - Fibonacci Retracement Data
struct FibonacciRetracementData {
    let timeframe: String
    let levels: [FibonacciLevel]
}

extension FibonacciRetracementData {
    static let sampleData = FibonacciRetracementData(
        timeframe: "Weekly Levels",
        levels: [
            FibonacciLevel(percentage: "0.0%", value: 182.45, isKey: true),
            FibonacciLevel(percentage: "23.6%", value: 180.78, isKey: false),
            FibonacciLevel(percentage: "38.2%", value: 179.34, isKey: false),
            FibonacciLevel(percentage: "50.0%", value: 178.42, isKey: false),
            FibonacciLevel(percentage: "61.8%", value: 177.23, isKey: false),
            FibonacciLevel(percentage: "78.6%", value: 175.89, isKey: false),
            FibonacciLevel(percentage: "100.0%", value: 174.39, isKey: true)
        ]
    )
}

// MARK: - Support/Resistance Level
struct SupportResistanceLevel: Identifiable {
    /// One of each name in a list. `at(livePrice:pivots:)` makes the rows anew at every price.
    var id: String { name }
    let name: String
    let value: Double
    let strength: LevelStrength
}

extension SupportResistanceLevel {
    /// The farther out a pivot level is, the stronger: the server's own scale.
    init(pivot: PivotPointLevel) {
        let strength: LevelStrength
        switch pivot.name {
        case "R1", "S1": strength = .weak
        case "R3", "S3": strength = .strong
        default: strength = .moderate
        }
        self.init(name: pivot.name, value: pivot.value, strength: strength)
    }
}

enum LevelStrength: String {
    case strong = "Strong"
    case moderate = "Moderate"
    case weak = "Weak"

    var color: Color {
        switch self {
        case .strong: return AppColors.bullish
        case .moderate: return AppColors.neutral
        case .weak: return AppColors.textMuted
        }
    }
}

// MARK: - Key Support & Resistance Data
struct SupportResistanceData {
    let currentPrice: Double
    let resistanceLevels: [SupportResistanceLevel]
    let supportLevels: [SupportResistanceLevel]

    var formattedCurrentPrice: String {
        currentPrice.asPriceLevelCurrency
    }

    /// The card at the price on the screen. The server's answer can be hours old while the market
    /// is open, and it leaves out a level ITS price had passed: the price can come back. So both
    /// lists are made from the pivot points of the same answer, which always hold all of them. A
    /// "resistance" below the price is not one.
    func at(livePrice: Double?, pivots: [PivotPointLevel]) -> SupportResistanceData {
        guard let price = livePrice, price.isFinite, price > 0 else { return self }
        return SupportResistanceData(
            currentPrice: price,
            resistanceLevels: pivots
                .filter { $0.levelType == .resistance && $0.value >= price }
                .map { SupportResistanceLevel(pivot: $0) },
            supportLevels: pivots
                .filter { $0.levelType == .support && $0.value <= price }
                .map { SupportResistanceLevel(pivot: $0) }
        )
    }
}

extension SupportResistanceData {
    static let sampleData = SupportResistanceData(
        currentPrice: 178.42,
        resistanceLevels: [
            SupportResistanceLevel(name: "R3", value: 184.56, strength: .strong),
            SupportResistanceLevel(name: "R2", value: 182.34, strength: .moderate),
            SupportResistanceLevel(name: "R1", value: 180.67, strength: .weak)
        ],
        supportLevels: [
            SupportResistanceLevel(name: "S1", value: 176.23, strength: .weak),
            SupportResistanceLevel(name: "S2", value: 174.89, strength: .moderate),
            SupportResistanceLevel(name: "S3", value: 172.45, strength: .strong)
        ]
    )
}

// MARK: - Complete Technical Analysis Detail Data
enum TechnicalTimeframe: String, CaseIterable {
    case daily = "Daily"
    case weekly = "Weekly"
}

struct TechnicalAnalysisDetailData {
    let symbol: String
    // Daily
    let movingAverages: [MovingAverageIndicator]
    let movingAveragesSummary: IndicatorSummary
    let oscillators: [OscillatorIndicator]
    let oscillatorsSummary: IndicatorSummary
    // Weekly
    let weeklyMovingAverages: [MovingAverageIndicator]
    let weeklyMovingAveragesSummary: IndicatorSummary?
    let weeklyOscillators: [OscillatorIndicator]
    let weeklyOscillatorsSummary: IndicatorSummary?
    // Extras
    let pivotPoints: PivotPointsData
    let volumeAnalysis: VolumeAnalysisData
    let fibonacciRetracement: FibonacciRetracementData
    let supportResistance: SupportResistanceData

    // Timeframe-aware accessors
    func currentMovingAverages(for timeframe: TechnicalTimeframe) -> [MovingAverageIndicator] {
        timeframe == .daily ? movingAverages : weeklyMovingAverages
    }

    func currentMovingAveragesSummary(for timeframe: TechnicalTimeframe) -> IndicatorSummary {
        timeframe == .daily ? movingAveragesSummary : (weeklyMovingAveragesSummary ?? movingAveragesSummary)
    }

    func currentOscillators(for timeframe: TechnicalTimeframe) -> [OscillatorIndicator] {
        timeframe == .daily ? oscillators : weeklyOscillators
    }

    func currentOscillatorsSummary(for timeframe: TechnicalTimeframe) -> IndicatorSummary {
        timeframe == .daily ? oscillatorsSummary : (weeklyOscillatorsSummary ?? oscillatorsSummary)
    }
}

extension TechnicalAnalysisDetailData {
    static let sampleData = TechnicalAnalysisDetailData(
        symbol: "AAPL",
        movingAverages: MovingAverageIndicator.sampleData,
        movingAveragesSummary: MovingAverageIndicator.sampleSummary,
        oscillators: OscillatorIndicator.sampleData,
        oscillatorsSummary: OscillatorIndicator.sampleSummary,
        weeklyMovingAverages: MovingAverageIndicator.sampleData,
        weeklyMovingAveragesSummary: MovingAverageIndicator.sampleSummary,
        weeklyOscillators: OscillatorIndicator.sampleData,
        weeklyOscillatorsSummary: OscillatorIndicator.sampleSummary,
        pivotPoints: PivotPointsData.sampleData,
        volumeAnalysis: VolumeAnalysisData.sampleData,
        fibonacciRetracement: FibonacciRetracementData.sampleData,
        supportResistance: SupportResistanceData.sampleData
    )
}

// MARK: - Earnings Section Models

// MARK: - Earnings Data Type (EPS vs Revenue)
enum EarningsDataType: String, CaseIterable {
    case eps = "EPS"
    case revenue = "Revenue"

    /// What the series actually IS, for captions and VoiceOver. The raw value stays the
    /// short toggle label (and the toggle's ForEach id).
    ///
    /// The Earnings card plots the EPS the company reports AGAINST consensus — adjusted
    /// (non-GAAP) for most large caps — while the Growth card directly below plots GAAP
    /// diluted EPS. Both were captioned plain "EPS", so the same quarter showed two numbers
    /// ~60% apart (AVGO: adjusted ≈1.58 vs GAAP ≈1.03) with nothing saying why.
    var seriesTitle: String {
        switch self {
        case .eps: return "Adjusted EPS"
        case .revenue: return "Revenue"
        }
    }
}

// MARK: - Earnings Time Range
enum EarningsTimeRange: String, CaseIterable {
    case oneYear = "1Y"
    case threeYears = "3Y"
}

// MARK: - Earnings Quarter Result
enum EarningsQuarterResult {
    case beat       // Green - actual > estimate
    case missed     // Red - actual < estimate
    case matched    // Green with dashed border - actual == estimate (0% surprise)
    case pending    // Gray - future quarter, only estimate available
    // Blue, no border - reported, but NO comparable analyst consensus existed. Not a
    // beat, a miss or a match: there was nothing to compare against.
    case noEstimate

    var dotColor: Color {
        switch self {
        case .beat, .matched:
            return AppColors.bullish
        case .missed:
            return AppColors.bearish
        case .pending:
            return AppColors.textSecondary
        case .noEstimate:
            // Neutral, and deliberately NOT the gray of an estimate dot: this is a real
            // reported figure. A text-role token, so the dot clears 4.5:1 as an icon.
            return AppColors.primaryBlue
        }
    }

    var hasDashedBorder: Bool {
        self == .matched
    }
}

// MARK: - Earnings Quarter Data
struct EarningsQuarterData: Identifiable {
    let id = UUID()
    let quarter: String          // e.g., "Q1 '24"
    let actualValue: Double?     // nil for future quarters
    let estimateValue: Double
    let surprisePercent: Double? // nil for future quarters
    /// "yyyy-MM-dd" fiscal PERIOD END (wire: `fiscal_date`). The price line falls back to it
    /// only when too few quarters carry a `reportDate` (see `EarningsPriceTimeline`).
    var fiscalDate: String? = nil
    /// False when no comparable analyst consensus existed for this quarter (wire:
    /// `has_estimate`). The backend still sends `estimate_value` = the actual so shipped
    /// builds keep decoding — which is exactly why it must never be compared. Defaults to
    /// true so an older payload without the key keeps today's behaviour.
    var hasEstimate: Bool = true
    /// "yyyy-MM-dd" day the company ANNOUNCED this quarter (wire: `report_date`); nil for a
    /// future quarter or one with no reported announcement on file. The price line pins the
    /// dot to this day, so a move just right of a dot is the reaction to that report.
    var reportDate: String? = nil

    var result: EarningsQuarterResult {
        // Pending is defined by the ABSENCE of a reported actual — NOT by a nil
        // surprisePercent. A reported quarter whose analyst estimate is exactly 0
        // (break-even consensus / 0-sentinel) has surprisePercent = nil (backend
        // guards the /0), which used to mislabel a real result as a gray "pending".
        guard let actual = actualValue else {
            return .pending
        }
        // Checked BEFORE the comparison: with no consensus the estimate slot holds a copy
        // of the actual, so `actual == estimateValue` and every uncovered quarter used to
        // render as a green dashed "met estimates exactly". Not keyed on a nil surprise —
        // a real estimate of 0 also has one, and that quarter is still a beat or a miss.
        guard hasEstimate else {
            return .noEstimate
        }
        if actual > estimateValue {
            return .beat
        } else if actual < estimateValue {
            return .missed
        } else {
            return .matched
        }
    }

    /// The 1Y row's caption. Precision by magnitude so it fits a ~48pt column and never
    /// contradicts the dot beside it:
    ///  * ≥ 1000% → compact ("+1.3k%"): a near-zero consensus makes the percentage explode,
    ///    and "+1300.0%" wrapped onto two lines while the 3Y axis said "1.3k%".
    ///  * ≥ 100% → whole percent ("+250%").
    ///  * otherwise one decimal ("+4.2%").
    ///  * a non-zero surprise that rounds to 0.0 → "<0.1%". The backend rounds to 2dp, so a
    ///    -0.04% miss printed a red "-0.0%", and a beat by 0.004% arrived as 0.0 and printed
    ///    "0%" — the info sheet's definition of Matched — beside a solid green Beat dot.
    ///    "0%" is reserved for a real match.
    var formattedSurprise: String? {
        guard let surprise = surprisePercent, surprise.isFinite else { return nil }
        let outcome = result
        guard outcome != .noEstimate, outcome != .pending else { return nil }
        return Self.surpriseText(surprise, isMatch: outcome == .matched)
    }

    /// The ONE surprise formatter: the 1Y row's caption (`formattedSurprise`), the 3Y bar
    /// chart's off-scale value label and every bar's VoiceOver label all read it, so the
    /// three can never disagree. The 3Y bars used to format with whole-percent
    /// `CompactNumberFormat.percentString`, which spoke a +0.3% beat as "+0%" and a −0.4%
    /// miss as "0%" (no sign: −0.4 rounds to −0, and the "+" was added only above 0) — the
    /// info sheet's definition of Matched — and printed a clamped 10.3% outlier as "+10%",
    /// the same text as the axis maximum beside a chevron saying the bar runs past it.
    ///
    /// The sign comes from the VALUE, never from the rounded string. `isMatch` alone may
    /// print "0%"; any other surprise under 0.05 in magnitude prints "<0.1%".
    static func surpriseText(_ surprise: Double, isMatch: Bool) -> String {
        guard surprise.isFinite else { return "—" }
        let magnitude: Double = abs(surprise)
        if magnitude < 0.05 {
            return isMatch ? "0%" : "<0.1%"
        }
        let sign: String = surprise > 0 ? "+" : "-"
        if magnitude >= 1000 {
            return sign + CompactNumberFormat.percentString(magnitude)
        }
        if magnitude >= 99.95 {
            return sign + String(format: "%.0f", magnitude) + "%"
        }
        return sign + String(format: "%.1f", magnitude) + "%"
    }

    /// The outcome word VoiceOver reads before the surprise, so a "<0.1%" caption (which
    /// carries no sign) is never ambiguous to a listener. Empty when there is no outcome.
    var spokenOutcome: String {
        switch result {
        case .beat: return "beat"
        case .missed: return "missed"
        case .matched: return "matched"
        case .pending, .noEstimate: return ""
        }
    }

    /// 2026-12-21 (EARN-IOS-3): a REPORTED quarter with an outcome (beat / missed / matched)
    /// but no printable percentage — a consensus of exactly 0 leaves the surprise undefined.
    /// The 1Y row draws a muted "—" for it, never the blank of a future quarter, and VoiceOver
    /// reads `noPercentageAccessibilityLabel`. `formattedSurprise` itself stays nil (pinned).
    var hasOutcomeWithoutPercentage: Bool {
        actualValue != nil && !spokenOutcome.isEmpty && formattedSurprise == nil
    }

    /// 2026-12-21 (EARN-IOS-3): "Q1 '25: beat, no percentage, the consensus was zero". The
    /// consensus clause only when the estimate really was 0.
    var noPercentageAccessibilityLabel: String {
        let base: String = "\(quarter): \(spokenOutcome), no percentage"
        return estimateValue == 0 ? base + ", the consensus was zero" : base
    }

    /// 2026-12-21 (EARN-IOS-4): VoiceOver for a 1Y caption — the 3Y bar's own sentence, so a
    /// sign-less "<0.1%" is never read without its quarter and outcome: "Q1 '25 missed,
    /// surprise <0.1%". `surprise` is `formattedSurprise`.
    func surpriseAccessibilityLabel(_ surprise: String) -> String {
        "\(quarter)\(spokenOutcome.isEmpty ? "" : " \(spokenOutcome),") surprise \(surprise)"
    }

    /// Taken from `result`, not from the surprise's sign, so the caption, the dot and the
    /// bar always tell one story (a beat that rounds to 0.0% is still a green beat).
    var surpriseColor: Color {
        guard surprisePercent != nil else { return AppColors.textSecondary }
        switch result {
        case .beat:
            return AppColors.bullish
        case .missed:
            return AppColors.bearish
        case .matched:
            return AppColors.accentCyan
        case .pending, .noEstimate:
            return AppColors.textSecondary
        }
    }
}

// MARK: - Earnings Price Data Point (for price overlay)
struct EarningsPricePoint: Identifiable {
    var id = UUID()
    let quarter: String
    let price: Double
    var fiscalDate: String? = nil
}

// MARK: - Earnings Daily Price Point (continuous price line)
struct EarningsDailyPricePoint: Identifiable {
    var id = UUID()
    let date: String   // "yyyy-MM-dd"
    let price: Double
}

// MARK: - Earnings Data (Combined)
// MARK: - Next Earnings Date
enum EarningsReportTiming: String {
    case beforeMarketOpen = "Before Market Open"
    case afterMarketClose = "After Market Close"
    case duringMarketHours = "During Market Hours"
    case unknown = "Time Not Specified"
}

struct NextEarningsDate {
    let date: Date
    let isConfirmed: Bool
    let timing: EarningsReportTiming

    var formattedDate: String {
        TickerDetailFormatters.longDateFormatter.string(from: date)
    }

    var statusText: String {
        isConfirmed ? "Confirmed" : "Expected"
    }
}

extension NextEarningsDate {
    static let sample = NextEarningsDate(
        date: {
            var components = DateComponents()
            components.year = 2024
            components.month = 1
            components.day = 25
            return Calendar.current.date(from: components) ?? Date()
        }(),
        isConfirmed: false,
        timing: .afterMarketClose
    )
}

struct EarningsData {
    let epsQuarters: [EarningsQuarterData]
    let revenueQuarters: [EarningsQuarterData]
    let priceHistory: [EarningsPricePoint]
    let dailyPriceHistory: [EarningsDailyPricePoint]
    let nextEarningsDate: NextEarningsDate?
    /// The server's reasons this build is PARTIAL (`EarningsResponse.degraded`: an upstream
    /// leg such as "income" or "estimates" failed); empty for a complete build. Assigned by
    /// `EarningsDTO.toDisplayModel()` AFTER construction, so it is a defaulted `var` and every
    /// existing init call keeps compiling.
    ///
    /// The card needs it to tell an outage from a fact: an FMP failure arrives as a 200 with
    /// empty quarter lists, which used to read "No Adjusted EPS history available for this
    /// ticker." for AAPL — a transient failure presented as a property of the company.
    var degraded: [String] = []

    var isDegraded: Bool { !degraded.isEmpty }

    init(
        epsQuarters: [EarningsQuarterData],
        revenueQuarters: [EarningsQuarterData],
        priceHistory: [EarningsPricePoint],
        dailyPriceHistory: [EarningsDailyPricePoint] = [],
        nextEarningsDate: NextEarningsDate? = nil
    ) {
        self.epsQuarters = epsQuarters
        self.revenueQuarters = revenueQuarters
        self.priceHistory = priceHistory
        self.dailyPriceHistory = dailyPriceHistory
        self.nextEarningsDate = nextEarningsDate
    }

    func quarters(for dataType: EarningsDataType) -> [EarningsQuarterData] {
        switch dataType {
        case .eps:
            return epsQuarters
        case .revenue:
            return revenueQuarters
        }
    }
}

extension EarningsData {
    /// PREVIEW-ONLY: gives the sample's calendar-quarter labels a period end and, for a
    /// reported quarter, a report day 28 days later, so the previews draw a price line (the
    /// chart places closes by these dates, never by a label). Live quarters carry the
    /// backend's real dates; their labels are FISCAL and must never be read as calendar.
    private static func previewDated(_ quarters: [EarningsQuarterData]) -> [EarningsQuarterData] {
        let periodEnds: [String] = ["03-31", "06-30", "09-30", "12-31"]
        let reportDays: [String] = ["04-28", "07-28", "10-28", "01-28"]
        return quarters.map { quarter -> EarningsQuarterData in
            var dated: EarningsQuarterData = quarter
            let parts: [String] = quarter.quarter.components(separatedBy: " '")
            guard parts.count == 2,
                  let number = Int(String(parts[0].dropFirst())), (1...4).contains(number),
                  let shortYear = Int(parts[1]) else { return dated }
            let year: Int = 2000 + shortYear
            dated.fiscalDate = "\(year)-\(periodEnds[number - 1])"
            if quarter.actualValue != nil {
                let reportYear: Int = number == 4 ? year + 1 : year
                dated.reportDate = "\(reportYear)-\(reportDays[number - 1])"
            }
            return dated
        }
    }

    static let sampleData = EarningsData(
        epsQuarters: previewDated([
            // 2022 data
            EarningsQuarterData(quarter: "Q1 '22", actualValue: 0.45, estimateValue: 0.42, surprisePercent: 7.1),
            EarningsQuarterData(quarter: "Q2 '22", actualValue: 0.52, estimateValue: 0.50, surprisePercent: 4.0),
            EarningsQuarterData(quarter: "Q3 '22", actualValue: 0.48, estimateValue: 0.52, surprisePercent: -7.7),
            EarningsQuarterData(quarter: "Q4 '22", actualValue: 0.55, estimateValue: 0.55, surprisePercent: 0),
            // 2023 data
            EarningsQuarterData(quarter: "Q1 '23", actualValue: 0.58, estimateValue: 0.55, surprisePercent: 5.5),
            EarningsQuarterData(quarter: "Q2 '23", actualValue: 0.62, estimateValue: 0.60, surprisePercent: 3.3),
            EarningsQuarterData(quarter: "Q3 '23", actualValue: 0.55, estimateValue: 0.58, surprisePercent: -5.2),
            EarningsQuarterData(quarter: "Q4 '23", actualValue: 0.68, estimateValue: 0.65, surprisePercent: 4.6),
            // 2024 data
            EarningsQuarterData(quarter: "Q1 '24", actualValue: 0.65, estimateValue: 0.58, surprisePercent: 4.2),
            EarningsQuarterData(quarter: "Q2 '24", actualValue: 1.20, estimateValue: 1.10, surprisePercent: 5.8),
            EarningsQuarterData(quarter: "Q3 '24", actualValue: 0.52, estimateValue: 0.55, surprisePercent: -1.2),
            EarningsQuarterData(quarter: "Q4 '24", actualValue: 0.25, estimateValue: 0.25, surprisePercent: 0),
            // 2025 future data
            EarningsQuarterData(quarter: "Q1 '25", actualValue: nil, estimateValue: 0.72, surprisePercent: nil),
            EarningsQuarterData(quarter: "Q2 '25", actualValue: nil, estimateValue: 1.35, surprisePercent: nil)
        ]),
        revenueQuarters: previewDated([
            // 2022 data
            EarningsQuarterData(quarter: "Q1 '22", actualValue: 78.5, estimateValue: 76.0, surprisePercent: 3.3),
            EarningsQuarterData(quarter: "Q2 '22", actualValue: 82.3, estimateValue: 80.0, surprisePercent: 2.9),
            EarningsQuarterData(quarter: "Q3 '22", actualValue: 79.8, estimateValue: 82.0, surprisePercent: -2.7),
            EarningsQuarterData(quarter: "Q4 '22", actualValue: 88.2, estimateValue: 88.2, surprisePercent: 0),
            // 2023 data
            EarningsQuarterData(quarter: "Q1 '23", actualValue: 85.5, estimateValue: 83.0, surprisePercent: 3.0),
            EarningsQuarterData(quarter: "Q2 '23", actualValue: 90.2, estimateValue: 88.5, surprisePercent: 1.9),
            EarningsQuarterData(quarter: "Q3 '23", actualValue: 86.8, estimateValue: 89.0, surprisePercent: -2.5),
            EarningsQuarterData(quarter: "Q4 '23", actualValue: 95.5, estimateValue: 93.0, surprisePercent: 2.7),
            // 2024 data
            EarningsQuarterData(quarter: "Q1 '24", actualValue: 94.8, estimateValue: 92.5, surprisePercent: 2.5),
            EarningsQuarterData(quarter: "Q2 '24", actualValue: 98.2, estimateValue: 95.0, surprisePercent: 3.4),
            EarningsQuarterData(quarter: "Q3 '24", actualValue: 89.5, estimateValue: 91.0, surprisePercent: -1.6),
            EarningsQuarterData(quarter: "Q4 '24", actualValue: 102.3, estimateValue: 102.3, surprisePercent: 0),
            // 2025 future data
            EarningsQuarterData(quarter: "Q1 '25", actualValue: nil, estimateValue: 96.0, surprisePercent: nil),
            EarningsQuarterData(quarter: "Q2 '25", actualValue: nil, estimateValue: 105.0, surprisePercent: nil)
        ]),
        priceHistory: [
            // 2022 data
            EarningsPricePoint(quarter: "Q1 '22", price: 0.42),
            EarningsPricePoint(quarter: "Q2 '22", price: 0.48),
            EarningsPricePoint(quarter: "Q3 '22", price: 0.52),
            EarningsPricePoint(quarter: "Q4 '22", price: 0.58),
            // 2023 data
            EarningsPricePoint(quarter: "Q1 '23", price: 0.55),
            EarningsPricePoint(quarter: "Q2 '23", price: 0.63),
            EarningsPricePoint(quarter: "Q3 '23", price: 0.68),
            EarningsPricePoint(quarter: "Q4 '23", price: 0.75),
            // 2024 data
            EarningsPricePoint(quarter: "Q1 '24", price: 0.60),
            EarningsPricePoint(quarter: "Q2 '24", price: 0.95),
            EarningsPricePoint(quarter: "Q3 '24", price: 0.98),
            EarningsPricePoint(quarter: "Q4 '24", price: 1.05),
            // 2025 future data
            EarningsPricePoint(quarter: "Q1 '25", price: 0.95),
            EarningsPricePoint(quarter: "Q2 '25", price: nil)
        ],
        dailyPriceHistory: {
            // Generate sample daily prices spanning Q1 '22 through Q4 '24
            var points: [EarningsDailyPricePoint] = []
            let calendar = Calendar.current
            var date = DateComponents(year: 2022, month: 3, day: 31)
            let endDate = DateComponents(year: 2024, month: 12, day: 31)
            let formatter = DateFormatter()
            formatter.dateFormat = "yyyy-MM-dd"
            var current = calendar.date(from: date)!
            let end = calendar.date(from: endDate)!
            var price = 145.0
            while current <= end {
                let weekday = calendar.component(.weekday, from: current)
                if weekday != 1 && weekday != 7 { // skip weekends
                    // Simulate realistic daily price movement
                    let noise = Double.random(in: -3.0...3.0)
                    let trend = 0.05 // slight uptrend
                    price = max(120, min(200, price + trend + noise))
                    points.append(EarningsDailyPricePoint(
                        date: formatter.string(from: current),
                        price: price
                    ))
                }
                current = calendar.date(byAdding: .day, value: 1, to: current)!
            }
            return points
        }(),
        nextEarningsDate: .sample
    )

    // Extended 3-year sample data
    static let sampleData3Year = EarningsData(
        epsQuarters: [
            EarningsQuarterData(quarter: "Q1 '22", actualValue: 0.45, estimateValue: 0.42, surprisePercent: 7.1),
            EarningsQuarterData(quarter: "Q2 '22", actualValue: 0.52, estimateValue: 0.50, surprisePercent: 4.0),
            EarningsQuarterData(quarter: "Q3 '22", actualValue: 0.48, estimateValue: 0.52, surprisePercent: -7.7),
            EarningsQuarterData(quarter: "Q4 '22", actualValue: 0.55, estimateValue: 0.55, surprisePercent: 0),
            EarningsQuarterData(quarter: "Q1 '23", actualValue: 0.58, estimateValue: 0.55, surprisePercent: 5.5),
            EarningsQuarterData(quarter: "Q2 '23", actualValue: 0.62, estimateValue: 0.60, surprisePercent: 3.3),
            EarningsQuarterData(quarter: "Q3 '23", actualValue: 0.55, estimateValue: 0.58, surprisePercent: -5.2),
            EarningsQuarterData(quarter: "Q4 '23", actualValue: 0.68, estimateValue: 0.65, surprisePercent: 4.6),
            EarningsQuarterData(quarter: "Q1 '24", actualValue: 0.65, estimateValue: 0.58, surprisePercent: 4.2),
            EarningsQuarterData(quarter: "Q2 '24", actualValue: 1.20, estimateValue: 1.10, surprisePercent: 5.8),
            EarningsQuarterData(quarter: "Q3 '24", actualValue: 0.52, estimateValue: 0.55, surprisePercent: -1.2),
            EarningsQuarterData(quarter: "Q4 '24", actualValue: 0.25, estimateValue: 0.25, surprisePercent: 0)
        ],
        revenueQuarters: [
            EarningsQuarterData(quarter: "Q1 '22", actualValue: 78.5, estimateValue: 76.0, surprisePercent: 3.3),
            EarningsQuarterData(quarter: "Q2 '22", actualValue: 82.3, estimateValue: 80.0, surprisePercent: 2.9),
            EarningsQuarterData(quarter: "Q3 '22", actualValue: 79.8, estimateValue: 82.0, surprisePercent: -2.7),
            EarningsQuarterData(quarter: "Q4 '22", actualValue: 88.2, estimateValue: 88.2, surprisePercent: 0),
            EarningsQuarterData(quarter: "Q1 '23", actualValue: 85.5, estimateValue: 83.0, surprisePercent: 3.0),
            EarningsQuarterData(quarter: "Q2 '23", actualValue: 90.2, estimateValue: 88.5, surprisePercent: 1.9),
            EarningsQuarterData(quarter: "Q3 '23", actualValue: 86.8, estimateValue: 89.0, surprisePercent: -2.5),
            EarningsQuarterData(quarter: "Q4 '23", actualValue: 95.5, estimateValue: 93.0, surprisePercent: 2.7),
            EarningsQuarterData(quarter: "Q1 '24", actualValue: 94.8, estimateValue: 92.5, surprisePercent: 2.5),
            EarningsQuarterData(quarter: "Q2 '24", actualValue: 98.2, estimateValue: 95.0, surprisePercent: 3.4),
            EarningsQuarterData(quarter: "Q3 '24", actualValue: 89.5, estimateValue: 91.0, surprisePercent: -1.6),
            EarningsQuarterData(quarter: "Q4 '24", actualValue: 102.3, estimateValue: 102.3, surprisePercent: 0)
        ],
        priceHistory: []
    )

    /// An FMP outage as the backend degrades it: a 200 with empty quarter lists and the
    /// failed legs named in `degraded`. Previews only.
    static let sampleTemporarilyUnavailable: EarningsData = {
        var data = EarningsData(epsQuarters: [], revenueQuarters: [], priceHistory: [])
        data.degraded = ["income", "estimates"]
        return data
    }()
}

// Fix for nil price in sample data
extension EarningsPricePoint {
    init(quarter: String, price: Double?) {
        self.id = UUID()
        self.quarter = quarter
        self.price = price ?? 0
    }
}

// MARK: - Financials `degraded` reasons (shared by the tab and the report)

/// 2026-12-21 (RPTFIN-3): ONE reading of a Financials payload's `degraded` reasons, for the
/// tab (`TickerDetailViewModel`'s partial-card and peer notes) AND the frozen report
/// (`TickerReportResponse.toTickerReportData`), so the two can never drift. The same sets and
/// rules as the view model's private helpers of the same names.
nonisolated enum FinancialsDegradedReasons {
    /// `degraded` reasons that are NOT a failed company data leg. "profile" / "benchmarks"
    /// leave the company series intact (only a label or the peer line is missing);
    /// "no_metrics", "cash_flow_row" and "cash_flow_statement_missing" describe what the
    /// company has filed — a retry returns the same answer, so none of them earns a notice.
    static let nonDataLegReasons: Set<String> = [
        "profile", "benchmarks", "no_metrics", "cash_flow_row", "cash_flow_statement_missing",
    ]

    /// The reason a section answers with when its industry/sector median lookup raised.
    static let peerLookupReason: String = "benchmarks"

    /// The reasons that ARE a failed data leg (an FMP 429/5xx replaced a statement with []):
    /// the series they fed are missing, not the company's own empty record.
    static func failedDataLegs(_ degraded: [String]?) -> [String] {
        (degraded ?? []).filter { !nonDataLegReasons.contains($0) }
    }

    /// True when the build lost its PEER lookup: the company's figures stand, the peer line
    /// and values are missing. Independent of `failedDataLegs`: both can be true.
    static func peerLookupFailed(_ degraded: [String]?) -> Bool {
        (degraded ?? []).contains(peerLookupReason)
    }
}
