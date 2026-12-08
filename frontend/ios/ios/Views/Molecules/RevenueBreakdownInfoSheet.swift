//
//  RevenueBreakdownInfoSheet.swift
//  ios
//
//  Molecule: Info sheet explaining revenue breakdown for value investors.
//  Text sizes match GrowthInfoSheet (owner 2026-12-07: "i want to have the same size as
//  here"): card titles bodyEmphasis, card text bodySmall, section headings headingSmall.
//

import SwiftUI

struct RevenueBreakdownInfoSheet: View {
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: AppSpacing.xxl) {
                    headerSection

                    // The one equation the four columns draw
                    formulaCard

                    chartExplanation

                    educationalSection

                    keyRatiosSection
                }
                .padding(AppSpacing.lg)
            }
            .background(AppColors.background)
            .navigationTitle("Understanding Revenue")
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

    // MARK: - Header

    private var headerSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            HStack(spacing: AppSpacing.sm) {
                Image(systemName: "chart.bar.xaxis")
                    .font(AppTypography.iconXL)
                    .foregroundColor(AppColors.primaryBlue)

                Text("Revenue Breakdown")
                    .font(AppTypography.titleCompact)
                    .foregroundColor(AppColors.textPrimary)
            }

            Text("This chart follows one year of a company's money: what came in from sales, what it spent, and what was left.")
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(AppSpacing.lg)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.large)
                .cardFill()
        )
    }

    // MARK: - Formula

    /// The standard income-statement chain (multi-step format): revenue − cost of sales =
    /// gross profit; − operating expenses = operating profit; ± non-operating items
    /// (interest, investment gains or losses, one-offs, minority interest) − tax = net
    /// profit. "Other" is ± because it goes either way: the backend's plug
    /// (`revenue − CoS − OpEx − tax − net income`) draws as a grey "Interest & Other" cost
    /// when positive and a green "Other Income" column when negative.
    private var formulaCard: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            Text("The Formula")
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)

            VStack(alignment: .leading, spacing: AppSpacing.sm) {
                Text("Revenue − Cost of Sales − Op. Expense − Tax ± Other = Net Profit (or Loss)")
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.primaryBlue)
                    .fixedSize(horizontal: false, vertical: true)

                Text("Start with all the money from sales. Take away what the products cost to make, what it cost to run the business, and taxes. Then add or take away everything else, like interest, gains or losses on investments, and one-time items. What is left is the profit. Below zero, it is a loss.")
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)

                Text("Why \"±\"? \"Other\" can go either way. When it adds money, the chart shows a green \"Other Income\" column. When it costs money, it shows a grey \"Interest & Other\" step.")
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)

                HStack(alignment: .top, spacing: AppSpacing.sm) {
                    Text("Example:")
                        .font(AppTypography.captionEmphasis)
                        .foregroundColor(AppColors.accentCyan)

                    Text("$100 − $40 − $30 − $5 + $10 = $35 profit")
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.top, AppSpacing.xs)
            }
            .padding(AppSpacing.md)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                    .cardFill()
            )
        }
    }

    // MARK: - Chart Explanation

    private var chartExplanation: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            Text("Reading the Chart")
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)

            VStack(spacing: AppSpacing.md) {
                explanationRow(
                    color: RevenueSource.iPhoneColor,
                    title: "Revenue (left column)",
                    description: "All the money from sales, split by business. If the company's units sell to each other, the stack is taller than real revenue and a grey \"Intersegment eliminations\" step takes the double count out. \"Unallocated\" is revenue no business line covers. On a lender, \"Interest Paid and Other\" is the interest it pays out, which its reported revenue includes."
                )

                explanationRow(
                    color: AppColors.loss,
                    title: "Costs (steps down)",
                    description: "Each step takes money away: Cost of Sales, Op. Expense, Tax, and a grey \"Interest & Other\" step when other items cost money."
                )

                explanationRow(
                    color: AppColors.gain,
                    title: "Other Income (green column)",
                    description: "Money from outside the main business, like investment gains or interest earned. It is added back on top of what the costs left."
                )

                explanationRow(
                    color: AppColors.textMuted,
                    title: "Result (right column)",
                    description: "Green above zero = Net Profit. Red below zero = Net Loss. In a loss year, the gap between the green column and the zero line is the loss. A small loss is drawn a little bigger so you can see it; the amounts under the bars show the real sizes."
                )
            }
        }
    }

    private func explanationRow(color: Color, title: String, description: String) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            HStack(spacing: AppSpacing.sm) {
                Circle()
                    .fill(color)
                    .frame(width: 12, height: 12)

                Text(title)
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.textPrimary)
            }

            Text(description)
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

    // MARK: - What to Look For

    private var educationalSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            Text("What to Look For")
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)

            VStack(spacing: AppSpacing.md) {
                ForEach(RevenueBreakdownInfoItem.educationalContent) { item in
                    infoCard(item: item)
                }
            }
        }
    }

    private func infoCard(item: RevenueBreakdownInfoItem) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            HStack(spacing: AppSpacing.sm) {
                Image(systemName: item.icon)
                    .font(AppTypography.iconDefault)
                    .foregroundColor(AppColors.primaryBlue)
                    .frame(width: 24)

                Text(item.title)
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.textPrimary)
            }

            Text(item.description)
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

    // MARK: - Key Ratios Section

    private var keyRatiosSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            Text("Key Profitability Ratios")
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)

            VStack(spacing: AppSpacing.md) {
                ratioRow(
                    name: "Gross Margin",
                    formula: "(Revenue − Cost of Sales) / Revenue",
                    benchmark: "Tech: 50-70%, Retail: 20-40%"
                )

                ratioRow(
                    name: "Operating Margin",
                    formula: "Operating Profit / Revenue",
                    benchmark: "Tech: 20-35%, Manufacturing: 5-15%"
                )

                ratioRow(
                    name: "Net Profit Margin",
                    formula: "Net Profit / Revenue",
                    benchmark: "Healthy: 10-20%, Excellent: >20%"
                )
            }
        }
    }

    private func ratioRow(name: String, formula: String, benchmark: String) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            Text(name)
                .font(AppTypography.bodyEmphasis)
                .foregroundColor(AppColors.primaryBlue)

            Text(formula)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)

            Text(benchmark)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.accentCyan)
        }
        .padding(AppSpacing.md)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                .cardFill()
        )
    }
}

#Preview {
    RevenueBreakdownInfoSheet()
}
