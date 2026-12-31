//
//  SearchLearnRow.swift
//  ios
//
//  Molecule: one of Wiser's own pages on the search screen, a lesson, a Money Move, a book or a
//  core. Same shape as `SearchResultRow`, which is built around a ticker.
//

import SwiftUI

struct SearchLearnRow: View {
    let hit: LearnSearchHit
    var onTap: (() -> Void)?

    var body: some View {
        Button(action: { onTap?() }) {
            HStack(spacing: AppSpacing.md) {
                IconTile(
                    systemName: hit.symbol,
                    accent: AppColors.primaryBlue,
                    size: 44,
                    cornerRadius: AppCornerRadius.small,
                    iconPointSize: 20
                )

                VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                    Text(hit.title)
                        .font(AppTypography.bodyEmphasis)
                        .foregroundColor(AppColors.textPrimary)

                    Text(hit.detail)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textSecondary)
                }
                // A core's title and its book's can both need two lines.
                .multilineTextAlignment(.leading)

                Spacer(minLength: AppSpacing.sm)

                Image(systemName: "chevron.right")
                    .font(AppTypography.iconSmall).fontWeight(.semibold)
                    .foregroundColor(AppColors.textMuted)
                    .accessibilityHidden(true)
            }
            .padding(.vertical, AppSpacing.md)
            .contentShape(Rectangle())
        }
        .buttonStyle(PlainButtonStyle())
    }
}

#Preview {
    VStack(spacing: 0) {
        ForEach(LearnSearchHit.sampleData) { hit in
            SearchLearnRow(hit: hit)
            Divider()
                .overlay(AppColors.cardBackgroundLight)
        }
    }
    .padding(.horizontal, AppSpacing.lg)
    .background(AppColors.background)
}
