//
//  ThemeInsightCard.swift
//  ios
//
//  Molecule: the theme detail's "Why it moved on Dec 18" card — a dated, one-paragraph summary of
//  what is driving the theme, written once per US trading day after the close from its
//  stocks' news (backend `theme_insights_service`). Its title always names the DAY: a summary
//  is about a specific session, and undated text beside live numbers reads as a claim about
//  today. The live side of the page is `ThemeTodayCard`, above it.
//

import SwiftUI

struct ThemeInsightCard: View {
    let insight: ThemeInsight
    /// The theme's change on the note's own day (`ThemeInsight.explained`); nil → no badge.
    var move: ThemeDayMove? = nil
    var onTickerTap: ((String) -> Void)? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            HStack(spacing: AppSpacing.sm) {
                Label(insight.title, systemImage: AppSymbols.ai)
                    .font(AppTypography.labelEmphasis)
                    .foregroundColor(AppColors.primaryBlue)
                if let move {
                    Spacer(minLength: 0)
                    DayChangeBadge(text: move.text, isPositive: move.isPositive)
                }
            }

            if !insight.headline.isEmpty {
                Text(insight.headline)
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Text(insight.summary)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)

            if !insight.tickers.isEmpty {
                HStack(spacing: 6) {
                    ForEach(insight.tickers.prefix(4), id: \.self) { ticker in
                        Button { onTickerTap?(ticker) } label: {
                            Text(ticker)
                                .font(AppTypography.captionEmphasis)
                                .foregroundColor(AppColors.textPrimary)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 4)
                                .background(Capsule().fill(AppColors.textPrimary.opacity(0.06)))
                        }
                        .buttonStyle(.plain)
                        .accessibilityHint("Opens \(ticker)")
                    }
                }
            }
        }
        .padding(AppSpacing.lg)
        .frame(maxWidth: .infinity, alignment: .leading)
        .cardSurface()
    }
}

#Preview {
    ThemeInsightCard(insight: ThemeInsight(dto: ThemeInsightDTO(
        asOf: "2026-09-23",
        headline: "Chip stocks slip as memory prices cool",
        summary: "Memory makers led the theme lower after an industry tracker reported softer DRAM contract prices; equipment names were steadier.",
        tickers: ["MU", "AMAT"]))!)
        .padding()
        .background(AppColors.background)
}
