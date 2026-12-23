//
//  ReportFundamentalsSection.swift
//  ios
//
//  Organism: Fundamentals & Growth deep dive content with 2x2 metric grid + assessment
//

import SwiftUI

struct ReportFundamentalsSection: View {
    let metrics: [DeepDiveMetricCard]
    let assessment: ReportOverallAssessment
    // Rich Growth chart data (parity with the free Growth chart). When present,
    // the Growth card becomes tappable and opens the rich chart in a sheet (like
    // the other cards open their history drill-down) instead of rendering inline.
    // nil on legacy reports → the Growth card falls back to its per-metric history
    // drill-down if it has one, else it's inert.
    var growthData: GrowthSectionData? = nil
    // The 4 margin series for the Profitability drill-down (from frozen profit_power).
    // When present, the Profitability card opens the rich 2-line ProfitabilityChartSheet
    // instead of the generic bars sheet. nil on legacy reports → generic fallback.
    var profitabilityData: [ProfitabilityMetricSeries]? = nil
    // 2026-12-21 (RPTFIN-3 / GROWTH-I-1): what the frozen growth_chart / profit_power lost
    // when the report was built, and the currency a pre-`reporting_currency` growth chart
    // falls back to (the report's Revenue Engine code). A report never refreshes, so each
    // sheet says so for THIS report instead of showing the outage as the company's record.
    // Legacy reports decode the flags as false and show no note.
    var growthChartLostData: Bool = false
    var growthChartPeerLost: Bool = false
    var profitPowerLostData: Bool = false
    var profitPowerPeerLost: Bool = false
    var growthCurrencyFallback: String? = nil

    // Tapping a card opens a drill-down sheet:
    //  • Growth (with chart data) → the rich Growth chart (GrowthChartSheet)
    //  • Profitability (with margin data) → the rich 2-line chart (ProfitabilityChartSheet)
    //  • Valuation / Health (with baked history) → FundamentalsHistorySheet
    // Legacy cards with none stay inert — selectedCard stays nil.
    @State private var selectedCard: DeepDiveMetricCard?

    /// A card is tappable when it's Growth/Profitability with rich chart data, OR it
    /// carries a baked per-metric time series.
    private func isTappable(_ metric: DeepDiveMetricCard) -> Bool {
        if metric.title == "Growth" && growthData != nil { return true }
        if metric.title == "Profitability" && profitabilityData != nil { return true }
        return metric.hasHistory
    }

    /// "industry" vs "sector" for the footnote — the peer group is uniform per
    /// ticker, so the first card carrying a level decides it (nil → "sector").
    private var peerWord: String {
        metrics.first(where: { $0.peerGroupLevel != nil })?.peerGroupLevel == "industry"
            ? "industry" : "sector"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // 2x2 metric grid — ALL fundamental cards (Growth included as a
            // compact card; its rich chart opens on tap, not inline).
            LazyVGrid(
                columns: [
                    GridItem(.flexible(), spacing: AppSpacing.sm),
                    GridItem(.flexible(), spacing: AppSpacing.sm)
                ],
                spacing: AppSpacing.md
            ) {
                ForEach(metrics) { metric in
                    if isTappable(metric) {
                        Button { selectedCard = metric } label: {
                            ReportDeepDiveMetricCard(data: metric, showsChevron: true)
                        }
                        .buttonStyle(.plain)
                    } else {
                        ReportDeepDiveMetricCard(data: metric)
                    }
                }
            }

            // Overall Assessment
            VStack(alignment: .leading, spacing: AppSpacing.sm) {
                HStack(spacing: AppSpacing.xs) {
                    Image(systemName: AppSymbols.ai)
                        .foregroundStyle(
                            AppColors.aiRampStart
                        )
                        .font(AppTypography.iconDefault).fontWeight(.semibold)

                    Text("Insight")
                        .font(AppTypography.bodySmallEmphasis)
                        .foregroundStyle(AppGradients.ai)
                }

                Text(assessment.text)
                    .font(AppTypography.body)
                    .foregroundColor(AppColors.textSecondary)
                    .lineSpacing(3)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .sheet(item: $selectedCard) { card in
            // The Growth card opens the rich chart; the others open the
            // per-metric history drill-down. Growth with no chart data falls
            // through to its history drill-down (legacy reports).
            if card.title == "Growth", let growthData {
                GrowthChartSheet(card: card, growthData: growthData,
                                 fallbackCurrency: growthCurrencyFallback,
                                 lostData: growthChartLostData, peerLost: growthChartPeerLost)
            } else if card.title == "Profitability", let profitabilityData {
                ProfitabilityChartSheet(card: card, marginSeries: profitabilityData,
                                        lostData: profitPowerLostData, peerLost: profitPowerPeerLost)
            } else {
                FundamentalsHistorySheet(card: card)
            }
        }
    }
}

#Preview {
    ReportFundamentalsSection(
        metrics: TickerReportData.sampleOracle.fundamentalMetrics,
        assessment: TickerReportData.sampleOracle.overallAssessment,
        growthData: GrowthSectionData.sampleData
    )
    .padding()
    .background(AppColors.cardBackground)
}
