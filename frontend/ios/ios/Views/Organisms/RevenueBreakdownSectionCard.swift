//
//  RevenueBreakdownSectionCard.swift
//  ios
//
//  Organism: "How [TICKER] Makes Money" section card for the Financial tab
//

import SwiftUI

struct RevenueBreakdownSectionCard: View {
    // MARK: - Properties

    let data: RevenueBreakdownData
    let onDetailTapped: () -> Void

    // MARK: - State

    @State private var showInfoSheet: Bool = false

    // MARK: - Body

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            // Header
            headerSection

            // 2026-12-21 (FIN-X-1 / RB-IOS-4): the segment feed failed, so the one bar is total
            // revenue, not the company's mix — said in one muted line, never silently.
            if data.segmentsUnavailable {
                segmentsUnavailableNote
            }

            // Chart (or its "No revenue reported" state — see `hasChartableMagnitude`)
            RevenueBreakdownChartView(data: data)

            // Legend — omitted when there is nothing to chart: it would only list a column
            // of zeros, and a "Net Profit 0" derived from no data is a fabricated figure.
            if data.hasChartableMagnitude {
                RevenueBreakdownLegendView(data: data)
                    .padding(.top, AppSpacing.md)
            }
        }
        .padding(AppSpacing.lg)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.large)
                .cardFill()
        )
        .sheet(isPresented: $showInfoSheet) {
            RevenueBreakdownInfoSheet()
        }
    }

    // MARK: - Header Section

    private var headerSection: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(alignment: .center) {
                Text("How \(data.tickerSymbol) Makes Money")
                    .font(AppTypography.heading)
                    .foregroundColor(AppColors.textPrimary)

                Spacer()

                GrowthInfoIcon {
                    showInfoSheet = true
                }

                // The "Details" affordance is hidden: all six handlers in
            // TickerDetailViewModel are `print()` stubs — no detail screen
            // exists — so the button did nothing when tapped. The callback
            // parameter is intentionally kept so re-enabling is a one-line
            // change once the drill-down ships.
                // Button(action: onDetailTapped) {
                // Text("Details")
                // .font(AppTypography.bodySmallEmphasis)
                // .foregroundColor(AppColors.primaryBlue)
                // }
                // .buttonStyle(.plain)
            }

            if !data.fiscalYear.isEmpty {
                Text("FY \(data.fiscalYear)")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            }
        }
    }

    // MARK: - Segments Unavailable Note

    /// 2026-12-21 (FIN-X-1 / FIN-STATE-3 / RB-IOS-4): Growth's partial-data line, in the model's
    /// own wording (`RevenueBreakdownData.segmentsUnavailableNote`).
    private var segmentsUnavailableNote: some View {
        HStack(alignment: .firstTextBaseline, spacing: AppSpacing.xs) {
            Image(systemName: "exclamationmark.triangle")
                .font(AppTypography.iconXS)
                .foregroundColor(AppColors.caution)
                .accessibilityHidden(true)
            Text(RevenueBreakdownData.segmentsUnavailableNote)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}

// MARK: - Preview

#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        ScrollView {
            VStack(spacing: AppSpacing.lg) {
                RevenueBreakdownSectionCard(
                    data: RevenueBreakdownData.sampleApple,
                    onDetailTapped: {}
                )

                RevenueBreakdownSectionCard(
                    data: RevenueBreakdownData.sampleLossCompany,
                    onDetailTapped: {}
                )

                // Outlier shapes (illustrative sample figures): the chart must stay inside
                // the card, above the legend.
                RevenueBreakdownSectionCard(
                    data: RevenueBreakdownData.sampleOperatingLossTurnedProfit,
                    onDetailTapped: {}
                )

                RevenueBreakdownSectionCard(
                    data: RevenueBreakdownData.sampleGainAboveRevenue,
                    onDetailTapped: {}
                )

                RevenueBreakdownSectionCard(
                    data: RevenueBreakdownData.sampleNoRevenue,
                    onDetailTapped: {}
                )

                // 2026-12-21: the segment feed failed — one Total Revenue bar under its note
                // (illustrative sample figures).
                RevenueBreakdownSectionCard(
                    data: RevenueBreakdownData(
                        tickerSymbol: "AAPL",
                        fiscalYear: "2024",
                        revenueSources: [
                            RevenueSource(name: "Total Revenue", value: 391_000_000_000, color: RevenueSource.otherColor)
                        ],
                        costOfSales: 210_000_000_000,
                        operatingExpense: 57_000_000_000,
                        tax: 29_000_000_000,
                        segmentsUnavailable: true
                    ),
                    onDetailTapped: {}
                )
            }
            .padding()
        }
    }
}
