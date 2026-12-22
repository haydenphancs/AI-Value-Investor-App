//
//  IndexDetailModels.swift
//  ios
//
//  Data models for the Index Detail screen
//

import Foundation
import SwiftUI

// MARK: - Cached Formatters
private enum IndexDetailFormatters {
    static let decimalFormatter: NumberFormatter = {
        let f = NumberFormatter()
        f.numberStyle = .decimal
        f.groupingSeparator = ","
        return f
    }()
}

// MARK: - Index Detail Tab
enum IndexDetailTab: String, CaseIterable {
    case overview = "Overview"
    case news = "News"
    case analysis = "Analysis"
}

// MARK: - ──────────────────────────────────────────────
// MARK:   SNAPSHOT MODELS (Hybrid Template System)
// MARK: - ──────────────────────────────────────────────

// MARK: - Valuation Level
enum ValuationLevel: String {
    case bargain = "Bargain"
    case fairValue = "Fair Value"
    case expensive = "Expensive"
    case overheated = "Overheated"

    var color: Color {
        switch self {
        case .bargain: return AppColors.bullish
        case .fairValue: return AppColors.caution   // Yellow
        case .expensive: return AppColors.alertOrange
        case .overheated: return AppColors.bearish
        }
    }

    var bgColor: Color {
        color.opacity(0.15)
    }

    var iconName: String {
        switch self {
        case .bargain: return "tag.fill"
        case .fairValue: return "equal.circle.fill"
        case .expensive: return "exclamationmark.triangle.fill"
        case .overheated: return "flame.fill"
        }
    }

    static func from(pe: Double) -> ValuationLevel {
        switch pe {
        case ..<18: return .bargain
        case 18..<24: return .fairValue
        case 24..<30: return .expensive
        default: return .overheated
        }
    }

    /// Position on the gauge (0.0 – 1.0).
    ///
    /// **Piecewise, not linear.** `ValuationTierBar` renders four EQUAL-width
    /// segments, so each tier owns exactly one quarter of the track — but the
    /// tiers' real P/E thresholds (18 / 24 / 30, see `from(pe:)`) are not evenly
    /// spaced over the 10–40 display range. A linear map therefore put the
    /// marker in the wrong segment: PE 18 landed at 0.267 when its boundary is
    /// 0.25, and PE 31 landed at 0.70 — inside *Expensive* — while *Overheated*
    /// was the tier highlighted. The gauge contradicted its own label.
    ///
    /// Mapping each tier's P/E span onto its own quarter keeps the marker and
    /// the highlighted segment in agreement for every input, by construction.
    static func gaugePosition(pe: Double) -> Double {
        let clamped = min(max(pe, 10), 40)
        switch clamped {
        case ..<18:    return interpolate(clamped, from: 10...18, to: 0.00...0.25)
        case 18..<24:  return interpolate(clamped, from: 18...24, to: 0.25...0.50)
        case 24..<30:  return interpolate(clamped, from: 24...30, to: 0.50...0.75)
        default:       return interpolate(clamped, from: 30...40, to: 0.75...1.00)
        }
    }

    private static func interpolate(
        _ value: Double,
        from source: ClosedRange<Double>,
        to target: ClosedRange<Double>
    ) -> Double {
        let span = source.upperBound - source.lowerBound
        guard span > 0 else { return target.lowerBound }
        let t = (value - source.lowerBound) / span
        return target.lowerBound + t * (target.upperBound - target.lowerBound)
    }
}

// MARK: - Valuation Tier (for the visual tier bar)
struct ValuationTier: Identifiable {
    let id = UUID()
    let level: ValuationLevel
    let rangeLabel: String
    let isActive: Bool
}

// MARK: - Index Valuation Snapshot
struct IndexValuationSnapshot {
    let peRatio: Double
    let forwardPE: Double
    let earningsYield: Double
    let historicalAvgPE: Double
    let historicalPeriod: String
    let storyTemplate: String
    /// See `ValuationSnapshotDTO.peKnown`. `false` means `peRatio` is the 0 sentinel.
    let peKnown: Bool
    /// See `ValuationSnapshotDTO.historicalAvgPeKnown`. `false` means `historicalAvgPE` is the
    /// 0 sentinel.
    let historicalAvgKnown: Bool

    /// `nil` when the P/E could not be computed — the caller must render no badge.
    ///
    /// 🔴 This was non-Optional and read `ValuationLevel.from(pe: peRatio)`. With `peRatio`
    /// at the 0 sentinel that returns `.bargain` (its first arm is `case ..<18`), so an
    /// index whose P/E the backend failed to derive shipped a green "Bargain" badge, a
    /// gauge marker pinned hard-left inside the Bargain quarter, and a story reading
    /// "trading at 0.0x earnings, which is considered Bargain — suggesting potential value".
    var level: ValuationLevel? {
        guard peKnown, peRatio > 0 else { return nil }
        return ValuationLevel.from(pe: peRatio)
    }

    /// `nil` when there is no level to point at, so the tier bar can be omitted entirely
    /// rather than drawn with the marker parked at zero.
    var gaugePosition: Double? {
        guard peKnown, peRatio > 0 else { return nil }
        return ValuationLevel.gaugePosition(pe: peRatio)
    }

    /// Formatted P/E figures, or "—". Never `String(format: "%.1fx", 0)`.
    var peDisplay: String { peKnown && peRatio > 0 ? String(format: "%.1fx", peRatio) : "—" }
    var forwardPEDisplay: String { peKnown && forwardPE > 0 ? String(format: "%.1fx", forwardPE) : "—" }

    /// The market composite's own 10-year average, or "—". Never "0x".
    var historicalAvgDisplay: String {
        historicalAvgKnown && historicalAvgPE > 0 ? String(format: "%.0fx", historicalAvgPE) : "—"
    }

    var tiers: [ValuationTier] {
        let current = level
        return [
            ValuationTier(level: .bargain, rangeLabel: "< 18x", isActive: current == .bargain),
            ValuationTier(level: .fairValue, rangeLabel: "18–24x", isActive: current == .fairValue),
            ValuationTier(level: .expensive, rangeLabel: "24–30x", isActive: current == .expensive),
            ValuationTier(level: .overheated, rangeLabel: "> 30x", isActive: current == .overheated)
        ]
    }

    /// Resolves the template by replacing placeholders with live data
    var resolvedStory: String {
        // When the P/E is unknown the backend sends prose with NO placeholders in it (it
        // says so plainly instead), so these substitutions are no-ops on that path. They
        // still have to degrade safely: `peDisplay` renders "—" rather than "0.0x", and the
        // label falls back rather than force-unwrapping the now-Optional `level`.
        storyTemplate
            .replacingOccurrences(of: "{PE_RATIO}", with: peDisplay)
            .replacingOccurrences(of: "{FORWARD_PE}", with: forwardPEDisplay)
            .replacingOccurrences(of: "{EARNINGS_YIELD}", with: earningsYield > 0 ? String(format: "%.2f%%", earningsYield) : "—")
            .replacingOccurrences(of: "{VALUATION_LABEL}", with: level?.rawValue ?? "not available")
            .replacingOccurrences(of: "{HISTORICAL_AVG_PE}", with: historicalAvgDisplay)
            .replacingOccurrences(of: "{HISTORICAL_PERIOD}", with: historicalPeriod)
    }
}

// MARK: - Sector Performance Entry
struct SectorPerformanceEntry: Identifiable {
    let id = UUID()
    let sector: String
    let changePercent: Double

    var isPositive: Bool {
        changePercent >= 0
    }

    var color: Color {
        if changePercent > 1.0 { return AppColors.bullish }
        if changePercent > 0 { return AppColors.bullish.opacity(0.7) }
        if changePercent > -1.0 { return AppColors.bearish.opacity(0.7) }
        return AppColors.bearish
    }

    var bgColor: Color {
        color.opacity(0.15)
    }

    /// `changePercent` at the two places the chip prints — the precision `advancingSectors` /
    /// `decliningSectors` and the backend's breadth sentence count on — IEEE -0.0 collapsed.
    /// The chip printed ONE place, so a +0.03% sector read "+0.0%" yet counted as up, and a
    /// -0.004% one (sent as -0.0) read "+-0.0%".
    var shownChange: Double {
        (changePercent * 100).rounded() / 100 + 0.0
    }

    /// "+0.03%" / "-0.03%" / "0.00%": a '+' only for a gain that shows, so a flat sector is
    /// neither up nor down, exactly as the counts read it.
    var formattedChange: String {
        let sign = shownChange > 0 ? "+" : ""
        return "\(sign)\(String(format: "%.2f", shownChange))%"
    }
}

// MARK: - Index Sector Performance Snapshot
struct IndexSectorPerformanceSnapshot {
    let sectors: [SectorPerformanceEntry]
    let storyTemplate: String

    var topSector: SectorPerformanceEntry? {
        sectors.max(by: { $0.changePercent < $1.changePercent })
    }

    var bottomSector: SectorPerformanceEntry? {
        sectors.min(by: { $0.changePercent < $1.changePercent })
    }

    var advancingSectors: Int {
        // On the two decimals the row shows: a flat sector (0.00%) is neither up nor down.
        sectors.filter { ($0.changePercent * 100).rounded() > 0 }.count
    }

    var decliningSectors: Int {
        sectors.filter { ($0.changePercent * 100).rounded() < 0 }.count
    }

    /// Resolves the template by replacing placeholders with live data
    var resolvedStory: String {
        storyTemplate
            .replacingOccurrences(of: "{TOP_SECTOR}", with: topSector?.sector ?? "N/A")
            .replacingOccurrences(of: "{TOP_SECTOR_CHANGE}", with: topSector?.formattedChange ?? "N/A")
            .replacingOccurrences(of: "{BOTTOM_SECTOR}", with: bottomSector?.sector ?? "N/A")
            .replacingOccurrences(of: "{BOTTOM_SECTOR_CHANGE}", with: bottomSector?.formattedChange ?? "N/A")
            .replacingOccurrences(of: "{ADVANCING_COUNT}", with: "\(advancingSectors)")
            .replacingOccurrences(of: "{DECLINING_COUNT}", with: "\(decliningSectors)")
    }
}

// MARK: - Macro Signal
enum MacroSignal: String {
    case positive = "Positive"
    case neutral = "Neutral"
    case cautious = "Cautious"

    var color: Color {
        switch self {
        case .positive: return AppColors.bullish
        case .neutral: return AppColors.alertOrange
        case .cautious: return AppColors.bearish
        }
    }

    var bgColor: Color {
        color.opacity(0.15)
    }

    var iconName: String {
        switch self {
        case .positive: return "arrow.up.circle.fill"
        case .neutral: return "equal.circle.fill"
        case .cautious: return "exclamationmark.triangle.fill"
        }
    }
}

// MARK: - Macro Forecast Item
struct MacroForecastItem: Identifiable {
    let id = UUID()
    let title: String
    let description: String
    let signal: MacroSignal
}

// MARK: - Index Macro Forecast Snapshot
struct IndexMacroForecastSnapshot {
    let indicators: [MacroForecastItem]
    let storyTemplate: String

    /// Resolves the template by replacing placeholders with live data
    var resolvedStory: String {
        let topIndicator = indicators.first
        return storyTemplate
            .replacingOccurrences(of: "{TOP_INDICATOR}", with: topIndicator?.title ?? "N/A")
            .replacingOccurrences(of: "{TOP_SIGNAL}", with: topIndicator?.signal.rawValue ?? "N/A")
            .replacingOccurrences(of: "{INDICATOR_COUNT}", with: "\(indicators.count)")
    }
}

// MARK: - Index Snapshots Data (Combined)
struct IndexSnapshotsData {
    let valuation: IndexValuationSnapshot
    let sectorPerformance: IndexSectorPerformanceSnapshot
    let macroForecast: IndexMacroForecastSnapshot
    /// A New York DAY (`parseNewYorkDay`), printed in New York by `IndexDetailSnapshotsSection`.
    let generatedDate: Date
    let generatedBy: String  // e.g. "Cay AI" — always provider-neutral
}

// MARK: - Index Profile
struct IndexProfile {
    let description: String
    let exchange: String
    let numberOfConstituents: Int
    let weightingMethodology: String
    let inceptionDate: String
    let indexProvider: String
    let website: String

    var formattedConstituents: String {
        IndexDetailFormatters.decimalFormatter.string(from: NSNumber(value: numberOfConstituents)) ?? "\(numberOfConstituents)"
    }
}

// MARK: - ──────────────────────────────────────────────
// MARK:   INDEX DETAIL DATA
// MARK: - ──────────────────────────────────────────────

/// The header's price formatting, in ONE place.
///
/// `IndexDetailData` and `IndexCoreData` both render the same header — the fast-core
/// slice paints first and the full response supersedes it in the same view — so two
/// copies of these rules would let the price visibly reformat mid-swap.
///
/// All three are `HeaderMoney`, the stock header's rule: en-US grouping ("$6,012.34"), and the
/// change and percent signed alike from their raw values (a flat line is drawn
/// "+0.00 (+0.00%)", `HeaderMoney.changeLine`). The change takes the PRICE's places, as the
/// stock header does, so a sub-$1 level's move is never a false "+0.00".
enum IndexHeaderFormat {
    static func price(_ value: Double) -> String {
        HeaderMoney.price(value, places: HeaderMoney.places(forPrice: value))
    }

    static func change(_ value: Double, price: Double) -> String {
        HeaderMoney.signed(value, places: HeaderMoney.places(forPrice: price))
    }

    static func changePercent(_ value: Double) -> String {
        HeaderMoney.changePercent(value)
    }
}

struct IndexDetailData: Identifiable {
    let id = UUID()
    let symbol: String
    let indexName: String
    var currentPrice: Double
    var priceChange: Double
    var priceChangePercent: Double
    /// False → `priceChange` / `priceChangePercent` are placeholders; render "—".
    var changeKnown: Bool = true
    // `var` on everything the 30-second light slice merges in place — see ETFDetailData.
    var marketStatus: MarketStatus
    var chartPricePoints: [StockPricePoint]
    var keyStatisticsGroups: [KeyStatisticsGroup]
    let performancePeriods: [PerformancePeriod]
    let snapshotsData: IndexSnapshotsData
    let indexProfile: IndexProfile
    let benchmarkSummary: PerformanceBenchmarkSummary?

    var chartData: [Double] {
        chartPricePoints.map { $0.close }
    }

    var isPositive: Bool {
        changeKnown && priceChange >= 0
    }

    /// Previous close (current price − today's change). Anchors the chart's
    /// dashed baseline to prior close, like Apple Stocks / Robinhood.
    var previousClose: Double {
        currentPrice - priceChange
    }

    var formattedPrice: String { IndexHeaderFormat.price(currentPrice) }
    var formattedChange: String {
        changeKnown ? IndexHeaderFormat.change(priceChange, price: currentPrice) : "—"
    }
    var formattedChangePercent: String {
        changeKnown ? IndexHeaderFormat.changePercent(priceChangePercent) : ""
    }
}

// MARK: - AI Suggestion for Index
struct IndexAISuggestion: Identifiable {
    let id = UUID()
    let text: String

    static let defaultSuggestions: [IndexAISuggestion] = [
        IndexAISuggestion(text: "What's the P/E ratio?"),
        IndexAISuggestion(text: "Which sectors lead?"),
        IndexAISuggestion(text: "What's the outlook?"),
        IndexAISuggestion(text: "Top constituents?")
    ]
}

// MARK: - ──────────────────────────────────────────────
// MARK:   SAMPLE DATA
// MARK: - ──────────────────────────────────────────────

extension IndexValuationSnapshot {
    static let sampleData = IndexValuationSnapshot(
        peRatio: 21.2,
        forwardPE: 0,
        earningsYield: 4.72,
        historicalAvgPE: 22.1,
        historicalPeriod: "10-year",
        storyTemplate: "The US market composite (the average of 11 sector median P/Es, the same on every index screen) trades at {PE_RATIO} earnings, in line with its own {HISTORICAL_PERIOD} average of about {HISTORICAL_AVG_PE}.",
        peKnown: true,
        historicalAvgKnown: true
    )
}

extension IndexSectorPerformanceSnapshot {
    static let sampleData = IndexSectorPerformanceSnapshot(
        sectors: [
            SectorPerformanceEntry(sector: "Technology", changePercent: 2.1),
            SectorPerformanceEntry(sector: "Communication", changePercent: 1.5),
            SectorPerformanceEntry(sector: "Healthcare", changePercent: 1.2),
            SectorPerformanceEntry(sector: "Consumer Disc.", changePercent: 0.8),
            SectorPerformanceEntry(sector: "Financials", changePercent: 0.6),
            SectorPerformanceEntry(sector: "Industrials", changePercent: 0.3),
            SectorPerformanceEntry(sector: "Materials", changePercent: 0.1),
            SectorPerformanceEntry(sector: "Utilities", changePercent: -0.2),
            SectorPerformanceEntry(sector: "Real Estate", changePercent: -0.4),
            SectorPerformanceEntry(sector: "Consumer Stpl.", changePercent: -0.5),
            SectorPerformanceEntry(sector: "Energy", changePercent: -0.8)
        ],
        storyTemplate: "The rally is narrow — {TOP_SECTOR} ({TOP_SECTOR_CHANGE}) and its mega-cap names are doing the heavy lifting, while defensive plays like {BOTTOM_SECTOR} ({BOTTOM_SECTOR_CHANGE}) are being left behind. {ADVANCING_COUNT} of 11 sectors are green, but the breadth isn't convincing. Watch for rotation if the leaders stumble."
    )
}

extension IndexMacroForecastSnapshot {
    static let sampleData = IndexMacroForecastSnapshot(
        indicators: [
            MacroForecastItem(
                title: "GDP Growth",
                description: "Economy growing at 2.3% annualized. Consumer spending and business investment remain solid.",
                signal: .positive
            ),
            MacroForecastItem(
                title: "Inflation & Fed Policy",
                description: "Core CPI at 2.8%, above the 2% target. Fed likely holds steady with 1–2 cuts priced in for late 2026.",
                signal: .neutral
            ),
            MacroForecastItem(
                title: "Labor Market",
                description: "Unemployment at 3.9%, ~180K jobs/month. Wage growth moderating but still above inflation.",
                signal: .positive
            ),
            MacroForecastItem(
                title: "Trade & Geopolitics",
                description: "Tariff uncertainty could pressure margins for globally exposed companies.",
                signal: .cautious
            )
        ],
        storyTemplate: "Macro outlook is constructive — {TOP_INDICATOR} is {TOP_SIGNAL}. We're watching {INDICATOR_COUNT} indicators. Growth is solid, but the Fed's next move and trade policy are the swing factors."
    )
}

extension IndexSnapshotsData {
    static let sampleData = IndexSnapshotsData(
        valuation: IndexValuationSnapshot.sampleData,
        sectorPerformance: IndexSectorPerformanceSnapshot.sampleData,
        macroForecast: IndexMacroForecastSnapshot.sampleData,
        // The New York day, at New York midnight, as `parseNewYorkDay` reads the real one.
        generatedDate: Calendar(identifier: .gregorian).date(from: DateComponents(
            timeZone: TimeZone(identifier: "America/New_York"), year: 2026, month: 2, day: 10))!,
        generatedBy: "Cay AI"
    )
}

extension IndexDetailData {
    static let sampleSP500 = IndexDetailData(
        symbol: "^GSPC",
        indexName: "S&P 500",
        currentPrice: 6025.99,
        priceChange: 58.44,
        priceChangePercent: 0.98,
        marketStatus: .closed(
            // A real close: Friday Feb 13, 2026 at 4:00 PM in New York (EST), the badge's zone.
            date: Calendar(identifier: .gregorian).date(from: DateComponents(
                timeZone: TimeZone(identifier: "America/New_York"), year: 2026, month: 2, day: 13, hour: 16))!,
            time: "4:00 PM",
            timezone: "EST"
        ),
        chartPricePoints: [5850, 5880, 5920, 5890, 5950, 5980, 5940, 6000, 5970, 6030, 6010, 6060, 6025].enumerated().map { i, c in
            StockPricePoint(date: "2026-02-\(String(format: "%02d", i+1))", close: c, open: c - 10, high: c + 15, low: c - 15, volume: 3_000_000_000)
        },
        keyStatisticsGroups: KeyStatisticsGroup.indexSampleData,
        performancePeriods: PerformancePeriod.indexSampleData,
        snapshotsData: IndexSnapshotsData.sampleData,
        indexProfile: IndexProfile(
            description: "The S&P 500 Index is a market-capitalization-weighted index of 500 leading publicly traded companies in the U.S. It is widely regarded as the best single gauge of large-cap U.S. equities and serves as the foundation for a wide range of investment products.",
            exchange: "NYSE / NASDAQ",
            numberOfConstituents: 503,
            weightingMethodology: "Market-Cap Weighted",
            inceptionDate: "March 4, 1957",
            indexProvider: "S&P Dow Jones Indices",
            website: "www.spglobal.com"
        ),
        benchmarkSummary: PerformanceBenchmarkSummary(
            avgAnnualReturn: 10.5, spBenchmark: 10.5,
            returnBasis: "price", basisNote: "Price change only. Excludes dividends."
        )
    )
}

extension KeyStatisticsGroup {
    static let indexSampleData: [KeyStatisticsGroup] = [
        // Column 1: Price & Breadth
        KeyStatisticsGroup(statistics: [
            KeyStatistic(label: "Constituents", value: "503"),
            KeyStatistic(label: "Open", value: "5,998.12"),
            KeyStatistic(label: "Previous Close", value: "5,967.55"),
            KeyStatistic(label: "Day High", value: "6,032.48"),
            KeyStatistic(label: "Day Low", value: "5,985.30")
        ]),
        // Column 2: Range & Volume
        KeyStatisticsGroup(statistics: [
            KeyStatistic(label: "52-Week High", value: "6,128.18"),
            KeyStatistic(label: "52-Week Low", value: "4,835.04"),
            KeyStatistic(label: "200-Day Avg", value: "5,654.38"),
            KeyStatistic(label: "Volume", value: "3.82B"),
            KeyStatistic(label: "Avg. Volume (30D)", value: "4.15B")
        ])
    ]
}

extension PerformancePeriod {
    static let indexSampleData: [PerformancePeriod] = [
        PerformancePeriod(label: "1 Month", changePercent: 3.12, vsMarketPercent: 3.12),
        PerformancePeriod(label: "YTD", changePercent: 4.82, vsMarketPercent: 4.82),
        PerformancePeriod(label: "1 Year", changePercent: 24.31, vsMarketPercent: 24.31),
        PerformancePeriod(label: "3 Years", changePercent: 38.92, vsMarketPercent: 38.92),
        PerformancePeriod(label: "5 Years", changePercent: 82.67, vsMarketPercent: 82.67),
        PerformancePeriod(label: "10 Years", changePercent: 193.24, vsMarketPercent: 193.24)
    ]
}
