//
//  ClubStakeRow.swift
//  ios
//
//  Molecule: one stake outside the 13F — logo or letter, name, what it is and where it was
//  disclosed on the left; the disclosed figure and what that figure means on the right.
//
//  The WHOLE row is one tap: a listed company opens its stock page, anything else opens the
//  document the figure comes from. A listed row keeps its source reachable through a separate
//  small button BESIDE the main one (never a Button inside a Button).
//
//  Nothing here may read as shares held when it is not: `rowKindLine` always says what the
//  stake is ("Commitment, not a holding"), and an amount is only drawn with its basis.
//

import SwiftUI

struct ClubStakeRow: View {
    let stake: ClubStake
    let onOpenTicker: (String) -> Void
    let onOpenSource: (URL) -> Void

    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    var body: some View {
        HStack(spacing: 0) {
            if let symbol = stake.symbol {
                Button { onOpenTicker(symbol) } label: { content }
                    .buttonStyle(.plain)
                    .accessibilityLabel(stake.accessibilityText)
                    .accessibilityHint("Opens \(symbol)")
                if let url = stake.sourceURL {
                    Button { onOpenSource(url) } label: {
                        Image(systemName: "doc.text")
                            .font(AppTypography.iconSmall)
                            .foregroundColor(AppColors.primaryBlue)
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Source: \(stake.sourceTitle)")
                    .accessibilityHint("Opens the source document")
                }
            } else if let url = stake.sourceURL {
                Button { onOpenSource(url) } label: { content }
                    .buttonStyle(.plain)
                    .accessibilityLabel(stake.accessibilityText)
                    .accessibilityHint("Opens the source document")
            } else {
                content
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(stake.accessibilityText)
            }
        }
    }

    private var content: some View {
        HStack(spacing: AppSpacing.md) {
            ClubLogoTile(symbol: stake.logoSymbol, monogram: stake.monogram)

            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .top, spacing: AppSpacing.sm) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(stake.rowName)
                            .font(AppTypography.bodyEmphasis)
                            .foregroundColor(AppColors.textPrimary)
                            .fixedSize(horizontal: false, vertical: true)
                        Text(stake.rowKindLine)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    if !dynamicTypeSize.isAccessibilitySize {
                        // Its own width, never a fixed column: the name gets what is left.
                        figure(.trailing)
                    }
                }
                if dynamicTypeSize.isAccessibilitySize { figure(.leading) }
                // Under both columns: a filing's name needs the whole width.
                Text(stake.sourceLine)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
                if let stale = stake.staleText {
                    Text(stale)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .multilineTextAlignment(.leading)
        }
        .padding(.vertical, AppSpacing.md)
        .padding(.leading, AppSpacing.md)
        // The source button brings its own 44pt, so a listed row gives up its trailing inset.
        .padding(.trailing, stake.symbol != nil && stake.sourceURL != nil ? 0 : AppSpacing.md)
        .contentShape(Rectangle())
    }

    @ViewBuilder
    private func figure(_ alignment: HorizontalAlignment) -> some View {
        if let main = stake.figureMain {
            VStack(alignment: alignment, spacing: 2) {
                Text(main)
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.textPrimary)
                    .monospacedDigit()
                if let basis = stake.figureBasis {
                    Text(basis)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textSecondary)
                        .multilineTextAlignment(alignment == .leading ? .leading : .trailing)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        } else if stake.kind != .commitment {
            // A commitment already says what it is on the left; anything else with no figure
            // must not look like a figure that failed to load.
            Text("Not disclosed")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
        }
    }
}

#Preview {
    VStack(spacing: 0) {
        ForEach(TrillionClubSamples.nvidiaDetailLocked?.stakes ?? []) {
            ClubStakeRow(stake: $0, onOpenTicker: { _ in }, onOpenSource: { _ in })
        }
    }
    .cardSurface()
    .padding()
    .background(AppColors.background)
}
