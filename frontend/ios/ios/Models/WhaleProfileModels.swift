//
//  WhaleProfileModels.swift
//  ios
//
//  Data models for the Whale Profile screen
//

import Foundation
import SwiftUI

// MARK: - Whale Profile
struct WhaleProfile: Identifiable, Codable {
    let id: String
    let name: String
    let title: String
    let description: String
    /// Firm a person-fronted whale runs ("Bridgewater Associates" for Ray
    /// Dalio). `var` with default so the memberwise init keeps old call sites
    /// (mocks) compiling; nil for institutions/politicians and old backends.
    var firmName: String? = nil
    let avatarURL: String?
    let riskProfile: WhaleRiskProfile
    let portfolioValue: Double
    let ytdReturn: Double
    let sectorExposure: [WhaleSectorAllocation]
    let currentHoldings: [WhaleHolding]
    let recentTradeGroups: [WhaleTradeGroup]
    let recentTrades: [WhaleTrade]
    let behaviorSummary: WhaleBehaviorSummary
    let sentimentSummary: String
    var isFollowing: Bool
    let dataSource: String
    let returnLabel: String
    /// Stat-tile provenance (migration 127). Declared AFTER `returnLabel` with
    /// defaults so the memberwise init keeps the sample fixtures compiling —
    /// the trick `firmName` already documents above.
    ///
    /// `WhaleProfile` is never decoded from JSON (only built by
    /// `WhaleProfileDTO.toWhaleProfile()`), so the non-Optional-with-default
    /// Codable trap does not apply here. It very much does on the DTO.
    /// The backend's RAW `risk_profile` string, kept so the badge can tell "we have no
    /// classification" from a real one. `WhaleRiskProfile.fromBackend` defaults an
    /// unrecognised value to `.moderate`, so a whale that has never been hydrated
    /// (`risk_profile: ""` — Mark Kelly is one in production today) rendered a
    /// confident blue "Moderate" badge for a filer we know nothing about. Same honesty
    /// class as the green "+0.0%" a NULL return used to produce.
    /// Activity disclosure (migration 145). Defaulted for the same memberwise-init
    /// reason as the block above.
    var activityStatus: String = ""
    var activityLabel: String = ""
    var lastActivityDate: String? = nil
    /// CURATED prose, shown verbatim and preferred over `activityLabel`.
    var lifecycleNote: String? = nil
    var riskProfileRaw: String = ""
    var returnSource: String = ""
    var returnStatus: String = ""
    var returnWindowYears: Int? = nil
    var portfolioStatus: String = ""
    var portfolioAsOf: String? = nil
    var filingDate: String? = nil

    /// Pro/Max gate (backend `entitlements.whale_detail_unlocked`). True means the
    /// position-level sections were WITHHELD SERVER-SIDE, so `currentHoldings`,
    /// `recentTradeGroups`, `recentTrades` are empty and `sentimentSummary` blank by the
    /// time they reach here — the view locks those sections rather than rendering an
    /// "empty portfolio", which would read as missing data instead of a paywall.
    ///
    /// Defaulted for the same memberwise-init reason as the block above.
    var isLocked: Bool = false
    /// The plan that unlocks, echoed from the server.
    var tierRequired: String? = nil

    // MARK: - Formatted Properties

    var formattedPortfolioValue: String {
        formatLargeNumber(portfolioValue)
    }

    /// Return rounded to the DISPLAYED precision (1 dp), with -0.0 normalized to
    /// 0.0 — otherwise a tiny negative like -0.03 renders "-0.0%" and colors RED
    /// for an essentially flat whale. Both the label and the color derive from
    /// this so they never disagree.
    private var displayedYTDReturn: Double {
        let r = (ytdReturn * 10).rounded() / 10
        return r == 0 ? 0 : r
    }

    var formattedYTDReturn: String {
        let r = displayedYTDReturn
        let sign = r >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.1f", r))%"
    }

    var isPositiveReturn: Bool {
        displayedYTDReturn >= 0
    }

    // MARK: - Stat-tile honesty
    //
    // The screen used to print a percent unconditionally. A NULL return arrived
    // as 0.0 and rendered as a confident GREEN "+0.0%", so "we have no data" and
    // "this whale was flat" were the same pixels. These predicates are what let
    // the tile decline to draw a number — and, like `displayedYTDReturn` above,
    // one predicate drives BOTH the value and its caption so they cannot disagree.

    /// `""` means the row predates migration 127 — trust the legacy value rather
    /// than blanking a good number during rollout.
    var hasDisplayableReturn: Bool {
        returnStatus.isEmpty ? !returnLabel.isEmpty : returnStatus == "ok"
    }

    /// "13F Portfolio CAGR · 5-yr". The window matters: a 2-year and a 10-year
    /// figure used to render identically because it was computed and discarded.
    var returnCaption: String {
        let base = returnLabel.isEmpty ? "Avg. Annual Return" : returnLabel
        guard let years = returnWindowYears, years > 1 else { return base }
        return "\(base) · \(years)-yr"
    }

    /// Caption under the em-dash. Distinguishes "not enough history" (a judgement
    /// about this whale) from "unavailable" (we could not read the source).
    var returnUnavailableCaption: String {
        returnStatus == "unavailable" ? "Return data unavailable" : "Not enough history"
    }

    var hasDisplayablePortfolioValue: Bool {
        portfolioStatus.isEmpty ? portfolioValue > 0 : portfolioStatus == "ok"
    }

    /// "13F Equity Portfolio · Q2 2026" — the quarter stamp is what stops a
    /// snapshot up to ~4.5 months old from reading as a live balance.
    var portfolioCaption: String {
        guard let quarter = portfolioAsOf, !quarter.isEmpty else {
            return "13F Equity Portfolio"
        }
        return "13F Equity Portfolio · \(quarter)"
    }

    /// True for the five whales with an `associated_ticker` (BRK-A, PSH.L, ARKK,
    /// IEP, MKL). Their percent is that vehicle's SHARE PRICE since inception —
    /// a different data source from the 13F tile beside it, which the caption
    /// and the info sheet both have to say out loud.
    var isStockProxyReturn: Bool { returnSource == "stock_cagr" }

    /// False when the backend sent no classification at all, so the badge hides rather
    /// than asserting a default. `""` is what an unhydrated whale carries; a legacy row
    /// that predates `riskProfileRaw` also reads `""`, and hiding a badge is the safe
    /// direction to be wrong in.
    // MARK: - Activity disclosure
    //
    // A filer can stop producing data at any time. Michael Burry's profile shipped a
    // confident $1.37B portfolio and +11.06% return next to ZERO holdings and ZERO
    // trades, and the only hint was a "Q3 2025" tile caption — which reads as a broken
    // app rather than as a fund that stopped filing.
    //
    // Deliberately does NOT blank the numbers. Burry's $1.37B really was his Q3 2025
    // book; the fix is disclosure, not deletion. Same posture as `returnStatus`, which
    // qualifies a number rather than removing it.

    /// Should the profile show an activity notice at all?
    var hasActivityNotice: Bool { !activityNotice.isEmpty }

    /// The sentence to render. A human-written note beats a derived label, because it
    /// can say WHY — which no amount of filing data ever can.
    var activityNotice: String {
        if let note = lifecycleNote?.trimmingCharacters(in: .whitespacesAndNewlines),
           !note.isEmpty {
            return note
        }
        return activityLabel
    }

    /// True for a filer that has missed two or more filing quarters, i.e. one that has
    /// genuinely stopped. Drives the slightly warmer `caution` treatment; everything
    /// else stays neutral `textMuted`.
    ///
    /// ⚠️ Never true for a congressional filer — a member who does not trade files
    /// nothing, so silence there is not evidence of anything.
    var hasStoppedFiling: Bool {
        activityStatus == "dormant" || activityStatus == "inactive"
    }

    var hasRiskProfile: Bool {
        !riskProfileRaw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var isCongressional: Bool {
        if dataSource.contains("congressional") { return true }
        let t = title.lowercased()
        return t.contains("senator") || t.contains("representative") || t.contains("u.s. rep")
    }

    // MARK: - Helpers

    private func formatLargeNumber(_ number: Double) -> String {
        // Roll up to the next unit when the lower unit's %.1f mantissa would
        // round to >= 1000.0 (999_950_000 → "$1.0B", not "$1000.0M") — matching
        // the backend and TrackingViewModel.formatDollars.
        let absNumber = abs(number)
        if absNumber >= 999_950_000_000 {
            return String(format: "$%.1fT", number / 1_000_000_000_000)
        } else if absNumber >= 999_950_000 {
            return String(format: "$%.1fB", number / 1_000_000_000)
        } else if absNumber >= 999_950 {
            return String(format: "$%.1fM", number / 1_000_000)
        } else if absNumber >= 1_000 {
            return String(format: "$%.1fK", number / 1_000)
        }
        return String(format: "$%.0f", number)
    }
}

// MARK: - Whale Risk Profile
enum WhaleRiskProfile: String, Codable {
    case safeLongTermValue = "Safe, Long-term Value"
    case growthFocused = "Growth Focused"
    case aggressive = "Aggressive"
    case moderate = "Moderate"
    case conservative = "Conservative"
    case highRisk = "High Risk"

    var color: Color {
        switch self {
        case .safeLongTermValue, .conservative:
            return AppColors.accentCyan
        case .moderate:
            return AppColors.primaryBlue
        case .growthFocused:
            return AppColors.bullish
        case .aggressive, .highRisk:
            return AppColors.bearish
        }
    }

    var iconName: String {
        switch self {
        case .safeLongTermValue, .conservative:
            return "shield.fill"
        case .moderate:
            return "chart.line.uptrend.xyaxis"
        case .growthFocused:
            return "arrow.up.right"
        case .aggressive, .highRisk:
            return "bolt.fill"
        }
    }

    /// Maps backend risk_profile label strings to the enum
    static func fromBackend(_ value: String) -> WhaleRiskProfile {
        // Try raw value init first
        if let profile = WhaleRiskProfile(rawValue: value) {
            return profile
        }
        // Map known backend labels
        switch value.lowercased() {
        case "conservative": return .conservative
        case "moderate": return .moderate
        case "aggressive": return .aggressive
        case "very_aggressive", "high risk": return .highRisk
        case "growth focused", "growth_focused": return .growthFocused
        case "safe, long-term value": return .safeLongTermValue
        default: return .moderate
        }
    }
}

// MARK: - Whale Sector Allocation
struct WhaleSectorAllocation: Identifiable, Codable {
    let id: String
    let name: String
    let percentage: Double
    let colorHex: String

    /// Server-supplied, so it can be any hue at any lightness — the sample
    /// payload alone contains #22C55E (2.28:1) and #F97316 (2.80:1), both of
    /// which vanish against a light card. Clamped to the graphic floor while
    /// keeping the backend's chosen hue.
    var color: Color {
        Color(themedHex: colorHex, role: .graphic, fallback: AppColors.growthSectorGray)
    }

    var formattedPercentage: String {
        "\(Int(percentage))%"
    }

    init(id: String = UUID().uuidString, name: String, percentage: Double, colorHex: String) {
        self.id = id
        self.name = name
        self.percentage = percentage
        self.colorHex = colorHex
    }
}

// MARK: - Whale Holding
struct WhaleHolding: Identifiable, Codable {
    let id: String
    let ticker: String
    let companyName: String
    let logoURL: String?
    let allocation: Double
    let changePercent: Double
    let assetType: String

    var formattedAllocation: String {
        String(format: "%.1f%%", allocation)
    }

    /// The change in this holding's WEIGHT in the portfolio, in percentage points, rounded to
    /// the displayed precision (1 dp) with -0.0 normalized to 0.0.
    var displayedChangePercent: Double {
        guard changePercent.isFinite else { return 0 }
        let c = (changePercent * 10).rounded() / 10
        return c == 0 ? 0 : c
    }

    /// "+15.0 pts", or nil when there is nothing to say.
    ///
    /// Points, never "%": the wire value is new weight − old weight, so it moves when only the
    /// rest of the book moved. As a green "+15.0%" it read as a purchase the filer never made,
    /// and an 18-point drop from 26% of the book read as an 18% trim. 0 is also what the server
    /// sends for a quarter that was never compared, so it claims no comparison.
    var weightChangeLabel: String? {
        let c = displayedChangePercent
        guard c != 0 else { return nil }
        return String(format: "%+.1f pts", c)
    }

    init(id: String = UUID().uuidString, ticker: String, companyName: String, logoURL: String? = nil, allocation: Double, changePercent: Double, assetType: String = "stock") {
        self.id = id
        self.ticker = ticker
        self.companyName = companyName
        self.logoURL = logoURL
        self.allocation = allocation
        self.changePercent = changePercent
        self.assetType = assetType
    }
}

// MARK: - Net Label

/// What a trade-group card may say about the group's net.
struct WhaleNetLabel: Equatable {
    /// nil when there is no figure that may be shown.
    let amount: String?
    /// "BOUGHT", "SOLD" or "Balanced".
    let word: String
    /// nil for a balanced group: it has no direction to colour.
    let direction: WhaleTradeAction?
}

// MARK: - Whale Trade Group
/// A batch of trades filed on a specific date, displayed as a single card
struct WhaleTradeGroup: Identifiable, Codable {
    let id: String
    let date: Date
    let tradeCount: Int
    let netAction: WhaleTradeAction
    let netAmount: Double
    /// Congress only: summed STOCK Act range label (e.g. "$50K – $250K"). When
    /// present, the honest range is shown instead of the midpoint `netAmount`.
    let netAmountRange: String?
    /// Congress only: when the filing became public (STOCK Act disclosure).
    let disclosureDate: Date?
    /// Congress only: when the trades actually happened.
    let transactionDate: Date?
    let summary: String?
    let insights: [String]
    let trades: [WhaleTrade]

    /// Congressional disclosures report ranges on a 30–45 day lag; we detect
    /// them by the presence of a range/disclosure date and render differently.
    var isCongressional: Bool {
        netAmountRange != nil || disclosureDate != nil
    }

    /// A date is real only if it parsed; `.distantPast` is the "unavailable"
    /// sentinel (see DateParser) — never treat it as a fabricated "Today".
    fileprivate static func isReal(_ d: Date?) -> Bool {
        guard let d else { return false }
        return d.timeIntervalSince1970 > 946_684_800  // 2000-01-01
    }

    /// Carries the YEAR: members disclose trades a year late, and "Traded Nov 13" on an August
    /// card read as a trade still to come. Gregorian and POSIX like `DateParser`, in the device
    /// zone `DateParser` read the day in.
    fileprivate static let shortDateFormatter: DateFormatter = {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "MMM d, yyyy"
        return f
    }()

    /// The group's own date, plain (e.g. "Feb 5, 2026").
    var formattedDateFull: String {
        guard WhaleTradeGroup.isReal(date) else { return "Date unavailable" }
        return WhaleTradeGroup.shortDateFormatter.string(from: date)
    }

    /// The trade-group screen's title. `nil` when nothing says which kind of filer this is.
    /// A 13F names its quarter; `formattedDateFull` there printed the quarter end as a trade day.
    func headerDate(whaleIsCongressional: Bool?) -> String {
        if isCongressional || whaleIsCongressional == true {
            let day: Date = disclosureDate ?? date
            guard WhaleTradeGroup.isReal(day) else { return "Recently disclosed" }
            return "Disclosed " + WhaleTradeGroup.shortDateFormatter.string(from: day)
        }
        guard WhaleTradeGroup.isReal(date), whaleIsCongressional == false else {
            return formattedDateFull
        }
        return ThirteenFQuarter.label(for: date)
    }

    /// Primary label for the trade-group card.
    ///
    /// Congress: absolute "Traded … · Disclosed …" (no relative labels — a
    /// disclosure can't honestly be "Today" given the STOCK Act lag).
    /// 13F: the quarter, "Q2 2026 13F" (`ThirteenFQuarter`). `date` is the quarter END the
    /// filing reports, never the day it was filed, so it gets no relative label either.
    ///
    /// `whaleIsCongressional` is the PROFILE's verdict. A congressional row written before
    /// migration 076 has no range or disclosure date, so `isCongressional` misses it — and a
    /// politician files no 13F, so that row keeps the plain date rather than a quarter.
    func formattedDate(whaleIsCongressional: Bool) -> String {
        if isCongressional {
            let tx = WhaleTradeGroup.isReal(transactionDate)
                ? WhaleTradeGroup.shortDateFormatter.string(from: transactionDate!)
                : nil
            let disc = WhaleTradeGroup.isReal(disclosureDate)
                ? WhaleTradeGroup.shortDateFormatter.string(from: disclosureDate!)
                : nil
            switch (tx, disc) {
            case let (tx?, disc?): return "Traded \(tx) · Disclosed \(disc)"
            case let (tx?, nil):   return "Traded \(tx)"
            case let (nil, disc?): return "Disclosed \(disc)"
            default:               return "Recently disclosed"
            }
        }

        guard WhaleTradeGroup.isReal(date) else { return "Date unavailable" }
        if whaleIsCongressional { return formattedDateFull }
        return ThirteenFQuarter.label(for: date)
    }

    var formattedTradeCount: String {
        "\(tradeCount) \(tradeCount == 1 ? "trade" : "trades")"
    }

    /// Purchases and sales cancel out (the server's own test is under a cent). Not true of a
    /// single trade, or of a group whose amounts could not be read: those net to 0 as well.
    var isBalanced: Bool {
        guard tradeCount > 1, abs(netAmount) < 0.01 else { return false }
        return trades.isEmpty || trades.contains { $0.amount != 0 }
    }

    /// The net as the card may show it.
    ///
    /// Congress: the summed STOCK Act range, no sign. With no range there is NO figure —
    /// `netAmount` is the midpoint sum and is never shown about a member of Congress.
    /// 13F: the signed dollar figure. A balanced group has neither a figure nor a direction.
    func netLabel(whaleIsCongressional: Bool) -> WhaleNetLabel {
        if isBalanced {
            return WhaleNetLabel(amount: nil, word: "Balanced", direction: nil)
        }
        if isCongressional || whaleIsCongressional {
            // No amount could be read: the net is 0 and the server's action means nothing, so
            // only rows that all go one way give a direction.
            if netAmountRange == nil, abs(netAmount) < 0.01, let first = trades.first {
                let oneWay = trades.allSatisfy { $0.action == first.action }
                return WhaleNetLabel(
                    amount: nil,
                    word: oneWay ? first.action.rawValue : "Bought and sold",
                    direction: oneWay ? first.action : nil
                )
            }
            return WhaleNetLabel(amount: netAmountRange, word: netAction.rawValue, direction: netAction)
        }
        let sign = netAction == .bought ? "+" : "-"
        return WhaleNetLabel(
            amount: sign + formatAmount(netAmount), word: netAction.rawValue, direction: netAction
        )
    }

    private func formatAmount(_ amount: Double) -> String {
        // Roll up at unit boundaries (mirrors backend format_amount_short /
        // TrackingViewModel.formatDollars): 999_950_000 → "$1.00B" not
        // "$1000.0M"; 999_500 → "$1.0M" not "$1000K".
        let absAmount = abs(amount)
        if absAmount >= 999_950_000 {
            return String(format: "$%.2fB", absAmount / 1_000_000_000)
        } else if absAmount >= 999_500 {
            return String(format: "$%.1fM", absAmount / 1_000_000)
        } else if absAmount >= 1_000 {
            return String(format: "$%.0fK", absAmount / 1_000)
        }
        return String(format: "$%.0f", absAmount)
    }

    init(
        id: String = UUID().uuidString,
        date: Date,
        tradeCount: Int,
        netAction: WhaleTradeAction,
        netAmount: Double,
        netAmountRange: String? = nil,
        disclosureDate: Date? = nil,
        transactionDate: Date? = nil,
        summary: String? = nil,
        insights: [String] = [],
        trades: [WhaleTrade] = []
    ) {
        self.id = id
        self.date = date
        self.tradeCount = tradeCount
        self.netAction = netAction
        self.netAmount = netAmount
        self.netAmountRange = netAmountRange
        self.disclosureDate = disclosureDate
        self.transactionDate = transactionDate
        self.summary = summary
        self.insights = insights
        self.trades = trades
    }
}

// MARK: - Trade Type (filter category)
enum WhaleTradeType: String, CaseIterable, Codable {
    case new = "New"
    case increased = "Increased"
    case decreased = "Decreased"
    case closed = "Closed"

    var iconName: String {
        switch self {
        case .new: return "plus.circle.fill"
        case .increased: return "plus"
        case .decreased: return "minus"
        case .closed: return "minus.circle.fill"
        }
    }

    var iconColor: Color {
        switch self {
        case .new: return AppColors.bullish
        case .increased: return AppColors.bullish
        case .decreased: return AppColors.bearish
        case .closed: return AppColors.bearish
        }
    }
}

// MARK: - Trade Filter Tab
enum TradeFilterTab: String {
    case all = "All"
    case new = "New"
    case increased = "Increased"
    case decreased = "Decreased"
    case closed = "Closed"
    case bought = "Bought"
    case sold = "Sold"

    /// A 13F: how each position changed from one quarter end to the next.
    static let positionChanges: [TradeFilterTab] = [.all, .new, .increased, .decreased, .closed]
    /// A member of Congress discloses a purchase or a sale, never whether it opened or closed a
    /// position, so "New" and "Closed" would be guesses.
    static let disclosedTrades: [TradeFilterTab] = [.all, .bought, .sold]

    func includes(_ trade: WhaleTrade) -> Bool {
        switch self {
        case .all: return true
        case .new: return trade.tradeType == .new
        case .increased: return trade.tradeType == .increased
        case .decreased: return trade.tradeType == .decreased
        case .closed: return trade.tradeType == .closed
        case .bought: return trade.action == .bought
        case .sold: return trade.action == .sold
        }
    }

    var iconName: String? {
        switch self {
        case .all: return nil
        case .new: return "plus.circle.fill"
        case .increased, .bought: return "plus"
        case .decreased, .sold: return "minus"
        case .closed: return "minus.circle.fill"
        }
    }

    var iconColor: Color {
        switch self {
        case .all: return .clear
        case .new, .increased, .bought: return AppColors.bullish
        case .decreased, .closed, .sold: return AppColors.bearish
        }
    }
}

// MARK: - Whale Trade
/// Individual trade — used inside a trade group detail screen
struct WhaleTrade: Identifiable, Codable {
    let id: String
    let ticker: String
    let companyName: String
    let action: WhaleTradeAction
    let tradeType: WhaleTradeType
    let amount: Double
    let amountRange: String?
    let previousAllocation: Double
    let newAllocation: Double
    let date: Date
    let disclosureDate: Date?
    let assetType: String

    var formattedAmount: String {
        formatTradeAmount(amount)
    }

    /// A member's disclosure rather than a 13F position change.
    var isCongressional: Bool {
        amountRange != nil || disclosureDate != nil
    }

    /// Label for the amount column: the disclosed STOCK Act bucket ("$1,001 - $15,000") for a
    /// member of Congress, the computed dollars for a 13F. nil for a member's trade with no
    /// bucket — `amount` is then a midpoint guess, which is never shown.
    func displayAmount(whaleIsCongressional: Bool) -> String? {
        if let amountRange, !amountRange.isEmpty { return amountRange }
        return (isCongressional || whaleIsCongressional) ? nil : formattedAmount
    }

    /// "Traded Nov 13, 2025" for a member's trade. nil on a 13F row, whose date is the quarter
    /// end — never the day anything traded.
    func tradedDateLabel(whaleIsCongressional: Bool) -> String? {
        guard isCongressional || whaleIsCongressional, WhaleTradeGroup.isReal(date) else { return nil }
        return "Traded " + WhaleTradeGroup.shortDateFormatter.string(from: date)
    }

    /// "Options", "Bond", "Crypto" or "Stock + Options" when the trade is not plain stock, read
    /// off the server's company name ("Apple · Options"). Two rows can share a ticker, so the
    /// row has to say which one it is.
    var instrumentLabel: String? {
        guard let separator = companyName.range(of: " · ", options: .backwards) else { return nil }
        let label = companyName[separator.upperBound...].trimmingCharacters(in: .whitespaces)
        return label.isEmpty ? nil : label
    }

    var formattedAllocationChange: String {
        let prev = String(format: "%.2f%%", previousAllocation)
        let new = String(format: "%.2f%%", newAllocation)
        return "\(prev) \u{2192} \(new)"
    }

    private func formatTradeAmount(_ amount: Double) -> String {
        // Roll up at unit boundaries so a value never renders a 4-digit mantissa
        // ("$1000.00M"). Thresholds match the %.2f precision used here:
        // 999_995_000 → "$1.00B"; 999_500 → "$1.00M" not "$1000K".
        let absAmount = abs(amount)
        if absAmount >= 999_995_000 {
            return String(format: "$%.2fB", absAmount / 1_000_000_000)
        } else if absAmount >= 999_500 {
            return String(format: "$%.2fM", absAmount / 1_000_000)
        } else if absAmount >= 1_000 {
            return String(format: "$%.0fK", absAmount / 1_000)
        }
        return String(format: "$%.0f", absAmount)
    }

    init(
        id: String = UUID().uuidString,
        ticker: String,
        companyName: String,
        action: WhaleTradeAction,
        tradeType: WhaleTradeType = .increased,
        amount: Double,
        amountRange: String? = nil,
        previousAllocation: Double = 0,
        newAllocation: Double = 0,
        date: Date = Date(),
        disclosureDate: Date? = nil,
        assetType: String = "stock"
    ) {
        self.id = id
        self.ticker = ticker
        self.companyName = companyName
        self.action = action
        self.tradeType = tradeType
        self.amount = amount
        self.amountRange = amountRange
        self.previousAllocation = previousAllocation
        self.newAllocation = newAllocation
        self.date = date
        self.disclosureDate = disclosureDate
        self.assetType = assetType
    }
}

// MARK: - Whale Trade Action
enum WhaleTradeAction: String, Codable {
    case bought = "BOUGHT"
    case sold = "SOLD"

    /// The badge SURFACE. `*Fill`, not `bullish`/`bearish` — its only consumer is
    /// `TradeActionBadge`, which paints this behind ink, and the text tokens are bright in
    /// dark, so white on them measured 2.28 / 2.77. Named `actionFillColor` rather than the
    /// bare `fillColor` because the theme guards merge fill-valued members by BARE NAME
    /// across the tree, and the existing global `fillColor` spans both fill families.
    ///
    /// Both arms are ADAPTIVE, so the ink is uniformly `AppColors.textOnFill` — see the badge.
    /// Replaced a `color` returning the text family; it had exactly one call site and leaving
    /// it in place would just be a trap for the next person to paint a badge with.
    var actionFillColor: Color {
        switch self {
        case .bought:
            return AppColors.gainFill
        case .sold:
            return AppColors.lossFill
        }
    }
}

// MARK: - Whale Behavior Summary
struct WhaleBehaviorSummary: Codable {
    let action: String
    let primaryFocus: String
    let secondaryAction: String
    let secondaryFocus: String

    /// Colour for the PRIMARY action verb.
    ///
    /// The backend's `traded_behavior` says Accumulating / Reducing / Rebalancing / Holding, or
    /// Exiting (every position named was closed); beside it Trimming / Adding to / Opening. This used to be hardcoded to
    /// `AppColors.bullish`, so a net-selling whale rendered "is currently **Reducing**"
    /// in green — the colour contradicting the word it was painting.
    ///
    /// Text-role tokens (`bullish`/`bearish` alias `gain`/`loss`), because this IS text.
    private static func color(forAction action: String) -> Color {
        switch action.lowercased() {
        case let a where a.hasPrefix("accumulat") || a.hasPrefix("buy") || a.hasPrefix("add")
            || a.hasPrefix("open"):
            return AppColors.bullish
        case let a where a.hasPrefix("reduc") || a.hasPrefix("trim") || a.hasPrefix("sell") || a.hasPrefix("sold")
            || a.hasPrefix("exit"):
            return AppColors.bearish
        default:
            // Rebalancing / Holding / anything unrecognised is DIRECTIONLESS. Neutral
            // rather than a coin-flip between green and red.
            return AppColors.textPrimary
        }
    }

    /// "In its Q3 2025 13F, this investor was reducing … ". Dated by the filing, in the past
    /// tense: it used to say "is currently" about filers whose last 13F is over a year old.
    /// "this investor" because the roster mixes people and firms.
    func formattedSummary(filingQuarter: String?) -> AttributedString {
        let quarter = (filingQuarter ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let filing = quarter.isEmpty ? "latest 13F" : "\(quarter) 13F"
        var result = AttributedString("In its \(filing), this investor was ")

        var actionPart = AttributedString(Self.midSentence(action))
        actionPart.foregroundColor = Self.color(forAction: action)
        result.append(actionPart)

        result.append(AttributedString(" \(primaryFocus) and "))

        var secondaryPart = AttributedString(Self.midSentence(secondaryAction))
        secondaryPart.foregroundColor = AppColors.textPrimary
        result.append(secondaryPart)

        result.append(AttributedString(" \(secondaryFocus)"))

        return result
    }

    /// The server capitalises its verbs ("Reducing"); both sit inside a sentence here.
    private static func midSentence(_ verb: String) -> String {
        verb.prefix(1).lowercased() + verb.dropFirst()
    }
}

// MARK: - Date Helper
private func dateFrom(month: Int, day: Int, year: Int) -> Date {
    var components = DateComponents()
    components.year = year
    components.month = month
    components.day = day
    return Calendar.current.date(from: components) ?? Date()
}

// MARK: - Sample Data
extension WhaleProfile {
    static let warrenBuffett = WhaleProfile(
        id: "warren-buffett",
        name: "Warren Buffett",
        title: "Berkshire Hathaway Chairman",
        description: "Warren Buffett, widely regarded as one of the greatest investors of all time, has built Berkshire Hathaway into a conglomerate worth hundreds of billions through his patient, value-oriented investment philosophy. Known as the 'Oracle of Omaha,' he focuses on businesses with strong fundamentals, competitive advantages, and reliable management. His approach emphasizes buying quality companies at reasonable prices and holding them for the long term, often decades.",
        avatarURL: nil,
        riskProfile: .safeLongTermValue,
        portfolioValue: 342_800_000_000,
        ytdReturn: 19.4,
        sectorExposure: [
            WhaleSectorAllocation(name: "Tech", percentage: 42, colorHex: "3B82F6"),
            WhaleSectorAllocation(name: "Finance", percentage: 31, colorHex: "22C55E"),
            WhaleSectorAllocation(name: "Energy", percentage: 17, colorHex: "F97316"),
            WhaleSectorAllocation(name: "Other", percentage: 10, colorHex: "6B7280")
        ],
        currentHoldings: [
            WhaleHolding(ticker: "AAPL", companyName: "Apple Inc.", allocation: 47.8, changePercent: 1.8),
            WhaleHolding(ticker: "BAC", companyName: "Bank of America", allocation: 11.2, changePercent: -0.5),
            WhaleHolding(ticker: "AXP", companyName: "American Express", allocation: 9.4, changePercent: 0.0),
            WhaleHolding(ticker: "KO", companyName: "Coca-Cola", allocation: 8.1, changePercent: 3.2),
            WhaleHolding(ticker: "CVX", companyName: "Chevron", allocation: 6.7, changePercent: 3.2),
            WhaleHolding(ticker: "OXY", companyName: "Occidental Petroleum", allocation: 4.9, changePercent: 2.2),
            WhaleHolding(ticker: "KHC", companyName: "Kraft Heinz", allocation: 3.8, changePercent: 0.0),
            WhaleHolding(ticker: "MCO", companyName: "Moody's Corp", allocation: 2.6, changePercent: 0.0),
            WhaleHolding(ticker: "USB", companyName: "U.S. Bancorp", allocation: 2.1, changePercent: 0.2),
            WhaleHolding(ticker: "BK", companyName: "Bank of NY Mellon", allocation: 1.8, changePercent: -0.5)
        ],
        recentTradeGroups: [
            WhaleTradeGroup(
                date: Calendar.current.date(byAdding: .day, value: -7, to: Date())!,
                tradeCount: 7,
                netAction: .bought,
                netAmount: 4_340_000_000,
                summary: "Significant rebalancing (trimmed 3 Tech positions)",
                insights: [
                    "Net accumulating over last filed +$2.2B new positions",
                    "Significant rebalancing (trimmed 3 Tech positions)"
                ],
                trades: [
                    WhaleTrade(ticker: "XYZ", companyName: "XYZ Corp", action: .bought, tradeType: .new, amount: 3_140_000_000, previousAllocation: 0, newAllocation: 1.5),
                    WhaleTrade(ticker: "AAPL", companyName: "Apple Inc.", action: .bought, tradeType: .increased, amount: 2_300_000_000, previousAllocation: 1.0, newAllocation: 2.5),
                    WhaleTrade(ticker: "KO", companyName: "Coca-Cola", action: .bought, tradeType: .increased, amount: 223_640_000, previousAllocation: 1.5, newAllocation: 2.5),
                    WhaleTrade(ticker: "CVX", companyName: "Chevron", action: .bought, tradeType: .increased, amount: 22_640_000, previousAllocation: 1.3, newAllocation: 1.5),
                    WhaleTrade(ticker: "BAC", companyName: "Bank of America", action: .sold, tradeType: .decreased, amount: 59_100_000, previousAllocation: 1.3, newAllocation: 0.5),
                    WhaleTrade(ticker: "BK", companyName: "Bank of NY Mellon", action: .sold, tradeType: .decreased, amount: 24_100_000, previousAllocation: 2.1, newAllocation: 1.8),
                    WhaleTrade(ticker: "ROKU", companyName: "Roku Inc.", action: .sold, tradeType: .closed, amount: 1_130_000_000, previousAllocation: 1.3, newAllocation: 0)
                ]
            ),
            WhaleTradeGroup(
                date: dateFrom(month: 1, day: 4, year: 2025),
                tradeCount: 12,
                netAction: .bought,
                netAmount: 2_200_000_000,
                insights: ["Broad accumulation across energy and finance sectors"],
                trades: [
                    WhaleTrade(ticker: "OXY", companyName: "Occidental Petroleum", action: .bought, tradeType: .increased, amount: 800_000_000, previousAllocation: 3.2, newAllocation: 4.9),
                    WhaleTrade(ticker: "CVX", companyName: "Chevron", action: .bought, tradeType: .increased, amount: 600_000_000, previousAllocation: 5.1, newAllocation: 6.7),
                    WhaleTrade(ticker: "AAPL", companyName: "Apple Inc.", action: .bought, tradeType: .increased, amount: 500_000_000, previousAllocation: 46.8, newAllocation: 47.8)
                ]
            ),
            WhaleTradeGroup(
                date: dateFrom(month: 12, day: 23, year: 2025),
                tradeCount: 9,
                netAction: .sold,
                netAmount: 4_500_000_000,
                summary: "Significant sold with 3 closed positions in Banking sector",
                insights: [
                    "Significant sold with 3 closed positions in Banking sector",
                    "Reduced exposure to regional banks"
                ],
                trades: [
                    WhaleTrade(ticker: "USB", companyName: "U.S. Bancorp", action: .sold, tradeType: .decreased, amount: 1_200_000_000, previousAllocation: 3.5, newAllocation: 2.1),
                    WhaleTrade(ticker: "BAC", companyName: "Bank of America", action: .sold, tradeType: .decreased, amount: 900_000_000, previousAllocation: 12.1, newAllocation: 11.2)
                ]
            ),
            WhaleTradeGroup(
                date: dateFrom(month: 10, day: 4, year: 2025),
                tradeCount: 9,
                netAction: .sold,
                netAmount: 2_870_000_000,
                trades: [
                    WhaleTrade(ticker: "KHC", companyName: "Kraft Heinz", action: .sold, tradeType: .decreased, amount: 870_000_000, previousAllocation: 4.5, newAllocation: 3.8),
                    WhaleTrade(ticker: "MCO", companyName: "Moody's Corp", action: .sold, tradeType: .decreased, amount: 500_000_000, previousAllocation: 3.2, newAllocation: 2.6)
                ]
            ),
            WhaleTradeGroup(
                date: dateFrom(month: 8, day: 29, year: 2025),
                tradeCount: 11,
                netAction: .bought,
                netAmount: 1_450_000_000,
                trades: [
                    WhaleTrade(ticker: "AAPL", companyName: "Apple Inc.", action: .bought, tradeType: .increased, amount: 650_000_000, previousAllocation: 45.2, newAllocation: 46.8),
                    WhaleTrade(ticker: "AXP", companyName: "American Express", action: .bought, tradeType: .increased, amount: 400_000_000, previousAllocation: 8.8, newAllocation: 9.4)
                ]
            )
        ],
        recentTrades: [],
        behaviorSummary: WhaleBehaviorSummary(
            action: "Accumulating",
            primaryFocus: "energy stocks",
            secondaryAction: "Holding",
            secondaryFocus: "core tech positions"
        ),
        sentimentSummary: "Warren Buffett maintains a conservative, value-driven approach with significant exposure to financial services and technology blue chips. Recent activity shows increased energy sector positioning while maintaining core long-term holdings. His strategy emphasizes quality businesses with strong fundamentals and predictable cash flows.",
        isFollowing: true,
        dataSource: "13f",
        returnLabel: "BRK-B CAGR"
    )

    static let cathieWood = WhaleProfile(
        id: "cathie-wood",
        name: "Cathie Wood",
        title: "ARK Invest CEO",
        description: "Cathie Wood is the founder and CEO of ARK Invest, known for her bold, research-driven approach to disruptive innovation investing. Her firm focuses on companies at the forefront of technological breakthroughs in areas like artificial intelligence, genomics, blockchain, and automation. Unlike traditional value investors, Wood embraces volatility and concentrates her portfolios in high-conviction growth stocks that she believes will reshape industries over the next decade.",
        avatarURL: nil,
        riskProfile: .growthFocused,
        portfolioValue: 14_200_000_000,
        ytdReturn: -8.3,
        sectorExposure: [
            WhaleSectorAllocation(name: "Tech", percentage: 55, colorHex: "3B82F6"),
            WhaleSectorAllocation(name: "Healthcare", percentage: 20, colorHex: "22C55E"),
            WhaleSectorAllocation(name: "Finance", percentage: 15, colorHex: "F97316"),
            WhaleSectorAllocation(name: "Other", percentage: 10, colorHex: "6B7280")
        ],
        currentHoldings: [
            WhaleHolding(ticker: "TSLA", companyName: "Tesla Inc.", allocation: 12.5, changePercent: -2.3),
            WhaleHolding(ticker: "COIN", companyName: "Coinbase", allocation: 8.2, changePercent: 5.1),
            WhaleHolding(ticker: "ROKU", companyName: "Roku Inc.", allocation: 7.8, changePercent: -1.2)
        ],
        recentTradeGroups: [
            WhaleTradeGroup(
                date: Calendar.current.date(byAdding: .day, value: -2, to: Date())!,
                tradeCount: 8,
                netAction: .bought,
                netAmount: 156_000_000,
                summary: "Heavy TSLA accumulation across ARK funds",
                insights: ["Heavy TSLA accumulation across ARK funds"],
                trades: [
                    WhaleTrade(ticker: "TSLA", companyName: "Tesla Inc.", action: .bought, tradeType: .increased, amount: 120_000_000, previousAllocation: 10.5, newAllocation: 12.5),
                    WhaleTrade(ticker: "COIN", companyName: "Coinbase", action: .bought, tradeType: .increased, amount: 36_000_000, previousAllocation: 7.5, newAllocation: 8.2)
                ]
            ),
            WhaleTradeGroup(
                date: Calendar.current.date(byAdding: .day, value: -9, to: Date())!,
                tradeCount: 5,
                netAction: .sold,
                netAmount: 42_000_000,
                trades: [
                    WhaleTrade(ticker: "ROKU", companyName: "Roku Inc.", action: .sold, tradeType: .decreased, amount: 42_000_000, previousAllocation: 8.5, newAllocation: 7.8)
                ]
            )
        ],
        recentTrades: [],
        behaviorSummary: WhaleBehaviorSummary(
            action: "Buying",
            primaryFocus: "innovation stocks",
            secondaryAction: "Reducing",
            secondaryFocus: "mature tech holdings"
        ),
        sentimentSummary: "Cathie Wood continues her focus on disruptive innovation, emphasizing AI, genomics, and blockchain technologies.",
        isFollowing: false,
        dataSource: "13f",
        returnLabel: "ARKK CAGR"
    )
}
