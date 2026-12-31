//
//  TrackingModels.swift
//  ios
//
//  Data models for the Tracking screen
//

import Foundation
import OSLog
import SwiftUI

private let insightsDecodeLog = Logger(subsystem: "com.phan.caydex", category: "portfolio-insights")

// MARK: - Notifications
extension Notification.Name {
    static let whaleFollowStateChanged = Notification.Name("whaleFollowStateChanged")
}

// MARK: - Tracking Tab
enum TrackingTab: String, CaseIterable {
    case assets = "Assets"
    case whales = "Whales"
    /// The notification inbox, and the home of the tab-bar badge.
    ///
    /// It lives HERE because that is what the notifications are about: 7 of the 9 kinds in
    /// `notification_kinds.py` fire on a watchlist ticker or a followed investor, and 8 of 9
    /// route to a ticker. The badge previously sat on Updates — a news feed that never reads
    /// the inbox — so tapping the badged tab could not clear it, and the only surface that
    /// could was buried at `Profile → Notification History`.
    ///
    /// Named broadly on purpose: `research_complete` (the one `CATEGORY_APP` kind, and the
    /// only one routing to `report`) and `profile_match` (discovery, not tracking) live here
    /// too. Filtering them out would need a category filter the inbox service does not have,
    /// and would leave their unread state with nothing able to clear it.
    case alerts = "Alerts"
}

// `AssetSortOption` lives in `Core/Utilities/HoldingsSort.swift`, beside the comparator that
// reads it (Foundation-only, so a test can run the sort itself).

// MARK: - Change Display Mode

/// Whether a holdings row shows its day move as a percentage or in dollars.
///
/// `String`-backed so it round-trips through `UserDefaults` the same way
/// ``AssetSortOption`` does — `TrackingViewModel` persists the user's choice.
enum ChangeDisplayMode: String, CaseIterable {
    case percent
    case amount

    var toggled: ChangeDisplayMode { self == .percent ? .amount : .percent }
}

// MARK: - Tracked Asset
struct TrackedAsset: Identifiable {
    /// Stable identity = ticker (unique within a watchlist). A per-instance
    /// `UUID()` was re-minted on every feed decode, so the Holdings `ForEach`
    /// saw an all-new id set on each 30s price refresh and tore down/rebuilt
    /// every row (a flash + any half-open swipe snapping shut). Keying on the
    /// ticker keeps identity stable so only genuinely-changed rows re-render.
    var id: String { ticker }
    let ticker: String
    let companyName: String
    let price: Double
    let changePercent: Double
    /// False → the matching float is a placeholder; render "—", never a number.
    var priceKnown: Bool = true
    var changeKnown: Bool = true
    var sparklineData: [Double]
    /// Where `sparklineData` sits inside this asset's own trading session, as
    /// fractions of the row's width. The series is a bare `[Double]` with no
    /// timestamps, so without this pair `SparklineView` spread the points edge to
    /// edge and a 10:15 row was pixel-identical to a completed day — while the
    /// detail chart one tap away correctly showed the session half-empty.
    ///
    /// Defaults are full width: the behaviour before the backend sent a span.
    var sparkFrom: Double = 0
    var sparkTo: Double = 1
    let assetType: String  // "stock", "crypto", "etf", "index", "commodity"
    let marketCap: Double?

    // Portfolio Insights holding info (server-side `watchlist_items` columns).
    // Populated when the user has opted this ticker into Portfolio Insights
    // via the config sheet. Used to pre-fill the sheet's inputs and to decide
    // which rows count toward the diversification score.
    let shares: Double?
    let marketValue: Double?
    let sector: String?
    let country: String?
    /// Authoritative previous close from the backend FMP quote (nil on older
    /// backends / degraded rows). Preferred over the derived value below.
    let backendPreviousClose: Double?
    /// The newest pre-market / after-hours print (`extended_*` on the wire), outside the
    /// regular session only. `extendedChangePercent` is its move FROM `price`, which stays
    /// the regular-session price. All three nil in the regular session, on a coin, index
    /// or commodity row, and on an older backend. Declared last with defaults so every
    /// existing memberwise call (the samples, the height probe's stand-in) still compiles.
    var extendedPrice: Double? = nil
    var extendedChangePercent: Double? = nil
    var extendedSession: ExtendedSession? = nil
    /// When the ticker joined the watchlist (`added_at` on the wire) — the "Date Added" sort
    /// key, never drawn. Nil from an older backend or an unreadable date (sorts last).
    var addedAt: Date? = nil
    /// The after-hours trading of the session `sparklineData` shows, drawn GRAY after the
    /// green/red line (owner, 2026-11-11), on a time axis from the open to the end of
    /// after-hours: the session line takes `extendedRegularShare` of it and the tail ends at
    /// `extendedSpanTo`. Empty / nil in the regular session, for coins (24/7, never gray),
    /// and from an older backend. Read through `afterHoursTail`, which checks the three
    /// together.
    var extendedSparkline: [Double] = []
    var extendedRegularShare: Double? = nil
    var extendedSpanTo: Double? = nil
    /// Set only when the backend confirmed this listing is delisted (`DelistedListing`). The
    /// row then shows a "Delisted" pill in place of its price and change (owner decision
    /// 2026-11-13, D1), and the sort treats its price, change and market cap as unknown.
    var delisting: DelistedListing? = nil
    /// The day `sparklineData` draws, "YYYY-MM-DD" (the server's `spark_day`); nil when unknown.
    var sparkDay: String? = nil
    /// The line came from an earlier answer: this row's own had none (`TrackingRowCarryOver`).
    var lineWasKept: Bool = false
    /// When the answer that brought the `extended*` print landed on this device: how long a
    /// partial answer may keep it is counted from here. Never on the wire; nil on a row read
    /// back from the saved snapshot, and on one with no print.
    var printReceivedAt: Date? = nil

    var isDelisted: Bool { delisting != nil }

    /// The gray tail, when all three parts are usable: a non-empty finite series and an axis
    /// on which the session ends before the tail does (0 < share < spanTo <= 1). Anything
    /// else draws no tail rather than a guessed one.
    var afterHoursTail: SparklineTail? {
        let data = extendedSparkline.filter(\.isFinite)
        guard !data.isEmpty,
              let share = extendedRegularShare, share.isFinite,
              let spanTo = extendedSpanTo, spanTo.isFinite,
              share > 0, share < spanTo, spanTo <= 1 else { return nil }
        return SparklineTail(data: data, regularShare: share, spanTo: spanTo)
    }

    /// Signed zero collapsed to +0 — see `PriceChangeLabel.normalizedChange`.
    /// `-0.0` (what a barely-negative move rounds to) satisfies `>= 0` yet still
    /// formats as "-0.00", so the two readers below would disagree on the sign.
    private var normalizedChange: Double {
        changePercent == 0 ? 0 : changePercent
    }

    var isPositive: Bool {
        changeKnown && normalizedChange >= 0
    }

    /// Previous trading day's close — the sparkline's dotted baseline. Uses the
    /// authoritative backend value when present (matches the detail chart),
    /// else derives it from price and day-change % as a fallback.
    var previousClose: Double? {
        if let pc = backendPreviousClose { return pc }
        guard changeKnown, priceKnown else { return nil }
        let factor = 1 + changePercent / 100
        guard factor.isFinite, factor != 0 else { return nil }
        return price / factor
    }

    /// The day move in dollars — what the row shows in ``ChangeDisplayMode/amount``.
    ///
    /// Derived rather than fetched: the backend drops FMP's raw `change` field, but it does
    /// send `previous_close`, and both sides are rounded to 2dp server-side, so this is exact
    /// to the cent. Adding `change` to the wire would cost a schema-parity update and a
    /// client rollout for a value we already hold.
    ///
    /// Nil only when `previousClose` is nil — which needs `backendPreviousClose` absent AND
    /// a move of exactly -100% (the `factor != 0` guard above) — or when either side is
    /// non-finite. The label renders "—" in that case rather than quietly falling back to the
    /// percentage, which would put a wrong number in a column of dollars.
    var changeAmount: Double? {
        guard changeKnown, priceKnown else { return nil }
        guard let prev = previousClose, prev.isFinite, price.isFinite else { return nil }
        let delta = price - prev
        return delta.isFinite ? delta : nil
    }

    /// Shared with ``PriceChangeLabel``'s dollar mode: grouped like `formattedPrice`, so a
    /// four-figure move reads "+$1,234.56" rather than "+$1234.56".
    static func formatSignedCurrency(_ value: Double) -> String {
        // Signed zero collapsed for the same reason as `normalizedChange`: `String(format:)`
        // and NumberFormatter both preserve the sign bit, so -0.0 would print "-$0.00"
        // beside an UP arrow.
        let normalized = value == 0 ? 0 : value
        let sign = normalized >= 0 ? "+" : "-"
        let formatter = NumberFormatter()
        formatter.numberStyle = .currency
        formatter.currencySymbol = "$"
        formatter.minimumFractionDigits = 2
        formatter.maximumFractionDigits = 2
        let magnitude = abs(normalized)
        let body = formatter.string(from: NSNumber(value: magnitude))
            ?? String(format: "$%.2f", magnitude)
        return "\(sign)\(body)"
    }

    /// `+$1.23` / `-$0.05`. The sign leads so a loss cannot read as `$-0.05`.
    var formattedChangeAmount: String? {
        guard let amount = changeAmount else { return nil }
        return TrackedAsset.formatSignedCurrency(amount)
    }

    /// The extended-hours move in dollars — the chip's value in ``ChangeDisplayMode/amount``.
    /// Derived like `changeAmount`: both sides are rounded to 2dp server-side, so it is exact
    /// to the cent. Nil when either side is unknown or non-finite.
    var extendedChangeAmount: Double? {
        guard priceKnown, price.isFinite, let ext = extendedPrice, ext.isFinite else { return nil }
        let delta = ext - price
        return delta.isFinite ? delta : nil
    }

    /// The extended-hours price as VoiceOver reads it, formatted like `formattedPrice`.
    var formattedExtendedPrice: String? {
        guard let ext = extendedPrice, ext.isFinite else { return nil }
        let formatter = NumberFormatter()
        formatter.numberStyle = .currency
        formatter.currencySymbol = "$"
        formatter.minimumFractionDigits = 2
        formatter.maximumFractionDigits = 2
        return formatter.string(from: NSNumber(value: ext)) ?? String(format: "$%.2f", ext)
    }

    /// `true` when this ticker is opted into Portfolio Insights — i.e. the
    /// user has provided either a share count or a dollar amount for it.
    var isHolding: Bool {
        (shares ?? 0) > 0 || (marketValue ?? 0) > 0
    }

    /// Convert to the ``PortfolioHolding`` shape that ``DiversificationCalculator``
    /// understands. Used by the offline / sample-data fallback in the
    /// ViewModel; production code uses the server-computed insights endpoint.
    func toPortfolioHolding() -> PortfolioHolding {
        let mappedAssetType: AssetType
        switch assetType.lowercased() {
        case "etf":     mappedAssetType = .etf
        case "bond":    mappedAssetType = .bond
        case "crypto":  mappedAssetType = .crypto
        case "cash":    mappedAssetType = .cash
        default:
            mappedAssetType = (country ?? "US") == "US" ? .stock : .internationalStock
        }
        return PortfolioHolding(
            ticker: ticker,
            companyName: companyName,
            marketValue: marketValue ?? 0,
            shares: shares,
            sector: sector,
            assetType: mappedAssetType,
            country: country ?? "US"
        )
    }

    var formattedPrice: String {
        guard priceKnown, price.isFinite else { return "—" }
        let formatter = NumberFormatter()
        formatter.numberStyle = .currency
        formatter.currencySymbol = "$"
        formatter.minimumFractionDigits = 2
        formatter.maximumFractionDigits = 2
        return formatter.string(from: NSNumber(value: price)) ?? String(format: "$%.2f", price)
    }

    var formattedChange: String {
        guard changeKnown else { return "—" }
        let sign = isPositive ? "+" : ""
        return "\(sign)\(String(format: "%.2f", normalizedChange))%"
    }
}

// MARK: - Extended Session

/// Which extended session a Tracking row's print belongs to: the backend's
/// `market_hours.WIRE_STATUS_PRE_MARKET` / `WIRE_STATUS_AFTER_HOURS`. Named by the print's
/// own New York time, so at 05:00 ET on a Monday, before any pre-market trade, Friday's
/// after-hours print still says after hours. `overnight` is the night session's print
/// (21:00-04:00 ET), which the backend sends in fields of its own (`overnight_*`) and never as
/// an `extended_session` value: an older app would drop its chip on a name it does not know.
enum ExtendedSession: String {
    case preMarket = "pre_market"
    case afterHours = "after_hours"
    case overnight

    /// The chip's glyph, drawn where the day change draws its arrow.
    var symbolName: String {
        switch self {
        case .preMarket: return "sun.max.fill"
        case .afterHours: return "moon.fill"
        case .overnight: return "moon.stars.fill"
        }
    }

    /// What VoiceOver says before the extended price.
    var spokenName: String {
        switch self {
        case .preMarket: return "Pre-market"
        case .afterHours: return "After hours"
        case .overnight: return "Overnight"
        }
    }
}

// MARK: - App Alert

/// Unified alert model for the Alerts & Upcoming Events section.
/// Each case carries its own specific data fields.
enum AppAlert: Identifiable {
    case earnings(EarningsData)
    case market(MarketData)
    case whaleTrade(WhaleTradeAlertData)
    case analystRating(AnalystRatingAlertData)
    case insiderTransaction(InsiderTransactionAlertData)

    /// Deterministic, content-derived identity. The three rollup cases are
    /// rebuilt (each with a fresh per-instance `UUID()`) every time
    /// `filteredAlerts` is read and on every 30s feed reload, so a UUID-based
    /// id churned the `ForEach` on each render (needless subtree rebuilds; a
    /// mid-tap press could be dropped). Deriving the id from stable content
    /// keeps identity steady across refreshes and trims that don't change the
    /// membership shown.
    var id: String {
        switch self {
        case .earnings(let data):
            return "earnings_\(data.ticker)_\(data.month)\(data.day)"
        case .market(let data):
            return "market_\(data.eventName)_\(data.month)\(data.day)"
        case .whaleTrade(let data):
            return "whale_\(data.action.rawValue)_\(data.tickers.sorted().joined(separator: ","))"
        case .analystRating(let data):
            return "analyst_\(data.tickers.sorted().joined(separator: ","))"
        case .insiderTransaction(let data):
            return "insider_\(data.action.rawValue)_\(data.tickers.sorted().joined(separator: ","))"
        }
    }

    // MARK: - Associated Data Types

    struct EarningsData: Identifiable {
        let id = UUID()
        let ticker: String
        let companyName: String
        /// ``nil`` when FMP didn't specify a trading session — matches the
        /// Financials Earnings section, which shows "Time Not Specified"
        /// rather than a hallucinated "before market open".
        let reportTime: EarningsReportTime?
        /// Short consensus string like "EPS Est: $1.00 · Rev Est: $20.0B",
        /// or empty when neither estimate was available.
        let consensus: String
        let day: Int
        let month: String

        // ── Live results (`earnings_live_service`) ──────────────────────────────
        // `var` with defaults so every existing call site (previews, sample data) still
        // compiles, and an older backend that sends none of these reads as `.upcoming` —
        // the card this build used to draw.
        var status: EarningsLiveStatus = .upcoming
        /// "YYYY-MM-DD" — `day`/`month` carry no year. Sent to the live endpoint.
        var reportDate: String? = nil
        var epsEstimate: Double? = nil
        var revenueEstimate: Double? = nil
        var epsActual: Double? = nil
        var revenueActual: Double? = nil
        var epsSurprisePct: Double? = nil
        var revenueSurprisePct: Double? = nil
        /// The EPS shown is GAAP (only the company's release had it): never coloured.
        var epsIsGAAP: Bool = false
        /// A shown figure is from the company's own release, not yet confirmed by FMP.
        var isPreliminary: Bool = false
        var checkedAt: Date? = nil
        /// A sanity guard holds this metric's figure: it exists, and is not shown until it is
        /// confirmed. The actual above stays nil.
        var epsChecking: Bool = false
        var revenueChecking: Bool = false
        /// The server's LIVE label (`earnings_live_label`): the report's own day, LIVE or in, to
        /// midnight ET (owner 2026-11-20, "LIVE all day until midnight"). Only the badge reads it;
        /// every sentence, chip and poll reads `status`, so a report whose results are all in says
        /// so beside the label. False from a backend that sends none: the badge follows `status`.
        var liveLabel: Bool = false
        /// The sheet's own poll gave up, so nothing is checking this report from here and the
        /// sentence must not wait on it. Set by `AlertDetailView.headerAlert`, never by the wire.
        var liveCheckEnded: Bool = false

        var formattedDay: String { String(day) }
        var formattedMonth: String { month.uppercased() }

        var epsOutcome: EarningsMetricOutcome {
            EarningsMetricOutcome(estimate: epsEstimate, actual: epsActual,
                                  surprisePct: epsSurprisePct, isPreliminary: isPreliminary,
                                  isGAAP: epsIsGAAP, isChecking: epsChecking)
        }

        var revenueOutcome: EarningsMetricOutcome {
            EarningsMetricOutcome(estimate: revenueEstimate, actual: revenueActual,
                                  surprisePct: revenueSurprisePct, isPreliminary: isPreliminary,
                                  isChecking: revenueChecking)
        }

        /// Any figure is in — the card trades its date badge for the result chips.
        var hasResults: Bool { epsActual != nil || revenueActual != nil }
    }

    struct MarketData: Identifiable {
        let id = UUID()
        let eventName: String
        let description: String
        let day: Int
        let month: String

        var formattedDay: String { String(day) }
        var formattedMonth: String { month.uppercased() }
    }

    struct WhaleTradeAlertData: Identifiable {
        let id = UUID()
        let action: WhaleAction             // .bought / .sold
        let totalAmount: String             // summed across items
        let timeWindowLabel: String         // e.g. "this week"
        let items: [WhaleTradeItem]

        var tickers: [String] { items.map(\.ticker) }
    }

    struct WhaleTradeItem: Identifiable {
        let id = UUID()
        let ticker: String
        let companyName: String
        let whaleCount: Int
        let amount: String
        let rawAmount: Double?
        // Summed STOCK Act bounds (congress). 13F: low == high == exact.
        // Open-ended top bucket: high == nil. Lets the client re-aggregate an
        // honest RANGE after trimming to the active portfolio.
        var rawAmountLow: Double? = nil
        var rawAmountHigh: Double? = nil
        // True → congressional STOCK Act range/estimate (never an exact dollar),
        // even when its bounds happen to collapse (malformed/single-value data).
        var isCongress: Bool = false
        let leadWhaleId: String?
        let leadWhaleName: String?
        let leadWhaleAvatarName: String?
        // Firm the lead whale runs — shown with the person's name.
        var leadWhaleFirm: String? = nil
    }

    struct AnalystRatingAlertData: Identifiable {
        let id = UUID()
        let timeWindowLabel: String         // e.g. "this week"
        let items: [AnalystRatingItem]

        var tickers: [String] { items.map(\.ticker) }
    }

    struct AnalystRatingItem: Identifiable {
        let id = UUID()
        let ticker: String
        let firmName: String
        let action: AnalystRatingAction
        let newRating: String
        let previousRating: String?
        let priceTarget: Double?
        let previousPriceTarget: Double?
        let day: Int
        let month: String

        var formattedDay: String { String(day) }
        var formattedMonth: String { month.uppercased() }
    }

    struct InsiderTransactionAlertData: Identifiable {
        let id = UUID()
        let action: WhaleAction             // .bought / .sold
        let totalAmount: String
        let timeWindowLabel: String
        let items: [InsiderTransactionItem]

        var tickers: [String] { items.map(\.ticker) }
    }

    struct InsiderTransactionItem: Identifiable {
        let id = UUID()
        let ticker: String
        let insiderName: String
        let insiderTitle: String
        let amount: String
        let rawAmount: Double?
        let day: Int
        let month: String

        var formattedDay: String { String(day) }
        var formattedMonth: String { month.uppercased() }
    }

    enum EarningsReportTime: String {
        case beforeOpen = "before_open"
        case afterClose = "after_close"

        var displayText: String {
            switch self {
            case .beforeOpen: return "before market open"
            case .afterClose: return "after market close"
            }
        }
    }

    // MARK: - Display Properties

    var title: String {
        switch self {
        case .earnings(let data):
            switch data.status {
            case .reported, .awaiting: return "Earnings Results"
            case .upcoming, .live, .notScheduled: return "Earnings Alert"
            }
        case .market: return "Market"
        case .whaleTrade(let data):
            return data.action == .bought ? "Whales Bought" : "Whales Sold"
        case .analystRating: return "Analyst Ratings"
        case .insiderTransaction(let data):
            return data.action == .bought ? "Insider Bought" : "Insider Sold"
        }
    }

    var description: String {
        switch self {
        case .earnings(let data):
            return AppAlert.earningsDescription(data)
        case .market(let data):
            return data.description
        case .whaleTrade(let data):
            return "\(AppAlert.joinTickers(data.tickers)) \(data.timeWindowLabel) — totaling \(data.totalAmount)."
        case .analystRating(let data):
            let countLabel = data.items.count == 1
                ? "1 rating change"
                : "\(data.items.count) rating changes"
            return "\(countLabel) on \(AppAlert.joinTickers(data.tickers)) \(data.timeWindowLabel)."
        case .insiderTransaction(let data):
            return "\(AppAlert.joinTickers(data.tickers)) \(data.timeWindowLabel) — totaling \(data.totalAmount)."
        }
    }

    /// The line under the title of the alert's own sheet (`AlertDetailView`).
    ///
    /// Owner 2026-12-03: once a report's results are in, the sheet reads only "CRM reported DEC 2,
    /// 2026" — the results card right below already shows every figure, so repeating "Revenue
    /// $11.6B vs $11.5B est · EPS …" here said everything twice. The Tracking and Activity ROWS keep
    /// `description` and its figures (`AlertCardView`): a row has no card below it.
    ///
    /// "Results in" means a figure is shown or held (`hasResults`, `*Checking`), or the report
    /// reads `reported`. An `awaiting` report with nothing held keeps its "results aren't in yet":
    /// "reported" would claim results that may not exist. Every other alert, and every other
    /// state, reads `description`.
    var sheetDescription: String {
        guard case .earnings(let data) = self else { return description }
        let resultsIn: Bool = data.hasResults || data.epsChecking || data.revenueChecking
        guard EarningsLiveDates.hasReported(data.status, resultsIn: resultsIn) else {
            return description
        }
        return EarningsLiveDates.reportedLine(ticker: data.ticker, reportDate: data.reportDate,
                                              month: data.month, day: data.day)
    }

    /// Is this something that HASN'T happened yet?
    ///
    /// Splits the digest across the Alerts tab's two sections. `.earnings` and `.market`
    /// carry a future day/month — a date the user can plan around — while the three
    /// roll-ups (`.whaleTrade`, `.analystRating`, `.insiderTransaction`) summarise what
    /// already happened this week and belong with the notifications.
    ///
    /// ⚠️ That is also why the two sections are not merged into one chronological feed:
    /// the roll-up containers carry a `timeWindowLabel` ("this week") and NO date, so
    /// interleaving them with timestamped notifications would mean inventing a
    /// timestamp for them.
    var isUpcoming: Bool {
        switch self {
        case .earnings, .market: return true
        case .whaleTrade, .analystRating, .insiderTransaction: return false
        }
    }

    var iconName: String {
        switch self {
        case .earnings, .market: return "bell.fill"
        case .whaleTrade: return "dollarsign.circle.fill"
        case .analystRating: return "chart.bar.doc.horizontal.fill"
        case .insiderTransaction: return "person.badge.key.fill"
        }
    }

    var iconColor: Color {
        switch self {
        case .earnings, .market: return AppColors.primaryBlue
        case .whaleTrade(let data): return data.action.color
        case .analystRating: return AppColors.alertOrange
        case .insiderTransaction(let data): return data.action.color
        }
    }

    /// The card's sentence for one earnings report, by status. Results are stated as
    /// "actual vs estimate", whichever metric has landed first.
    static func earningsDescription(_ data: EarningsData) -> String {
        let dateText = (!data.formattedMonth.isEmpty && data.day > 0)
            ? "\(data.formattedMonth) \(data.formattedDay)" : ""
        switch data.status {
        case .upcoming:
            var pieces: [String] = ["\(data.ticker) reports earnings"]
            if !dateText.isEmpty { pieces.append("on \(dateText)") }
            if let timing = data.reportTime { pieces.append(timing.displayText) }
            var sentence = pieces.joined(separator: " ") + "."
            if !data.consensus.isEmpty { sentence += " \(data.consensus)" }
            return sentence
        case .notScheduled:
            return "\(data.ticker) has no earnings report in the next two weeks."
        case .live where !data.hasResults && !data.epsChecking && !data.revenueChecking:
            var sentence = "\(data.ticker) reports today."
            if !data.consensus.isEmpty { sentence += " \(data.consensus)." }
            return data.liveCheckEnded ? sentence : sentence + " Waiting for results…"
        case .live, .reported:
            let lead = data.status == .live
                ? "\(data.ticker) is reporting."
                : (dateText.isEmpty ? "\(data.ticker) reported." : "\(data.ticker) reported \(dateText).")
            let results: String = earningsResultsLine(data)
            return results.isEmpty ? lead : lead + " " + results
        case .awaiting:
            let when = dateText.isEmpty ? "" : " \(dateText)"
            // Every figure held and none shown ends as `awaiting`. A held figure exists, so
            // "aren't in yet" would sit above the sheet's "Confirming…" and contradict it.
            guard data.epsChecking || data.revenueChecking else {
                return "\(data.ticker)'s\(when) results aren't in yet."
            }
            return "\(data.ticker)'s\(when) results: \(earningsResultsLine(data))"
        }
    }

    /// The upcoming card's sentence without its date ("LULU reports earnings after market
    /// close. Rev Est: $2.3B · EPS Est: $1.01"): the date badge beside it already says "8 DEC"
    /// (owner, 2026-12-07). Nil on every other status. The detail screen keeps the date
    /// (`earningsDescription`), having no badge.
    static func earningsUpcomingCardText(_ data: EarningsData) -> String? {
        guard data.status == .upcoming else { return nil }
        var pieces: [String] = ["\(data.ticker) reports earnings"]
        if let timing = data.reportTime { pieces.append(timing.displayText) }
        var sentence = pieces.joined(separator: " ") + "."
        // The estimates on a line of their own, so "Rev Est" never starts mid-line and both
        // estimates read together (owner, 2026-12-07).
        if !data.consensus.isEmpty { sentence += "\n\(data.consensus)" }
        return sentence
    }

    /// The card's lead while `EarningsResultsGrid` draws its results ("MRVL reported DEC 1."),
    /// nil while the card keeps its whole sentence: before any figure is in or held, and on any
    /// status with no results to draw. The sentence (`earningsDescription`) still serves the
    /// detail screen; this only shortens the card, the grid saying the rest.
    static func earningsCardLead(_ data: EarningsData) -> String? {
        guard data.hasResults || data.epsChecking || data.revenueChecking else { return nil }
        let dateText = (!data.formattedMonth.isEmpty && data.day > 0)
            ? "\(data.formattedMonth) \(data.formattedDay)" : ""
        switch data.status {
        case .live:
            return "\(data.ticker) is reporting."
        case .reported, .awaiting:
            return dateText.isEmpty ? "\(data.ticker) reported." : "\(data.ticker) reported \(dateText)."
        case .upcoming, .notScheduled:
            return nil
        }
    }

    /// "Revenue $17.1B vs $16.6B est · EPS $0.44 vs $0.41 est". A metric not out yet says so, a
    /// held one says it is being confirmed (the push's own words), and a metric nothing is
    /// coming for says nothing: a finished report with no consensus for it (`is_complete`).
    /// Each pair in its row's format, so a beat never reads "$2.5B vs $2.5B est".
    static func earningsResultsLine(_ data: EarningsData) -> String {
        func part(_ label: String, _ actual: Double?, _ estimate: Double?, checking: Bool,
                  _ format: (Double) -> String) -> String? {
            guard let actual else {
                if checking { return "\(label) being confirmed" }
                return data.status == .live || estimate != nil ? "\(label) not out yet" : nil
            }
            guard let estimate else { return "\(label) \(format(actual))" }
            return "\(label) \(format(actual)) vs \(format(estimate)) est"
        }
        let epsLabel = data.epsIsGAAP ? "GAAP EPS" : "EPS"
        let parts: [String?] = [
            part("Revenue", data.revenueActual, data.revenueEstimate,
                 checking: data.revenueChecking,
                 EarningsFigureFormat.revenueRow(actual: data.revenueActual,
                                                 estimate: data.revenueEstimate,
                                                 beatOrMiss: data.revenueOutcome.isBeatOrMiss)),
            part(epsLabel, data.epsActual, data.epsIsGAAP ? nil : data.epsEstimate,
                 checking: data.epsChecking,
                 EarningsFigureFormat.epsRow(actual: data.epsActual, estimate: data.epsEstimate,
                                             beatOrMiss: data.epsOutcome.isBeatOrMiss)),
        ]
        return parts.compactMap { $0 }.joined(separator: " · ")
    }

    /// True while the report is LIVE, its results still to come — the Tracking poll keeps asking
    /// about it, through its own route, once no price on the tab can move.
    var isLiveEarnings: Bool {
        if case .earnings(let data) = self { return data.status == .live }
        return false
    }

    /// True while the card wears the red LIVE label: its results still to come, or its own day
    /// to midnight ET with them in (the server's `earnings_live_label`). Never from the device
    /// clock; the poll reads `isLiveEarnings`, never this.
    var showsLiveLabel: Bool {
        if case .earnings(let data) = self { return data.status == .live || data.liveLabel }
        return false
    }

    /// Join tickers with truncation ("AAPL, CRM and 2 more").
    static func joinTickers(_ tickers: [String], maxVisible: Int = 4) -> String {
        guard !tickers.isEmpty else { return "" }
        if tickers.count <= maxVisible {
            return tickers.joined(separator: ", ")
        }
        let head = tickers.prefix(maxVisible).joined(separator: ", ")
        return "\(head) and \(tickers.count - maxVisible) more"
    }
}

// MARK: - Analyst Rating Action

enum AnalystRatingAction: String {
    case upgrade
    case downgrade
    case initiate
    /// Matches the backend's `_analyst_common.normalize_fmp_action()` canon
    /// ("upgrade" | "downgrade" | "initiate" | "maintain"). The alert feed
    /// filters maintains out today, but the fallback decode path still needs
    /// a bucket for them if the filter ever loosens.
    case maintain

    var iconName: String {
        switch self {
        case .upgrade: return "arrow.up.right"
        case .downgrade: return "arrow.down.right"
        case .initiate: return AppSymbols.ai
        case .maintain: return "equal"
        }
    }

    var color: Color {
        switch self {
        case .upgrade: return AppColors.bullish
        case .downgrade: return AppColors.bearish
        case .initiate: return AppColors.primaryBlue
        case .maintain: return AppColors.alertOrange
        }
    }
}

// MARK: - Sector Allocation
struct SectorAllocation: Identifiable {
    let id = UUID()
    let name: String
    let percentage: Double

    var formattedPercentage: String {
        "\(Int(percentage))%"
    }
}

// MARK: - Diversification Sub-Score

/// One additive dimension of the diversification score. `points` out of
/// `maxPoints`; the dimensions' maxPoints sum to 100, so the bars add up to the
/// overall score. `zone` ("green"/"yellow"/"red") drives the bar color.
///
/// Score v2 (`scoringVersion` 2) sends "position" ("Holdings Spread", /60, or /100 when no
/// sector is known) and, optionally, "sector" ("Sector Spread", /40) — never "marketcap".
/// v1 (an older server) sent "position" / "sector" / "marketcap".
struct DiversificationSubScore: Identifiable {
    let id = UUID()
    let key: String       // "position" | "sector" (| "marketcap" from a v1 server)
    let label: String
    let points: Int       // earned, 0…maxPoints
    let maxPoints: Int    // budget for this dimension
    let zone: String      // "green" | "yellow" | "red"
    /// One factual line on WHY the bar sits there ("Technology holds 72% of value"),
    /// code-owned by the server (and by the v2 offline estimate, which builds the same line).
    /// nil from an older backend and from the v1 offline estimate.
    var detail: String? = nil

    var progressValue: Double { maxPoints > 0 ? Double(points) / Double(maxPoints) : 0 }
    var pointsText: String { "\(points)/\(maxPoints)" }
}

// MARK: - Diversification Score
struct DiversificationScore: Identifiable {
    let id: UUID
    let score: Int                                 // 0–100 = sum of sub-score points
    let zone: String                               // "green" | "yellow" | "red"
    let effectiveHoldings: Double
    let message: String
    let sectorCount: Int
    let subScores: [DiversificationSubScore]
    let sectorAllocations: [SectorAllocation]
    let marketcapAllocations: [SectorAllocation]
    /// How many holdings the score was actually computed over — the server's
    /// `holdings_count` (rows with a POSITIVE market value after pricing), or the
    /// calculator's own count offline. Optional so a caller that cannot know it (the
    /// preview sample) says nothing rather than "0": the coverage caption then falls back
    /// to the client-side count and the small-book hint stays silent. The DTO always
    /// decoded this field; it was dropped on the way to the UI model, which is why
    /// "Based on N of M tickers" could count a holding the server had dropped.
    let holdingsCount: Int?
    /// When the server computed this answer. nil for the offline estimate (labelled as an
    /// estimate instead) and from an older backend.
    var computedAt: Date? = nil
    /// Every ticker of the portfolio with whether it counted (server only).
    var holdingStatuses: [PortfolioHoldingStatus] = []
    var concentration: PortfolioConcentration? = nil
    /// True for the on-device estimate shown when the server could not be reached.
    var isOfflineEstimate: Bool = false
    /// The server's score scale (`scoring_version`): 2 = fixed-scale breadth ("Holdings
    /// Spread" / "Sector Spread"); nil = a v1 server (the evenness score). The v2 offline
    /// estimate sets 2. A kept snapshot older than this build's scale is never painted
    /// (`TrackingSnapshot.keptInsights`).
    var scoringVersion: Int? = nil
    /// ETF look-through (`look_through`): what could be seen inside the book's funds. nil
    /// when the book holds no fund, from a v1 server, and offline.
    var lookThrough: PortfolioLookThrough? = nil
    /// The sectors folded into the "Smaller sectors" slice of `sectorAllocations`
    /// (`sector_rollup`, 0…100 each). Empty when nothing was folded. "Other" in
    /// `sectorAllocations` means value with an UNKNOWN sector, never small sectors.
    var sectorRollup: [SectorAllocation] = []
    /// The server's cue that the Ask Cay AI portfolio entry may be offered (`ask_cay_ai`).
    /// Set per live response only: never kept in a snapshot, never set offline. nil = no cue
    /// (an older server, a snapshot, the estimate) — treated as "do not offer".
    var askCayAI: Bool? = nil

    /// True on the fixed-scale breadth score (v2 or newer).
    var usesBreadthScale: Bool { (scoringVersion ?? 1) >= DiversificationBreadth.scoringVersion }

    init(
        id: UUID = UUID(),
        score: Int,
        zone: String,
        effectiveHoldings: Double,
        message: String,
        sectorCount: Int,
        subScores: [DiversificationSubScore] = [],
        sectorAllocations: [SectorAllocation] = [],
        marketcapAllocations: [SectorAllocation] = [],
        holdingsCount: Int? = nil,
        computedAt: Date? = nil,
        holdingStatuses: [PortfolioHoldingStatus] = [],
        concentration: PortfolioConcentration? = nil,
        isOfflineEstimate: Bool = false,
        scoringVersion: Int? = nil,
        lookThrough: PortfolioLookThrough? = nil,
        sectorRollup: [SectorAllocation] = [],
        askCayAI: Bool? = nil
    ) {
        self.id = id
        self.score = score
        self.zone = zone
        self.effectiveHoldings = effectiveHoldings
        self.message = message
        self.sectorCount = sectorCount
        self.subScores = subScores
        self.sectorAllocations = sectorAllocations
        self.marketcapAllocations = marketcapAllocations
        self.holdingsCount = holdingsCount
        self.computedAt = computedAt
        self.holdingStatuses = holdingStatuses
        self.concentration = concentration
        self.isOfflineEstimate = isOfflineEstimate
        self.scoringVersion = scoringVersion
        self.lookThrough = lookThrough
        self.sectorRollup = sectorRollup
        self.askCayAI = askCayAI
    }

    var progressValue: Double { Double(score) / 100.0 }
    var effectiveHoldingsText: String { String(format: "%.1f", effectiveHoldings) }

    /// Tickers the server could not count, in its order: shares with no price, zero, or
    /// nothing entered. Empty when the server sent no statuses (older backend, offline).
    var uncountedTickers: [PortfolioHoldingStatus] {
        holdingStatuses.filter { $0.status != .scored }
    }
}

/// One ticker of the scored portfolio and whether it counted (server `holdings[]`).
struct PortfolioHoldingStatus: Identifiable, Equatable {
    enum Status: Equatable {
        case scored, unpriced, zero, notEntered
        /// A status this build does not know: treated as "not counted", never as scored.
        case other(String)

        init(wire: String) {
            switch wire {
            case "scored": self = .scored
            case "unpriced": self = .unpriced
            case "zero": self = .zero
            case "not_entered": self = .notEntered
            default: self = .other(wire)
            }
        }
    }

    var id: String { ticker }
    let ticker: String
    let status: Status
    /// 0…100 share of the scored value (scored rows only).
    let weight: Double?
    let sector: String?
    let size: String?
    /// A holding entered as a dollar amount: the amount typed, and what it is worth now (the
    /// server moves it with the price). Both nil for shares, and from a server without it.
    var enteredAmount: Double? = nil
    var valueNow: Double? = nil

    /// Today's value of the typed amount `stored`, or nil unless the server valued THAT amount
    /// (after an edit, the old answer says nothing about the new one).
    func valueToday(of stored: Double?) -> Double? {
        guard let stored, let enteredAmount, let valueNow,
              abs(stored - enteredAmount) < 0.005 else { return nil }
        return valueNow
    }
}

/// One named share of a whole (an industry inside the top sector). 0…100.
struct NamedShare: Equatable {
    let name: String
    let percentage: Double
}

/// Where the scored value sits (server `concentration`). Percentages are 0…100.
struct PortfolioConcentration: Equatable {
    let largestTicker: String
    let largestPct: Double
    let top3Pct: Double
    let top5Pct: Double
    let topSector: String
    let topSectorPct: Double
    let topSectorIndustries: [NamedShare]
}

// MARK: - ETF look-through (score v2, 2026-12-10)

/// What the server could see inside the portfolio's funds (`look_through`). Facts only;
/// every status and reason this build does not know is kept as `.other(raw)` and must read
/// as "not split" / "not looked through" — never as a split.
struct PortfolioLookThrough: Equatable {
    enum Status: Equatable {
        /// Every fund's composition was read (each then split or shown whole by rule).
        case complete
        /// At least one fund was not read (unavailable, still loading, past the per-answer
        /// cap): it stays whole, never a guessed split.
        case partial
        case other(String)

        init(wire: String) {
            switch wire {
            case "complete": self = .complete
            case "partial": self = .partial
            default: self = .other(wire)
            }
        }
    }

    let status: Status
    /// What the holdings look-through reads: "top_holdings" (a fund's listed top holdings).
    let basis: String
    /// True only when some fund's weight really was spread over its sectors.
    let sectorsSplit: Bool
    /// True only when some fund's listed holdings really counted as positions.
    let holdingsLookedThrough: Bool
    /// Every fund of the book, largest first.
    let funds: [LookThroughFund]
    /// Sector shares that came from inside funds (0…100 of the scored value).
    let sectorViaFunds: [NamedShare]
    /// Directly held tickers also found inside a looked-through fund.
    let overlap: [LookThroughOverlap]
    /// The effective number of holdings counting each fund as ONE position (before look-through).
    let directEffectiveHoldings: Double?
}

/// One fund of the portfolio and what look-through could do with it.
struct LookThroughFund: Identifiable, Equatable {
    enum SectorsStatus: Equatable {
        /// Its weight is spread over its sector weightings.
        case split
        /// Shown as one slice (`bucket`).
        case whole
        /// Its composition could not be read for this answer.
        case unavailable
        case other(String)

        init(wire: String) {
            switch wire {
            case "split": self = .split
            case "whole": self = .whole
            case "unavailable": self = .unavailable
            default: self = .other(wire)
            }
        }
    }

    enum HoldingsStatus: Equatable {
        /// Its listed top holdings count as positions.
        case lookedThrough
        /// The fund counts as one position.
        case whole
        case unavailable
        case other(String)

        init(wire: String) {
            switch wire {
            case "looked_through": self = .lookedThrough
            case "whole": self = .whole
            case "unavailable": self = .unavailable
            default: self = .other(wire)
            }
        }
    }

    /// Why the whole fund was not looked into.
    enum Reason: Equatable {
        case nonEquity
        /// Its structure is not split — never a claim about the fund.
        case shownWhole
        case unavailable
        /// Still loading.
        case pending
        /// Past the per-answer fund cap.
        case notChecked
        /// Read, but no usable sector or holdings data.
        case noBreakdown
        case other(String)

        init(wire: String) {
            switch wire {
            case "non_equity": self = .nonEquity
            case "shown_whole": self = .shownWhole
            case "unavailable": self = .unavailable
            case "pending": self = .pending
            case "not_checked": self = .notChecked
            case "no_breakdown": self = .noBreakdown
            default: self = .other(wire)
            }
        }
    }

    var id: String { symbol }
    let symbol: String
    /// 0…100 of the scored value.
    let weight: Double
    let sectorsStatus: SectorsStatus
    let holdingsStatus: HoldingsStatus
    /// The donut slice a fund not split by sector lands in ("Funds", "Bonds", "Commodities",
    /// "Currencies", "Crypto"); nil when split.
    let bucket: String?
    let reason: Reason?
    /// 0…100 of the fund its sector rows cover.
    let sectorCoverage: Double?
    /// How many listed holdings were read.
    let holdingsListed: Int?
    /// 0…100 of the fund those listed holdings make up.
    let holdingsListedPct: Double?
    /// The day its composition describes (YYYY-MM-DD), when known.
    let asOf: String?
}

/// A directly held ticker that is also inside a looked-through fund. 0…100 of the scored value.
struct LookThroughOverlap: Identifiable, Equatable {
    var id: String { ticker }
    let ticker: String
    let directPct: Double
    let viaFundsPct: Double
    let totalPct: Double
    /// True when the real total may be higher (a fund was not looked through, or its list was
    /// cut before it could name this ticker): word it "at least".
    let lowerBound: Bool
    /// Per fund: name = the fund's symbol, percentage = the share held through it.
    let funds: [NamedShare]
}

// MARK: - API Response DTOs (Codable)

/// Top-level response from GET /api/v1/tracking/assets
struct TrackingFeedResponse: nonisolated Codable {
    let assets: [TrackedAssetDTO]
    let alerts: [AlertDTO]
    /// The previous trading day's earnings cards (reported, or awaiting until 12:00 ET), so an
    /// after-close report is still on screen with its results the next morning. Optional: an
    /// older backend does not send it. Same `AlertDTO` shape (type "earnings").
    let recentEarningsAlerts: [AlertDTO]?
    /// The server's night-session switch. Optional: an older backend does not send it.
    let overnightEnabled: Bool?
    /// False when the server answered at its time budget with part of the feed still loading
    /// (a sparkline, an extended-hours chip or an alert section); the prices are always
    /// complete. The view model then re-asks a few seconds later (`scheduleFeedCatchUp`).
    /// Optional: an older backend does not send it, and nil means complete.
    let complete: Bool?
    /// False when the server could not say which reports are coming, so no card does not mean
    /// none. Optional: an older backend does not send it (`complete` stands in).
    let upcomingKnown: Bool?

    enum CodingKeys: String, CodingKey {
        case assets, alerts
        case recentEarningsAlerts = "recent_earnings_alerts"
        case overnightEnabled = "overnight_enabled"
        case complete
        case upcomingKnown = "upcoming_known"
    }
}

// MARK: - Portfolio Insights DTO

/// Response from GET /api/v1/portfolios/{id}/insights — the server-computed
/// diversification score, sub-scores and breakdown allocations. (No nudges: the
/// server's `message` is a neutral descriptor; any hint is derived on the client.)
struct PortfolioInsightsDTO: Codable {
    let score: Int
    let zone: String
    let effectiveHoldings: Double
    let message: String
    let sectorCount: Int
    let subScores: [DiversificationSubScoreDTO]
    let sectorAllocations: [SectorAllocationDTO]
    let marketcapAllocations: [SectorAllocationDTO]
    let holdingsCount: Int
    let totalValue: Double
    // ── 2026-12, all Optional and LENIENT: a missing, null or malformed value is dropped
    // (and logged), never a failed decode — a failed decode would blank the whole card. ──
    let computedAt: String?
    let holdings: [PortfolioHoldingStatusDTO]?
    let concentration: ConcentrationDTO?
    // ── 2026-12-10 (score v2 + ETF look-through + the Ask Cay AI cue). The server OMITS each
    // when absent (a v1 answer has none of them); all Optional and LENIENT, like the above. ──
    let scoringVersion: Int?
    let lookThrough: LookThroughDTO?
    let sectorRollup: [SectorAllocationDTO]?
    let askCayAI: Bool?

    enum CodingKeys: String, CodingKey {
        case score, zone, message, holdings, concentration
        case effectiveHoldings = "effective_holdings"
        case sectorCount = "sector_count"
        case subScores = "sub_scores"
        case sectorAllocations = "sector_allocations"
        case marketcapAllocations = "marketcap_allocations"
        case holdingsCount = "holdings_count"
        case totalValue = "total_value"
        case computedAt = "computed_at"
        case scoringVersion = "scoring_version"
        case lookThrough = "look_through"
        case sectorRollup = "sector_rollup"
        case askCayAI = "ask_cay_ai"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        // Required — strict, exactly as every shipped build decodes them.
        score = try c.decode(Int.self, forKey: .score)
        zone = try c.decode(String.self, forKey: .zone)
        effectiveHoldings = try c.decode(Double.self, forKey: .effectiveHoldings)
        message = try c.decode(String.self, forKey: .message)
        sectorCount = try c.decode(Int.self, forKey: .sectorCount)
        subScores = try c.decode([DiversificationSubScoreDTO].self, forKey: .subScores)
        sectorAllocations = try c.decode([SectorAllocationDTO].self, forKey: .sectorAllocations)
        marketcapAllocations = try c.decode([SectorAllocationDTO].self, forKey: .marketcapAllocations)
        holdingsCount = try c.decode(Int.self, forKey: .holdingsCount)
        totalValue = try c.decode(Double.self, forKey: .totalValue)
        // Optional — lenient, field by field and row by row.
        computedAt = Self.lenient(c, String.self, .computedAt)
        holdings = Self.lenient(c, [LenientElement<PortfolioHoldingStatusDTO>].self, .holdings)?
            .compactMap(\.value)
        concentration = Self.lenient(c, ConcentrationDTO.self, .concentration)
        scoringVersion = Self.lenient(c, Int.self, .scoringVersion)
        lookThrough = Self.lenient(c, LookThroughDTO.self, .lookThrough)
        sectorRollup = Self.lenient(c, [LenientElement<SectorAllocationDTO>].self, .sectorRollup)?
            .compactMap(\.value)
        askCayAI = Self.lenient(c, Bool.self, .askCayAI)
    }

    private static func lenient<T: Decodable>(
        _ c: KeyedDecodingContainer<CodingKeys>, _ type: T.Type, _ key: CodingKeys
    ) -> T? {
        do {
            return try c.decodeIfPresent(type, forKey: key)
        } catch {
            insightsDecodeLog.warning("portfolio insights: dropped optional `\(key.stringValue, privacy: .public)` — \(String(describing: error), privacy: .public)")
            return nil
        }
    }

    func toDiversificationScore() -> DiversificationScore {
        DiversificationScore(
            score: score,
            zone: zone,
            effectiveHoldings: effectiveHoldings,
            message: message,
            sectorCount: sectorCount,
            subScores: subScores.map { $0.toSubScore() },
            sectorAllocations: sectorAllocations.map { $0.toSectorAllocation() },
            marketcapAllocations: marketcapAllocations.map { $0.toSectorAllocation() },
            holdingsCount: holdingsCount,
            computedAt: computedAt.flatMap { Self.parseDate($0) },
            holdingStatuses: (holdings ?? []).map { $0.toStatus() },
            concentration: concentration?.toConcentration(),
            scoringVersion: scoringVersion,
            lookThrough: lookThrough?.toLookThrough(),
            sectorRollup: (sectorRollup ?? []).map { $0.toSectorAllocation() },
            askCayAI: askCayAI
        )
    }

    /// The server sends `2026-12-10T14:03:22+00:00` (whole seconds, with an offset).
    private static func parseDate(_ raw: String) -> Date? {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        if let d = f.date(from: raw) { return d }
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f.date(from: raw)
    }
}

/// Decodes one element of an optional array, dropping (and logging) a malformed one.
private struct LenientElement<Wrapped: Decodable>: Decodable {
    let value: Wrapped?

    init(from decoder: Decoder) throws {
        do {
            value = try Wrapped(from: decoder)
        } catch {
            value = nil
            insightsDecodeLog.warning("portfolio insights: dropped \(String(describing: Wrapped.self), privacy: .public) at \(decoder.codingPath.map(\.stringValue).joined(separator: "."), privacy: .public): \(String(describing: error), privacy: .public)")
        }
    }
}

struct PortfolioHoldingStatusDTO: Codable {
    let ticker: String
    let status: String
    let weight: Double?
    let sector: String?
    let size: String?
    let enteredAmount: Double?
    let valueNow: Double?

    enum CodingKeys: String, CodingKey {
        case ticker, status, weight, sector, size
        case enteredAmount = "entered_amount"
        case valueNow = "value_now"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ticker = try c.decode(String.self, forKey: .ticker)
        status = try c.decode(String.self, forKey: .status)
        weight = try c.decodeIfPresent(Double.self, forKey: .weight)
        sector = try c.decodeIfPresent(String.self, forKey: .sector)
        size = try c.decodeIfPresent(String.self, forKey: .size)
        // For the holdings sheet only: a malformed one never costs the row its status.
        enteredAmount = Self.amount(c, .enteredAmount)
        valueNow = Self.amount(c, .valueNow)
    }

    private static func amount(_ c: KeyedDecodingContainer<CodingKeys>, _ key: CodingKeys) -> Double? {
        do {
            guard let value = try c.decodeIfPresent(Double.self, forKey: key) else { return nil }
            return value.isFinite && value > 0 ? value : nil
        } catch {
            insightsDecodeLog.warning("portfolio insights: dropped a holding's `\(key.stringValue, privacy: .public)` — \(String(describing: error), privacy: .public)")
            return nil
        }
    }

    func toStatus() -> PortfolioHoldingStatus {
        PortfolioHoldingStatus(
            ticker: ticker.uppercased(),
            status: .init(wire: status),
            weight: weight.flatMap { $0.isFinite ? $0 : nil },
            sector: sector,
            size: size,
            enteredAmount: enteredAmount,
            valueNow: valueNow
        )
    }
}

struct ConcentrationDTO: Codable {
    let largestTicker: String
    let largestPct: Double
    let top3Pct: Double
    let top5Pct: Double
    let topSector: String
    let topSectorPct: Double
    let topSectorIndustries: [SectorAllocationDTO]?

    enum CodingKeys: String, CodingKey {
        case largestTicker = "largest_ticker"
        case largestPct = "largest_pct"
        case top3Pct = "top3_pct"
        case top5Pct = "top5_pct"
        case topSector = "top_sector"
        case topSectorPct = "top_sector_pct"
        case topSectorIndustries = "top_sector_industries"
    }

    func toConcentration() -> PortfolioConcentration {
        PortfolioConcentration(
            largestTicker: largestTicker,
            largestPct: largestPct,
            top3Pct: top3Pct,
            top5Pct: top5Pct,
            topSector: topSector,
            topSectorPct: topSectorPct,
            topSectorIndustries: (topSectorIndustries ?? []).map {
                NamedShare(name: $0.name, percentage: $0.percentage)
            }
        )
    }
}

// MARK: - ETF look-through DTOs (score v2, 2026-12-10)

/// One optional look-through field read leniently: missing or null → nil; malformed → nil and
/// a warning. Never a failed decode — that would blank the whole Diversification card.
private func lenientLookThroughField<K: CodingKey, T: Decodable>(
    _ c: KeyedDecodingContainer<K>, _ type: T.Type, _ key: K
) -> T? {
    do {
        return try c.decodeIfPresent(type, forKey: key)
    } catch {
        insightsDecodeLog.warning("portfolio insights: dropped look-through `\(key.stringValue, privacy: .public)` — \(String(describing: error), privacy: .public)")
        return nil
    }
}

/// A finite 0…100 share, or nil (a non-finite one is dropped, never drawn).
private func lookThroughNamedShare(_ a: SectorAllocationDTO) -> NamedShare? {
    guard a.percentage.isFinite else { return nil }
    return NamedShare(name: a.name, percentage: a.percentage)
}

/// `look_through` (schemas/tracking.py `LookThroughResponse`). Lenient field by field: a
/// missing status reads as `.other("")` (never a split), missing flags read false, a malformed
/// row is dropped and logged.
struct LookThroughDTO: Codable {
    let status: String
    let basis: String
    let sectorsSplit: Bool
    let holdingsLookedThrough: Bool
    let funds: [LookThroughFundDTO]
    let sectorViaFunds: [SectorAllocationDTO]
    let overlap: [LookThroughOverlapDTO]
    let directEffectiveHoldings: Double?

    enum CodingKeys: String, CodingKey {
        case status, basis, funds, overlap
        case sectorsSplit = "sectors_split"
        case holdingsLookedThrough = "holdings_looked_through"
        case sectorViaFunds = "sector_via_funds"
        case directEffectiveHoldings = "direct_effective_holdings"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        status = lenientLookThroughField(c, String.self, .status) ?? ""
        basis = lenientLookThroughField(c, String.self, .basis) ?? "top_holdings"
        sectorsSplit = lenientLookThroughField(c, Bool.self, .sectorsSplit) ?? false
        holdingsLookedThrough = lenientLookThroughField(c, Bool.self, .holdingsLookedThrough) ?? false
        let fundRows = lenientLookThroughField(c, [LenientElement<LookThroughFundDTO>].self, .funds) ?? []
        funds = fundRows.compactMap(\.value)
        let viaRows = lenientLookThroughField(c, [LenientElement<SectorAllocationDTO>].self, .sectorViaFunds) ?? []
        sectorViaFunds = viaRows.compactMap(\.value)
        let overlapRows = lenientLookThroughField(c, [LenientElement<LookThroughOverlapDTO>].self, .overlap) ?? []
        overlap = overlapRows.compactMap(\.value)
        directEffectiveHoldings = lenientLookThroughField(c, Double.self, .directEffectiveHoldings)
    }

    func toLookThrough() -> PortfolioLookThrough {
        PortfolioLookThrough(
            status: PortfolioLookThrough.Status(wire: status),
            basis: basis,
            sectorsSplit: sectorsSplit,
            holdingsLookedThrough: holdingsLookedThrough,
            funds: funds.compactMap { $0.toFund() },
            sectorViaFunds: sectorViaFunds.compactMap { lookThroughNamedShare($0) },
            overlap: overlap.compactMap { $0.toOverlap() },
            directEffectiveHoldings: directEffectiveHoldings.flatMap { $0.isFinite ? $0 : nil }
        )
    }
}

/// One fund row of `look_through.funds`. Its symbol and weight are required (a row without
/// them is dropped); every status and reason is a plain String with a fallback.
struct LookThroughFundDTO: Codable {
    let symbol: String
    let weight: Double
    let sectorsStatus: String
    let holdingsStatus: String
    let bucket: String?
    let reason: String?
    let sectorCoverage: Double?
    let holdingsListed: Int?
    let holdingsListedPct: Double?
    let asOf: String?

    enum CodingKeys: String, CodingKey {
        case symbol, weight, bucket, reason
        case sectorsStatus = "sectors_status"
        case holdingsStatus = "holdings_status"
        case sectorCoverage = "sector_coverage"
        case holdingsListed = "holdings_listed"
        case holdingsListedPct = "holdings_listed_pct"
        case asOf = "as_of"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        symbol = try c.decode(String.self, forKey: .symbol)
        weight = try c.decode(Double.self, forKey: .weight)
        sectorsStatus = lenientLookThroughField(c, String.self, .sectorsStatus) ?? ""
        holdingsStatus = lenientLookThroughField(c, String.self, .holdingsStatus) ?? ""
        bucket = lenientLookThroughField(c, String.self, .bucket)
        reason = lenientLookThroughField(c, String.self, .reason)
        sectorCoverage = lenientLookThroughField(c, Double.self, .sectorCoverage)
        holdingsListed = lenientLookThroughField(c, Int.self, .holdingsListed)
        holdingsListedPct = lenientLookThroughField(c, Double.self, .holdingsListedPct)
        asOf = lenientLookThroughField(c, String.self, .asOf)
    }

    func toFund() -> LookThroughFund? {
        let ticker = symbol.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !ticker.isEmpty, weight.isFinite else { return nil }
        let fundReason: LookThroughFund.Reason? = reason.map { LookThroughFund.Reason(wire: $0) }
        return LookThroughFund(
            symbol: ticker,
            weight: weight,
            sectorsStatus: LookThroughFund.SectorsStatus(wire: sectorsStatus),
            holdingsStatus: LookThroughFund.HoldingsStatus(wire: holdingsStatus),
            bucket: bucket,
            reason: fundReason,
            sectorCoverage: sectorCoverage.flatMap { $0.isFinite ? $0 : nil },
            holdingsListed: holdingsListed,
            holdingsListedPct: holdingsListedPct.flatMap { $0.isFinite ? $0 : nil },
            asOf: asOf
        )
    }
}

/// One row of `look_through.overlap`. The ticker and the three percentages are required (a
/// row without them is dropped); a missing `lower_bound` reads TRUE ("at least" never
/// overstates).
struct LookThroughOverlapDTO: Codable {
    let ticker: String
    let directPct: Double
    let viaFundsPct: Double
    let totalPct: Double
    let lowerBound: Bool
    let funds: [SectorAllocationDTO]

    enum CodingKeys: String, CodingKey {
        case ticker, funds
        case directPct = "direct_pct"
        case viaFundsPct = "via_funds_pct"
        case totalPct = "total_pct"
        case lowerBound = "lower_bound"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ticker = try c.decode(String.self, forKey: .ticker)
        directPct = try c.decode(Double.self, forKey: .directPct)
        viaFundsPct = try c.decode(Double.self, forKey: .viaFundsPct)
        totalPct = try c.decode(Double.self, forKey: .totalPct)
        lowerBound = lenientLookThroughField(c, Bool.self, .lowerBound) ?? true
        let legRows = lenientLookThroughField(c, [LenientElement<SectorAllocationDTO>].self, .funds) ?? []
        funds = legRows.compactMap(\.value)
    }

    func toOverlap() -> LookThroughOverlap? {
        let symbol = ticker.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !symbol.isEmpty, directPct.isFinite, viaFundsPct.isFinite, totalPct.isFinite else {
            return nil
        }
        return LookThroughOverlap(
            ticker: symbol,
            directPct: directPct,
            viaFundsPct: viaFundsPct,
            totalPct: totalPct,
            lowerBound: lowerBound,
            funds: funds.compactMap { lookThroughNamedShare($0) }
        )
    }
}

// MARK: - Portfolio quality mix (GET /portfolios/{id}/insights/quality)
//
// Since 2026-12-11 the card is the portfolio Snapshots radar (`PortfolioSnapshotsCard`): it
// draws `axes` — the stock screen's five Snapshot ratings, each averaged over the holdings
// by value on the server — and never the three `dimensions` bands, which stay on the wire for
// a build that predates the radar. Everything from this MARK to the closing one below is
// Foundation-only (plus `LenientElement`, `LenientInt` and the decode log):
// `tests/test_ios_portfolio_snapshots_decode_vectors.py` cuts it out and runs it.

/// Where the on-demand quality mix stands for the active group.
enum PortfolioQualityPhase: Equatable { case idle, loading, loaded, failed }

struct PortfolioQualityDTO: Codable {
    let computedAt: String
    let considered: Int
    let scored: Int
    let consideredValuePct: Double
    /// The three bands from before the radar. Read leniently (a bad row is dropped, never the
    /// answer): the card does not draw them.
    let dimensions: [QualityDimensionDTO]
    /// The five-axis Snapshots radar (`QualityAxisResponse`). nil = a server that predates it,
    /// or a field that was not an array (dropped and logged): the card then shows its failed
    /// state with Retry — never the old bars, never made-up axes.
    var axes: [QualityAxisDTO]? = nil
    /// 0…100: the share of the considered value rated on at least one axis.
    var radarRatedValuePct: Double? = nil

    enum CodingKeys: String, CodingKey {
        case considered, scored, dimensions, axes
        case computedAt = "computed_at"
        case consideredValuePct = "considered_value_pct"
        case radarRatedValuePct = "radar_rated_value_pct"
    }

    /// Ratings the server could not read in time (the budget ran out, the build is still
    /// running). They show as "Not rated" until asked again — the next answer reads the
    /// cache those builds fill. The radar's axes when the answer has them (what the card
    /// draws), else the older bands.
    var pendingCount: Int {
        if let radar = snapshotAxes {
            return radar.reduce(0) { $0 + $1.pending }
        }
        return dimensions.reduce(0) { $0 + max(0, $1.pending ?? 0) }
    }

    /// Ratings still loading — or no radar at all (a server from before it, or nothing the app
    /// can draw): the card shows that as its failed state, and opening the card or pulling
    /// to refresh asks again (`shouldLoadOnOpen`, `TrackingViewModel.qualityNeedsReask`).
    var isIncomplete: Bool { pendingCount > 0 || snapshotAxes == nil }
}

extension PortfolioQualityDTO {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        // Required — strict, as before the radar.
        computedAt = try c.decode(String.self, forKey: .computedAt)
        considered = try c.decode(Int.self, forKey: .considered)
        scored = try c.decode(Int.self, forKey: .scored)
        consideredValuePct = try c.decode(Double.self, forKey: .consideredValuePct)
        // Lenient — field by field and row by row: one bad row never fails the answer.
        dimensions = lenientQualityField(c, [LenientElement<QualityDimensionDTO>].self, .dimensions)?
            .compactMap(\.value) ?? []
        let radar = lenientQualityField(c, [LenientElement<QualityAxisDTO>].self, .axes)?
            .compactMap(\.value)
        axes = radar
        radarRatedValuePct = lenientQualityField(c, Double.self, .radarRatedValuePct)
        if let radar {
            let unknown = radar.map { Self.canonicalAxisKey($0.key) }
                .filter { !Self.snapshotAxisKeys.contains($0) }
            if !unknown.isEmpty {
                insightsDecodeLog.warning("portfolio quality: \(unknown.count, privacy: .public) radar axis key(s) this build does not draw: \(unknown.joined(separator: ","), privacy: .public)")
            }
        }
    }

    /// The radar's axis keys, as the server's `RADAR_AXES` sends them
    /// (backend/app/services/portfolio_insights_service.py).
    static let snapshotAxisKeys = ["profitability", "growth", "price", "health", "ownership"]

    static func canonicalAxisKey(_ raw: String?) -> String {
        (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }

    /// The axes the card can draw, in `snapshotAxisKeys` order: an unknown key is left out, a
    /// repeated one keeps its first. nil = no radar (`axes` missing, or none of its axes
    /// known) — the card's failed state.
    var snapshotAxes: [PortfolioSnapshotAxis]? {
        guard let axes else { return nil }
        var byKey: [String: PortfolioSnapshotAxis] = [:]
        for axis in axes {
            let key = Self.canonicalAxisKey(axis.key)
            guard Self.snapshotAxisKeys.contains(key), byKey[key] == nil else { continue }
            byKey[key] = Self.snapshotAxis(axis, key: key)
        }
        guard !byKey.isEmpty else { return nil }
        return Self.snapshotAxisKeys.compactMap { byKey[$0] }
    }

    /// True when at least one holding is rated on at least one axis.
    var radarHasAnyRating: Bool {
        (snapshotAxes ?? []).contains { axis in axis.holdings.contains { $0.rating > 0 } }
    }

    /// True when EVERY holding the radar lists is rated on at least one axis: only then can
    /// its share read "100%" (a fund worth 0.0% of the value still keeps it at ">99%").
    var radarCoversEveryHolding: Bool {
        let axes = snapshotAxes ?? []
        let listed = Set(axes.flatMap { $0.holdings.map(\.ticker) })
        let rated = Set(axes.flatMap { $0.holdings.filter { $0.rating > 0 }.map(\.ticker) })
        return !listed.isEmpty && listed.isSubset(of: rated)
    }

    /// One wire axis as the card draws it. Rated only with a 1-5 `level` AND a finite
    /// `score` — the server sends the two together; one without the other is drift, drawn as
    /// not rated rather than guessed.
    private static func snapshotAxis(_ axis: QualityAxisDTO, key: String) -> PortfolioSnapshotAxis {
        var holdings: [PortfolioSnapshotHolding] = []
        for (position, row) in axis.holdings.enumerated() {
            let ticker = (row.ticker ?? "").trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
            guard !ticker.isEmpty else { continue }
            let rating = row.rating ?? 0
            let weight = row.weightPct ?? -1
            holdings.append(PortfolioSnapshotHolding(
                id: position,
                ticker: ticker,
                weightPct: weight.isFinite && weight >= 0 ? weight : nil,
                rating: (1...5).contains(rating) ? rating : 0,
                isPending: row.pending == true
            ))
        }
        let level = axis.level ?? 0
        let score = axis.score ?? .nan
        let isRated = (1...5).contains(level) && score.isFinite
        let ratedShare = axis.ratedValuePct ?? -1
        return PortfolioSnapshotAxis(
            key: key,
            level: isRated ? level : 0,
            score: isRated ? score : nil,
            ratedValuePct: ratedShare.isFinite && ratedShare >= 0 ? ratedShare : nil,
            // A missing count falls back to the rows that say so.
            pending: max(0, axis.pending ?? holdings.filter(\.isPending).count),
            holdings: holdings
        )
    }
}

/// One axis of the portfolio Snapshots radar (`QualityAxisResponse`). Every field is optional
/// and read leniently: a wrong-typed field is nil, a bad holding row is dropped — never the
/// axis, never the answer.
struct QualityAxisDTO: Codable {
    var key: String? = nil
    var label: String? = nil
    /// The value-weighted mean of the rated holdings' 1-5 ratings; null when none is rated.
    var score: Double? = nil
    /// The server's 1-5 band of that mean (rounded half up); 0 = none rated.
    var level: Int? = nil
    var ratedValuePct: Double? = nil
    var pending: Int? = nil
    var holdings: [QualityAxisHoldingDTO] = []

    enum CodingKeys: String, CodingKey {
        case key, label, score, level, pending, holdings
        case ratedValuePct = "rated_value_pct"
    }
}

extension QualityAxisDTO {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        key = lenientQualityField(c, String.self, .key)
        label = lenientQualityField(c, String.self, .label)
        score = lenientQualityField(c, Double.self, .score)
        level = lenientQualityField(c, LenientInt.self, .level)?.value
        ratedValuePct = lenientQualityField(c, Double.self, .ratedValuePct)
        pending = lenientQualityField(c, LenientInt.self, .pending)?.value
        holdings = lenientQualityField(c, [LenientElement<QualityAxisHoldingDTO>].self, .holdings)?
            .compactMap(\.value) ?? []
    }
}

/// One considered holding's own Snapshot rating on one axis (`QualityAxisHoldingResponse`).
struct QualityAxisHoldingDTO: Codable {
    var ticker: String? = nil
    /// 0…100 of the considered value.
    var weightPct: Double? = nil
    /// 1-5, or 0 = no rating (a fund, a coin, a failed build, or not read in time).
    var rating: Int? = nil
    /// Not read in time: "Loading", not "Not rated".
    var pending: Bool? = nil

    enum CodingKeys: String, CodingKey {
        case ticker, rating, pending
        case weightPct = "weight_pct"
    }
}

extension QualityAxisHoldingDTO {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ticker = lenientQualityField(c, String.self, .ticker)
        weightPct = lenientQualityField(c, Double.self, .weightPct)
        rating = lenientQualityField(c, LenientInt.self, .rating)?.value
        pending = lenientQualityField(c, Bool.self, .pending)
    }
}

/// One radar axis as the card draws it (`PortfolioQualityDTO.snapshotAxes`).
struct PortfolioSnapshotAxis: Equatable {
    /// One of `PortfolioQualityDTO.snapshotAxisKeys`.
    let key: String
    /// The server's 1-5 band; 0 = no holding rated on this axis.
    let level: Int
    /// The value-weighted mean (1-5); nil exactly when `level` is 0.
    let score: Double?
    /// 0…100: the share of the considered value rated on this axis; nil when not sent.
    let ratedValuePct: Double?
    /// Ratings on this axis not read in time.
    let pending: Int
    /// Every considered holding, largest first, as the server lists them.
    let holdings: [PortfolioSnapshotHolding]
}

/// One holding's rating on one axis.
struct PortfolioSnapshotHolding: Equatable, Identifiable {
    /// The row's position in the server's list: a ticker can repeat, a position cannot.
    let id: Int
    let ticker: String
    /// 0…100 of the considered value; nil when missing or malformed (shown as "—").
    let weightPct: Double?
    /// 1-5, or 0 = no rating.
    let rating: Int
    let isPending: Bool
}

/// One optional radar field read leniently: missing or null → nil; malformed → nil and a
/// warning. Never a failed decode — that would blank the whole card.
private func lenientQualityField<K: CodingKey, T: Decodable>(
    _ c: KeyedDecodingContainer<K>, _ type: T.Type, _ key: K
) -> T? {
    do {
        return try c.decodeIfPresent(type, forKey: key)
    } catch {
        insightsDecodeLog.warning("portfolio quality: dropped `\(key.stringValue, privacy: .public)` — \(String(describing: error), privacy: .public)")
        return nil
    }
}

struct QualityDimensionDTO: Codable, Identifiable {
    var id: String { key }
    let key: String
    let label: String
    let buckets: [QualityBucketDTO]
    /// How many of this dimension's "Not rated" holdings were not READ in time — not "no
    /// rating". Optional: a server that predates it omits it (read as 0).
    let pending: Int?
}

struct QualityBucketDTO: Codable, Identifiable {
    var id: String { key }
    let key: String
    let label: String
    let count: Int
    let weightPct: Double
    let tickers: [String]?

    enum CodingKeys: String, CodingKey {
        case key, label, count, tickers
        case weightPct = "weight_pct"
    }
}

// MARK: - End of the portfolio quality mix

struct SectorAllocationDTO: Codable {
    let name: String
    let percentage: Double

    func toSectorAllocation() -> SectorAllocation {
        SectorAllocation(name: name, percentage: percentage)
    }
}

struct DiversificationSubScoreDTO: Codable {
    let key: String
    let label: String
    let points: Int
    let maxPoints: Int
    let zone: String
    /// Optional (2026-12): an older backend does not send it.
    let detail: String?

    enum CodingKeys: String, CodingKey {
        case key, label, points, zone, detail
        case maxPoints = "max_points"
    }

    func toSubScore() -> DiversificationSubScore {
        DiversificationSubScore(
            key: key, label: label, points: points, maxPoints: maxPoints, zone: zone,
            detail: detail
        )
    }
}

// In an extension so the memberwise init stays. The five original fields stay strict (every
// shipped build reads them so); `detail` is lenient: a non-string `detail` sits inside the
// REQUIRED `sub_scores` array, so a strict read would fail the whole insights answer.
extension DiversificationSubScoreDTO {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        key = try c.decode(String.self, forKey: .key)
        label = try c.decode(String.self, forKey: .label)
        points = try c.decode(Int.self, forKey: .points)
        maxPoints = try c.decode(Int.self, forKey: .maxPoints)
        zone = try c.decode(String.self, forKey: .zone)
        do {
            detail = try c.decodeIfPresent(String.self, forKey: .detail)
        } catch {
            detail = nil
            insightsDecodeLog.warning("portfolio insights: dropped sub-score `detail` — \(String(describing: error), privacy: .public)")
        }
    }
}

/// A watchlist item enriched with real-time price data from the backend.
struct TrackedAssetDTO: nonisolated Codable, Identifiable {
    var id: String { ticker }
    let ticker: String
    let companyName: String
    let price: Double
    let changePercent: Double
    // Optional so an older backend (no key) still decodes cleanly.
    let previousClose: Double?
    let sparklineData: [Double]
    /// Session span of `sparklineData`. Optional so an older backend (no key)
    /// still decodes — `toTrackedAsset()` substitutes the full-width default.
    let sparkFrom: Double?
    let sparkTo: Double?
    /// The day the line draws; nil from a server that predates it, which keeps no line.
    let sparkDay: String?
    let logoUrl: String?
    let sector: String?
    let country: String?
    let marketCap: Double?
    let assetType: String?
    let shares: Double?
    let marketValue: Double?
    /// `pe_known` pattern: `price` / `changePercent` are plain Doubles on the wire, so
    /// these say whether they are measurements or 0.0 placeholders (the backend's own
    /// `price_service` reports an unknown day change as None, and the feed used to fold
    /// it into "+0.00%" in green). `nil` (older backend) reads as known.
    let priceKnown: Bool?
    let changeKnown: Bool?
    /// The pre-market / after-hours print. Optional on the wire and here: an older backend
    /// sends no key, and every row in the regular session sends null.
    let extendedPrice: Double?
    let extendedChangePercent: Double?
    let extendedSession: String?
    /// The sparkline's gray after-hours tail (`extended_sparkline` / `extended_regular_share` /
    /// `extended_span_to`). Optional on the wire: an older backend sends no keys, and every
    /// row in the regular session, every coin and every row without a chip sends [] / null.
    let extendedSparkline: [Double]
    let extendedRegularShare: Double?
    let extendedSpanTo: Double?
    /// The night session's print while it is the newest trade, and its move from `price`. Both
    /// or neither; Optional like the rest. They take the chip over from the after-hours print
    /// in `toTrackedAsset()`.
    let overnightPrice: Double?
    let overnightChangePercent: Double?
    /// When the ticker joined the watchlist, as the backend's UTC-milliseconds ISO string.
    /// Optional: an older backend sends no key, and saved snapshots predate it.
    let addedAt: String?
    /// The delisting label's four keys (`DelistedListing`). All null unless the backend
    /// confirmed a delisting. Optional: an older backend and a saved snapshot send no keys,
    /// which reads as "not delisted" — the live feed replaces the snapshot.
    let listingStatus: String?
    let delistedDate: String?
    let delistedExchange: String?
    let lastTradeDate: String?

    enum CodingKeys: String, CodingKey {
        case ticker
        case companyName = "company_name"
        case price
        case changePercent = "change_percent"
        case priceKnown = "price_known"
        case changeKnown = "change_known"
        case previousClose = "previous_close"
        case sparklineData = "sparkline_data"
        case sparkFrom = "spark_from"
        case sparkTo = "spark_to"
        case sparkDay = "spark_day"
        case logoUrl = "logo_url"
        case sector, country, shares
        case marketCap = "market_cap"
        case assetType = "asset_type"
        case marketValue = "market_value"
        case extendedPrice = "extended_price"
        case extendedChangePercent = "extended_change_percent"
        case extendedSession = "extended_session"
        case extendedSparkline = "extended_sparkline"
        case extendedRegularShare = "extended_regular_share"
        case extendedSpanTo = "extended_span_to"
        case overnightPrice = "overnight_price"
        case overnightChangePercent = "overnight_change_percent"
        case addedAt = "added_at"
        case listingStatus = "listing_status"
        case delistedDate = "delisted_date"
        case delistedExchange = "delisted_exchange"
        case lastTradeDate = "last_trade_date"
    }

    /// Hand-written so ONE malformed row cannot destroy the entire watchlist.
    ///
    /// Synthesized `Codable` is all-or-nothing across an array: a single unusable element makes
    /// `TrackingFeedResponse` throw, `loadTrackingFeed()` returns false, and the user's whole
    /// watchlist AND every alert vanish behind a decode-error string — the exact "you own
    /// nothing" outcome the degradation comment in `TrackingViewModel` argues against, reached
    /// by a different door.
    ///
    /// Not a hypothetical null: `schemas/tracking.py` declares `price: float = 0.0` and a
    /// default-empty `sparkline_data`, so the backend cannot send null for those. What it CAN
    /// send is a non-finite float — `NaN`/`Infinity` serialize to bare tokens that are invalid
    /// JSON, which `JSONDecoder` rejects outright — or a type it did not intend. This codebase
    /// has shipped that class of bug repeatedly on the FMP-derived paths.
    ///
    /// Defaults deliberately mirror the backend's own declared defaults, so the client is not
    /// inventing a second convention for "price unknown".
    nonisolated init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)

        /// Absent, null, or the wrong shape all collapse to nil rather than throwing.
        func lenient<T: Decodable>(_ type: T.Type, _ key: CodingKeys) -> T? {
            (try? c.decodeIfPresent(type, forKey: key)) ?? nil
        }

        // The one genuinely required field: it is this row's identity, and a row we cannot
        // name is not a row we can render or act on. Throwing here drops just this element
        // once the enclosing array decodes leniently.
        ticker = try c.decode(String.self, forKey: .ticker)

        companyName = lenient(String.self, .companyName) ?? ticker
        price = lenient(Double.self, .price).finiteOrNil ?? 0
        changePercent = lenient(Double.self, .changePercent).finiteOrNil ?? 0
        previousClose = lenient(Double.self, .previousClose).finiteOrNil
        sparklineData = (lenient([Double].self, .sparklineData) ?? []).filter(\.isFinite)
        sparkFrom = lenient(Double.self, .sparkFrom).finiteOrNil
        sparkTo = lenient(Double.self, .sparkTo).finiteOrNil
        sparkDay = lenient(String.self, .sparkDay)
        logoUrl = lenient(String.self, .logoUrl)
        sector = lenient(String.self, .sector)
        country = lenient(String.self, .country)
        marketCap = lenient(Double.self, .marketCap).finiteOrNil
        assetType = lenient(String.self, .assetType)
        shares = lenient(Double.self, .shares).finiteOrNil
        marketValue = lenient(Double.self, .marketValue).finiteOrNil
        priceKnown = lenient(Bool.self, .priceKnown)
        changeKnown = lenient(Bool.self, .changeKnown)
        extendedPrice = lenient(Double.self, .extendedPrice).finiteOrNil
        extendedChangePercent = lenient(Double.self, .extendedChangePercent).finiteOrNil
        extendedSession = lenient(String.self, .extendedSession)
        extendedSparkline = (lenient([Double].self, .extendedSparkline) ?? []).filter(\.isFinite)
        extendedRegularShare = lenient(Double.self, .extendedRegularShare).finiteOrNil
        extendedSpanTo = lenient(Double.self, .extendedSpanTo).finiteOrNil
        overnightPrice = lenient(Double.self, .overnightPrice).finiteOrNil
        overnightChangePercent = lenient(Double.self, .overnightChangePercent).finiteOrNil
        addedAt = lenient(String.self, .addedAt)
        listingStatus = lenient(String.self, .listingStatus)
        delistedDate = lenient(String.self, .delistedDate)
        delistedExchange = lenient(String.self, .delistedExchange)
        lastTradeDate = lenient(String.self, .lastTradeDate)
    }

    /// Map to the view-layer model used by AssetsListSection
    func toTrackedAsset() -> TrackedAsset {
        // Both or neither, as the backend sends them: the night print is then the newest trade.
        let showsOvernight: Bool = overnightPrice != nil && overnightChangePercent != nil
        return TrackedAsset(
            ticker: ticker,
            // Display-only: strips legal-entity suffixes so the row shows "Oracle" rather
            // than "Oracle Corpo…". Applied HERE, at the DTO->display-model boundary, exactly
            // as CompanyNameFormatter's header prescribes — the raw legal name stays in the
            // DTO so search and matching still see the original.
            companyName: CompanyNameFormatter.clean(companyName),
            price: price,
            changePercent: changePercent,
            priceKnown: priceKnown ?? true,
            changeKnown: changeKnown ?? true,
            sparklineData: sparklineData,
            // A missing, non-finite or inverted pair falls back to the full
            // width — the pre-span behaviour. Never narrow a row we cannot place.
            sparkFrom: sparkFrom ?? 0,
            sparkTo: sparkTo ?? 1,
            assetType: assetType ?? "stock",
            marketCap: marketCap,
            shares: shares,
            marketValue: marketValue,
            sector: sector,
            country: country,
            backendPreviousClose: previousClose,
            extendedPrice: showsOvernight ? overnightPrice : extendedPrice,
            extendedChangePercent: showsOvernight ? overnightChangePercent : extendedChangePercent,
            // An unknown session string (a newer backend) maps to nil, which hides the chip
            // rather than guessing a glyph.
            extendedSession: showsOvernight
                ? .overnight : extendedSession.flatMap(ExtendedSession.init(rawValue:)),
            addedAt: HoldingsSort.parseAddedAt(addedAt),
            extendedSparkline: extendedSparkline,
            extendedRegularShare: extendedRegularShare,
            extendedSpanTo: extendedSpanTo,
            delisting: DelistedListing.from(status: listingStatus, delistedDate: delistedDate,
                                            exchange: delistedExchange, lastTradeDate: lastTradeDate),
            sparkDay: sparkDay
        )
    }
}

/// An alert or event from the backend. The `type` discriminator selects
/// which subset of the optional fields is populated.
struct AlertDTO: nonisolated Codable, Identifiable {
    var id: String { "\(type)_\(action ?? "")_\(ticker ?? "")_\(description.hashValue)" }
    let type: String
    let title: String
    let description: String

    // earnings / market
    let ticker: String?
    let companyName: String?
    let day: Int?
    let month: String?
    let reportTime: String?
    let epsEstimate: Double?
    let revenueEstimate: Double?

    // live earnings results (all optional; absent on every non-earnings row)
    let earningsStatus: String?
    let reportDate: String?
    let epsActual: Double?
    let revenueActual: Double?
    let epsSurprisePct: Double?
    let revenueSurprisePct: Double?
    let epsBasis: String?
    let resultsPreliminary: Bool?
    let resultsCheckedAt: String?
    let epsChecking: Bool?
    let revenueChecking: Bool?
    let earningsLiveLabel: Bool?

    // shared rollup
    let action: String?
    let totalAmount: String?
    let timeWindowLabel: String?

    // rollup item lists
    let whaleTradeItems: [WhaleTradeItemDTO]?
    let analystRatingItems: [AnalystRatingItemDTO]?
    let insiderTransactionItems: [InsiderTransactionItemDTO]?

    enum CodingKeys: String, CodingKey {
        case type, title, description, ticker
        case companyName = "company_name"
        case day, month
        case reportTime = "report_time"
        case epsEstimate = "eps_estimate"
        case revenueEstimate = "revenue_estimate"
        case earningsStatus = "earnings_status"
        case reportDate = "report_date"
        case epsActual = "eps_actual"
        case revenueActual = "revenue_actual"
        case epsSurprisePct = "eps_surprise_pct"
        case revenueSurprisePct = "revenue_surprise_pct"
        case epsBasis = "eps_basis"
        case resultsPreliminary = "results_preliminary"
        case resultsCheckedAt = "results_checked_at"
        case epsChecking = "eps_checking"
        case revenueChecking = "revenue_checking"
        case earningsLiveLabel = "earnings_live_label"
        case action
        case totalAmount = "total_amount"
        case timeWindowLabel = "time_window_label"
        case whaleTradeItems = "whale_trade_items"
        case analystRatingItems = "analyst_rating_items"
        case insiderTransactionItems = "insider_transaction_items"
    }

    func toAppAlert() -> AppAlert {
        switch type {
        case "earnings":
            let mappedTime: AppAlert.EarningsReportTime?
            switch reportTime {
            case "before_open": mappedTime = .beforeOpen
            case "after_close": mappedTime = .afterClose
            default:            mappedTime = nil
            }

            let consensus = AppAlert.EarningsData.consensusText(epsEstimate: epsEstimate,
                                                                revenueEstimate: revenueEstimate)

            return .earnings(AppAlert.EarningsData(
                ticker: ticker ?? "",
                companyName: companyName ?? "",
                reportTime: mappedTime,
                consensus: consensus,
                day: day ?? 0,
                month: month ?? "",
                status: EarningsLiveStatus(wire: earningsStatus),
                reportDate: reportDate,
                epsEstimate: epsEstimate,
                revenueEstimate: revenueEstimate,
                epsActual: epsActual,
                revenueActual: revenueActual,
                epsSurprisePct: epsSurprisePct,
                revenueSurprisePct: revenueSurprisePct,
                epsIsGAAP: epsBasis == "gaap",
                isPreliminary: resultsPreliminary ?? false,
                checkedAt: EarningsLiveDates.parse(resultsCheckedAt),
                epsChecking: epsChecking ?? false,
                revenueChecking: revenueChecking ?? false,
                liveLabel: earningsLiveLabel ?? false
            ))
        case "whale_trade":
            let items = (whaleTradeItems ?? []).map { $0.toItem() }
            return .whaleTrade(AppAlert.WhaleTradeAlertData(
                action: (action?.lowercased() == "sold") ? .sold : .bought,
                totalAmount: totalAmount ?? "",
                timeWindowLabel: timeWindowLabel ?? "this week",
                items: items
            ))
        case "analyst_rating":
            let items = (analystRatingItems ?? []).map { $0.toItem() }
            return .analystRating(AppAlert.AnalystRatingAlertData(
                timeWindowLabel: timeWindowLabel ?? "this week",
                items: items
            ))
        case "insider_transaction":
            let items = (insiderTransactionItems ?? []).map { $0.toItem() }
            return .insiderTransaction(AppAlert.InsiderTransactionAlertData(
                action: (action?.lowercased() == "sold") ? .sold : .bought,
                totalAmount: totalAmount ?? "",
                timeWindowLabel: timeWindowLabel ?? "this week",
                items: items
            ))
        default:
            return .market(AppAlert.MarketData(
                eventName: title,
                description: description,
                day: day ?? 0,
                month: month ?? ""
            ))
        }
    }
}

// MARK: - Alert Item DTOs

struct WhaleTradeItemDTO: nonisolated Codable {
    let ticker: String
    let companyName: String
    let whaleCount: Int
    let amount: String
    let rawAmount: Double?
    let rawAmountLow: Double?
    let rawAmountHigh: Double?
    let isCongress: Bool?
    let leadWhaleId: String?
    let leadWhaleName: String?
    let leadWhaleAvatarName: String?
    let leadWhaleFirm: String?

    enum CodingKeys: String, CodingKey {
        case ticker
        case companyName = "company_name"
        case whaleCount = "whale_count"
        case amount
        case rawAmount = "raw_amount"
        case rawAmountLow = "raw_amount_low"
        case rawAmountHigh = "raw_amount_high"
        case isCongress = "is_congress"
        case leadWhaleId = "lead_whale_id"
        case leadWhaleName = "lead_whale_name"
        case leadWhaleAvatarName = "lead_whale_avatar_name"
        case leadWhaleFirm = "lead_whale_firm"
    }

    func toItem() -> AppAlert.WhaleTradeItem {
        AppAlert.WhaleTradeItem(
            ticker: ticker,
            companyName: companyName,
            whaleCount: whaleCount,
            amount: amount,
            rawAmount: rawAmount,
            rawAmountLow: rawAmountLow,
            rawAmountHigh: rawAmountHigh,
            isCongress: isCongress ?? false,
            leadWhaleId: leadWhaleId,
            leadWhaleName: leadWhaleName,
            leadWhaleAvatarName: leadWhaleAvatarName,
            leadWhaleFirm: leadWhaleFirm
        )
    }
}

struct AnalystRatingItemDTO: nonisolated Codable {
    let ticker: String
    let firmName: String
    let ratingAction: String
    let newRating: String
    let previousRating: String?
    let priceTarget: Double?
    let previousPriceTarget: Double?
    let day: Int?
    let month: String?

    enum CodingKeys: String, CodingKey {
        case ticker
        case firmName = "firm_name"
        case ratingAction = "rating_action"
        case newRating = "new_rating"
        case previousRating = "previous_rating"
        case priceTarget = "price_target"
        case previousPriceTarget = "previous_price_target"
        case day, month
    }

    func toItem() -> AppAlert.AnalystRatingItem {
        AppAlert.AnalystRatingItem(
            ticker: ticker,
            firmName: firmName,
            action: AnalystRatingAction(rawValue: ratingAction.lowercased()) ?? .maintain,
            newRating: newRating,
            previousRating: previousRating,
            priceTarget: priceTarget,
            previousPriceTarget: previousPriceTarget,
            day: day ?? 0,
            month: month ?? ""
        )
    }
}

struct InsiderTransactionItemDTO: nonisolated Codable {
    let ticker: String
    let insiderName: String
    let insiderTitle: String
    let amount: String
    let rawAmount: Double?
    let day: Int?
    let month: String?

    enum CodingKeys: String, CodingKey {
        case ticker
        case insiderName = "insider_name"
        case insiderTitle = "insider_title"
        case amount
        case rawAmount = "raw_amount"
        case day, month
    }

    func toItem() -> AppAlert.InsiderTransactionItem {
        AppAlert.InsiderTransactionItem(
            ticker: ticker,
            insiderName: insiderName,
            insiderTitle: insiderTitle,
            amount: amount,
            rawAmount: rawAmount,
            day: day ?? 0,
            month: month ?? ""
        )
    }
}

// MARK: - Whale Category
enum WhaleCategory: String, CaseIterable {
    case investors = "Investors"
    case institutions = "Institutions"
    case politicians = "Politicians"

    /// Maps lowercase backend category strings to the enum
    static func fromBackend(_ value: String) -> WhaleCategory {
        switch value.lowercased() {
        case "investors": return .investors
        case "institutions": return .institutions
        case "politicians": return .politicians
        default: return .investors
        }
    }

    /// Returns lowercase category string for API queries
    var backendValue: String {
        switch self {
        case .investors: return "investors"
        case .institutions: return "institutions"
        case .politicians: return "politicians"
        }
    }
}

// MARK: - Whale Action
enum WhaleAction: String {
    case bought = "BOUGHT"
    case sold = "SOLD"

    var color: Color {
        switch self {
        case .bought: return AppColors.bullish
        case .sold: return AppColors.bearish
        }
    }
}

// MARK: - Whale Activity
struct WhaleActivity: Identifiable {
    let id = UUID()
    let entityName: String
    let entityAvatarName: String
    let action: WhaleAction
    let ticker: String
    let amount: String
    let source: String
    let date: Date

    var timeAgo: String {
        let formatter = RelativeDateTimeFormatter()
        formatter.unitsStyle = .abbreviated
        return formatter.localizedString(for: date, relativeTo: Date())
    }
}

// MARK: - Trending Whale
struct TrendingWhale: Identifiable {
    let id: String
    let name: String
    let category: WhaleCategory
    let avatarName: String
    let followersCount: Int
    let isFollowing: Bool
    let title: String
    let description: String
    let recentTradeCount: Int
    /// Firm a person-fronted whale runs ("Bridgewater Associates" for Ray
    /// Dalio) — always displayed with the name. nil for institutions/politicians.
    let firmName: String?
    /// This caller's plan does not allow TRACKING this whale. The row renders in full
    /// either way — only the Follow button becomes a paywall. Never true for a whale the
    /// user already follows, so unfollowing is always available.
    let isLocked: Bool
    /// The user follows this whale, but their plan doesn't surface it — the activity feed
    /// serves only the covered subset. Follows are truncated on read, never deleted, so a
    /// downgraded account keeps rows it can't see. Distinct from `isLocked`, which is about
    /// whether a NEW follow is allowed.
    let isFollowingInactive: Bool
    /// Whether this filer is still producing data (server-classified). `""` = nothing to
    /// say. Distinct from `isFollowingInactive`, which is about the caller's PLAN, not
    /// about the whale — a Max subscriber can still be following a fund that stopped
    /// filing, and those two facts want different words.
    let activityStatus: String
    /// The sentence the chip renders, owned by the server so the client never has to
    /// turn a status enum into copy.
    let activityLabel: String

    /// True when this whale is no longer filing on cadence and has something to say
    /// about it.
    var hasActivityNotice: Bool {
        !activityStatus.isEmpty && !activityLabel.isEmpty
    }

    /// Caution for a filer that stopped, muted for one that is only quiet or late. Both are
    /// TEXT-role tokens, as the chip needs.
    var activityNoticeColor: Color {
        activityStatus == "dormant" || activityStatus == "inactive"
            ? AppColors.caution
            : AppColors.textMuted
    }

    /// The ROSTER CHIP's text: one short word derived from the status, never the server's
    /// sentence.
    ///
    /// `activityLabel` is a sentence ("No trades disclosed since Nov 2025", and for a
    /// curated filer a whole paragraph). In a capsule beside the follower count there is
    /// room for neither: it truncated to "No trades disclose…" — dropping the date, the
    /// only informative half — and before that wrapped the capsule into a circle. A roster
    /// card only needs to say THAT something is off; the profile says what, verbatim, in
    /// `WhaleActivityNotice`.
    var activityChipLabel: String {
        switch activityStatus {
        case "dormant":  return "Dormant"
        case "inactive": return "Inactive"
        case "late":     return "Late filing"
        case "quiet":    return "Quiet"
        case "none":     return "No trades yet"
        // Any status this build does not know about. `hasActivityNotice` already gated on
        // the server having something to say, so falling back to a neutral word keeps a
        // future status visible instead of silently dropping the disclosure.
        default:         return "Inactive"
        }
    }

    init(id: String = UUID().uuidString, name: String, category: WhaleCategory, avatarName: String, followersCount: Int, isFollowing: Bool, title: String = "", description: String = "", recentTradeCount: Int = 0, firmName: String? = nil, isLocked: Bool = false, isFollowingInactive: Bool = false, activityStatus: String = "", activityLabel: String = "") {
        self.id = id
        self.name = name
        self.category = category
        self.avatarName = avatarName
        self.followersCount = followersCount
        self.isFollowing = isFollowing
        self.title = title
        self.description = description
        self.recentTradeCount = recentTradeCount
        self.firmName = firmName
        self.isLocked = isLocked
        self.isFollowingInactive = isFollowingInactive
        self.activityStatus = activityStatus
        self.activityLabel = activityLabel
    }

    /// Returns a copy with `isFollowing` flipped, threading EVERY other field
    /// through so nothing silently drops (id → breaks profile nav, firmName →
    /// vanishes from the row). Centralizes the field-by-field rebuild that was
    /// hand-copied across the follow-state call sites.
    func withFollowing(_ following: Bool) -> TrendingWhale {
        TrendingWhale(
            id: id,
            name: name,
            category: category,
            avatarName: avatarName,
            followersCount: followersCount,
            isFollowing: following,
            title: title,
            description: description,
            recentTradeCount: recentTradeCount,
            firmName: firmName,
            // Following it clears the lock by definition — the server never locks a whale
            // you already track, so unfollowing stays available.
            isLocked: following ? false : isLocked,
            // UNfollowing always clears it (you no longer follow it at all). Following is
            // the optimistic case: whether the new follow lands inside the plan's allowance
            // is the server's call, so keep the current value until the next list refresh
            // rather than guessing here.
            isFollowingInactive: following ? isFollowingInactive : false,
            // Activity is a property of the WHALE, not of the caller's follow state, so
            // it passes through untouched. Omitting it here would make a dormant fund
            // look active the moment you followed it — this rebuild is hand-written, so
            // every field has to be threaded or it silently defaults away.
            activityStatus: activityStatus,
            activityLabel: activityLabel
        )
    }

    var formattedFollowers: String {
        // Singular matters: the roster shipped reading "1 followers" on every row a
        // single user tracked. And the thousands branch used INTEGER division, so 1,999
        // rendered "1K followers" — a 50% under-count presented as a fact.
        if followersCount >= 1_000 {
            let thousands = Double(followersCount) / 1_000
            let text = thousands >= 10
                ? String(format: "%.0fK", thousands)
                : String(format: "%.1fK", thousands)
            return "\(text) followers"
        }
        return followersCount == 1 ? "1 follower" : "\(followersCount) followers"
    }

    var formattedTradeCount: String {
        if recentTradeCount == 1 {
            return "1 trade"
        }
        return "\(recentTradeCount) trades"
    }
}

/// What the Whales tab draws in the Recent Trades slot when there is no timeline.
enum RecentTradesPlaceholder: Equatable {
    case failed(message: String)
    case noneDisclosed
}

// MARK: - Whale Trade Group Activity (for Recent Trades timeline)
struct WhaleTradeGroupActivity: Identifiable {
    let id: String          // trade group id — matches GET /whales/{whale}/trade-groups/{id}
    let whaleId: String     // owner of the trade group
    let entityName: String
    let entityAvatarName: String
    /// Firm shown with a person-fronted entity name (nil for institutions/politicians).
    let entityFirmName: String?
    let category: WhaleCategory?
    let action: WhaleAction
    let tradeCount: Int
    let totalAmount: String
    let summary: String?
    let date: Date

    init(id: String = UUID().uuidString, whaleId: String = "", entityName: String, entityAvatarName: String, entityFirmName: String? = nil, category: WhaleCategory? = nil, action: WhaleAction, tradeCount: Int, totalAmount: String, summary: String?, date: Date) {
        self.id = id
        self.whaleId = whaleId
        self.entityName = entityName
        self.entityAvatarName = entityAvatarName
        self.entityFirmName = entityFirmName
        self.category = category
        self.action = action
        self.tradeCount = tradeCount
        self.totalAmount = totalAmount
        self.summary = summary
        self.date = date
    }

    var formattedDate: String {
        // `.distantPast` is DateParser's "unparseable" sentinel. Formatting it printed
        // "Jan 01, 0001" as a timeline section header; the trade-group model already
        // guards this and the activity model did not.
        guard date.timeIntervalSince1970 > 946_684_800 else {  // 2000-01-01
            return "Date unavailable"
        }

        // 13F filers: `date` is the QUARTER END the filing reports, never the day it was
        // filed, so "5 days ago" read as a trade last week. Named by quarter instead
        // ("Q2 2026 13F", `ThirteenFQuarter`), which also buckets one quarter's filings
        // under one timeline header.
        if category == .investors || category == .institutions {
            return ThirteenFQuarter.label(for: date)
        }

        // Congressional rows are dated by DISCLOSURE, not by when the trade happened —
        // the STOCK Act lag is 30-45 days. Saying "Today" over a filing about a trade
        // from six weeks ago states something false, so politicians get an explicit,
        // absolute "Disclosed …" label instead of any relative wording.
        //
        // Fixed calendar and locale: under a Buddhist or Japanese calendar "yyyy" prints
        // another year, and the quarter label above is Gregorian on every phone.
        let formatter = DateFormatter()
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX")
        if category == .politicians {
            formatter.dateFormat = "MMM d, yyyy"
            return "Disclosed \(formatter.string(from: date))"
        }

        // No category: the whale's row was missing from the feed's join, so nothing says
        // whether this is a 13F or a disclosure — a plain date, claiming neither recency
        // nor a filing.
        formatter.dateFormat = "MMM dd, yyyy"
        return formatter.string(from: date)
    }

    /// The backend already emits a SIGNED string (`_format_amount` →
    /// "+$4.34B" / "-$2.1M"), so we render it verbatim. Re-adding a sign here
    /// produced "++$4.34B" for buys and "- -$2.1M" for sells.
    var formattedAmount: String {
        totalAmount
    }

    /// Buys and sells that cancel out. The backend still has to send an action ("BOUGHT") and
    /// an unsigned "$0"; a green BOUGHT over it claims a direction the filing does not have.
    /// One trade is never balanced: a zero there is an amount that was not disclosed.
    var isBalanced: Bool {
        tradeCount > 1 && totalAmount.trimmingCharacters(in: .whitespaces) == "$0"
    }

    var formattedTradeCount: String {
        if tradeCount == 1 {
            return "1 trade"
        }
        return "\(tradeCount) trades"
    }
}

// MARK: - Grouped Whale Trades (for timeline sections)
struct GroupedWhaleTrades: Identifiable {
    let id = UUID()
    let sectionTitle: String
    let activities: [WhaleTradeGroupActivity]
}

// MARK: - Sample Data
extension TrackedAsset {
    static let sampleData: [TrackedAsset] = [
        TrackedAsset(
            ticker: "AAPL",
            companyName: "Apple Inc.",
            price: 178.42,
            changePercent: 2.34,
            sparklineData: [165, 168, 170, 172, 175, 173, 176, 178],
            assetType: "stock",
            marketCap: 2_750_000_000_000,
            shares: 100,
            marketValue: 17_842,
            sector: "Technology",
            country: "US",
            backendPreviousClose: nil
        ),
        TrackedAsset(
            ticker: "NVDA",
            companyName: "NVIDIA Corp.",
            price: 495.22,
            changePercent: 5.67,
            sparklineData: [450, 460, 470, 465, 480, 490, 495],
            assetType: "stock",
            marketCap: 1_220_000_000_000,
            shares: 50,
            marketValue: 24_761,
            sector: "Technology",
            country: "US",
            backendPreviousClose: nil
        ),
        TrackedAsset(
            ticker: "MSFT",
            companyName: "Microsoft Corp.",
            price: 378.91,
            changePercent: -1.23,
            sparklineData: [390, 388, 385, 382, 380, 378, 379],
            assetType: "stock",
            marketCap: 2_810_000_000_000,
            shares: 50,
            marketValue: 18_945.50,
            sector: "Technology",
            country: "US",
            backendPreviousClose: nil
        ),
        TrackedAsset(
            ticker: "GOOGL",
            companyName: "Alphabet Inc.",
            price: 139.67,
            changePercent: 1.89,
            sparklineData: [135, 136, 137, 138, 137, 139, 140],
            assetType: "stock",
            marketCap: 1_750_000_000_000,
            shares: 100,
            marketValue: 13_967,
            sector: "Communication Services",
            country: "US",
            backendPreviousClose: nil
        )
    ]
}

extension AppAlert {
    static let sampleData: [AppAlert] = [
        .earnings(EarningsData(
            ticker: "NVDA",
            companyName: "NVIDIA Corp.",
            reportTime: .afterClose,
            consensus: "EPS Est: $1.00 · Rev Est: $20.0B",
            day: 22,
            month: "FEB"
        )),
        .market(MarketData(
            eventName: "Fed Interest Rate Decision",
            description: "Fed interest rate decision. FOMC meeting announcement",
            day: 24,
            month: "FEB"
        )),
        .whaleTrade(WhaleTradeAlertData(
            action: .bought,
            totalAmount: "$2.52B",
            timeWindowLabel: "this week",
            items: [
                WhaleTradeItem(
                    ticker: "AAPL",
                    companyName: "Apple Inc.",
                    whaleCount: 5,
                    amount: "$2.4B",
                    rawAmount: 2_400_000_000,
                    leadWhaleId: nil,
                    leadWhaleName: "Warren Buffett",
                    leadWhaleAvatarName: "avatar_buffett"
                ),
                WhaleTradeItem(
                    ticker: "CRM",
                    companyName: "Salesforce Inc.",
                    whaleCount: 2,
                    amount: "$120M",
                    rawAmount: 120_000_000,
                    leadWhaleId: nil,
                    leadWhaleName: "Ro Khanna",
                    leadWhaleAvatarName: nil
                )
            ]
        )),
        .whaleTrade(WhaleTradeAlertData(
            action: .sold,
            totalAmount: "$689M",
            timeWindowLabel: "this week",
            items: [
                WhaleTradeItem(
                    ticker: "GOOGL",
                    companyName: "Alphabet Inc.",
                    whaleCount: 3,
                    amount: "$688.4M",
                    rawAmount: 688_400_000,
                    leadWhaleId: nil,
                    leadWhaleName: "Tommy Tuberville",
                    leadWhaleAvatarName: nil
                ),
                WhaleTradeItem(
                    ticker: "AAPL",
                    companyName: "Apple Inc.",
                    whaleCount: 2,
                    amount: "$669K",
                    rawAmount: 669_000,
                    leadWhaleId: nil,
                    leadWhaleName: "Tommy Tuberville",
                    leadWhaleAvatarName: nil
                )
            ]
        )),
        .analystRating(AnalystRatingAlertData(
            timeWindowLabel: "this week",
            items: [
                AnalystRatingItem(
                    ticker: "GOOGL",
                    firmName: "Morgan Stanley",
                    action: .upgrade,
                    newRating: "Overweight",
                    previousRating: "Equal-Weight",
                    priceTarget: 210.0,
                    previousPriceTarget: 185.0,
                    day: 18,
                    month: "FEB"
                ),
                AnalystRatingItem(
                    ticker: "CRM",
                    firmName: "BTIG",
                    action: .upgrade,
                    newRating: "Buy",
                    previousRating: "Neutral",
                    priceTarget: nil,
                    previousPriceTarget: nil,
                    day: 17,
                    month: "FEB"
                )
            ]
        )),
        .insiderTransaction(InsiderTransactionAlertData(
            action: .bought,
            totalAmount: "$5.2M",
            timeWindowLabel: "this week",
            items: [
                InsiderTransactionItem(
                    ticker: "NVDA",
                    insiderName: "Colette Kress",
                    insiderTitle: "CFO",
                    amount: "$5.2M",
                    rawAmount: 5_200_000,
                    day: 16,
                    month: "FEB"
                )
            ]
        ))
    ]
}

extension DiversificationScore {
    /// The offline v2 estimate over the sample holdings. The fund row (VTI) is left out: the
    /// estimate is withheld for any book holding a fund (look-through needs the server).
    static let sampleData: DiversificationScore = {
        let directOnly: [PortfolioHolding] = PortfolioHolding.sampleData.filter { $0.assetType != .etf }
        if let calculated = DiversificationCalculator.calculate(holdings: directOnly) {
            return calculated
        }
        // Fallback (should never reach here with valid sample data)
        return DiversificationScore(
            score: 0,
            zone: "red",
            effectiveHoldings: 0,
            message: "Add assets to see your diversification score",
            sectorCount: 0
        )
    }()

    /// A server-shaped v2 answer for previews: reason lines, statuses and concentration.
    /// The figures are `portfolio_breadth` over NVDA 31 / MSFT 22 / AAPL 19 / JNJ 10 /
    /// BTCUSD 7 / XOM 6 / UNH 5 (Technology, Healthcare, Crypto, Energy).
    static let sampleServerAnswer = DiversificationScore(
        score: 45,
        zone: "yellow",
        effectiveHoldings: 5.0,
        message: "Somewhat concentrated",
        sectorCount: 4,
        subScores: [
            DiversificationSubScore(key: "position", label: "Holdings Spread", points: 32, maxPoints: 60,
                                    zone: "yellow", detail: "Largest: NVDA 31% · weighted like 5 equal-size holdings"),
            DiversificationSubScore(key: "sector", label: "Sector Spread", points: 13, maxPoints: 40,
                                    zone: "red", detail: "Technology holds 72% of value · 4 groups"),
        ],
        sectorAllocations: [
            SectorAllocation(name: "Technology", percentage: 72),
            SectorAllocation(name: "Healthcare", percentage: 15),
            SectorAllocation(name: "Crypto", percentage: 7),
            SectorAllocation(name: "Energy", percentage: 6),
        ],
        marketcapAllocations: [
            SectorAllocation(name: "Mega Cap", percentage: 87),
            SectorAllocation(name: "Crypto", percentage: 7),
            SectorAllocation(name: "Large Cap", percentage: 6),
        ],
        holdingsCount: 7,
        computedAt: Date(),
        holdingStatuses: [
            PortfolioHoldingStatus(ticker: "NVDA", status: .scored, weight: 31, sector: "Technology", size: "Mega Cap"),
            PortfolioHoldingStatus(ticker: "SMCI", status: .unpriced, weight: nil, sector: nil, size: nil),
            PortfolioHoldingStatus(ticker: "AMD", status: .notEntered, weight: nil, sector: nil, size: nil),
        ],
        concentration: PortfolioConcentration(
            largestTicker: "NVDA", largestPct: 31, top3Pct: 72, top5Pct: 89,
            topSector: "Technology", topSectorPct: 72,
            topSectorIndustries: [
                NamedShare(name: "Semiconductors", percentage: 43),
                NamedShare(name: "Software", percentage: 31),
                NamedShare(name: "Hardware", percentage: 26),
            ]
        ),
        scoringVersion: 2,
        askCayAI: true
    )

    /// One sector holds almost everything (AAPL 40 / MSFT 35 / NVDA 24.7 / DOGEUSD 0.3, the
    /// v2 offline estimate): the card lists ranked bars instead of a donut.
    static let sampleLopsided = DiversificationScore(
        score: 21,
        zone: "red",
        effectiveHoldings: 2.9,
        message: "Highly concentrated",
        sectorCount: 2,
        subScores: [
            DiversificationSubScore(key: "position", label: "Holdings Spread", points: 21, maxPoints: 60,
                                    zone: "red", detail: "Largest: AAPL 40% · weighted like 2.9 equal-size holdings"),
            DiversificationSubScore(key: "sector", label: "Sector Spread", points: 0, maxPoints: 40,
                                    zone: "red", detail: "Technology holds >99% of value · 2 groups"),
        ],
        sectorAllocations: [
            SectorAllocation(name: "Technology", percentage: 99.7),
            SectorAllocation(name: "Crypto", percentage: 0.3),
        ],
        marketcapAllocations: [
            SectorAllocation(name: "Mega Cap", percentage: 99.7),
            SectorAllocation(name: "Crypto", percentage: 0.3),
        ],
        holdingsCount: 4,
        isOfflineEstimate: true,
        scoringVersion: 2
    )

    /// A v2 answer with ETF look-through (VOO 60 / BND 20 / AAPL 20), the figures the server
    /// returns for that book: VOO split by sector and looked through, BND shown whole as
    /// "Bonds" (not counted in Sector Spread), AAPL also held inside VOO.
    static let sampleLookThrough: DiversificationScore = {
        let voo = LookThroughFund(
            symbol: "VOO", weight: 60, sectorsStatus: .split, holdingsStatus: .lookedThrough,
            bucket: nil, reason: nil, sectorCoverage: 100, holdingsListed: 2,
            holdingsListedPct: 13, asOf: "2026-12-05"
        )
        let bnd = LookThroughFund(
            symbol: "BND", weight: 20, sectorsStatus: .whole, holdingsStatus: .whole,
            bucket: "Bonds", reason: .nonEquity, sectorCoverage: nil, holdingsListed: nil,
            holdingsListedPct: nil, asOf: nil
        )
        let aapl = LookThroughOverlap(
            ticker: "AAPL", directPct: 20, viaFundsPct: 4.8, totalPct: 24.8, lowerBound: true,
            funds: [NamedShare(name: "VOO", percentage: 4.8)]
        )
        let lookThrough = PortfolioLookThrough(
            status: .complete, basis: "top_holdings", sectorsSplit: true,
            holdingsLookedThrough: true, funds: [voo, bnd],
            sectorViaFunds: [
                NamedShare(name: "Technology", percentage: 24),
                NamedShare(name: "Energy", percentage: 18),
                NamedShare(name: "Healthcare", percentage: 18),
            ],
            overlap: [aapl], directEffectiveHoldings: 2.3
        )
        let subScores: [DiversificationSubScore] = [
            DiversificationSubScore(
                key: "position", label: "Holdings Spread", points: 20, maxPoints: 60, zone: "red",
                detail: "Largest: VOO 60% · weighted like 2.7 equal-size holdings, counting fund holdings"
            ),
            DiversificationSubScore(
                key: "sector", label: "Sector Spread", points: 20, maxPoints: 40, zone: "yellow",
                detail: "Technology holds 44% of value · 3 sectors · Bonds 20% not counted"
            ),
        ]
        return DiversificationScore(
            score: 40,
            zone: "yellow",
            effectiveHoldings: 2.7,
            message: "Somewhat concentrated",
            sectorCount: 3,
            subScores: subScores,
            sectorAllocations: [
                SectorAllocation(name: "Technology", percentage: 44),
                SectorAllocation(name: "Bonds", percentage: 20),
                SectorAllocation(name: "Energy", percentage: 18),
                SectorAllocation(name: "Healthcare", percentage: 18),
            ],
            marketcapAllocations: [
                SectorAllocation(name: "Funds", percentage: 80),
                SectorAllocation(name: "Mega Cap", percentage: 20),
            ],
            holdingsCount: 3,
            computedAt: Date(),
            scoringVersion: 2,
            lookThrough: lookThrough,
            askCayAI: true
        )
    }()
}

extension WhaleActivity {
    static let sampleData: [WhaleActivity] = [
        WhaleActivity(
            entityName: "Warren Buffett",
            entityAvatarName: "avatar_buffett",
            action: .bought,
            ticker: "AAPL",
            amount: "$2.4B",
            source: "13F Filing",
            date: Calendar.current.date(byAdding: .day, value: -1, to: Date())!
        ),
        WhaleActivity(
            entityName: "Nancy Pelosi",
            entityAvatarName: "avatar_pelosi",
            action: .sold,
            ticker: "NVDA",
            amount: "$1.5M",
            source: "Congressional Disclosure",
            date: Calendar.current.date(byAdding: .day, value: -2, to: Date())!
        )
    ]
}

extension TrendingWhale {
    // Whales the user is following (shown in FollowedWhalesRow)
    static let trackedWhalesData: [TrendingWhale] = [
        TrendingWhale(
            name: "Warren Buffett",
            category: .investors,
            avatarName: "avatar_buffett",
            followersCount: 125000,
            isFollowing: true,
            recentTradeCount: 3
        ),
        TrendingWhale(
            name: "Nancy Pelosi",
            category: .politicians,
            avatarName: "avatar_pelosi",
            followersCount: 156000,
            isFollowing: true,
            recentTradeCount: 8
        ),
        TrendingWhale(
            name: "Bill Ackman",
            category: .investors,
            avatarName: "avatar_ackman",
            followersCount: 76000,
            isFollowing: true,
            recentTradeCount: 4,
            firmName: "Pershing Square Capital"
        ),
        TrendingWhale(
            name: "Michael Burry",
            category: .investors,
            avatarName: "avatar_burry",
            followersCount: 98000,
            isFollowing: true,
            recentTradeCount: 1,
            firmName: "Scion Asset Management"
        )
    ]

    // Top popular whales for main screen (mixed categories)
    static let topPopularWhalesData: [TrendingWhale] = [
        TrendingWhale(
            name: "Ray Dalio",
            category: .investors,
            avatarName: "avatar_dalio",
            followersCount: 112000,
            isFollowing: false,
            title: "Bridgewater Associates Founder",
            firmName: "Bridgewater Associates"
        ),
        TrendingWhale(
            name: "George Soros",
            category: .investors,
            avatarName: "avatar_soros",
            followersCount: 95000,
            isFollowing: false,
            title: "Soros Fund Management Founder",
            firmName: "Soros Fund Management"
        ),
        TrendingWhale(
            name: "Cathie Wood",
            category: .investors,
            avatarName: "avatar_wood",
            followersCount: 89000,
            isFollowing: false,
            title: "ARK Invest CEO",
            firmName: "ARK Invest"
        ),
        TrendingWhale(
            name: "Tommy Tuberville",
            category: .politicians,
            avatarName: "avatar_tuberville",
            followersCount: 67000,
            isFollowing: false,
            title: "U.S. Senator"
        )
    ]

    // Hero whales for the carousel
    static let heroWhalesData: [TrendingWhale] = [
        TrendingWhale(
            name: "Warren Buffett",
            category: .investors,
            avatarName: "avatar_buffett",
            followersCount: 125000,
            isFollowing: false,
            title: "Berkshire Hathaway Chairman",
            description: "The Oracle of Omaha. Value investing legend with 50+ years of market-beating returns.",
            firmName: "Berkshire Hathaway"
        ),
        TrendingWhale(
            name: "Cathie Wood",
            category: .investors,
            avatarName: "avatar_wood",
            followersCount: 89000,
            isFollowing: false,
            title: "ARK Invest CEO",
            description: "Disruptive innovation champion. Leading the charge in AI, genomics, and blockchain investing.",
            firmName: "ARK Invest"
        ),
        TrendingWhale(
            name: "Ray Dalio",
            category: .investors,
            avatarName: "avatar_dalio",
            followersCount: 112000,
            isFollowing: false,
            title: "Bridgewater Associates Founder",
            description: "Macro investing pioneer. Built the world's largest hedge fund with radical transparency.",
            firmName: "Bridgewater Associates"
        ),
        TrendingWhale(
            name: "Michael Burry",
            category: .investors,
            avatarName: "avatar_burry",
            followersCount: 98000,
            isFollowing: false,
            title: "Scion Asset Management",
            description: "The Big Short. Legendary contrarian known for calling the 2008 housing crisis.",
            firmName: "Scion Asset Management"
        )
    ]

    // MARK: - All Whales by Category (for AllWhalesView)

    // 10 Investors — person-fronted, firm always alongside (post-merge shape:
    // one whale per 13F filer; the person is the profile, firmName the firm).
    static let allInvestorsData: [TrendingWhale] = [
        TrendingWhale(name: "Warren Buffett", category: .investors, avatarName: "avatar_buffett", followersCount: 125000, isFollowing: false, title: "Berkshire Hathaway Chairman", firmName: "Berkshire Hathaway"),
        TrendingWhale(name: "Michael Burry", category: .investors, avatarName: "avatar_burry", followersCount: 98000, isFollowing: false, title: "Scion Asset Management", firmName: "Scion Asset Management"),
        TrendingWhale(name: "George Soros", category: .investors, avatarName: "avatar_soros", followersCount: 95000, isFollowing: false, title: "Soros Fund Management Founder", firmName: "Soros Fund Management"),
        TrendingWhale(name: "Ray Dalio", category: .investors, avatarName: "avatar_dalio", followersCount: 112000, isFollowing: false, title: "Bridgewater Associates Founder", firmName: "Bridgewater Associates"),
        TrendingWhale(name: "Cathie Wood", category: .investors, avatarName: "avatar_wood", followersCount: 89000, isFollowing: false, title: "ARK Invest CEO", firmName: "ARK Invest"),
        TrendingWhale(name: "Bill Ackman", category: .investors, avatarName: "avatar_ackman", followersCount: 76000, isFollowing: false, title: "Pershing Square Capital", firmName: "Pershing Square Capital"),
        TrendingWhale(name: "Carl Icahn", category: .investors, avatarName: "avatar_icahn", followersCount: 87000, isFollowing: false, title: "Icahn Enterprises", firmName: "Icahn Enterprises"),
        TrendingWhale(name: "Stanley Druckenmiller", category: .investors, avatarName: "avatar_druckenmiller", followersCount: 83000, isFollowing: false, title: "Duquesne Family Office", firmName: "Duquesne Family Office"),
        TrendingWhale(name: "Howard Marks", category: .investors, avatarName: "avatar_marks", followersCount: 68000, isFollowing: false, title: "Oaktree Capital Co-Chairman", firmName: "Oaktree Capital"),
        TrendingWhale(name: "Seth Klarman", category: .investors, avatarName: "avatar_klarman", followersCount: 54000, isFollowing: false, title: "Baupost Group", firmName: "Baupost Group")
    ]

    // 10 Institutions — firm-branded filers only (no person duplicates; the
    // person-led funds above live under Investors since the migration-080 merge).
    static let allInstitutionsData: [TrendingWhale] = [
        TrendingWhale(name: "Renaissance Technologies", category: .institutions, avatarName: "avatar_simons", followersCount: 78000, isFollowing: false, title: "Quantitative Hedge Fund"),
        TrendingWhale(name: "Citadel Advisors", category: .institutions, avatarName: "avatar_griffin", followersCount: 92000, isFollowing: false, title: "Multi-Strategy Hedge Fund"),
        TrendingWhale(name: "Point72 Asset Management", category: .institutions, avatarName: "avatar_cohen", followersCount: 67000, isFollowing: false, title: "Multi-Strategy Hedge Fund"),
        TrendingWhale(name: "Tiger Global Management", category: .institutions, avatarName: "avatar_coleman", followersCount: 51000, isFollowing: false, title: "Technology-Focused Hedge Fund"),
        TrendingWhale(name: "Two Sigma Investments", category: .institutions, avatarName: "avatar_twosigma", followersCount: 44000, isFollowing: false, title: "Quantitative Hedge Fund"),
        TrendingWhale(name: "Millennium Management", category: .institutions, avatarName: "avatar_millennium", followersCount: 42000, isFollowing: false, title: "Multi-Strategy Hedge Fund"),
        TrendingWhale(name: "D.E. Shaw", category: .institutions, avatarName: "avatar_deshaw", followersCount: 41000, isFollowing: false, title: "Quantitative Hedge Fund"),
        TrendingWhale(name: "AQR Capital Management", category: .institutions, avatarName: "avatar_aqr", followersCount: 36000, isFollowing: false, title: "Quantitative Investment Manager"),
        TrendingWhale(name: "Norges Bank", category: .institutions, avatarName: "avatar_norges", followersCount: 33000, isFollowing: false, title: "Norwegian Sovereign Wealth Fund"),
        TrendingWhale(name: "Baillie Gifford", category: .institutions, avatarName: "avatar_baillie", followersCount: 29000, isFollowing: false, title: "Long-Horizon Growth Manager")
    ]

    // 10 Politicians
    static let allPoliticiansData: [TrendingWhale] = [
        TrendingWhale(name: "Nancy Pelosi", category: .politicians, avatarName: "avatar_pelosi", followersCount: 156000, isFollowing: false, title: "U.S. Representative (CA)"),
        TrendingWhale(name: "Tommy Tuberville", category: .politicians, avatarName: "avatar_tuberville", followersCount: 67000, isFollowing: false, title: "U.S. Senator (AL)"),
        TrendingWhale(name: "Dan Crenshaw", category: .politicians, avatarName: "avatar_crenshaw", followersCount: 53000, isFollowing: false, title: "U.S. Representative (TX)"),
        TrendingWhale(name: "Ro Khanna", category: .politicians, avatarName: "avatar_khanna", followersCount: 35000, isFollowing: false, title: "U.S. Representative (CA)"),
        TrendingWhale(name: "Josh Gottheimer", category: .politicians, avatarName: "avatar_gottheimer", followersCount: 31000, isFollowing: false, title: "U.S. Representative (NJ)"),
        TrendingWhale(name: "Mark Green", category: .politicians, avatarName: "avatar_green", followersCount: 28000, isFollowing: false, title: "U.S. Representative (TN)"),
        TrendingWhale(name: "Michael McCaul", category: .politicians, avatarName: "avatar_mccaul", followersCount: 24000, isFollowing: false, title: "U.S. Representative (TX)"),
        TrendingWhale(name: "John Curtis", category: .politicians, avatarName: "avatar_curtis", followersCount: 22000, isFollowing: false, title: "U.S. Senator (UT)"),
        TrendingWhale(name: "Pat Fallon", category: .politicians, avatarName: "avatar_fallon", followersCount: 19000, isFollowing: false, title: "U.S. Representative (TX)"),
        TrendingWhale(name: "Dan Sullivan", category: .politicians, avatarName: "avatar_sullivan", followersCount: 18000, isFollowing: false, title: "U.S. Senator (AK)")
    ]

    // All popular whales combined
    static let allPopularWhalesData: [TrendingWhale] = allInvestorsData + allInstitutionsData + allPoliticiansData

    // Combined for backward compatibility
    static let sampleData: [TrendingWhale] = trackedWhalesData + topPopularWhalesData
}

extension WhaleTradeGroupActivity {
    static let sampleData: [WhaleTradeGroupActivity] = [
        WhaleTradeGroupActivity(
            entityName: "Warren Buffett",
            entityAvatarName: "avatar_buffett",
            action: .bought,
            tradeCount: 6,
            totalAmount: "$4.34B",
            summary: "Significant rebalancing, trimmed 3 Tech positions",
            date: Calendar.current.date(byAdding: .day, value: -7, to: Date())!
        ),
        WhaleTradeGroupActivity(
            entityName: "Bill Ackman",
            entityAvatarName: "avatar_ackman",
            action: .bought,
            tradeCount: 4,
            totalAmount: "$2.82B",
            summary: nil,
            date: Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 26))!
        ),
        WhaleTradeGroupActivity(
            entityName: "Nancy Pelosi",
            entityAvatarName: "avatar_pelosi",
            action: .bought,
            tradeCount: 8,
            totalAmount: "$6.53B",
            summary: "Huge bought, add 4 new positions in Tech sector",
            date: Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 2))!
        ),
        WhaleTradeGroupActivity(
            entityName: "Warren Buffett",
            entityAvatarName: "avatar_buffett",
            action: .sold,
            tradeCount: 12,
            totalAmount: "$4.5B",
            summary: "Significant sold with 3 closed positions in Banking sector",
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 12, day: 14))!
        )
    ]

    static var groupedSampleData: [GroupedWhaleTrades] {
        sampleData.map { activity in
            GroupedWhaleTrades(
                sectionTitle: activity.formattedDate,
                activities: [activity]
            )
        }
    }

    // Extended sample data for "All Recent Trades" view
    static let allSampleData: [WhaleTradeGroupActivity] = [
        WhaleTradeGroupActivity(
            entityName: "Warren Buffett",
            entityAvatarName: "avatar_buffett",
            action: .bought,
            tradeCount: 6,
            totalAmount: "$4.34B",
            summary: "Significant rebalancing, trimmed 3 Tech positions",
            date: Calendar.current.date(byAdding: .day, value: -7, to: Date())!
        ),
        WhaleTradeGroupActivity(
            entityName: "Bill Ackman",
            entityAvatarName: "avatar_ackman",
            action: .bought,
            tradeCount: 4,
            totalAmount: "$2.82B",
            summary: nil,
            date: Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 26))!
        ),
        WhaleTradeGroupActivity(
            entityName: "Nancy Pelosi",
            entityAvatarName: "avatar_pelosi",
            action: .bought,
            tradeCount: 8,
            totalAmount: "$6.53B",
            summary: "Huge bought, add 4 new positions in Tech sector",
            date: Calendar.current.date(from: DateComponents(year: 2026, month: 1, day: 2))!
        ),
        WhaleTradeGroupActivity(
            entityName: "Warren Buffett",
            entityAvatarName: "avatar_buffett",
            action: .sold,
            tradeCount: 12,
            totalAmount: "$4.5B",
            summary: "Significant sold with 3 closed positions in Banking sector",
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 12, day: 14))!
        ),
        WhaleTradeGroupActivity(
            entityName: "Cathie Wood",
            entityAvatarName: "avatar_wood",
            action: .bought,
            tradeCount: 5,
            totalAmount: "$1.92B",
            summary: "New positions in AI and robotics sectors",
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 12, day: 10))!
        ),
        WhaleTradeGroupActivity(
            entityName: "Ray Dalio",
            entityAvatarName: "avatar_dalio",
            action: .sold,
            tradeCount: 7,
            totalAmount: "$3.21B",
            summary: "Reduced exposure to emerging markets",
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 12, day: 8))!
        ),
        WhaleTradeGroupActivity(
            entityName: "Carl Icahn",
            entityAvatarName: "avatar_icahn",
            action: .bought,
            tradeCount: 3,
            totalAmount: "$5.67B",
            summary: "Large stake in energy sector",
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 12, day: 5))!
        ),
        WhaleTradeGroupActivity(
            entityName: "Michael Burry",
            entityAvatarName: "avatar_burry",
            action: .sold,
            tradeCount: 9,
            totalAmount: "$2.45B",
            summary: "Closed multiple tech positions",
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 12, day: 3))!
        ),
        WhaleTradeGroupActivity(
            entityName: "Stanley Druckenmiller",
            entityAvatarName: "avatar_druckenmiller",
            action: .bought,
            tradeCount: 6,
            totalAmount: "$4.11B",
            summary: "Increased healthcare holdings",
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 12, day: 1))!
        ),
        WhaleTradeGroupActivity(
            entityName: "George Soros",
            entityAvatarName: "avatar_soros",
            action: .bought,
            tradeCount: 4,
            totalAmount: "$3.87B",
            summary: "Strategic moves in financial sector",
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 11, day: 28))!
        ),
        WhaleTradeGroupActivity(
            entityName: "David Tepper",
            entityAvatarName: "avatar_tepper",
            action: .sold,
            tradeCount: 8,
            totalAmount: "$2.93B",
            summary: "Portfolio rebalancing across sectors",
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 11, day: 25))!
        ),
        WhaleTradeGroupActivity(
            entityName: "Ken Griffin",
            entityAvatarName: "avatar_griffin",
            action: .bought,
            tradeCount: 11,
            totalAmount: "$6.78B",
            summary: "Major investment in growth stocks",
            date: Calendar.current.date(from: DateComponents(year: 2025, month: 11, day: 22))!
        )
    ]

    static var allGroupedSampleData: [GroupedWhaleTrades] {
        allSampleData.map { activity in
            GroupedWhaleTrades(
                sectionTitle: activity.formattedDate,
                activities: [activity]
            )
        }
    }
}

