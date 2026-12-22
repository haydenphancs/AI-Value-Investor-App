//
//  ETFDetailOverviewContent.swift
//  ios
//
//  Organism: Overview tab content combining all sections for ETF Detail
//  Sections: Key Statistics, Performance, Snapshots, ETF Profile, People Also Check
//

import SwiftUI

struct ETFDetailOverviewContent: View {
    let etfData: ETFDetailData
    var onDeepResearchTap: (() -> Void)?
    /// Receives the address `ETFProfileSection`'s Website row drew (the row's one source).
    var onWebsiteTap: ((String) -> Void)?
    var onRelatedETFTap: ((RelatedTicker) -> Void)?

    var body: some View {
        VStack(spacing: AppSpacing.lg) {
            // Key Statistics (FMP data)
            ETFDetailKeyStatsSection(statisticsGroups: etfData.keyStatisticsGroups)

            // Performance
            TickerDetailPerformanceSection(
                periods: etfData.performancePeriods,
                benchmarkSummary: etfData.benchmarkSummary,
                symbol: etfData.symbol
            )

            // Snapshots (Identity & Rating, Strategy, Net Yield, Holdings & Risk)
            ETFDetailSnapshotsSection(
                etfData: etfData,
                onDeepResearchTap: onDeepResearchTap
            )

            // ETF Profile
            ETFProfileSection(
                profile: etfData.etfProfile,
                symbol: etfData.symbol,
                onWebsiteTap: onWebsiteTap
            )

            // People Also Check
            TickerDetailRelatedSection(
                relatedTickers: etfData.relatedETFs,
                onTickerTap: onRelatedETFTap
            )

            // Bottom spacing for AI bar
            Spacer()
                .frame(height: AppSpacing.aiBarReserve)
        }
        .padding(.horizontal, AppSpacing.lg)
        .padding(.top, AppSpacing.lg)
    }
}

#Preview {
    ScrollView {
        ETFDetailOverviewContent(etfData: ETFDetailData.sampleSPY)
    }
    .background(AppColors.background)
}
