//
//  TickerDetailPerformanceSection.swift
//  ios
//
//  Organism: Performance section for Ticker Detail
//

import SwiftUI

struct TickerDetailPerformanceSection: View {
    let periods: [PerformancePeriod]
    var benchmarkSummary: PerformanceBenchmarkSummary?
    /// Column header for the asset side of the comparison table. Every one of the five
    /// detail screens already holds its own symbol, so this costs nothing to thread.
    var symbol: String = ""

    /// Three columns, except that a card holding EXACTLY four tiles lays out 2×2.
    ///
    /// The crypto card gained a "2 Years" tile (TestFlight, build 1.0 (9), BNB: *"We have 2 year
    /// for bitcoin right? Add 2 year also"*), and four tiles in a three-column grid wrap to 3 + 1
    /// with a lone tile on the second row. The rule is by COUNT, not asset class, so it also
    /// covers the other four-tile cards: a 3-5-year-old equity, ETF or index ("1 Month" / "YTD" /
    /// "1 Year" / "3 Years" — the backends omit "5 Years" below 1261 rows and "10 Years" below
    /// 2521) and a commodity with 6-12 months of history ("1 Month" / "3 Months" / "6 Months" /
    /// "YTD"; its full card is those plus "1 Year" … "10 Years", eight tiles). Six tiles stay
    /// 3×2, five 3+2, eight 3+3+2, and a coin younger than two years keeps its three in one row.
    private var columns: [GridItem] {
        let count = periods.count == 4 ? 2 : 3
        return Array(repeating: GridItem(.flexible(), spacing: AppSpacing.sm), count: count)
    }

    var body: some View {
        // Nothing to show → no card at all. A stock in its first weeks after listing (no 1M
        // window, no prior-year close, < 252 rows for the summary) and the /overview-failed
        // fallback both arrive with no periods and no summary; the card used to draw its title
        // over an empty grid on all five detail screens. With no `else`, the parent stack
        // gives the missing card no spacing either.
        if !periods.isEmpty || benchmarkSummary != nil {
            VStack(alignment: .leading, spacing: AppSpacing.lg) {
                // Section title inside card styling
                Text("Performance")
                    .font(AppTypography.heading)
                    .foregroundColor(AppColors.textPrimary)

                // Performance grid
                if !periods.isEmpty {
                    LazyVGrid(columns: columns, spacing: AppSpacing.sm) {
                        ForEach(periods) { period in
                            PerformanceItem(period: period)
                        }
                    }
                }

                // Benchmark summary
                if let summary = benchmarkSummary {
                    // `divider`, not `cardBackgroundLight`: that is a SURFACE token (#EDF0F5
                    // light / #252B3B dark), so the separator was drawn in a colour barely
                    // distinguishable from the card itself. "Or add lines?" — the line was
                    // there all along, just invisible. Only between two blocks: with no
                    // tiles above it, it would underline the title.
                    if !periods.isEmpty {
                        Rectangle()
                            .fill(AppColors.divider)
                            .frame(height: 1)
                    }

                    PerformanceBenchmarkRow(summary: summary, symbol: symbol)
                }

                // The server's basis note ("Price change only. Excludes dividends."), once, at
                // the foot of the card: the tiles above are price-only too. No note → nothing.
                if let note = benchmarkSummary?.displayBasisNote {
                    Text(note)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding(AppSpacing.lg)
            .background(
                RoundedRectangle(cornerRadius: AppCornerRadius.large)
                    .cardFill()
            )
        }
    }
}

// MARK: - Performance Benchmark Summary

/// One or two rows of "annualised return, asset vs benchmark".
///
/// ⚠️ EVERY ROW'S TWO NUMBERS COVER THE SAME WINDOW, and `windowLabel` + `sinceDate` name
/// it. That is a backend guarantee (`benchmark_math.overlapping_cagrs`), and the table
/// below depends on it: it prints ONE window per row spanning both columns. If a service
/// ever starts measuring its two sides differently, the table becomes a false statement,
/// not merely an imprecise one.
///
/// `benchmarkSinceDate` is gone — it was always either a duplicate of `sinceDate` or nil,
/// and printing it is what produced the two identical "Since Aug 2021" labels a TestFlight
/// tester reported as hard to compare.
struct PerformanceBenchmarkSummary {
    let avgAnnualReturn: Double
    let spBenchmark: Double
    let benchmarkName: String
    let sinceDate: String?
    let badgeThreshold: Double
    /// "5-year" | "All-time". Nil on an older backend — the row then shows its date alone.
    let windowLabel: String?
    /// `false` means the backend could not measure the benchmark. `spBenchmark` is then a
    /// placeholder 0.0 that must NOT be rendered: it used to show as "S&P 500 0.0%" with
    /// an "Outperforming" badge beside it whenever an upstream fetch failed.
    let benchmarkAvailable: Bool
    let alltimeAnnualReturn: Double?
    let alltimeBenchmark: Double?
    let alltimeSinceDate: String?
    /// What the two columns measure: "price" (split-adjusted closes, no dividends — what every
    /// service sends today) or "total". Nil on an older backend, which keeps today's wording.
    let returnBasis: String?
    /// The server's one-line note on that basis ("Price change only. Excludes dividends." on
    /// the stock, ETF and index screens), drawn once under the card. Nil → no note.
    let basisNote: String?

    init(
        avgAnnualReturn: Double,
        spBenchmark: Double,
        benchmarkName: String = "S&P 500",
        sinceDate: String? = nil,
        badgeThreshold: Double = 0,
        windowLabel: String? = nil,
        benchmarkAvailable: Bool = true,
        alltimeAnnualReturn: Double? = nil,
        alltimeBenchmark: Double? = nil,
        alltimeSinceDate: String? = nil,
        returnBasis: String? = nil,
        basisNote: String? = nil
    ) {
        self.avgAnnualReturn = avgAnnualReturn
        self.spBenchmark = spBenchmark
        self.benchmarkName = benchmarkName
        self.sinceDate = sinceDate
        self.badgeThreshold = badgeThreshold
        self.windowLabel = windowLabel
        self.benchmarkAvailable = benchmarkAvailable
        self.alltimeAnnualReturn = alltimeAnnualReturn
        self.alltimeBenchmark = alltimeBenchmark
        self.alltimeSinceDate = alltimeSinceDate
        self.returnBasis = returnBasis
        self.basisNote = basisNote
    }

    /// True when the server says the figures are PRICE change only. A dividend payer's CAGR
    /// without its dividends is not its "return", so the card must not call it one.
    var isPriceOnly: Bool {
        returnBasis?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == "price"
    }

    /// The caption above the table. "Average annual return" for a total-return basis and for
    /// an older backend that does not say (its wording, unchanged).
    var captionText: String {
        isPriceOnly ? "Average annual price change" : "Average annual return"
    }

    /// `basisNote` when it says something; nil for absent, empty or whitespace-only.
    var displayBasisNote: String? {
        guard let note = basisNote?.trimmingCharacters(in: .whitespacesAndNewlines), !note.isEmpty else {
            return nil
        }
        return note
    }

    /// The rows the table draws, primary first. Built here rather than in the view so the
    /// "same window on both sides" rule has exactly one place to live.
    ///
    /// With no window label the primary row reads a neutral "Average annual" on every basis:
    /// `captionText` sits directly above the table and already says "price change" or
    /// "return", so repeating it here printed "Average annual price change" twice, one line
    /// over the other, and wrapped the narrow label column. The label never says "return".
    var rows: [BenchmarkComparisonRow] {
        var out = [
            BenchmarkComparisonRow(
                label: windowLabel ?? "Average annual",
                since: sinceDate,
                assetValue: avgAnnualReturn,
                benchmarkValue: benchmarkAvailable ? spBenchmark : nil
            )
        ]
        // The secondary row only exists when the backend measured a genuinely different
        // window; it sends nil rather than repeating the primary one.
        if let alltime = alltimeAnnualReturn {
            out.append(
                BenchmarkComparisonRow(
                    label: "All-time",
                    since: alltimeSinceDate,
                    assetValue: alltime,
                    benchmarkValue: alltimeBenchmark
                )
            )
        }
        return out
    }

    var isOutperforming: Bool {
        avgAnnualReturn >= spBenchmark
    }

    /// The verdict pill describes the PRIMARY row only, which is why its text names that
    /// row's window. Without the window it read "Underperforming" directly above an
    /// all-time row where the asset was ahead — the contradiction in the tester's
    /// screenshot (5-year 8.7 vs 11.4, all-time 10.0 vs 9.1).
    var shouldShowBadge: Bool {
        benchmarkAvailable && abs(avgAnnualReturn - spBenchmark) > badgeThreshold
    }

    var badgeLabel: String {
        let verdict = isOutperforming ? "Outperforming" : "Underperforming"
        guard let window = windowLabel?.lowercased(), !window.isEmpty else { return verdict }
        return window == "all-time"
            ? "\(verdict) all-time"
            : "\(verdict) over \(window == "5-year" ? "5 years" : window)"
    }
}

struct PerformanceBenchmarkRow: View {
    let summary: PerformanceBenchmarkSummary
    var symbol: String = ""

    private var badgeColor: Color {
        summary.isOutperforming ? AppColors.gain : AppColors.loss
    }

    /// Falls back to the benchmark's own wording when the caller has no symbol to show,
    /// so the header never renders an empty column.
    private var assetLabel: String {
        let trimmed = symbol.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? "This asset" : trimmed.uppercased()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            // "Average annual price change" when the server says the figures are price-only
            // (no dividends); an older server keeps "Average annual return".
            Text(summary.captionText)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)

            BenchmarkComparisonTable(
                assetLabel: assetLabel,
                // "S&P 500 Benchmark" was the old default and the word "Benchmark" is
                // dead weight in a column header — the column IS the benchmark. Crypto
                // sends "Bitcoin (BTC)" here, so this is not always the S&P.
                benchmarkLabel: summary.benchmarkName,
                rows: summary.rows
            )

            if summary.shouldShowBadge {
                HStack {
                    Text(summary.badgeLabel)
                        .font(AppTypography.caption)
                        .fontWeight(.semibold)
                        .foregroundColor(badgeColor)
                        .padding(.horizontal, AppSpacing.md)
                        .padding(.vertical, AppSpacing.xs)
                        // Opaque: gain/loss on their own 15% tint are 4.39/4.34:1 in
                        // light even on a white card (test_ios_theme_parity §6c).
                        .background(
                            Capsule()
                                .fill(AppColors.cardBackgroundLight)
                        )

                    Spacer()
                }
            }
        }
    }
}

#Preview {
    ScrollView {
        TickerDetailPerformanceSection(
            periods: PerformancePeriod.sampleData,
            benchmarkSummary: PerformanceBenchmarkSummary(
                avgAnnualReturn: 8.7,
                spBenchmark: 11.4,
                benchmarkName: "S&P 500",
                sinceDate: "Aug 2021",
                windowLabel: "5-year",
                alltimeAnnualReturn: 10.0,
                alltimeBenchmark: 9.1,
                alltimeSinceDate: "Oct 05, 2006"
            ),
            symbol: "BRK.B"
        )
        .padding()
    }
    .background(AppColors.background)
}

#Preview("Price-only basis") {
    ScrollView {
        VStack(spacing: AppSpacing.xl) {
            // What a current server sends for a stock / ETF: "Average annual price change"
            // over the table and the basis note at the foot of the card.
            TickerDetailPerformanceSection(
                periods: PerformancePeriod.sampleData,
                benchmarkSummary: PerformanceBenchmarkSummary(
                    avgAnnualReturn: 9.8,
                    spBenchmark: 11.4,
                    benchmarkName: "S&P 500",
                    sinceDate: "Aug 2021",
                    windowLabel: "5-year",
                    returnBasis: "price",
                    basisNote: "Price change only. Excludes dividends."
                ),
                symbol: "KO"
            )

            // No window label (the index DTO decodes none; today's index sends no summary at
            // all): the caption carries the basis, and the row label stays "Average annual"
            // so the two lines never repeat each other.
            TickerDetailPerformanceSection(
                periods: [],
                benchmarkSummary: PerformanceBenchmarkSummary(
                    avgAnnualReturn: 13.1,
                    spBenchmark: 10.5,
                    returnBasis: "price",
                    basisNote: "Price change only. Excludes dividends."
                ),
                symbol: "^NDX"
            )
        }
        .padding()
    }
    .background(AppColors.background)
}
