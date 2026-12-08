//
//  TrackingModels.swift
//  ios
//
//  Data models for the Tracking screen
//

import Foundation
import SwiftUI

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
    let sparklineData: [Double]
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
/// after-hours print still says after hours.
enum ExtendedSession: String {
    case preMarket = "pre_market"
    case afterHours = "after_hours"

    /// The chip's glyph, drawn where the day change draws its arrow.
    var symbolName: String {
        switch self {
        case .preMarket: return "sun.max.fill"
        case .afterHours: return "moon.fill"
        }
    }

    /// What VoiceOver says before the extended price.
    var spokenName: String {
        switch self {
        case .preMarket: return "Pre-market"
        case .afterHours: return "After hours"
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
struct DiversificationSubScore: Identifiable {
    let id = UUID()
    let key: String       // "position" | "sector" | "marketcap"
    let label: String
    let points: Int       // earned, 0…maxPoints
    let maxPoints: Int    // budget for this dimension
    let zone: String      // "green" | "yellow" | "red"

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
        holdingsCount: Int? = nil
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
    }

    var progressValue: Double { Double(score) / 100.0 }
    var effectiveHoldingsText: String { String(format: "%.1f", effectiveHoldings) }
}

// MARK: - API Response DTOs (Codable)

/// Top-level response from GET /api/v1/tracking/assets
struct TrackingFeedResponse: Codable {
    let assets: [TrackedAssetDTO]
    let alerts: [AlertDTO]
    /// The previous trading day's earnings cards (reported, or awaiting until 12:00 ET), so an
    /// after-close report is still on screen with its results the next morning. Optional: an
    /// older backend does not send it. Same `AlertDTO` shape (type "earnings").
    let recentEarningsAlerts: [AlertDTO]?

    enum CodingKeys: String, CodingKey {
        case assets, alerts
        case recentEarningsAlerts = "recent_earnings_alerts"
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

    enum CodingKeys: String, CodingKey {
        case score, zone, message
        case effectiveHoldings = "effective_holdings"
        case sectorCount = "sector_count"
        case subScores = "sub_scores"
        case sectorAllocations = "sector_allocations"
        case marketcapAllocations = "marketcap_allocations"
        case holdingsCount = "holdings_count"
        case totalValue = "total_value"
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
            holdingsCount: holdingsCount
        )
    }
}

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

    enum CodingKeys: String, CodingKey {
        case key, label, points, zone
        case maxPoints = "max_points"
    }

    func toSubScore() -> DiversificationSubScore {
        DiversificationSubScore(
            key: key, label: label, points: points, maxPoints: maxPoints, zone: zone
        )
    }
}

/// A watchlist item enriched with real-time price data from the backend.
struct TrackedAssetDTO: Codable, Identifiable {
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
    init(from decoder: Decoder) throws {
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
        addedAt = lenient(String.self, .addedAt)
        listingStatus = lenient(String.self, .listingStatus)
        delistedDate = lenient(String.self, .delistedDate)
        delistedExchange = lenient(String.self, .delistedExchange)
        lastTradeDate = lenient(String.self, .lastTradeDate)
    }

    /// Map to the view-layer model used by AssetsListSection
    func toTrackedAsset() -> TrackedAsset {
        TrackedAsset(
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
            extendedPrice: extendedPrice,
            extendedChangePercent: extendedChangePercent,
            // An unknown session string (a newer backend) maps to nil, which hides the chip
            // rather than guessing a glyph.
            extendedSession: extendedSession.flatMap(ExtendedSession.init(rawValue:)),
            addedAt: HoldingsSort.parseAddedAt(addedAt),
            extendedSparkline: extendedSparkline,
            extendedRegularShare: extendedRegularShare,
            extendedSpanTo: extendedSpanTo,
            delisting: DelistedListing.from(status: listingStatus, delistedDate: delistedDate,
                                            exchange: delistedExchange, lastTradeDate: lastTradeDate)
        )
    }
}

/// An alert or event from the backend. The `type` discriminator selects
/// which subset of the optional fields is populated.
struct AlertDTO: Codable, Identifiable {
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

struct WhaleTradeItemDTO: Codable {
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

struct AnalystRatingItemDTO: Codable {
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

struct InsiderTransactionItemDTO: Codable {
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
        let formatter = DateFormatter()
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
    static let sampleData: DiversificationScore = {
        if let calculated = DiversificationCalculator.calculate(
            holdings: PortfolioHolding.sampleData
        ) {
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

