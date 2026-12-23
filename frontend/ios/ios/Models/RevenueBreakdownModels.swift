//
//  RevenueBreakdownModels.swift
//  ios
//
//  Data models for the "How [TICKER] Makes Money" section in the Financial tab
//

import Foundation
import SwiftUI

// MARK: - Revenue Source
struct RevenueSource: Identifiable {
    let id = UUID()
    let name: String
    let value: Double
    let color: Color

    var percentage: Double {
        0 // Will be calculated in context of total revenue
    }

    /// Share of `total`, or NaN when there is no positive revenue to share — `PercentShare`
    /// renders that as "—". A literal 0 here printed "Total Revenue 0 (0%)" and, through the
    /// same rule on `CostItem`, "Op. Expense 500M (0%)" for a pre-revenue company.
    func percentage(of total: Double) -> Double {
        guard total > 0 else { return .nan }
        return (value / total) * 100
    }

    var formattedValue: String {
        formatLargeNumber(value)
    }

    func formattedPercentage(of total: Double) -> String {
        // Same formatter as the cost column, so a tiny segment says "<0.1%" instead of
        // claiming "0%" beside a non-zero amount.
        PercentShare.string(percentage(of: total))
    }

    private func formatLargeNumber(_ number: Double) -> String {
        // Shared formatter. This copy was itself inconsistent — `%.1fT`, `%.0fB`,
        // `%.1fM`, `%.1fK`: a decimal everywhere EXCEPT billions, which is the tier most
        // large caps land in. It and the chart axis are on the same screen and disagreed.
        CompactNumberFormat.string(number)
    }
}

// MARK: - Cost Item
struct CostItem: Identifiable {
    let id = UUID()
    let name: String
    let value: Double
    let color: Color
    /// True when the underlying line came back NEGATIVE and has been flipped into a credit.
    ///
    /// A negative "cost" is not an expense, it is income — FMP reports LMT's
    /// `operatingExpenses` as −112M (SG&A 50M + R&D 2.0B + other income −2.16B) and Ford's
    /// `incomeTaxExpense` as −3.67B (a tax benefit). The legend used to print the signed
    /// value, compute its percentage with `abs()`, and let the bar clamp it to zero — three
    /// different readings of one number in one row, which is what got reported. Credits now
    /// carry a positive magnitude, an income colour and their own label; see
    /// `RevenueBreakdownData.costLine`.
    let isCredit: Bool
    /// Fill for the stacked bar. Deliberately separate from `color`: the legend dot is read
    /// as meaningful content and takes a TEXT-role token (4.5:1), while a chart fill takes
    /// the 3:1 `*Graphic` variant. Keeping both on the item is what lets the bar iterate
    /// these items without a text token leaking into the chart layer.
    let chartColor: Color

    init(name: String, value: Double, color: Color, chartColor: Color? = nil, isCredit: Bool = false) {
        self.name = name
        self.value = value
        self.color = color
        self.chartColor = chartColor ?? color
        self.isCredit = isCredit
    }

    /// Share of revenue, **signed**. The `abs()` that used to live here silently reported a
    /// credit as a positive share of revenue. NaN (→ "—") with no positive revenue: a 500M
    /// cost is not "0%" of nothing.
    func percentage(of total: Double) -> Double {
        guard total > 0 else { return .nan }
        // 2026-12-21 (RB-IOS-1): no ±999 clamp. JOBY's 704M OpEx is 1,319% of its 53M revenue
        // and the clamp printed "999%" — a false figure. `PercentShare.string` keeps a large
        // share narrow instead ("1.3k%").
        return (value / total) * 100
    }

    var formattedValue: String {
        CompactNumberFormat.string(value)
    }

    func formattedPercentage(of total: Double) -> String {
        PercentShare.string(percentage(of: total))
    }
}

// MARK: - Percentage formatting

/// Share-of-revenue formatting for this card.
///
/// ⚠️ `String(format: "%.0f%%", …)` was the whole of the old implementation, and it printed
/// **"0%" next to a non-zero amount** — LMT's −112M is 0.15% of revenue, which floors to
/// zero. A percentage that contradicts the number beside it is worse than no percentage, and
/// a tester reported exactly that. Below 1% the value keeps a decimal; below 0.1% it says so
/// rather than claiming zero. At 1% and above the output is byte-identical to before, so the
/// rest of the card looks untouched.
enum PercentShare {
    static func string(_ pct: Double) -> String {
        guard pct.isFinite else { return "—" }
        let magnitude = abs(pct)
        if magnitude < 0.05 {
            // Genuinely zero reads as "0%"; a rounding artefact must not.
            return magnitude == 0 ? "0%" : (pct < 0 ? "<-0.1%" : "<0.1%")
        }
        if magnitude < 1 {
            return String(format: "%.1f%%", pct)
        }
        if magnitude >= 1000 {
            // 2026-12-21 (RB-IOS-1): a share of 1,000% or more (a pre-revenue company's costs)
            // prints compact — "1.3k%", "-1.7k%" — so the legend's "(…)" stays narrow and the
            // figure stays true. Below 1,000% the output is unchanged.
            return CompactNumberFormat.percentString(pct)
        }
        return String(format: "%.0f%%", pct)
    }
}

// MARK: - Revenue Breakdown Data
struct RevenueBreakdownData {
    let tickerSymbol: String
    let fiscalYear: String  // e.g. "2024" — which fiscal year this data represents
    let revenueSources: [RevenueSource]
    let costOfSales: Double
    let operatingExpense: Double
    let tax: Double

    // ── Server-supplied composition. nil ⇒ pre-fix backend or a stale cached row. ──
    /// FMP `netIncome`. See `netProfit`.
    let reportedNetIncome: Double?
    /// FMP `revenue`. See `revenueBasis`.
    let reportedRevenue: Double?
    /// Interest, non-operating items, minority interest, discontinued ops.
    let otherExpense: Double?
    /// Intersegment sales inside the segment stack, eliminated in consolidation — a POSITIVE
    /// magnitude. INTC FY2025: Client 32.2B + Foundry 17.8B + Data Center 16.9B + Other
    /// 3.6B = 70.5B of segments against 52.9B of revenue, because Intel Foundry's sales to
    /// Intel's own product groups count in both. The segments stay as Intel reported them;
    /// this is the bridge from their sum down to revenue. nil ⇒ the stack IS the revenue.
    let intersegmentEliminations: Double?
    /// 2026-12-21 (FIN-X-1 / FIN-STATE-3 / RB-IOS-4): true when the segment feed FAILED for this
    /// build (the server's `degraded` holds "segmentation_unavailable"), so the one Total Revenue
    /// bar is an OUTAGE, not the company's answer (the owner's "under 50% coverage → Total
    /// Revenue only" state reads the same and is a statement about the company). The view model
    /// keeps a snapshot card, offers Try Again and drops the mix line from the chat context;
    /// the card shows `segmentsUnavailableNote`. Never set for "earnings_calendar_unavailable"
    /// (freshness only) or "income_statement_empty" / "revenue_unreported" (company state).
    let segmentsUnavailable: Bool

    /// The card's muted line while `segmentsUnavailable` is set.
    static let segmentsUnavailableNote: String =
        "Segment detail is temporarily unavailable, so only total revenue is shown."
    /// The chat context's line in place of the "Revenue mix" line while `segmentsUnavailable`
    /// is set — the backend chat tool's own wording (`chat_financials_tool`, "incomplete").
    static let segmentsUnavailableContextLine: String =
        "Segment detail did not load in this build; only total revenue is shown."

    init(tickerSymbol: String,
         fiscalYear: String,
         revenueSources: [RevenueSource],
         costOfSales: Double,
         operatingExpense: Double,
         tax: Double,
         reportedNetIncome: Double? = nil,
         reportedRevenue: Double? = nil,
         otherExpense: Double? = nil,
         intersegmentEliminations: Double? = nil,
         segmentsUnavailable: Bool = false) {
        self.tickerSymbol = tickerSymbol
        self.fiscalYear = fiscalYear
        self.revenueSources = revenueSources
        self.costOfSales = costOfSales
        self.operatingExpense = operatingExpense
        self.tax = tax
        self.reportedNetIncome = reportedNetIncome
        self.reportedRevenue = reportedRevenue
        self.otherExpense = otherExpense
        self.intersegmentEliminations = intersegmentEliminations
        self.segmentsUnavailable = segmentsUnavailable
    }

    // MARK: - Computed Properties

    /// Sum of the revenue SEGMENTS — the height of the revenue bar. GROSS of intersegment
    /// sales when `intersegmentEliminations` is set: the stack then tops out above revenue
    /// (INTC 133%) and the eliminations step brings the waterfall down to `netRevenue`.
    var totalRevenue: Double {
        revenueSources.reduce(0) { $0 + $1.value }
    }

    /// The stack net of eliminations — what consolidation actually books as revenue, and
    /// the level the cost waterfall measures against. Equals `totalRevenue` for every
    /// company whose segments already sum to revenue.
    var netRevenue: Double {
        totalRevenue - (intersegmentEliminations ?? 0)
    }

    /// The legend line that makes the revenue column add to 100%: a NEGATIVE item beside
    /// the segments, in the same muted grey the chart draws the step in. nil unless gross.
    var eliminationsLegendItem: RevenueSource? {
        guard let intersegmentEliminations, intersegmentEliminations > 0 else { return nil }
        return RevenueSource(name: "Intersegment eliminations",
                             value: -intersegmentEliminations,
                             color: AppColors.growthSectorGray)
    }

    /// Denominator for every percentage on the card.
    ///
    /// ⚠️ NOT `totalRevenue`. Segments do not have to add up to revenue — LMT FY2025 reports
    /// 75.06B while its segments sum to 74.4B — so dividing by the segment sum ran every
    /// percentage ~0.9% high, and further wherever segment coverage is thinner. Falls back to
    /// the segment sum only when the backend did not send reported revenue.
    var revenueBasis: Double {
        if let reportedRevenue, reportedRevenue > 0 { return reportedRevenue }
        return totalRevenue
    }

    var totalCosts: Double {
        costOfSales + operatingExpense + tax + (otherExpense ?? 0)
    }

    /// The bottom line.
    ///
    /// 🔴 THIS IS REPORTED, NOT DERIVED — do not "simplify" it back to `revenue - costs`.
    /// That residual omits interest expense and every non-operating item, so it is operating
    /// profit after tax under a "Net Profit" label. Measured against live FMP data across 12
    /// large caps, 9 were off by more than 10% and **two inverted the sign of profitability**:
    /// the card showed Ford at +$6.2bn in a year it lost $8.2bn, and Boeing loss-making in a
    /// year it earned $2.2bn. `otherExpense` is the bucket that makes the rest reconcile.
    ///
    /// The fallback is the old residual, used only when the backend sent no `net_income`
    /// (an older deploy, or a cache row written before this shipped). Wrong in the same way it
    /// always was, but never worse — and never a fabricated zero.
    var netProfit: Double {
        if let reportedNetIncome { return reportedNetIncome }
        return netRevenue - totalCosts
    }

    var isProfit: Bool {
        netProfit >= 0
    }

    var netProfitLabel: String {
        isProfit ? "Net Profit" : "Net Loss"
    }

    /// The legend's right-column heading follows the sign like the row beneath it: a
    /// loss-maker's costs column was headed "Costs & Profit" over a "Net Loss -1.6B" row
    /// (PLUG, TestFlight build 1.0 (8)). Keyed on `isProfit` — the REPORTED net income —
    /// not on `costsExceedRevenue`, whose segment-sum residual can disagree in sign.
    var costsColumnTitle: String {
        isProfit ? "Costs & Profit" : "Costs & Loss"
    }

    var netProfitColor: Color {
        isProfit ? AppColors.gain : AppColors.loss
    }

    /// Builds one legend line, flipping a negative cost into a credit.
    ///
    /// A line that comes back below zero is income, not expense, so it gets the credit label,
    /// a positive magnitude and the gain colour. Everything downstream — percentage, legend,
    /// bar — then agrees on it, instead of the legend showing a minus sign, the percentage
    /// showing `abs()` and the bar clamping it away.
    private func costLine(_ label: String,
                          credit creditLabel: String,
                          value: Double,
                          color: Color,
                          chartColor: Color? = nil) -> CostItem {
        value < 0
            ? CostItem(name: creditLabel, value: -value, color: AppColors.gain,
                       chartColor: AppColors.gainGraphic, isCredit: true)
            : CostItem(name: label, value: value, color: color, chartColor: chartColor)
    }

    /// The eliminations as the FIRST step of the waterfall: from the gross segment stack
    /// down to reported revenue, before Cost of Sales. Muted, because it is a
    /// consolidation entry, not a cost — which is also why it is NOT in `costItems` (the
    /// legend's cost column) but beside the segments via `eliminationsLegendItem`.
    var eliminationsWaterfallStep: CostItem? {
        guard let intersegmentEliminations, intersegmentEliminations > 0 else { return nil }
        return CostItem(name: "Intersegment eliminations",
                        value: intersegmentEliminations,
                        color: AppColors.growthSectorGray,
                        chartColor: AppColors.growthSectorGray.opacity(0.55))
    }

    /// What the cost column DRAWS: the eliminations bridge (when gross) then the costs.
    var waterfallItems: [CostItem] {
        (eliminationsWaterfallStep.map { [$0] } ?? []) + costItems
    }

    /// Total height of the cost LANE, in value units: the eliminations bridge plus every
    /// NON-credit cost. A credit is income, not a cost, so it is not stacked here — it rises
    /// in its own green lane beside this one (`creditItems`, `creditStepTop`). The cost lane
    /// on its own can therefore end BELOW net income (an operating loss rescued by other
    /// income or a tax benefit), and the chart's FLOOR sizes itself from this (never its
    /// top: the lane hangs DOWN from the revenue top, so nothing is drawn at this level above
    /// zero; 2026-12-21, RB-IOS-3) rather than `totalCosts`, whose credits are netted in. Same expression as the floor in
    /// `RevenueBreakdownChartView.chartBottomValue` (pinned equal by a test).
    var drawnWaterfallTotal: Double {
        waterfallItems.filter { !$0.isCredit }.reduce(0) { $0 + $1.value }
    }

    /// The credits, in waterfall order — what the chart's green lane stacks bottom-up.
    ///
    /// They used to be listed in the legend and drawn nowhere: INTC FY2025's legend showed a
    /// green "Other Income 3.5B" beside a chart with no green in it, and the cost column
    /// ended at −3.7B under a −0.27B net-loss bar with nothing explaining the gap.
    var creditItems: [CostItem] {
        waterfallItems.filter { $0.isCredit }
    }

    /// Height of the green credit lane, in value units (each credit is a positive magnitude).
    var drawnCreditTotal: Double {
        creditItems.reduce(0) { $0 + $1.value }
    }

    /// The credits' total as the chart prints it under the green column: signed "+",
    /// since it is added back ("+3.5B" for INTC FY2025).
    var formattedCreditTotal: String {
        "+" + CompactNumberFormat.string(drawnCreditTotal)
    }

    /// Where the credit lane ends: it rises from the cost lane's foot by the credits.
    ///
    /// The backend's "Interest & Other" is the plug `revenue − CoS − OpEx − tax − NI`, so
    /// this is net income EXACTLY when the segments net to reported revenue, and within the
    /// ±3% segment band otherwise — which is why the lane ends level with the net bar. An
    /// older backend sends no plug, so a tax benefit alone may end elsewhere; the chart's
    /// top reads this value too, so the lane stays inside the plot either way.
    var creditStepTop: Double {
        totalRevenue - drawnWaterfallTotal + drawnCreditTotal
    }

    /// One VoiceOver sentence for the whole chart, in the order it is drawn: revenue, the
    /// costs taken off it, the credits added back, the bottom line. The chart's own texts are
    /// bare axis ticks, which read as a list of unrelated numbers.
    var chartAccessibilityLabel: String {
        var sentences = [fiscalYear.isEmpty ? "How \(tickerSymbol) makes money"
                                            : "How \(tickerSymbol) makes money, fiscal \(fiscalYear)"]
        if let intersegmentEliminations, intersegmentEliminations > 0 {
            sentences.append("Segments \(CompactNumberFormat.string(totalRevenue)), "
                             + "less intersegment eliminations \(CompactNumberFormat.string(intersegmentEliminations))")
        }
        sentences.append("Revenue \(formattedTotalRevenue)")
        let costs = costItems.filter { !$0.isCredit }.map { "\($0.name) \($0.formattedValue)" }
        if !costs.isEmpty {
            sentences.append("Costs: " + costs.joined(separator: ", "))
        }
        for credit in creditItems {
            sentences.append("\(credit.name) adds back \(credit.formattedValue)")
        }
        sentences.append("\(netProfitLabel) \(formattedNetProfit)")
        return sentences.joined(separator: ". ") + "."
    }

    /// False when nothing the chart would draw reaches a dollar — no revenue, no drawn cost,
    /// no net income (the backend's "no revenue data at all" placeholder, or a shell with
    /// every line at zero). The chart used to stand that on a constant 1-dollar scale, where
    /// any later value painted thousands of points tall; it shows "No revenue reported"
    /// instead, and the card drops a legend that would only list zeros.
    var hasChartableMagnitude: Bool {
        let largest = max(totalRevenue, drawnWaterfallTotal, abs(netProfit))
        return largest.isFinite && largest >= 1
    }

    /// The amount printed beside a revenue row in the legend.
    ///
    /// When REPORTED revenue is at or below zero the backend still sends the single
    /// "Total Revenue" bar at 0.0 — a negative source would invert the stack and the
    /// chart's scale — and carries the signed figure in `reported_revenue`. The legend
    /// prints that figure, so a negative-revenue filer reads "Total Revenue -1.2B (—)"
    /// rather than a revenue of 0 that the cost lines beneath it do not reconcile with.
    func legendValue(for source: RevenueSource) -> String {
        if revenueSources.count == 1, source.name == "Total Revenue", source.value == 0,
           let reportedRevenue, reportedRevenue.isFinite, reportedRevenue < 0 {
            return CompactNumberFormat.string(reportedRevenue)
        }
        return source.formattedValue
    }

    // Cost items for display
    var costItems: [CostItem] {
        var items: [CostItem] = [
            // A 3-step tonal ramp that stays separable in BOTH modes. The old
            // frozen tints (#F87171 2.77:1, #FCA5A5 1.90:1) collapsed against a
            // light card, so the bar rendered as two segments instead of three.
            costLine("Cost of Sales", credit: "Cost of Sales", value: costOfSales,
                     color: AppColors.loss, chartColor: AppColors.lossGraphic),
            costLine("Op. Expense", credit: "Other Operating Income", value: operatingExpense, color: AppColors.alertOrange),
            costLine("Tax", credit: "Tax Benefit", value: tax, color: AppColors.caution)
        ]
        // Only present once the backend sends the composition. Without it the waterfall
        // silently dropped interest and every non-operating item into "Net Profit".
        if let otherExpense {
            items.append(costLine("Interest & Other",
                                  credit: "Other Income",
                                  value: otherExpense,
                                  color: AppColors.growthSectorGray))
        }
        return items
    }

    // Net profit/loss as a cost item (for legend)
    var netProfitItem: CostItem {
        CostItem(
            name: netProfitLabel,
            value: netProfit,
            color: netProfitColor
        )
    }

    // Formatted values
    var formattedTotalRevenue: String {
        CompactNumberFormat.string(revenueBasis)
    }

    var formattedNetProfit: String {
        // `CompactNumberFormat` already carries the sign; the old code hand-prefixed "-"
        // onto an `abs()` value using its own duplicate formatter.
        CompactNumberFormat.string(netProfit)
    }

    /// Net margin as a percentage of revenue, **signed**.
    ///
    /// This used to return `abs(netProfit) / totalRevenue`, so a company losing
    /// more than its revenue rendered as a bare "103%" in the legend next to
    /// the "Net Loss" label — a reader scanning the percentage column saw a
    /// positive-looking figure for a loss. The sign is the whole point here. NaN (→ "—")
    /// with no positive revenue: "Net Loss -480M (0%)" contradicted the amount beside it.
    func netProfitPercentage() -> Double {
        guard revenueBasis > 0 else { return .nan }
        // 2026-12-21 (RB-IOS-1): no ±999 clamp — JOBY's net loss is −1,741% of revenue, not
        // "−999%". `PercentShare.string` prints it compact ("-1.7k%").
        return (netProfit / revenueBasis) * 100
    }

    /// Net margin, formatted the same way every other share on the card is.
    var formattedNetProfitPercentage: String {
        PercentShare.string(netProfitPercentage())
    }

    // MARK: - Chart Calculations

    /// Maximum value for chart scaling - uses larger of revenue or total costs
    var chartMaxValue: Double {
        max(totalRevenue, totalCosts) * 1.1
    }

    /// Whether costs exceed revenue (company is loss-making) — against NET revenue: a gross
    /// stack would otherwise call INTC's loss year profitable.
    var costsExceedRevenue: Bool {
        totalCosts > netRevenue
    }

    /// Revenue as percentage of chart max (for break-even line positioning)
    var revenuePercentageOfMax: Double {
        guard chartMaxValue > 0 else { return 0 }
        return netRevenue / chartMaxValue
    }

    // NB: a `waterfallPosition(for:)` used to sit here. Nothing called it, and it subtracted
    // a credit as if it were a cost — the chart's geometry lives in the view, from
    // `drawnWaterfallTotal` and `creditStepTop`.

    // NB: the private `formatLargeNumber` that used to live here is gone — it was the third
    // byte-identical copy of a formatter whose millions tier was hardcoded `%.1f`, which is
    // why a legend could print "67B" beside "-112.0M". Everything routes through
    // `CompactNumberFormat` now, which is the migration its own header comment asked for.
}

// MARK: - Revenue Source Colors
extension RevenueSource {
    static let iPhoneColor = AppColors.primaryBlue      // Blue
    static let servicesColor = AppColors.alertPurple    // Purple
    static let macColor = AppColors.alertOrange         // Orange
    static let iPadColor = AppColors.accentCyan        // Cyan
    static let otherColor = AppColors.growthSectorGray       // Gray
    static let wearablesColor = AppColors.caution   // Amber
}

// MARK: - Sample Data
extension RevenueBreakdownData {
    // Apple - Profitable company
    static let sampleApple = RevenueBreakdownData(
        tickerSymbol: "AAPL",
        fiscalYear: "2024",
        revenueSources: [
            RevenueSource(name: "iPhone", value: 205_500_000_000, color: RevenueSource.iPhoneColor),
            RevenueSource(name: "Services", value: 73_100_000_000, color: RevenueSource.servicesColor),
            RevenueSource(name: "Mac", value: 32_200_000_000, color: RevenueSource.macColor),
            RevenueSource(name: "iPad", value: 25_100_000_000, color: RevenueSource.iPadColor),
            RevenueSource(name: "Other", value: 20_450_000_000, color: RevenueSource.otherColor)
        ],
        costOfSales: 192_000_000_000,
        operatingExpense: 91_000_000_000,
        tax: 5_000_000_000
    )

    // Example of a company with net loss
    static let sampleLossCompany = RevenueBreakdownData(
        tickerSymbol: "RIVN",
        fiscalYear: "2024",
        revenueSources: [
            RevenueSource(name: "Vehicles", value: 4_400_000_000, color: RevenueSource.iPhoneColor),
            RevenueSource(name: "Services", value: 300_000_000, color: RevenueSource.servicesColor),
            RevenueSource(name: "Other", value: 100_000_000, color: RevenueSource.otherColor)
        ],
        costOfSales: 6_500_000_000,
        operatingExpense: 3_200_000_000,
        tax: 50_000_000
    )

    // Microsoft
    static let sampleMicrosoft = RevenueBreakdownData(
        tickerSymbol: "MSFT",
        fiscalYear: "2024",
        revenueSources: [
            RevenueSource(name: "Cloud", value: 110_000_000_000, color: RevenueSource.iPhoneColor),
            RevenueSource(name: "Office", value: 48_000_000_000, color: RevenueSource.servicesColor),
            RevenueSource(name: "Windows", value: 22_000_000_000, color: RevenueSource.macColor),
            RevenueSource(name: "Gaming", value: 16_000_000_000, color: RevenueSource.iPadColor),
            RevenueSource(name: "LinkedIn", value: 15_000_000_000, color: RevenueSource.wearablesColor),
            RevenueSource(name: "Other", value: 14_000_000_000, color: RevenueSource.otherColor)
        ],
        costOfSales: 72_000_000_000,
        operatingExpense: 63_000_000_000,
        tax: 16_000_000_000
    )

    // ── Preview-only outlier shapes (illustrative figures, fictional "SAMPLE" ticker) ──
    // Each one broke the chart's frame before its bounds came from the drawn geometry.

    /// An operating LOSS turned into a small net profit by other income: the drawn costs
    /// exceed revenue, so the cost column ends below zero in a PROFIT year.
    static let sampleOperatingLossTurnedProfit = RevenueBreakdownData(
        tickerSymbol: "SAMPLE",
        fiscalYear: "2024",
        revenueSources: [
            RevenueSource(name: "Rides", value: 5_790_000_000, color: RevenueSource.iPhoneColor)
        ],
        costOfSales: 3_400_000_000,
        operatingExpense: 2_540_000_000,
        tax: 10_000_000,
        reportedNetIncome: 23_000_000,
        reportedRevenue: 5_790_000_000,
        otherExpense: -183_000_000
    )

    /// Net income ABOVE revenue (a one-off divestiture gain booked as other income).
    static let sampleGainAboveRevenue = RevenueBreakdownData(
        tickerSymbol: "SAMPLE",
        fiscalYear: "2021",
        revenueSources: [
            RevenueSource(name: "Marketplace", value: 10_420_000_000, color: RevenueSource.iPhoneColor)
        ],
        costOfSales: 3_000_000_000,
        operatingExpense: 5_000_000_000,
        tax: 1_500_000_000,
        reportedNetIncome: 13_600_000_000,
        reportedRevenue: 10_420_000_000,
        otherExpense: -12_680_000_000
    )

    /// A small net loss: the "-Net Loss" caption needs room under a ~2pt bar.
    static let sampleSmallLoss = RevenueBreakdownData(
        tickerSymbol: "SAMPLE",
        fiscalYear: "2024",
        revenueSources: [
            RevenueSource(name: "Products", value: 50_000_000_000, color: RevenueSource.iPhoneColor)
        ],
        costOfSales: 40_000_000_000,
        operatingExpense: 9_500_000_000,
        tax: 500_000_000,
        reportedNetIncome: -500_000_000,
        reportedRevenue: 50_000_000_000,
        otherExpense: 500_000_000
    )

    /// A gross segment stack, a loss, and other income that rescues most of it — the INTC
    /// FY2025 shape. The cost lane ends near −3.7B; the green lane rises from there to the
    /// −0.27B net loss.
    static let sampleGrossLossWithCredit = RevenueBreakdownData(
        tickerSymbol: "SAMPLE",
        fiscalYear: "2025",
        revenueSources: [
            RevenueSource(name: "Client", value: 32_200_000_000, color: RevenueSource.iPhoneColor),
            RevenueSource(name: "Foundry", value: 17_800_000_000, color: RevenueSource.servicesColor),
            RevenueSource(name: "Data Center", value: 16_900_000_000, color: RevenueSource.macColor),
            RevenueSource(name: "Other", value: 3_600_000_000, color: RevenueSource.otherColor)
        ],
        costOfSales: 34_500_000_000,
        operatingExpense: 20_600_000_000,
        tax: 1_500_000_000,
        reportedNetIncome: -270_000_000,
        reportedRevenue: 52_900_000_000,
        otherExpense: -3_430_000_000,
        intersegmentEliminations: 17_600_000_000
    )

    /// Two credits (a tax benefit, then other income) stacked bottom-up in one green lane:
    /// an operating loss that ends as a small profit, so the lane crosses the zero line.
    static let sampleMultipleCredits = RevenueBreakdownData(
        tickerSymbol: "SAMPLE",
        fiscalYear: "2024",
        revenueSources: [
            RevenueSource(name: "Products", value: 8_000_000_000, color: RevenueSource.iPhoneColor)
        ],
        costOfSales: 5_000_000_000,
        operatingExpense: 4_200_000_000,
        tax: -600_000_000,
        reportedNetIncome: 400_000_000,
        reportedRevenue: 8_000_000_000,
        otherExpense: -1_000_000_000
    )

    /// The backend's "no revenue data at all" placeholder: nothing to chart.
    static let sampleNoRevenue = RevenueBreakdownData(
        tickerSymbol: "SAMPLE",
        fiscalYear: "",
        revenueSources: [
            RevenueSource(name: "Total Revenue", value: 0, color: RevenueSource.iPhoneColor)
        ],
        costOfSales: 0,
        operatingExpense: 0,
        tax: 0
    )
}

// MARK: - Info Items for Educational Content
struct RevenueBreakdownInfoItem: Identifiable {
    let id = UUID()
    let title: String
    let description: String
    let icon: String
}

extension RevenueBreakdownInfoItem {
    static let educationalContent: [RevenueBreakdownInfoItem] = [
        RevenueBreakdownInfoItem(
            title: "Revenue Diversification",
            description: "Companies with multiple revenue streams are generally more stable. A single dominant source (>70%) can indicate concentration risk.",
            icon: "chart.pie.fill"
        ),
        RevenueBreakdownInfoItem(
            title: "Gross Margin",
            description: "Revenue minus Cost of Sales shows gross profit. Higher margins indicate pricing power or operational efficiency.",
            icon: "arrow.up.right.circle.fill"
        ),
        RevenueBreakdownInfoItem(
            title: "Operating Expenses",
            description: "Includes R&D, sales, marketing, and administrative costs. Watch for expenses growing faster than revenue.",
            icon: "building.2.fill"
        ),
        RevenueBreakdownInfoItem(
            title: "Net Profit Margin",
            description: "Net profit as a percentage of revenue. Compare to industry peers - tech companies often have 15-25% margins.",
            icon: "percent"
        ),
        RevenueBreakdownInfoItem(
            title: "Revenue Quality",
            description: "Recurring revenue (subscriptions, services) is more valuable than one-time sales. Look for growing services segments.",
            icon: "repeat.circle.fill"
        )
    ]
}
