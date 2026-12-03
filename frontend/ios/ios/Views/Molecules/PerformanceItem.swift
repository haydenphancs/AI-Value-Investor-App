//
//  PerformanceItem.swift
//  ios
//
//  Molecule: Individual performance period display with label and percentage
//

import SwiftUI

struct PerformanceItem: View {
    let period: PerformancePeriod

    private var color: Color {
        period.isPositive ? AppColors.bullish : AppColors.bearish
    }

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xs) {
            // Period label
            Text(period.label)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)

            // Percentage change
            // A withheld period (painted from the on-device snapshot) reads "—" in muted ink:
            // no sign, no gain/loss hue for a return it does not show.
            Text(period.formattedChange)
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(period.valueWithheld ? AppColors.textMuted : color)

            // Benchmark comparison (only shown when data exists)
            if let vsText = period.formattedVsMarket {
                // Two lines rather than shrinking: `minimumScaleFactor(0.6)` on an 11pt
                // caption bottoms out around 6.6pt, which is below anything legible and
                // is the other half of "hard to read" on this card. Let it wrap instead.
                Text(vsText)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .lineLimit(2)
                    .minimumScaleFactor(0.9)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, AppSpacing.sm)
        .padding(.horizontal, AppSpacing.md)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.small)
                // Opaque and neutral while withheld: no gain/loss hue behind the "—".
                .fill(period.valueWithheld ? AppColors.cardBackgroundLight : color.opacity(0.1))
        )
    }
}

#Preview {
    LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: AppSpacing.sm), count: 3), spacing: AppSpacing.sm) {
        PerformanceItem(period: PerformancePeriod(label: "1 Month", changePercent: 8.42, vsMarketPercent: 4.1))
        PerformanceItem(period: PerformancePeriod(label: "YTD", changePercent: -3.15, vsMarketPercent: -7.5))
        PerformanceItem(period: PerformancePeriod(label: "1 Year", changePercent: 18.67, vsMarketPercent: -3.5))
        PerformanceItem(period: PerformancePeriod(label: "3 Years", changePercent: 42.89, vsMarketPercent: 12.3))
        PerformanceItem(period: PerformancePeriod(label: "5 Years", changePercent: 38.24))
        PerformanceItem(period: PerformancePeriod(label: "10 Years", changePercent: 287.45, vsMarketPercent: 95.2))
    }
    .padding()
    .background(AppColors.background)
}
