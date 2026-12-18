//
//  ClubWhatChangedCard.swift
//  ios
//
//  Molecule: "What changed" at the top of a Trillion-Dollar Club company — one sentence, the
//  reported total, and a chip per holding whose share count moved. Every word is written by
//  code from the filing's numbers (`TrillionClubDetail.whatChanged`); there is no AI text here.
//
//  The chips are labels, not buttons: the holdings themselves are tappable rows further down.
//

import SwiftUI

struct ClubWhatChangedCard: View {
    let summary: ClubWhatChanged

    @State private var showsAll = false

    /// Alphabet changes dozens of holdings in a quarter; the card shows the first few.
    static let chipLimit = 8

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
                Image(systemName: "doc.text")
                    .font(AppTypography.iconSmall)
                    .foregroundColor(AppColors.primaryBlue)
                    .accessibilityHidden(true)
                Text("What changed")
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.primaryBlue)
                    .accessibilityAddTraits(.isHeader)
                Spacer(minLength: AppSpacing.sm)
                if let filed = summary.filedText {
                    Text(filed)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                }
            }

            Text(summary.headline)
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)
                .fixedSize(horizontal: false, vertical: true)

            if let valued = summary.body {
                Text(valued)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if !summary.chips.isEmpty {
                FlowLayout(spacing: AppSpacing.sm, lineSpacing: AppSpacing.sm) {
                    ForEach(visibleChips) { chip in
                        TintedTagBadge(text: chip.text, color: ClubHoldingRow.ink(chip.direction))
                            .monospacedDigit()
                            .accessibilityElement(children: .ignore)
                            .accessibilityLabel(chip.accessibilityText)
                    }
                }
                if summary.chips.count > visibleChips.count {
                    Button { showsAll = true } label: {
                        Text("Show all \(summary.chips.count) changes")
                            .font(AppTypography.labelEmphasis)
                            .foregroundColor(AppColors.primaryBlue)
                            .frame(minHeight: 44, alignment: .leading)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }

            if let gone = summary.goneText {
                Text(gone)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if let footnote = summary.footnote {
                Text(footnote)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(AppSpacing.lg)
        .frame(maxWidth: .infinity, alignment: .leading)
        .cardSurface(cornerRadius: AppCornerRadius.large)
    }

    private var visibleChips: [ClubChangeChip] {
        showsAll ? summary.chips : Array(summary.chips.prefix(Self.chipLimit))
    }
}

#Preview {
    Group {
        if let summary = TrillionClubSamples.nvidiaDetailLocked?.whatChanged {
            ClubWhatChangedCard(summary: summary)
        }
    }
    .padding()
    .background(AppColors.background)
}
