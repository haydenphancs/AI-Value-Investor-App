//
//  SearchResultsSection.swift
//  ios
//
//  Organism: the LIVE ticker/company results for whatever is currently typed, or the line that
//  says there are none.
//
//  Split out from RecentSearchesSection, which used to render these under a "Recent Searches"
//  heading — one array doing two unrelated jobs, which is why the history never existed.
//

import SwiftUI

struct SearchResultsSection: View {
    let items: [SearchResultItem]
    /// The text a FINISHED search found nothing for. nil while none has finished, so nothing is
    /// drawn for a debounce in flight or a failed search (that one has its own banner).
    let nothingFoundFor: String?
    /// Wiser's search lists its own lessons and books above these rows. There the rows are named for
    /// what they are, and the hint names what else that search can find.
    var isBelowLearn = false
    var onItemTapped: ((SearchResultItem) -> Void)?

    var body: some View {
        if !items.isEmpty {
            VStack(alignment: .leading, spacing: AppSpacing.md) {
                Text(isBelowLearn ? "Companies, Funds & Coins" : "Results")
                    .font(AppTypography.heading)
                    .foregroundColor(AppColors.textPrimary)
                    .padding(.horizontal, AppSpacing.lg)

                VStack(spacing: 0) {
                    ForEach(items) { item in
                        SearchResultRow(item: item, onTap: { onItemTapped?(item) })

                        if item.id != items.last?.id {
                            Divider()
                                .overlay(AppColors.cardBackgroundLight.opacity(0.5))
                        }
                    }
                }
                .padding(.horizontal, AppSpacing.lg)
            }
        } else if let nothingFoundFor {
            VStack(spacing: AppSpacing.sm) {
                Image(systemName: "magnifyingglass")
                    .font(AppTypography.iconLarge)
                    .foregroundColor(AppColors.textMuted)
                    .accessibilityHidden(true)

                Text("Nothing found for “\(nothingFoundFor)”")
                    .font(AppTypography.body)
                    .foregroundColor(AppColors.textPrimary)
                    .lineLimit(3)

                Text(isBelowLearn
                     ? "Try a topic, a book or the name of a company."
                     : "Try the name or ticker of a company, fund or coin.")
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
            }
            .multilineTextAlignment(.center)
            .frame(maxWidth: .infinity)
            .padding(.horizontal, AppSpacing.xl)
            .padding(.top, AppSpacing.xxl)
            .accessibilityElement(children: .combine)
        }
    }
}

#Preview {
    ScrollView {
        SearchResultsSection(items: SearchResultItem.sampleData, nothingFoundFor: nil)
        SearchResultsSection(items: [], nothingFoundFor: "zzqqx")
        SearchResultsSection(items: [], nothingFoundFor: "zzqqx", isBelowLearn: true)
    }
    .background(AppColors.background)
}
