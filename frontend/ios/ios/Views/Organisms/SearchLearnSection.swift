//
//  SearchLearnSection.swift
//  ios
//
//  Organism: what Wiser itself has for the typed text, above the company results: lessons, Money
//  Moves, books and cores, each under its own heading.
//

import SwiftUI

struct SearchLearnSection: View {
    let hits: [LearnSearchHit]
    /// The text these rows answer. New text folds the long lists again.
    let searchText: String
    var onHitTapped: ((LearnSearchHit) -> Void)?

    /// A short word can match most of the 97 cores, and the company results sit below them.
    private static let foldedCount = 5

    @State private var openGroups: Set<LearnSearchGroup> = []

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xxl) {
            ForEach(LearnSearchGroup.allCases, id: \.self) { group in
                let found = hits.filter { $0.target.group == group }
                if !found.isEmpty {
                    list(of: found, in: group)
                }
            }
        }
        .padding(.horizontal, AppSpacing.lg)
        .onChange(of: searchText) { openGroups = [] }
    }

    private func list(of found: [LearnSearchHit], in group: LearnSearchGroup) -> some View {
        // Hiding a single row behind a button saves nothing.
        let folds = found.count > Self.foldedCount + 1
        let isOpen = openGroups.contains(group)
        let shown = folds && !isOpen ? Array(found.prefix(Self.foldedCount)) : found

        return VStack(alignment: .leading, spacing: AppSpacing.md) {
            Text(group.title)
                .font(AppTypography.heading)
                .foregroundColor(AppColors.textPrimary)
                .accessibilityAddTraits(.isHeader)

            VStack(spacing: 0) {
                ForEach(shown) { hit in
                    SearchLearnRow(hit: hit, onTap: { onHitTapped?(hit) })

                    if hit.id != shown.last?.id {
                        Divider()
                            .overlay(AppColors.cardBackgroundLight.opacity(0.5))
                    }
                }

                if folds {
                    foldButton(group, count: found.count, isOpen: isOpen)
                }
            }
        }
    }

    private func foldButton(_ group: LearnSearchGroup, count: Int, isOpen: Bool) -> some View {
        Button {
            if isOpen {
                openGroups.remove(group)
            } else {
                openGroups.insert(group)
            }
        } label: {
            HStack(spacing: AppSpacing.xs) {
                Text(isOpen ? "Show less" : "Show all \(count)")
                    .font(AppTypography.bodySmallEmphasis)

                Image(systemName: isOpen ? "chevron.up" : "chevron.down")
                    .font(AppTypography.caption)
                    .accessibilityHidden(true)
            }
            .foregroundColor(AppColors.primaryBlue)
            .frame(maxWidth: .infinity, minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(isOpen ? "Show fewer \(group.title)" : "Show all \(count) \(group.title)")
    }
}

#Preview {
    ScrollView {
        SearchLearnSection(hits: LearnSearchHit.sampleData, searchText: "moat")
    }
    .background(AppColors.background)
}
