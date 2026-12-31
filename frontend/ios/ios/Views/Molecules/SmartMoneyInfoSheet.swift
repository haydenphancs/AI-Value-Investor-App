//
//  SmartMoneyInfoSheet.swift
//  ios
//
//  Molecule: Educational sheet explaining smart money tracking
//  Includes Peter Lynch quote and guidance for novice investors
//

import SwiftUI

struct SmartMoneyInfoSheet: View {
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: AppSpacing.xl) {
                    // Peter Lynch Quote
                    quoteSection

                    // What is Smart Money
                    whatIsSmartMoneySection

                    // Types of Smart Money
                    smartMoneyTypesSection

                    // Key Takeaways
                    keyTakeawaysSection
                }
                .padding(AppSpacing.lg)
            }
            .background(AppColors.background)
            .navigationTitle("Smart Money")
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

    // MARK: - Quote Section

    private var quoteSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            Image(systemName: "quote.opening")
                .font(AppTypography.iconXL)
                .foregroundColor(AppColors.primaryBlue)

            // Lynch's own words only. "(taxes, divorce, buying a house)" used to sit inside the
            // quotation marks; it is not in his line, so it made a real person say something he
            // did not.
            Text("Insiders might sell their shares for any number of reasons, but they buy them for only one: they think the price will rise.")
                .font(AppTypography.body)
                .italic()
                .foregroundColor(AppColors.textPrimary)
                .fixedSize(horizontal: false, vertical: true)

            Text("— Peter Lynch")
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.primaryBlue)
        }
        .padding(AppSpacing.lg)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.large)
                .cardFill()
                .overlay(
                    RoundedRectangle(cornerRadius: AppCornerRadius.large)
                        .stroke(AppColors.primaryBlue.opacity(0.3), lineWidth: 1)
                )
        )
    }

    // MARK: - What is Smart Money

    private var whatIsSmartMoneySection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            Text("What is Smart Money?")
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)

            Text("\"Smart Money\" refers to capital invested by those with deep knowledge of the market or a specific company. Tracking their buying and selling patterns can provide valuable signals about a stock's future direction.")
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)

            Text("The chart shows stock price (top) alongside buy/sell activity (bottom), letting you see when smart money acted relative to price movements.")
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    // MARK: - Smart Money Types

    private var smartMoneyTypesSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            Text("Types of Smart Money")
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)

            VStack(spacing: AppSpacing.md) {
                smartMoneyTypeCard(
                    icon: "person.fill.checkmark",
                    title: "Insider Trading",
                    description: "Legal trades by company executives, directors, and employees. They have the deepest knowledge of the company.",
                    signal: "Insider buying is one of the strongest bullish signals. Selling is less meaningful (they may need cash).",
                    signalType: .bullish
                )

                smartMoneyTypeCard(
                    icon: "building.columns.fill",
                    title: "Institutions",
                    description: "Mutual funds, pension funds, hedge funds, and other large investors. 13F filings show what they hold at the end of a quarter, so each bar is the net change in shares, not every purchase and sale.",
                    signal: "Large position increases by major institutions often precede gains. Watch for coordinated buying.",
                    signalType: .neutral
                )

                smartMoneyTypeCard(
                    icon: "building.2.fill",
                    title: "Congress",
                    description: "U.S. lawmakers must disclose their stock trades. Some have access to non-public information.",
                    signal: "Trades by members on relevant committees (e.g., tech committee buying tech stocks) can be informative.",
                    signalType: .neutral
                )
            }
        }
    }

    private enum SignalType {
        case bullish, neutral, bearish

        var color: Color {
            switch self {
            case .bullish: return AppColors.bullish
            case .neutral: return AppColors.neutral
            case .bearish: return AppColors.bearish
            }
        }
    }

    private func smartMoneyTypeCard(
        icon: String,
        title: String,
        description: String,
        signal: String,
        signalType: SignalType
    ) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            HStack(spacing: AppSpacing.sm) {
                Image(systemName: icon)
                    .font(AppTypography.iconMedium)
                    .foregroundColor(AppColors.primaryBlue)
                    .frame(width: 24)

                Text(title)
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.textPrimary)
            }

            Text(description)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)

            Text(signal)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.top, AppSpacing.xs)
        }
        .padding(AppSpacing.md)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                .cardFill()
        )
    }

    // MARK: - Key Takeaways

    private var keyTakeawaysSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            Text("Key Takeaways")
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)

            VStack(spacing: AppSpacing.md) {
                takeawayRow(
                    number: "1",
                    title: "Buying > Selling",
                    description: "Pay more attention to buying activity. Selling has many innocent explanations."
                )

                takeawayRow(
                    number: "2",
                    title: "Look for Patterns",
                    description: "Consistent buying over months is more meaningful than a single large purchase."
                )

                takeawayRow(
                    number: "3",
                    title: "Compare to Price",
                    description: "Smart money buying during dips suggests they see value. Buying at highs shows strong conviction."
                )

                takeawayRow(
                    number: "4",
                    title: "Don't Follow Blindly",
                    description: "Smart money can be wrong. Use this as one data point among many in your research."
                )
            }
        }
    }

    private func takeawayRow(number: String, title: String, description: String) -> some View {
        HStack(alignment: .top, spacing: AppSpacing.md) {
            Text(number)
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.primaryBlue)
                .frame(width: 24, height: 24)
                .background(
                    // Opaque: `primaryBlue` on its own 15% tint is 4.19:1 in light
                    // (test_ios_theme_parity §6c). The row is a `.cardFill()`.
                    Circle()
                        .fill(AppColors.cardBackgroundLight)
                )

            VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                Text(title)
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.textPrimary)

                Text(description)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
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
    SmartMoneyInfoSheet()
}
