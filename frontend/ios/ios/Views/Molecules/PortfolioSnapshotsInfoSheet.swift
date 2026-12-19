//
//  PortfolioSnapshotsInfoSheet.swift
//  ios
//
//  Molecule: "About portfolio Snapshots", opened by the "i" beside the Snapshots title in
//  Portfolio Insights (owner 2026-12-18: like the stock screen's "About Snapshots", "but focus on
//  the Portfolio insights"). It shares that sheet's blocks (`SnapshotBulletPoint`,
//  `RatingExplanation`, `ProTipCard`).
//
//  Descriptive only: what the numbers are, never what to do with them. Every line matches how the
//  server works the ratings out (`portfolio_insights_service.py`): a value-weighted average of
//  the holdings' own 1-5 ratings, a holding with no rating left out, the level rounded half up.
//

import SwiftUI

struct PortfolioSnapshotsInfoSheet: View {
    @Environment(\.dismiss) private var dismiss

    /// What each rating reads, in the card's row order.
    static let ratings: [(category: SnapshotCategory, text: String)] = [
        (.profitability, "Margins and returns on capital, compared with each stock's sector."),
        (.growth, "Growth in sales, earnings and cash flow, compared with each stock's sector."),
        (.price, "Valuation multiples, such as P/E, compared with each stock's peers. High means lower multiples than its peers. It is not a fair value and not a view on where a price is going."),
        (.financialHealth, "Balance-sheet checks, such as debt and short-term liquidity."),
        (.insidersOwnership, "How much insiders and institutions own, and their recent net share activity."),
    ]

    /// What each level means HERE: the portfolio's average, rounded to the nearest whole rating.
    static let levels: [(level: SnapshotRatingLevel, text: String)] = [
        (.excellent, "Your stocks' ratings average 4.5 or more out of 5."),
        (.strong, "Your stocks' ratings average 3.5 to just under 4.5."),
        (.average, "Your stocks' ratings average 2.5 to just under 3.5."),
        (.weak, "Your stocks' ratings average 1.5 to just under 2.5."),
        (.poor, "Your stocks' ratings average under 1.5."),
    ]

    static let notes: [(icon: String, text: String)] = [
        ("hand.tap.fill", "Tap a rating to see each holding behind it: its share of the value and its own rating."),
        ("arrow.up.arrow.down", "A level can move because a stock's own rating changed, or because your holdings or their values did. Levels are rounded, so a small move in the average may not show."),
        ("circle.slash", "ETFs, funds and coins have no Snapshot rating, so they are left out of the averages. A rating that couldn't be read, or that rests on too little data, is left out too. It shows as Not rated here, even where the stock's own screen shows one."),
        ("clock.arrow.circlepath", "With Pro or Max, Recent changes shows which ratings moved between your last two weekly summaries. It is updated every Saturday, so the ratings above it can already have moved again."),
        ("list.number", "When you hold many stocks, only your largest holdings are read. The card says how much of the value they cover."),
    ]

    static let overview = "Your whole portfolio on the same five Snapshot ratings each stock's detail screen shows. Each rating here is the average of your stocks' own ratings, weighted by value: a holding worth twice as much counts twice as much."

    static let disclaimer = "For education only. Not personalized investment advice."

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: AppSpacing.xl) {
                    section(icon: "chart.pie.fill", title: "What this card shows") {
                        Text(Self.overview)
                            .font(AppTypography.body)
                            .foregroundColor(AppColors.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    section(icon: "square.grid.2x2.fill", title: "The five ratings") {
                        ForEach(Self.ratings, id: \.category) { rating in
                            SnapshotBulletPoint(
                                icon: rating.category.iconName,
                                title: rating.category.rawValue,
                                description: rating.text
                            )
                            .accessibilityElement(children: .combine)
                        }
                    }
                    section(icon: "star.fill", title: "What the levels mean") {
                        ForEach(Self.levels, id: \.level) { item in
                            RatingExplanation(
                                rating: item.level.displayName,
                                color: item.level.color,
                                stars: item.level.starCount,
                                description: item.text
                            )
                            .accessibilityElement(children: .ignore)
                            .accessibilityLabel("\(item.level.displayName), \(item.level.starCount) of 5. \(item.text)")
                        }
                    }
                    section(icon: "lightbulb.fill", title: "Good to know") {
                        ForEach(Self.notes, id: \.icon) { note in
                            ProTipCard(icon: note.icon, tip: note.text)
                                .accessibilityElement(children: .combine)
                        }
                    }
                    Text(Self.disclaimer)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(AppSpacing.lg)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .background(AppColors.background)
            .navigationTitle("About portfolio Snapshots")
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

    private func section<Content: View>(icon: String, title: String,
                                        @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            HStack(spacing: AppSpacing.sm) {
                Image(systemName: icon)
                    .font(AppTypography.iconMedium)
                    .foregroundColor(AppColors.neutral)
                    .accessibilityHidden(true)
                Text(title)
                    .font(AppTypography.headingSmall)
                    .foregroundColor(AppColors.textPrimary)
                    .accessibilityAddTraits(.isHeader)
            }
            content()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

#Preview {
    PortfolioSnapshotsInfoSheet()
}
