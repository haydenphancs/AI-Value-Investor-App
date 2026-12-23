//
//  GrowthInfoSheet.swift
//  ios
//
//  Molecule: Educational sheet explaining growth metrics for value investing
//

import SwiftUI

struct GrowthInfoSheet: View {
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: AppSpacing.xxl) {
                    // Header Section
                    headerSection

                    // Understanding Growth Section
                    understandingGrowthSection

                    // Value Investing Tips
                    valueInvestingTipsSection

                    // Chart Reading Guide
                    chartReadingGuideSection
                }
                .padding(AppSpacing.lg)
            }
            .background(AppColors.background)
            .navigationTitle("Understanding Growth")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") {
                        dismiss()
                    }
                    .foregroundColor(AppColors.primaryBlue)
                }
            }
        }
    }

    // MARK: - Header Section

    private var headerSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            HStack(spacing: AppSpacing.sm) {
                Image(systemName: "chart.line.uptrend.xyaxis")
                    .font(AppTypography.iconXL)
                    .foregroundColor(AppColors.primaryBlue)

                Text("Growth Analysis")
                    .font(AppTypography.titleCompact)
                    .foregroundColor(AppColors.textPrimary)
            }

            Text("Growth metrics help you understand how a company's financial performance is improving (or declining) over time. For value investors, sustainable growth at reasonable prices is key.")
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(AppSpacing.lg)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.large)
                .cardFill()
        )
    }

    // MARK: - Understanding Growth Section

    private var understandingGrowthSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            Text("Key Metrics Explained")
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)

            VStack(spacing: AppSpacing.md) {
                ForEach(GrowthMetricType.allCases) { metric in
                    metricExplanationRow(metric: metric)
                }
            }
        }
    }

    private func metricExplanationRow(metric: GrowthMetricType) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            Text(metric.displayName)
                .font(AppTypography.bodyEmphasis)
                .foregroundColor(AppColors.primaryBlue)

            Text(metric.description)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(AppSpacing.md)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                .cardFill()
        )
    }

    // MARK: - Value Investing Tips Section

    private var valueInvestingTipsSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            HStack(spacing: AppSpacing.sm) {
                Image(systemName: "lightbulb.fill")
                    .foregroundColor(AppColors.neutral)

                Text("Value Investing Tips")
                    .font(AppTypography.headingSmall)
                    .foregroundColor(AppColors.textPrimary)
            }

            VStack(spacing: AppSpacing.md) {
                ForEach(GrowthInfoItem.valueInvestingTips) { tip in
                    tipCard(tip: tip)
                }
            }
        }
    }

    private func tipCard(tip: GrowthInfoItem) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            HStack(spacing: AppSpacing.sm) {
                Image(systemName: tip.icon)
                    .font(AppTypography.iconDefault)
                    .foregroundColor(AppColors.bullish)
                    .frame(width: 24)

                Text(tip.title)
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.textPrimary)
            }

            Text(tip.description)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)

            if let example = tip.example {
                HStack(alignment: .top, spacing: AppSpacing.sm) {
                    Text("Example:")
                        .font(AppTypography.captionEmphasis)
                        .foregroundColor(AppColors.accentCyan)

                    Text(example)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.top, AppSpacing.xs)
            }
        }
        .padding(AppSpacing.md)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                .cardFill()
        )
    }

    // MARK: - Chart Reading Guide Section

    private var chartReadingGuideSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            Text("Reading the Chart")
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)

            VStack(alignment: .leading, spacing: AppSpacing.md) {
                // 2026-12-21 (GROWTH-I-2): a loss-maker's bars are red and point DOWN from zero,
                // so "taller bars mean higher values" read a bigger loss as a bigger value.
                chartLegendExplanation(
                    color: AppColors.growthBarBlue,
                    title: "Bars (Value)",
                    description: "The reported value for each period. Blue bars are positive values, red bars below zero are negative values (losses): the longer a red bar, the bigger the loss."
                )

                // 2026-12-21 (GROWTH-I-2): the line is scaled to its own values (no % axis), so
                // the plot's middle is not 0%: "above the midline" called a slowdown a decline.
                chartLegendExplanation(
                    color: AppColors.growthYoYYellow,
                    title: "Yellow Line (YoY %)",
                    description: "Year-over-year growth, period by period. The line shows how growth moved; its height is relative, as there is no % axis. The exact figure is printed in the percentage row under the bars: green for growth, red for decline."
                )

                chartLegendExplanation(
                    color: AppColors.growthSectorGray,
                    title: "Gray Dashed Line (Industry or Sector Avg)",
                    description: "Peer median growth: the company's industry when enough peers report, otherwise its sector. The legend says which. Quarterly values compare the same calendar quarter, even when the company's fiscal quarters are offset."
                )

                chartLegendExplanation(
                    color: AppColors.bullish,
                    title: "Green Percentages",
                    description: "Positive YoY growth - the company improved from the previous year."
                )

                chartLegendExplanation(
                    color: AppColors.bearish,
                    title: "Red Percentages",
                    description: "Negative YoY growth - decline from the previous year."
                )
            }
            .padding(AppSpacing.lg)
            .background(
                RoundedRectangle(cornerRadius: AppCornerRadius.large)
                    .cardFill()
            )
        }
    }

    private func chartLegendExplanation(color: Color, title: String, description: String) -> some View {
        HStack(alignment: .top, spacing: AppSpacing.md) {
            Circle()
                .fill(color)
                .frame(width: 12, height: 12)
                .padding(.top, 4)

            VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                Text(title)
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundColor(AppColors.textPrimary)

                Text(description)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

#Preview {
    GrowthInfoSheet()
}
