//
//  ReportInsiderSection.swift
//  ios
//
//  Organism: Insider & Management deep dive — insider activity, capital
//  allocation (buybacks + dividends), and key management.
//

import SwiftUI

struct ReportInsiderSection: View {
    let insiderData: ReportInsiderData
    let management: ReportKeyManagement

    // Owns the mini-chart's selected quarter so a tap anywhere outside a chart
    // column dismisses the popup (mirrors the Institutions chart in Wall Street
    // Consensus). The chart's own tap wins for taps on a column.
    @State private var selectedChartPeriod: String?
    // The Insider Activity chart's tapped month (a separate popup from Capital
    // Allocation's). Owned here too so a tap anywhere in the section dismisses it.
    @State private var selectedInsiderPeriod: String?

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xxl) {
            // Insider Activity
            ReportInsiderActivityTable(
                insiderData: insiderData,
                selectedInsiderPeriod: $selectedInsiderPeriod
            )

            // Capital Allocation (buybacks + dividends) — shown when available.
            if let ca = insiderData.capitalAllocation {
                capitalAllocationCard(ca)
            }

            // Key Management
            ReportKeyManagementTable(management: management)
        }
        .contentShape(Rectangle())
        .onTapGesture {
            selectedChartPeriod = nil
            selectedInsiderPeriod = nil
        }
    }

    // MARK: - Capital Allocation

    private func capitalAllocationCard(_ ca: ReportCapitalAllocation) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            // Section header — OUTSIDE the card, same style as "Insider Activity"
            // / "Key Management" (bodySmallEmphasis · textSecondary).
            Text("Capital Allocation")
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textSecondary)

            // The three metrics in one gray card — shared strip (same style as
            // Congressional Trades / Short Selling).
            ReportMetricsStrip(metrics: [
                ReportMetricItem(
                    label: "Dividend Yield",
                    value: ca.dividendYieldCellText
                ),
                // Buybacks = gross $ actually spent on repurchases this quarter
                // (green), "$0" white when none — NOT the dilution verdict.
                ReportMetricItem(
                    label: ca.newestBuybackLabel,
                    value: ca.newestBuybackText,
                    valueColor: ca.newestBuybackColor
                ),
                // Share Count = the % first, with the net verdict in parens only
                // when meaningful (beyond ±2%), e.g. "+3.7% (Diluting)". Color
                // follows the verdict (red diluting / green reducing / neutral).
                ReportMetricItem(
                    label: "Share Count",
                    value: ca.shareCountVerdictText,
                    valueColor: ca.shareCountVerdictColor
                ),
            ])

            // 2026-12-22: why the buyback cell and the chart's amounts carry no symbol — the
            // quarters mix two reporting currencies. Under the strip, so it covers both.
            if ca.currencyMixed {
                Text(SignalOfConfidenceFormat.mixedCurrencyNote)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }

            // Dilution mini-chart — FLAT (no card), so the chart reads cleanly
            // against the section like the Hidden Market Signals charts. Shows
            // WHY the buyback status reads as it does (rising shares = diluting);
            // the x-axis labels the quarters; tap a quarter for values. Hidden
            // when fewer than 2 quarters exist.
            if ca.hasTrend {
                VStack(spacing: AppSpacing.xs) {
                    CapitalAllocationMiniChart(
                        dataPoints: ca.dataPoints,
                        selectedPeriod: $selectedChartPeriod,
                        yieldsKnown: ca.yieldsKnown,
                        reportingCurrency: ca.reportingCurrency,
                        currencyMixed: ca.currencyMixed
                    )

                    SignalOfConfidenceLegendView()
                        .frame(maxWidth: .infinity, alignment: .center)
                }
            }
        }
    }
}

#Preview {
    ReportInsiderSection(
        insiderData: TickerReportData.sampleOracle.insiderData,
        management: TickerReportData.sampleOracle.keyManagement
    )
    .padding()
    .background(AppColors.cardBackground)
}
