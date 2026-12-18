//
//  ClubValueHistoryCard.swift
//  ios
//
//  Molecule: "Value of its stock holdings" — what each quarter's 13F added up to, one bar per
//  quarter end, the latest highlighted. The earlier quarters are Pro: a Free caller never
//  receives them, so `isLocked` shows the plan card in the bars' place.
//
//  The total moves with share PRICES as well as with the shares held, and the note says so.
//

import SwiftUI

struct ClubValueHistoryCard: View {
    let points: [ClubValuePoint]
    let isLocked: Bool
    let onUnlock: () -> Void

    private static let barHeight: CGFloat = 104

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                Text("Value of its stock holdings")
                    .font(AppTypography.headingSmall)
                    .foregroundColor(AppColors.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityAddTraits(.isHeader)
                Text("U.S.-listed stocks, at each quarter end")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if isLocked {
                LockedSectionCard(
                    title: "Value of its stock holdings",
                    message: "Earlier quarters of this company's 13F are part of a plan. "
                        + "The latest quarter stays free.",
                    nested: true,
                    onTap: onUnlock
                )
            } else {
                HStack(alignment: .bottom, spacing: AppSpacing.sm) {
                    ForEach(points) { bar($0) }
                }
                Text("Includes price moves, not only changes in shares.")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(AppSpacing.lg)
        .frame(maxWidth: .infinity, alignment: .leading)
        .cardSurface(cornerRadius: AppCornerRadius.large)
    }

    private func bar(_ point: ClubValuePoint) -> some View {
        VStack(spacing: AppSpacing.xs) {
            caption(point.valueText, isLatest: point.isLatest)
            RoundedRectangle(cornerRadius: 5, style: .continuous)
                .fill(point.isLatest ? AppColors.primaryGraphic : AppColors.growthSectorGray)
                // A quarter that is tiny beside the largest still draws a sliver.
                .frame(height: max(4, Self.barHeight * point.fraction))
            caption(point.label, isLatest: point.isLatest)
        }
        .frame(maxWidth: .infinity)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(point.accessibilityText)
    }

    private func caption(_ text: String, isLatest: Bool) -> some View {
        Text(text)
            .font(isLatest ? AppTypography.captionEmphasis : AppTypography.caption)
            .foregroundColor(isLatest ? AppColors.textPrimary : AppColors.textSecondary)
            .monospacedDigit()
            .lineLimit(1)
            .minimumScaleFactor(0.6)
    }
}

#Preview {
    ClubValueHistoryCard(points: [], isLocked: true, onUnlock: {})
        .padding()
        .background(AppColors.background)
}
