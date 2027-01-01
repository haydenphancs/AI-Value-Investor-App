//
//  HoldersModels.swift
//  ios
//
//  Data models for the Holders tab in Ticker Detail
//  Includes shareholder breakdown and smart money flow data
//

import Foundation
import SwiftUI

// MARK: - Shareholder Breakdown

/// Represents the ownership distribution of a company
struct ShareholderBreakdown: Identifiable {
    let id = UUID()
    let insidersPercent: Double
    let institutionsPercent: Double
    let publicOtherPercent: Double
    /// True when the server could not establish a plausible institutional figure; the
    /// two percentages are then 0.0 placeholders, rendered "—" rather than as facts.
    var institutionsUnknown: Bool = false
    /// The same for the insiders' share, "—" and never 0%.
    var insidersUnknown: Bool = false

    /// Top 10 institutional holders data (legacy)
    let topHolders: [InstitutionalHolder]

    /// Top 10 owners data (institutions and insiders)
    let top10Owners: Top10OwnersData

    init(
        insidersPercent: Double,
        institutionsPercent: Double,
        publicOtherPercent: Double,
        institutionsUnknown: Bool = false,
        insidersUnknown: Bool = false,
        topHolders: [InstitutionalHolder],
        top10Owners: Top10OwnersData
    ) {
        self.insidersPercent = insidersPercent
        self.institutionsPercent = institutionsPercent
        self.publicOtherPercent = publicOtherPercent
        self.institutionsUnknown = institutionsUnknown
        self.insidersUnknown = insidersUnknown
        self.topHolders = topHolders
        self.top10Owners = top10Owners
    }

    // Computed property for validation
    var totalPercent: Double {
        insidersPercent + institutionsPercent + publicOtherPercent
    }

    /// The public holds what the other two leave, so it is unknown as soon as one of them is.
    var publicOtherUnknown: Bool {
        insidersUnknown || institutionsUnknown
    }

    // Formatted strings — always show 1 decimal
    var formattedInsiders: String {
        insidersUnknown ? "—" : String(format: "%.1f%%", insidersPercent)
    }

    var formattedInstitutions: String {
        institutionsUnknown ? "—" : String(format: "%.1f%%", institutionsPercent)
    }

    var formattedPublicOther: String {
        publicOtherUnknown ? "—" : String(format: "%.1f%%", publicOtherPercent)
    }
}

/// Individual institutional holder
struct InstitutionalHolder: Identifiable {
    let id = UUID()
    let name: String
    let sharesHeld: Double
    let percentOwnership: Double
    let changePercent: Double?

    var formattedShares: String {
        if sharesHeld >= 1_000_000_000 {
            return String(format: "%.2fB", sharesHeld / 1_000_000_000)
        } else if sharesHeld >= 1_000_000 {
            return String(format: "%.2fM", sharesHeld / 1_000_000)
        }
        return String(format: "%.0f", sharesHeld)
    }

    var formattedPercent: String {
        formatOwnershipPercent(percentOwnership)
    }

    var formattedChange: String? {
        guard let change = changePercent else { return nil }
        let sign = change >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.1f", change))%"
    }

    var changeColor: Color {
        guard let change = changePercent else { return AppColors.textSecondary }
        return change >= 0 ? AppColors.bullish : AppColors.bearish
    }
}

// MARK: - Smart Money Tab Types

// NAMING (canonical): the `hedgeFunds` case is FMP 13F institutional-ownership
// data, and its raw value — the user-facing label — is "Institutions", NOT
// "Hedge Funds". This is the source of the `hedgeFund*` / `hedge_fund_*` naming
// used app-wide (report DTOs/models, ReportConsensusBar, backend holders_service,
// the `hedge_fund_quarters` table). Wherever the code says "hedge fund", the
// screen shows "Institutions".
enum SmartMoneyTab: String, CaseIterable {
    case insider = "Insider"
    case hedgeFunds = "Institutions"  // code name `hedgeFunds` → UI label "Institutions"
    case congress = "Congress"
}

// MARK: - Stock Price Data Point

/// Stock price data for a specific month (for comparison with smart money activity)
struct StockPriceDataPoint: Identifiable {
    let id = UUID()
    let month: String
    let price: Double  // Closing price for the month

    var formattedPrice: String {
        String(format: "$%.2f", price)
    }
}

// MARK: - Daily Price Data Point

/// Daily stock price for detailed smart money price chart
struct DailyPricePoint: Identifiable {
    let id = UUID()
    let date: String   // "YYYY-MM-DD"
    let price: Double
}

// MARK: - Smart Money Flow Data

/// Monthly smart money flow data point
struct SmartMoneyFlowDataPoint: Identifiable {
    let id = UUID()
    let month: String
    let buyVolume: Double   // In millions
    let sellVolume: Double  // In millions
    let hasActivity: Bool   // False when both buy and sell are 0
    // Real 13F signals (hedge-fund chart only; nil for insider/congress & legacy).
    let netShares: Double?  // Real net share change (millions); preferred over buy−sell
    let buyersCount: Int?   // Real # institutions that added
    let sellersCount: Int?  // Real # institutions that trimmed

    init(month: String, buyVolume: Double, sellVolume: Double, hasActivity: Bool = true,
         netShares: Double? = nil, buyersCount: Int? = nil, sellersCount: Int? = nil) {
        self.month = month
        self.buyVolume = buyVolume
        self.sellVolume = sellVolume
        self.hasActivity = hasActivity
        self.netShares = netShares
        self.buyersCount = buyersCount
        self.sellersCount = sellersCount
    }

    /// Real net when present (from FMP), else derived from buy−sell (legacy/other tabs).
    var netFlow: Double {
        netShares ?? (buyVolume - sellVolume)
    }

    var isPositiveNet: Bool {
        netFlow >= 0
    }

    var formattedNetFlow: String {
        let sign = netFlow >= 0 ? "+" : ""
        if abs(netFlow) >= 1000 {
            return "\(sign)\(String(format: "%.1f", netFlow / 1000))B"
        }
        return "\(sign)\(String(format: "%.1f", netFlow))M"
    }
}

/// Unit a smart-money flow's BARS are denominated in.
///
/// Hedge-fund (13F) and insider (Form 4) bars are SHARES — both report exact share
/// counts, and share counts are comparable across periods where dollars are distorted by
/// price drift. Congress is dollars (the STOCK Act discloses ranges, never share counts).
/// (This comment previously claimed insider flow was dollars; the mapper has always set
/// `.shares` for it, so the prose was simply wrong. The insider VERDICT is now dollars —
/// see `SmartMoneyFlowSummary.netFlowUsdMillions` — but the bars are not.)
enum SmartMoneyFlowUnit {
    case dollars
    case shares
}

/// Summary of smart money activity
struct SmartMoneyFlowSummary {
    let totalNetFlow: Double  // Total net (millions of $ or millions of shares)
    let totalBuy: Double      // Total buy (millions of $ or millions of shares)
    let totalSell: Double     // Total sell (millions of $ or millions of shares)
    let isPositive: Bool
    let periodDescription: String  // e.g., "12-Month"
    var unit: SmartMoneyFlowUnit = .dollars

    /// Dollar totals, sent for the INSIDER tab only.
    ///
    /// When present these are the VERDICT — the badge's value, sign, arrow and colour —
    /// while the CHART BARS stay in `unit` (millions of shares). The split is deliberate:
    /// Form 4 reports exact share counts, and a trade whose price FMP omits would
    /// silently disappear from a dollar-denominated chart; but economic significance is
    /// what the verdict should express, and `TickerReportView` has always judged insider
    /// sentiment on net dollar value. While this card judged on shares the two screens
    /// could state OPPOSITE conclusions for one ticker — buy 1M shares at $1, sell 100K
    /// at $50 reads "Net Buy 900K shares" (green) here and "Net Selling / critical" (red)
    /// there. Nil for the Institutions and Congress tabs, and from an older backend, in
    /// which case everything below falls back to the share-denominated behaviour.
    var netFlowUsdMillions: Double? = nil
    var totalBuyUsdMillions: Double? = nil
    var totalSellUsdMillions: Double? = nil
    /// The dollars above hold a trade valued at its close: printed with "~", never as filed.
    var usdEstimated: Bool = false

    /// The number the badge actually PRINTS, and the unit it prints it in.
    private var verdict: (value: Double, unit: SmartMoneyFlowUnit) {
        if let usd = netFlowUsdMillions { return (usd, .dollars) }
        return (totalNetFlow, unit)
    }

    /// SINGLE source of truth for the badge's sign, arrow and colour.
    ///
    /// Previously the printed sign came from `totalNetFlow >= 0` while the arrow
    /// and colour came from the separate wire field `isPositive`, which the
    /// backend computes from the UNROUNDED net. Python's `round(-0.002, 2)` is
    /// `-0.0`, and `-0.0 >= 0` is `true` in IEEE-754, so the two halves of one
    /// badge disagreed: a red `arrow.down` immediately followed by red text
    /// reading "+0.00M shares". Deriving everything from the value we actually
    /// PRINT makes that impossible. Exactly-flat is its own state — `isPositive`
    /// is `net >= 0`, so a genuinely flat series was being painted bullish green.
    private var direction: Int {
        let v = verdict.value
        if v > 0 { return 1 }
        if v < 0 { return -1 }
        return 0
    }

    var formattedNetFlow: String {
        let sign = direction < 0 ? "-" : (direction > 0 ? "+" : "")
        let mark = usdEstimated && verdict.unit == .dollars ? "~" : ""
        return mark + sign + Self.formatMagnitude(verdict.value, unit: verdict.unit)
    }

    var formattedBuy: String {
        let mark = usdEstimated && totalBuyUsdMillions != nil ? "~" : ""
        return mark + Self.formatMagnitude(totalBuyUsdMillions ?? totalBuy,
                                           unit: totalBuyUsdMillions != nil ? .dollars : unit)
    }

    var formattedSell: String {
        let mark = usdEstimated && totalSellUsdMillions != nil ? "~" : ""
        return mark + Self.formatMagnitude(totalSellUsdMillions ?? totalSell,
                                           unit: totalSellUsdMillions != nil ? .dollars : unit)
    }

    /// The signed value the badge prints — dollars for Insider, the bars' unit
    /// otherwise. Anything deriving a tone or a colour must use THIS, never
    /// `totalNetFlow`, or it describes a different number than the one on screen.
    var verdictValue: Double { verdict.value }

    /// What the chart's own axis is denominated in — always the BARS' unit, never the
    /// verdict's. Kept separate so a dollar verdict can never relabel a share axis.
    var barUnit: SmartMoneyFlowUnit { unit }

    /// Unit-aware magnitude label — mirrors `formattedNetFlow`'s unit switch so a
    /// share-denominated total isn't mislabeled with a "$" (37.35B shares would
    /// otherwise read "$37.35B").
    ///
    /// Values are in MILLIONS. The sub-1M branches are load-bearing: a 12-month
    /// insider total of 2,000 shares arrives as 0.002 and a small congressional
    /// disclosure as 0.008 ($8K) — with only a `>= 1000` (B) branch both
    /// collapsed to "0.00M shares" / "$0.00M" in the headline badge while the
    /// chart below drew a visible bar and Recent Activities printed the same
    /// trade as "2K shares" / "$8K". Mirrors the sibling formatters
    /// `InsiderActivitySummary.formatShares` and
    /// `CongressActivitySummary.formattedNetFlow`, which already branch this way.
    fileprivate static func formatMagnitude(_ value: Double, unit: SmartMoneyFlowUnit) -> String {
        let mag = abs(value)
        switch unit {
        case .dollars:
            if mag >= 1000 { return "$\(String(format: "%.2f", mag / 1000))B" }
            if mag >= 1 { return "$\(String(format: "%.2f", mag))M" }
            if mag >= 0.001 { return "$\(String(format: "%.0f", mag * 1000))K" }
            return "$\(String(format: "%.0f", mag * 1_000_000))"
        case .shares:
            let shares = (mag * 1_000_000).rounded()
            if shares >= 1e9 { return String(format: "%.2fB shares", shares / 1e9) }
            if shares >= 1e6 { return String(format: "%.2fM shares", shares / 1e6) }
            if shares >= 1e3 { return String(format: "%.0fK shares", shares / 1e3) }
            return String(format: "%.0f shares", shares)
        }
    }

    var flowColor: Color {
        switch direction {
        case 1: return AppColors.bullish
        case -1: return AppColors.bearish
        default: return AppColors.textSecondary
        }
    }

    var flowIcon: String {
        switch direction {
        case 1: return "arrow.up"
        case -1: return "arrow.down"
        default: return "minus"
        }
    }
}

/// Complete smart money data for a specific tab (Insider/Hedge Funds/Congress)
struct SmartMoneyData: Identifiable {
    let id = UUID()
    let tab: SmartMoneyTab
    let priceData: [StockPriceDataPoint]  // Stock price for comparison
    let dailyPrices: [DailyPricePoint]    // Daily prices for detailed chart
    let flowData: [SmartMoneyFlowDataPoint]
    let summary: SmartMoneyFlowSummary
    /// The tab's source fetch FAILED for this build (the Insider tab): its zero bars are a
    /// placeholder, so the tab says "couldn't be loaded", never "no activity".
    var isUnavailable: Bool = false
}

// MARK: - Combined Holders Data

struct HoldersData {
    let shareholderBreakdown: ShareholderBreakdown
    let insiderData: SmartMoneyData
    let hedgeFundsData: SmartMoneyData
    let congressData: SmartMoneyData
    let recentActivities: RecentActivitiesData
    /// Congress is Pro/Max: when true the server has withheld `congressData` and the
    /// Congress rows of `recentActivities`, and the card shows the locked stub instead
    /// of an empty chart. Defaulted `var`s keep the memberwise init used by `sampleData`.
    var isCongressLocked: Bool = false
    var congressTierRequired: String? = nil

    func smartMoneyData(for tab: SmartMoneyTab) -> SmartMoneyData {
        switch tab {
        case .insider:
            return insiderData
        case .hedgeFunds:
            return hedgeFundsData
        case .congress:
            return congressData
        }
    }
}

// MARK: - Sample Data

extension ShareholderBreakdown {
    static let sampleData = ShareholderBreakdown(
        insidersPercent: 12,
        institutionsPercent: 55,
        publicOtherPercent: 33,
        topHolders: InstitutionalHolder.sampleData,
        top10Owners: Top10OwnersData.sampleData
    )
}

extension InstitutionalHolder {
    static let sampleData: [InstitutionalHolder] = [
        InstitutionalHolder(name: "The Vanguard Group", sharesHeld: 1_340_000_000, percentOwnership: 8.61, changePercent: 0.3),
        InstitutionalHolder(name: "BlackRock Inc.", sharesHeld: 1_080_000_000, percentOwnership: 6.94, changePercent: -0.2),
        InstitutionalHolder(name: "Berkshire Hathaway", sharesHeld: 905_000_000, percentOwnership: 5.82, changePercent: 0.0),
        InstitutionalHolder(name: "State Street Corp", sharesHeld: 625_000_000, percentOwnership: 4.02, changePercent: 0.5),
        InstitutionalHolder(name: "FMR LLC", sharesHeld: 420_000_000, percentOwnership: 2.70, changePercent: -0.8),
        InstitutionalHolder(name: "Geode Capital Management", sharesHeld: 310_000_000, percentOwnership: 1.99, changePercent: 0.1),
        InstitutionalHolder(name: "Morgan Stanley", sharesHeld: 285_000_000, percentOwnership: 1.83, changePercent: 1.2),
        InstitutionalHolder(name: "Northern Trust Corp", sharesHeld: 245_000_000, percentOwnership: 1.57, changePercent: -0.3),
        InstitutionalHolder(name: "Bank of America Corp", sharesHeld: 198_000_000, percentOwnership: 1.27, changePercent: 0.4),
        InstitutionalHolder(name: "JP Morgan Chase", sharesHeld: 175_000_000, percentOwnership: 1.12, changePercent: 0.6)
    ]
}

extension StockPriceDataPoint {
    /// Sample stock price data (AAPL-like prices for 12 months)
    static let sampleData: [StockPriceDataPoint] = [
        StockPriceDataPoint(month: "02/2025", price: 155.30),
        StockPriceDataPoint(month: "03/2025", price: 158.20),
        StockPriceDataPoint(month: "04/2025", price: 162.40),
        StockPriceDataPoint(month: "05/2025", price: 165.10),
        StockPriceDataPoint(month: "06/2025", price: 168.50),
        StockPriceDataPoint(month: "07/2025", price: 170.80),
        StockPriceDataPoint(month: "08/2025", price: 171.20),
        StockPriceDataPoint(month: "09/2025", price: 168.90),
        StockPriceDataPoint(month: "10/2025", price: 165.80),
        StockPriceDataPoint(month: "11/2025", price: 170.50),
        StockPriceDataPoint(month: "12/2025", price: 175.20),
        StockPriceDataPoint(month: "01/2026", price: 178.42)
    ]
}

extension StockPriceDataPoint {
    /// Quarterly price data for hedge fund chart (8 quarters, 2 years)
    static let hedgeFundQuarterlySampleData: [StockPriceDataPoint] = [
        StockPriceDataPoint(month: "Q2\n'24", price: 192.50),
        StockPriceDataPoint(month: "Q3\n'24", price: 228.80),
        StockPriceDataPoint(month: "Q4\n'24", price: 248.20),
        StockPriceDataPoint(month: "Q1\n'25", price: 232.10),
        StockPriceDataPoint(month: "Q2\n'25", price: 214.30),
        StockPriceDataPoint(month: "Q3\n'25", price: 228.50),
        StockPriceDataPoint(month: "Q4\n'25", price: 255.40),
        StockPriceDataPoint(month: "Q1\n'26", price: 242.80)
    ]
}

extension SmartMoneyFlowDataPoint {
    static let insiderSampleData: [SmartMoneyFlowDataPoint] = [
        SmartMoneyFlowDataPoint(month: "02/2025", buyVolume: 10.2, sellVolume: 6.5),
        SmartMoneyFlowDataPoint(month: "03/2025", buyVolume: 7.8, sellVolume: 9.2),
        SmartMoneyFlowDataPoint(month: "04/2025", buyVolume: 8.5, sellVolume: 12.3),
        SmartMoneyFlowDataPoint(month: "05/2025", buyVolume: 11.2, sellVolume: 5.8),
        SmartMoneyFlowDataPoint(month: "06/2025", buyVolume: 12.5, sellVolume: 8.2),
        SmartMoneyFlowDataPoint(month: "07/2025", buyVolume: 6.9, sellVolume: 10.5),
        SmartMoneyFlowDataPoint(month: "08/2025", buyVolume: 8.3, sellVolume: 11.1),
        SmartMoneyFlowDataPoint(month: "09/2025", buyVolume: 9.5, sellVolume: 7.2),
        SmartMoneyFlowDataPoint(month: "10/2025", buyVolume: 14.7, sellVolume: 7.5),
        SmartMoneyFlowDataPoint(month: "11/2025", buyVolume: 10.8, sellVolume: 8.9),
        SmartMoneyFlowDataPoint(month: "12/2025", buyVolume: 13.2, sellVolume: 6.1),
        SmartMoneyFlowDataPoint(month: "01/2026", buyVolume: 16.2, sellVolume: 7.9)
    ]

    /// One dominant month dwarfing the rest — models the real ORCL case
    /// (Safra Catz's ~8.7M-share June-2025 sale, ~96% of the 12-mo total,
    /// among otherwise sub-150K months). Exercises the chart's outlier clip
    /// + value-label path. Values are millions of shares.
    static let insiderOutlierSampleData: [SmartMoneyFlowDataPoint] = [
        SmartMoneyFlowDataPoint(month: "06/2025", buyVolume: 0.0, sellVolume: 8.72),
        SmartMoneyFlowDataPoint(month: "07/2025", buyVolume: 0.0005, sellVolume: 0.013),
        SmartMoneyFlowDataPoint(month: "08/2025", buyVolume: 0.0, sellVolume: 0.016),
        SmartMoneyFlowDataPoint(month: "09/2025", buyVolume: 0.0, sellVolume: 0.085),
        SmartMoneyFlowDataPoint(month: "10/2025", buyVolume: 0.0, sellVolume: 0.119),
        SmartMoneyFlowDataPoint(month: "11/2025", buyVolume: 0.0, sellVolume: 0.0),
        SmartMoneyFlowDataPoint(month: "12/2025", buyVolume: 0.0, sellVolume: 0.027),
        SmartMoneyFlowDataPoint(month: "01/2026", buyVolume: 0.0, sellVolume: 0.035),
        SmartMoneyFlowDataPoint(month: "02/2026", buyVolume: 0.0, sellVolume: 0.010),
        SmartMoneyFlowDataPoint(month: "03/2026", buyVolume: 0.0, sellVolume: 0.0),
        SmartMoneyFlowDataPoint(month: "04/2026", buyVolume: 0.0, sellVolume: 0.015),
        SmartMoneyFlowDataPoint(month: "05/2026", buyVolume: 0.0, sellVolume: 0.0)
    ]

    static let hedgeFundsSampleData: [SmartMoneyFlowDataPoint] = [
        SmartMoneyFlowDataPoint(month: "Q2\n'24", buyVolume: 4200, sellVolume: 3520),
        SmartMoneyFlowDataPoint(month: "Q3\n'24", buyVolume: 3850, sellVolume: 4210),
        SmartMoneyFlowDataPoint(month: "Q4\n'24", buyVolume: 5210, sellVolume: 4130),
        SmartMoneyFlowDataPoint(month: "Q1\n'25", buyVolume: 4890, sellVolume: 3250),
        SmartMoneyFlowDataPoint(month: "Q2\n'25", buyVolume: 4520, sellVolume: 3850),
        SmartMoneyFlowDataPoint(month: "Q3\n'25", buyVolume: 3980, sellVolume: 4520),
        SmartMoneyFlowDataPoint(month: "Q4\n'25", buyVolume: 5120, sellVolume: 3680),
        SmartMoneyFlowDataPoint(month: "Q1\n'26", buyVolume: 5580, sellVolume: 3120)
    ]

    static let congressSampleData: [SmartMoneyFlowDataPoint] = [
        SmartMoneyFlowDataPoint(month: "02/2025", buyVolume: 1.8, sellVolume: 1.2),
        SmartMoneyFlowDataPoint(month: "03/2025", buyVolume: 2.1, sellVolume: 1.8),
        SmartMoneyFlowDataPoint(month: "04/2025", buyVolume: 2.5, sellVolume: 3.1),
        SmartMoneyFlowDataPoint(month: "05/2025", buyVolume: 3.2, sellVolume: 1.5),
        SmartMoneyFlowDataPoint(month: "06/2025", buyVolume: 2.1, sellVolume: 1.5),
        SmartMoneyFlowDataPoint(month: "07/2025", buyVolume: 1.5, sellVolume: 2.8),
        SmartMoneyFlowDataPoint(month: "08/2025", buyVolume: 3.2, sellVolume: 0.8),
        SmartMoneyFlowDataPoint(month: "09/2025", buyVolume: 2.8, sellVolume: 1.9),
        SmartMoneyFlowDataPoint(month: "10/2025", buyVolume: 1.8, sellVolume: 2.9),
        SmartMoneyFlowDataPoint(month: "11/2025", buyVolume: 3.5, sellVolume: 1.2),
        SmartMoneyFlowDataPoint(month: "12/2025", buyVolume: 2.9, sellVolume: 2.1),
        SmartMoneyFlowDataPoint(month: "01/2026", buyVolume: 3.9, sellVolume: 1.4)
    ]
}

extension SmartMoneyData {
    static let insiderSampleData = SmartMoneyData(
        tab: .insider,
        priceData: StockPriceDataPoint.sampleData,
        dailyPrices: [],
        flowData: SmartMoneyFlowDataPoint.insiderSampleData,
        summary: SmartMoneyFlowSummary(
            totalNetFlow: 8.27,
            totalBuy: 129.8,
            totalSell: 121.53,
            isPositive: true,
            periodDescription: "12-Month"
        )
    )

    static let hedgeFundsSampleData = SmartMoneyData(
        tab: .hedgeFunds,
        priceData: StockPriceDataPoint.hedgeFundQuarterlySampleData,
        dailyPrices: [],
        flowData: SmartMoneyFlowDataPoint.hedgeFundsSampleData,
        summary: SmartMoneyFlowSummary(
            totalNetFlow: 4990,
            totalBuy: 37350,
            totalSell: 32360,
            isPositive: true,
            periodDescription: "2-Year"
        )
    )

    static let congressSampleData = SmartMoneyData(
        tab: .congress,
        priceData: StockPriceDataPoint.sampleData,
        dailyPrices: [],
        flowData: SmartMoneyFlowDataPoint.congressSampleData,
        summary: SmartMoneyFlowSummary(
            totalNetFlow: 7.4,
            totalBuy: 31.3,
            totalSell: 23.9,
            isPositive: true,
            periodDescription: "12-Month"
        )
    )
}

extension HoldersData {
    static let sampleData = HoldersData(
        shareholderBreakdown: ShareholderBreakdown.sampleData,
        insiderData: SmartMoneyData.insiderSampleData,
        hedgeFundsData: SmartMoneyData.hedgeFundsSampleData,
        congressData: SmartMoneyData.congressSampleData,
        recentActivities: RecentActivitiesData.sampleData
    )
}

// MARK: - Holders Colors

/// Centralized colors for the Holders tab
struct HoldersColors {
    // Shareholder breakdown colors
    static let insiders = AppColors.caution       // Orange/Amber
    static let institutions = AppColors.primaryBlue  // Blue
    static let publicOther = AppColors.growthSectorGray    // Gray

    // Smart money flow colors
    static let buyVolume = AppColors.bullish         // Green
    static let sellVolume = AppColors.bearish        // Red
    static let flowLine = AppColors.primaryBlue      // Blue for cumulative flow line
}

// MARK: - Top 10 Owner Tab

enum Top10OwnerTab: String, CaseIterable {
    case institutions = "Institutions"
    case insiders = "Insiders"
}

// MARK: - Top Institution Owner

/// Represents a top institutional owner
struct TopInstitution: Identifiable {
    let id = UUID()
    let rank: Int
    let name: String
    let category: String  // e.g., "Asset Management", "Investment Banking"
    let valueInBillions: Double
    let percentOwnership: Double

    /// "$14.5B", "$460.2M", "$65.3K": whole millions made every stake under half a million "$0M".
    var formattedValue: String {
        SignalDollarFormat.compact(valueInBillions * 1_000_000_000)
    }

    var formattedPercent: String {
        formatOwnershipPercent(percentOwnership)
    }
}

// MARK: - Top Insider Owner

/// Represents a top insider owner
struct TopInsider: Identifiable {
    let id = UUID()
    let rank: Int
    let name: String
    let title: String  // e.g., "CEO", "CFO", "Director"
    let valueInMillions: Double
    let percentOwnership: Double

    /// "—" when the server had no price to value the shares with (it sends 0).
    var formattedValue: String {
        SignalDollarFormat.compact(valueInMillions * 1_000_000)
    }

    var formattedPercent: String {
        formatOwnershipPercent(percentOwnership)
    }
}

/// Adaptive decimal formatting — shows enough precision so small values never display as 0.00%
private func formatOwnershipPercent(_ value: Double) -> String {
    if value >= 1 {
        return String(format: "%.1f%%", value)
    } else if value >= 0.01 {
        return String(format: "%.2f%%", value)
    } else if value >= 0.001 {
        return String(format: "%.3f%%", value)
    } else if value > 0 {
        return String(format: "%.4f%%", value)
    }
    return "0.00%"
}

// MARK: - Top 10 Owners Data

struct Top10OwnersData {
    let institutions: [TopInstitution]
    let insiders: [TopInsider]
}

// MARK: - Top 10 Sample Data

extension TopInstitution {
    static let sampleData: [TopInstitution] = [
        TopInstitution(rank: 1, name: "Vanguard Group Inc", category: "Asset Management", valueInBillions: 14.5, percentOwnership: 5.2),
        TopInstitution(rank: 2, name: "BlackRock Fund Advisors", category: "Investment Management", valueInBillions: 12.8, percentOwnership: 4.6),
        TopInstitution(rank: 3, name: "State Street Corporation", category: "Financial Services", valueInBillions: 9.2, percentOwnership: 3.3),
        TopInstitution(rank: 4, name: "Fidelity Management", category: "Mutual Funds", valueInBillions: 8.7, percentOwnership: 3.1),
        TopInstitution(rank: 5, name: "Geode Capital Management", category: "Investment Advisor", valueInBillions: 6.4, percentOwnership: 2.3),
        TopInstitution(rank: 6, name: "Northern Trust Corporation", category: "Wealth Management", valueInBillions: 5.9, percentOwnership: 2.1),
        TopInstitution(rank: 7, name: "Morgan Stanley", category: "Investment Banking", valueInBillions: 5.1, percentOwnership: 1.8),
        TopInstitution(rank: 8, name: "JPMorgan Chase & Co", category: "Commercial Banking", valueInBillions: 4.7, percentOwnership: 1.7),
        TopInstitution(rank: 9, name: "Bank of America Corporation", category: "Financial Services", valueInBillions: 4.3, percentOwnership: 1.5),
        TopInstitution(rank: 10, name: "Goldman Sachs Group Inc", category: "Investment Banking", valueInBillions: 3.8, percentOwnership: 1.4)
    ]
}

extension TopInsider {
    static let sampleData: [TopInsider] = [
        TopInsider(rank: 1, name: "Tim Cook", title: "Chief Executive Officer", valueInMillions: 1850.5, percentOwnership: 0.66),
        TopInsider(rank: 2, name: "Arthur D. Levinson", title: "Chairman of the Board", valueInMillions: 892.3, percentOwnership: 0.32),
        TopInsider(rank: 3, name: "Jeff Williams", title: "Chief Operating Officer", valueInMillions: 645.8, percentOwnership: 0.23),
        TopInsider(rank: 4, name: "Luca Maestri", title: "Chief Financial Officer", valueInMillions: 421.2, percentOwnership: 0.15),
        TopInsider(rank: 5, name: "Katherine Adams", title: "General Counsel & SVP", valueInMillions: 312.5, percentOwnership: 0.11),
        TopInsider(rank: 6, name: "Deirdre O'Brien", title: "SVP Retail + People", valueInMillions: 285.4, percentOwnership: 0.10),
        TopInsider(rank: 7, name: "Craig Federighi", title: "SVP Software Engineering", valueInMillions: 268.9, percentOwnership: 0.10),
        TopInsider(rank: 8, name: "John Ternus", title: "SVP Hardware Engineering", valueInMillions: 245.1, percentOwnership: 0.09),
        TopInsider(rank: 9, name: "Greg Joswiak", title: "SVP Worldwide Marketing", valueInMillions: 198.7, percentOwnership: 0.07),
        TopInsider(rank: 10, name: "James A. Bell", title: "Independent Director", valueInMillions: 156.2, percentOwnership: 0.06)
    ]
}

extension Top10OwnersData {
    static let sampleData = Top10OwnersData(
        institutions: TopInstitution.sampleData,
        insiders: TopInsider.sampleData
    )
}

// MARK: - Shared Date Formatters (avoid per-render instantiation)

private enum HoldersDateFormatters {
    static let displayFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "MM/dd/yyyy"
        f.locale = Locale(identifier: "en_US_POSIX")
        return f
    }()

    static let isoFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd"
        f.locale = Locale(identifier: "en_US_POSIX")
        return f
    }()
}

// MARK: - Recent Activities Tab

enum RecentActivitiesTab: String, CaseIterable {
    case insiders = "Insiders"
    case institutions = "Institutions"
    case congress = "Congress"
}

// MARK: - Recent Activities Sort Option

enum RecentActivitiesSortOption: String, CaseIterable {
    case byValue = "By Value ($)"
    case byDate = "By Date"
}

// MARK: - Institutional Activity

/// Represents a recent institutional trading activity
struct InstitutionalActivity: Identifiable {
    let id = UUID()
    let institutionName: String
    let category: String  // e.g., "Asset Management", "Investment Banking"
    let date: Date
    let changeInMillions: Double  // Positive = bought, Negative = sold
    let changePercent: Double
    let totalHeldInBillions: Double
    // Brand-new position this quarter (prev held 0). Defaulted so sample/mock
    // construction sites don't need to set it.
    var isNewPosition: Bool = false

    var isPositive: Bool {
        changeInMillions >= 0
    }

    var formattedChange: String {
        let sign = changeInMillions >= 0 ? "+" : "-"
        let amount = abs(changeInMillions)
        if amount >= 1000 {
            return "\(sign)$\(String(format: "%.2f", amount / 1000))B"
        }
        if amount >= 1 {
            return "\(sign)$\(String(format: "%.2f", amount))M"
        }
        return sign + Self.dollars(amount * 1_000_000)
    }

    var formattedChangePercent: String {
        // A new position is FMP's "+100%" — show "New" so it doesn't read as
        // "the stake doubled".
        if isNewPosition { return "New" }
        let sign = changePercent >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.2f", changePercent))%"
    }

    var formattedTotalHeld: String {
        "Held: \(Self.dollars(totalHeldInBillions * 1_000_000_000))"
    }

    /// Nothing held or changed is "$0" here, not the "—" of an unknown amount.
    private static func dollars(_ amount: Double) -> String {
        amount > 0 ? SignalDollarFormat.compact(amount) : "$0"
    }

    var formattedDate: String {
        HoldersDateFormatters.displayFormatter.string(from: date)
    }

    var changeColor: Color {
        isPositive ? AppColors.bullish : AppColors.bearish
    }
}

// MARK: - Recent Activities Flow Summary

/// The newest filed 13F quarter over all institutions.
///
/// Filings show what an institution holds at the end of a quarter, never what it bought and sold
/// in between. So there is a net and the number of institutions on each side, and no amount
/// bought or sold: the "In Flow" and "Out Flow" shown until 2026-12-28 were estimated.
struct RecentActivitiesFlowSummary {
    let periodDescription: String  // e.g., "Oct - Dec 2025"
    let quarterDescription: String  // e.g., "Q4"
    /// Net change in shares held over the quarter, at its closing price ($B). nil = not known.
    let netFlowInBillions: Double?
    /// Institutions that opened or added to a position, and that trimmed or closed one. nil =
    /// not known (a stock split makes nearly every holder look as if it had added).
    var institutionsAdded: Int? = nil
    var institutionsTrimmed: Int? = nil
    /// The quarter's total couldn't be read: the net adds up only the institutions listed below.
    var listedHoldersOnly: Bool = false

    /// Quarter + year for the header, e.g. "Q1 2026". Year is the trailing token
    /// of `periodDescription` ("Jan - Mar 2026"); falls back to the quarter alone
    /// if the year can't be parsed.
    var quarterYearDescription: String {
        if let year = periodDescription.split(separator: " ").last, year.count == 4 {
            return "\(quarterDescription) \(year)"
        }
        return quarterDescription
    }

    var netFlowLabel: String {
        listedHoldersOnly
            ? "\(quarterDescription) Net Flow of the holders below:"
            : "\(quarterDescription) Net Flow:"
    }

    /// "+ $12.20B", "- $40M", "+ $350K" — most companies' quarterly flow is far under $1B.
    /// nil = nothing known, so nothing is printed.
    var formattedNetFlow: String? {
        guard let net = netFlowInBillions, net.isFinite else { return nil }
        let mag: Double = abs(net)
        guard mag > 0 else { return "$0" }
        let sign: String = net > 0 ? "+ " : "- "
        if mag >= 0.9995 { return sign + String(format: "$%.2fB", mag) }
        if mag >= 0.0009995 { return sign + String(format: "$%.0fM", mag * 1000) }
        return sign + String(format: "$%.0fK", mag * 1_000_000)
    }

    var netFlowColor: Color {
        guard let net = netFlowInBillions, net != 0 else { return AppColors.textSecondary }
        return net > 0 ? AppColors.bullish : AppColors.bearish
    }
}

// MARK: - Recent Activities Data

struct RecentActivitiesData {
    let institutionalFlowSummary: RecentActivitiesFlowSummary
    let institutionalActivities: [InstitutionalActivity]
    let insiderActivities: InsiderActivitiesData
    let congressActivities: CongressActivitiesData

    func sortedInstitutionalActivities(by option: RecentActivitiesSortOption) -> [InstitutionalActivity] {
        switch option {
        case .byValue:
            return institutionalActivities.sorted { abs($0.changeInMillions) > abs($1.changeInMillions) }
        case .byDate:
            return institutionalActivities.sorted { $0.date > $1.date }
        }
    }
}

// MARK: - Recent Activities Sample Data

extension RecentActivitiesFlowSummary {
    static let sampleData = RecentActivitiesFlowSummary(
        periodDescription: "Oct - Dec 2025",
        quarterDescription: "Q4",
        netFlowInBillions: 0.3,
        institutionsAdded: 2417,
        institutionsTrimmed: 1905
    )
}

extension InstitutionalActivity {
    static func createDate(_ month: Int, _ day: Int, _ year: Int) -> Date {
        var components = DateComponents()
        components.month = month
        components.day = day
        components.year = year
        return Calendar.current.date(from: components) ?? Date()
    }

    static let sampleData: [InstitutionalActivity] = [
        InstitutionalActivity(
            institutionName: "Vanguard Group Inc",
            category: "Asset Management",
            date: createDate(12, 30, 2025),
            changeInMillions: 49.43,
            changePercent: 0.34,
            totalHeldInBillions: 14.5
        ),
        InstitutionalActivity(
            institutionName: "BlackRock Fund Advisors",
            category: "Investment Management",
            date: createDate(11, 14, 2025),
            changeInMillions: 15.90,
            changePercent: 0.54,
            totalHeldInBillions: 11.5
        ),
        InstitutionalActivity(
            institutionName: "State Street Corporation",
            category: "Financial Services",
            date: createDate(12, 20, 2025),
            changeInMillions: -10.40,
            changePercent: -0.24,
            totalHeldInBillions: 5.0
        ),
        InstitutionalActivity(
            institutionName: "Fidelity Management",
            category: "Mutual Funds",
            date: createDate(12, 10, 2025),
            changeInMillions: 9.30,
            changePercent: 0.21,
            totalHeldInBillions: 4.8
        ),
        InstitutionalActivity(
            institutionName: "Morgan Stanley",
            category: "Financial Services",
            date: createDate(12, 20, 2025),
            changeInMillions: 7.30,
            changePercent: 0.18,
            totalHeldInBillions: 4.5
        ),
        InstitutionalActivity(
            institutionName: "JPMorgan Chase & Co",
            category: "Commercial Banking",
            date: createDate(10, 25, 2025),
            changeInMillions: -4.40,
            changePercent: -0.34,
            totalHeldInBillions: 3.4
        ),
        InstitutionalActivity(
            institutionName: "Goldman Sachs Group",
            category: "Investment Banking",
            date: createDate(11, 28, 2025),
            changeInMillions: 12.80,
            changePercent: 0.42,
            totalHeldInBillions: 3.2
        ),
        InstitutionalActivity(
            institutionName: "Northern Trust Corp",
            category: "Wealth Management",
            date: createDate(12, 5, 2025),
            changeInMillions: -8.50,
            changePercent: -0.28,
            totalHeldInBillions: 2.8
        )
    ]
}

extension RecentActivitiesData {
    static let sampleData = RecentActivitiesData(
        institutionalFlowSummary: RecentActivitiesFlowSummary.sampleData,
        institutionalActivities: InstitutionalActivity.sampleData,
        insiderActivities: InsiderActivitiesData.sampleData,
        congressActivities: CongressActivitiesData.sampleData
    )
}

// MARK: - Insider Activity Transaction Type

/// Type of insider transaction with informative classification
enum InsiderTransactionType: String, CaseIterable {
    case informativeBuy = "Informative Buy"
    case informativeSell = "Informative Sell"
    case uninformativeBuy = "Uninformative Buy"
    case uninformativeSell = "Uninformative Sell"

    var isBuy: Bool {
        self == .informativeBuy || self == .uninformativeBuy
    }

    var isInformative: Bool {
        self == .informativeBuy || self == .informativeSell
    }

    var color: Color {
        switch self {
        case .informativeBuy:
            return AppColors.bullish
        case .informativeSell:
            return AppColors.bearish
        case .uninformativeBuy, .uninformativeSell:
            return AppColors.textSecondary
        }
    }

    var valueColor: Color {
        isBuy ? AppColors.bullish : AppColors.bearish
    }
}

// MARK: - Insider Activity Filter Option

enum InsiderActivityFilterOption: String, CaseIterable {
    case all = "All"
    case informative = "Informative"
}

// MARK: - Insider Activity

/// Represents a recent insider trading activity
struct InsiderActivity: Identifiable {
    let id = UUID()
    let name: String  // e.g., "Tim Cook"
    let title: String  // e.g., "CEO"
    let date: Date
    let changeInMillions: Double  // Positive = bought, Negative = sold
    let transactionType: InsiderTransactionType
    let priceAtTransaction: Double
    /// The price is the trade-date close, because the filing showed none.
    var priceEstimated: Bool = false

    var isPositive: Bool {
        changeInMillions >= 0
    }

    // Insider change is in millions of SHARES (Form 4 share counts). Format the
    // raw share count so small trades read exactly (e.g. "+200 shares").
    var formattedChange: String {
        let sign = changeInMillions >= 0 ? "+" : "-"
        let exact = abs(changeInMillions) * 1_000_000
        // A converted line can be under one share: 200 Class B on a BRK-A report.
        if exact > 0 && exact < 1 { return sign + String(format: "%.2f shares", exact) }
        let shares = exact.rounded()
        let body: String
        if shares >= 1e9 { body = String(format: "%.2fB shares", shares / 1e9) }
        else if shares >= 1e6 { body = String(format: "%.2fM shares", shares / 1e6) }
        else if shares >= 1e3 { body = String(format: "%.0fK shares", shares / 1e3) }
        else { body = String(format: "%.0f shares", shares) }
        return sign + body
    }

    var formattedDate: String {
        HoldersDateFormatters.displayFormatter.string(from: date)
    }

    var formattedPrice: String {
        if priceAtTransaction > 0 {
            return (priceEstimated ? "~" : "") + String(format: "$%.2f", priceAtTransaction)
        }
        return "$0"
    }

    var changeColor: Color {
        isPositive ? AppColors.bullish : AppColors.bearish
    }
}

// MARK: - Insider Activity Summary

/// Summary of insider trading activity (Informative Buys vs Sells)
struct InsiderActivitySummary {
    let periodDescription: String  // e.g., "Last 12 Months"
    let informativeBuysInMillions: Double
    let informativeSellsInMillions: Double
    let numBuyers: Int
    let numSellers: Int

    var netInformativeFlowInMillions: Double {
        informativeBuysInMillions - informativeSellsInMillions
    }

    var isNetPositive: Bool {
        netDirection > 0
    }

    /// Sign of the net flow AS PRINTED (whole shares): +1, -1, or 0 for exactly flat.
    /// Flat used to be `>= 0` — "+ 0 shares" in bullish green on a ticker with no
    /// informative trades at all (the tri-state SmartMoneyFlowSummary already uses).
    private var netDirection: Int {
        let shares = (netInformativeFlowInMillions * 1_000_000).rounded()
        if shares > 0 { return 1 }
        if shares < 0 { return -1 }
        return 0
    }

    // Insider informative buys/sells are in millions of SHARES. Format the raw
    // share count so small trades read exactly (e.g. "200 shares"), not "0".
    private func formatShares(_ millions: Double) -> String {
        let shares = (millions * 1_000_000).rounded()
        if shares >= 1e9 { return String(format: "%.2fB shares", shares / 1e9) }
        if shares >= 1e6 { return String(format: "%.2fM shares", shares / 1e6) }
        if shares >= 1e3 { return String(format: "%.0fK shares", shares / 1e3) }
        return String(format: "%.0f shares", shares)
    }

    var formattedBuys: String { formatShares(informativeBuysInMillions) }

    var formattedSells: String { formatShares(informativeSellsInMillions) }

    var formattedNetFlow: String {
        let sign = netDirection > 0 ? "+ " : (netDirection < 0 ? "- " : "")
        return sign + formatShares(abs(netInformativeFlowInMillions))
    }

    var netFlowColor: Color {
        switch netDirection {
        case 1: return AppColors.bullish
        case -1: return AppColors.bearish
        default: return AppColors.textSecondary
        }
    }

    var buyersLabel: String {
        "\(numBuyers) Buyer\(numBuyers == 1 ? "" : "s")"
    }

    var sellersLabel: String {
        "\(numSellers) Seller\(numSellers == 1 ? "" : "s")"
    }
}

// MARK: - Insider Activities Data

struct InsiderActivitiesData {
    let summary: InsiderActivitySummary
    let activities: [InsiderActivity]
    /// The insider fetch FAILED for this build: an empty list is not "no insider trades".
    var isUnavailable: Bool = false

    func filteredActivities(by filter: InsiderActivityFilterOption) -> [InsiderActivity] {
        switch filter {
        case .all:
            return activities
        case .informative:
            return activities.filter { $0.transactionType.isInformative }
        }
    }

    func sortedActivities(by option: RecentActivitiesSortOption, filter: InsiderActivityFilterOption) -> [InsiderActivity] {
        let filtered = filteredActivities(by: filter)
        switch option {
        case .byValue:
            return filtered.sorted { abs($0.changeInMillions) > abs($1.changeInMillions) }
        case .byDate:
            return filtered.sorted { $0.date > $1.date }
        }
    }
}

// MARK: - Congress Activity

/// Represents a recent congressional trading activity
struct CongressActivity: Identifiable {
    let id = UUID()
    let name: String           // "Pelosi, Nancy"
    let role: String           // "Representative (CA-11)" or "Senator (KY)"
    let date: Date
    let changeInMillions: Double  // Midpoint of range, signed (for summary aggregation)
    let amountRange: String    // "$1,001 - $15,000"
    let amountRangeMaxMillions: Double  // Max of range in millions (for sorting)
    let owner: String          // "Self", "Spouse", "Joint"
    let transactionType: String // "Purchase" or "Sale"
    let priceAtTransaction: Double

    var isBuy: Bool {
        transactionType == "Purchase"
    }

    var isPositive: Bool {
        changeInMillions >= 0
    }

    /// Formats the raw range into a human-readable display string.
    /// "$1,001 - $15,000" → "+$1K - $15K"
    /// "$5,000,001 - $25,000,000" → "-$5M - $25M"
    var formattedRange: String {
        let sign = isPositive ? "+" : "-"
        // Parse the raw range string
        let clean = amountRange.replacingOccurrences(of: "$", with: "")
            .replacingOccurrences(of: ",", with: "")
            .trimmingCharacters(in: .whitespaces)

        if clean.contains(" - ") {
            let parts = clean.components(separatedBy: " - ")
            if parts.count == 2,
               let low = Double(parts[0].trimmingCharacters(in: .whitespaces)),
               let high = Double(parts[1].trimmingCharacters(in: .whitespaces)) {
                return "(\(sign)) \(Self.formatDollarCompact(low)) - \(Self.formatDollarCompact(high))"
            }
        }

        // Handle "Over X" format
        if clean.lowercased().hasPrefix("over ") {
            let numStr = String(clean.dropFirst(5)).trimmingCharacters(in: .whitespaces)
            if let val = Double(numStr) {
                return "(\(sign)) Over \(Self.formatDollarCompact(val))"
            }
        }

        // Fallback to midpoint display
        return formattedChange
    }

    /// Fallback: format midpoint as single number
    var formattedChange: String {
        let sign = changeInMillions >= 0 ? "+" : "-"
        if abs(changeInMillions) >= 1000 {
            return "(\(sign)) $\(String(format: "%.2f", abs(changeInMillions) / 1000))B"
        }
        if abs(changeInMillions) >= 1 {
            return "(\(sign)) $\(String(format: "%.2f", abs(changeInMillions)))M"
        }
        return "(\(sign)) $\(String(format: "%.0f", abs(changeInMillions) * 1000))K"
    }

    var formattedDate: String {
        HoldersDateFormatters.displayFormatter.string(from: date)
    }

    var formattedPrice: String {
        if priceAtTransaction > 0 {
            return String(format: "$%.2f", priceAtTransaction)
        }
        return ""
    }

    var changeColor: Color {
        isPositive ? AppColors.bullish : AppColors.bearish
    }

    var ownerLabel: String {
        owner
    }

    var ownerColor: Color {
        switch owner {
        case "Spouse", "Joint":
            return AppColors.textSecondary
        default:
            return AppColors.textMuted
        }
    }

    /// Format a dollar amount into compact notation: $1K, $50K, $5M, $25M, $1B
    static func formatDollarCompact(_ value: Double) -> String {
        // Round to a whole unit when within rounding distance (congress brackets
        // are $X,001 → e.g. 15.001 → "$15K", not "$15.0K"); keep a decimal only
        // for a genuine fraction like $2.5K.
        if value >= 1_000_000_000 {
            let b = value / 1_000_000_000
            return abs(b - b.rounded()) < 0.01
                ? String(format: "$%.0fB", b.rounded())
                : String(format: "$%.1fB", b)
        }
        if value >= 1_000_000 {
            let m = value / 1_000_000
            return abs(m - m.rounded()) < 0.01
                ? String(format: "$%.0fM", m.rounded())
                : String(format: "$%.1fM", m)
        }
        if value >= 1_000 {
            let k = value / 1_000
            return abs(k - k.rounded()) < 0.01
                ? String(format: "$%.0fK", k.rounded())
                : String(format: "$%.1fK", k)
        }
        return String(format: "$%.0f", value)
    }
}

// MARK: - Congress Activity Summary

struct CongressActivitySummary {
    let periodDescription: String  // "Totals: last 12 months"
    /// The first trade day the totals count. The list under them goes back years.
    var windowStart: Date? = nil
    let totalBuysInMillions: Double
    let totalSellsInMillions: Double
    let numBuyers: Int
    let numSellers: Int

    var netFlowInMillions: Double {
        totalBuysInMillions - totalSellsInMillions
    }

    /// A trade from before the period the totals count.
    func isOlder(_ activity: CongressActivity) -> Bool {
        windowStart.map { activity.date < $0 } ?? false
    }

    // Printed by the chart's formatter: the card said "+ $0K" where the chart said "$0".
    var formattedBuys: String {
        SmartMoneyFlowSummary.formatMagnitude(totalBuysInMillions, unit: .dollars)
    }

    var formattedSells: String {
        SmartMoneyFlowSummary.formatMagnitude(totalSellsInMillions, unit: .dollars)
    }

    var formattedNetFlow: String {
        let net = netFlowInMillions
        let sign = net > 0 ? "+ " : (net < 0 ? "- " : "")
        return sign + SmartMoneyFlowSummary.formatMagnitude(net, unit: .dollars)
    }

    var netFlowColor: Color {
        let net = netFlowInMillions
        return net > 0 ? AppColors.bullish : (net < 0 ? AppColors.bearish : AppColors.textSecondary)
    }

    var buyersLabel: String {
        "\(numBuyers) Buyer\(numBuyers == 1 ? "" : "s")"
    }

    var sellersLabel: String {
        "\(numSellers) Seller\(numSellers == 1 ? "" : "s")"
    }
}

// MARK: - Congress Activities Data

struct CongressActivitiesData {
    let summary: CongressActivitySummary
    let activities: [CongressActivity]

    /// Honest-empty value for degrade paths — NEVER fabricated sample trades.
    /// (The backend always emits `congress_activities`, so this is defensive:
    /// if the field is ever genuinely absent, show a zeroed card, not fake
    /// Pelosi/Tuberville rows.)
    static let empty = CongressActivitiesData(
        summary: CongressActivitySummary(
            periodDescription: "Last 12 Months",
            totalBuysInMillions: 0,
            totalSellsInMillions: 0,
            numBuyers: 0,
            numSellers: 0
        ),
        activities: []
    )

    /// The trades the totals count come first in either order; the older ones follow them. Mixed, a
    /// $5M-$25M sale from 13 months ago stood right under "Totals: last 12 months, $1.06M sold".
    func sortedActivities(by option: RecentActivitiesSortOption) -> [CongressActivity] {
        activities.sorted { a, b in
            let aIsOlder = summary.isOlder(a)
            guard aIsOlder == summary.isOlder(b) else { return !aIsOlder }
            switch option {
            case .byValue:
                // By max of range (largest potential exposure first)
                return a.amountRangeMaxMillions > b.amountRangeMaxMillions
            case .byDate:
                return a.date > b.date
            }
        }
    }
}

// MARK: - Insider Activities Sample Data

extension InsiderActivitySummary {
    static let sampleData = InsiderActivitySummary(
        periodDescription: "Last 12 Months",
        informativeBuysInMillions: 11.34,
        informativeSellsInMillions: 2.7,
        numBuyers: 2,
        numSellers: 4
    )
}

extension InsiderActivity {
    static let sampleData: [InsiderActivity] = [
        InsiderActivity(
            name: "Tim Cook",
            title: "CEO",
            date: InstitutionalActivity.createDate(12, 30, 2025),
            changeInMillions: 3.43,
            transactionType: .informativeBuy,
            priceAtTransaction: 160.50
        ),
        InsiderActivity(
            name: "Luca Maestri",
            title: "President & CFO",
            date: InstitutionalActivity.createDate(12, 20, 2025),
            changeInMillions: 1.90,
            transactionType: .informativeBuy,
            priceAtTransaction: 161.50
        ),
        InsiderActivity(
            name: "Monica Lozano",
            title: "Director",
            date: InstitutionalActivity.createDate(12, 19, 2025),
            changeInMillions: 5.40,
            transactionType: .uninformativeBuy,
            priceAtTransaction: 0
        ),
        InsiderActivity(
            name: "Jeff Williams",
            title: "COO",
            date: InstitutionalActivity.createDate(12, 19, 2025),
            changeInMillions: -1.30,
            transactionType: .uninformativeSell,
            priceAtTransaction: 160.90
        ),
        InsiderActivity(
            name: "Oscar Munoz",
            title: "Director",
            date: InstitutionalActivity.createDate(12, 19, 2025),
            changeInMillions: -1.47,
            transactionType: .informativeSell,
            priceAtTransaction: 150.54
        ),
        InsiderActivity(
            name: "Craig Federighi",
            title: "SVP Software Engineering",
            date: InstitutionalActivity.createDate(12, 15, 2025),
            changeInMillions: -0.85,
            transactionType: .uninformativeSell,
            priceAtTransaction: 158.20
        ),
        InsiderActivity(
            name: "Katherine Adams",
            title: "General Counsel",
            date: InstitutionalActivity.createDate(12, 10, 2025),
            changeInMillions: 2.15,
            transactionType: .informativeBuy,
            priceAtTransaction: 155.80
        ),
        InsiderActivity(
            name: "Deirdre O'Brien",
            title: "SVP Retail + People",
            date: InstitutionalActivity.createDate(12, 5, 2025),
            changeInMillions: -0.92,
            transactionType: .informativeSell,
            priceAtTransaction: 152.30
        )
    ]
}

extension InsiderActivitiesData {
    static let sampleData = InsiderActivitiesData(
        summary: InsiderActivitySummary.sampleData,
        activities: InsiderActivity.sampleData
    )
}

// MARK: - Congress Sample Data

extension CongressActivitySummary {
    static let sampleData = CongressActivitySummary(
        periodDescription: "Last 12 Months",
        totalBuysInMillions: 0.15,
        totalSellsInMillions: 0.08,
        numBuyers: 3,
        numSellers: 2
    )
}

extension CongressActivity {
    static let sampleData: [CongressActivity] = [
        CongressActivity(
            name: "Pelosi, Nancy",
            role: "Representative (CA-11)",
            date: InstitutionalActivity.createDate(1, 15, 2026),
            changeInMillions: 0.033,
            amountRange: "$15,001 - $50,000",
            amountRangeMaxMillions: 0.05,
            owner: "Spouse",
            transactionType: "Purchase",
            priceAtTransaction: 242.50
        ),
        CongressActivity(
            name: "Tuberville, Tommy",
            role: "Senator (AL)",
            date: InstitutionalActivity.createDate(1, 10, 2026),
            changeInMillions: -0.075,
            amountRange: "$50,001 - $100,000",
            amountRangeMaxMillions: 0.1,
            owner: "Self",
            transactionType: "Sale",
            priceAtTransaction: 238.20
        ),
        CongressActivity(
            name: "Mullin, Markwayne",
            role: "Senator (OK)",
            date: InstitutionalActivity.createDate(12, 20, 2025),
            changeInMillions: 0.008,
            amountRange: "$1,001 - $15,000",
            amountRangeMaxMillions: 0.015,
            owner: "Joint",
            transactionType: "Purchase",
            priceAtTransaction: 255.10
        ),
    ]
}

extension CongressActivitiesData {
    static let sampleData = CongressActivitiesData(
        summary: CongressActivitySummary.sampleData,
        activities: CongressActivity.sampleData
    )
}
