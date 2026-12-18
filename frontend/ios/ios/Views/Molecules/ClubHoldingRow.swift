//
//  ClubHoldingRow.swift
//  ios
//
//  Molecule: one 13F position of a Trillion-Dollar Club company — logo, name,
//  "SPCX · $19.7B · 41%", and how the NUMBER OF SHARES moved since the quarter before.
//
//  COLOUR MEANS SHARES, NOT PROFIT. Until 2026-12-18 the chip was always grey. The owner then
//  chose a design with green for more shares and red for fewer ("use All 8 holdings … in B").
//  Two things keep it honest: the chip always says "shares" (or "More shares"), and "Newly
//  reported" is never green — most new rows in Q2 2026 were IPO conversions, not purchases.
//  Pinned by backend/tests/test_ios_trillion_club_guards.py.
//
//  Not a Button: the screen wraps a row in one only when it has a routable symbol, so a row
//  with nowhere to go never looks tappable.
//
//  LOCKED (`isLocked`): a blurred stand-in for a holding a Free caller does not receive, drawn
//  over placeholder words in the same layout so the list keeps its real length. It never loads
//  a logo. The gate is on the server; the blur hides nothing real.
//

import SwiftUI

struct ClubHoldingRow: View {
    let position: ClubPosition
    var isLocked: Bool = false

    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    static let logoSize: CGFloat = 40
    /// Enough to make the text unreadable without smearing past the row (ThemeCompanyRow's).
    static let lockBlurRadius: CGFloat = 6

    var body: some View {
        if isLocked {
            row
                .blur(radius: Self.lockBlurRadius)
                .accessibilityHidden(true)
        } else {
            row
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(position.accessibilityText)
        }
    }

    private var row: some View {
        HStack(spacing: AppSpacing.md) {
            // A listed holding's symbol, through the LOGO sanitiser, so an odd symbol draws a
            // letter rather than another company's mark. A locked row has no symbol at all.
            ClubLogoTile(symbol: isLocked ? nil : ClubSanitize.logoSymbol(position.symbol),
                         monogram: position.monogram, size: Self.logoSize)

            VStack(alignment: .leading, spacing: 2) {
                Text(position.name)
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.textPrimary)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                if let line = isLocked ? "Ticker · value · share" : position.rowLine {
                    Text(line)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textSecondary)
                        .monospacedDigit()
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let listed = position.newlyListedText {
                    Text(listed)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                // At the largest text sizes the chip takes its own line under the name.
                if dynamicTypeSize.isAccessibilitySize { changeTag }
            }
            .multilineTextAlignment(.leading)

            Spacer(minLength: AppSpacing.sm)
            if !dynamicTypeSize.isAccessibilitySize {
                changeTag
                    .layoutPriority(1)
            }
        }
        .padding(AppSpacing.md)
        .frame(minHeight: 64)
    }

    @ViewBuilder
    private var changeTag: some View {
        if let tag = position.shareChangeTag {
            if tag.direction == .unchanged {
                Text(tag.text)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize()
            } else {
                TintedTagBadge(text: tag.text, color: Self.ink(tag.direction))
                    .fixedSize()
            }
        }
    }

    /// TEXT-role inks: the chip behind them is opaque `cardBackgroundLight`, which every text
    /// token clears at 4.5:1.
    static func ink(_ direction: ClubShareChangeTag.Direction) -> Color {
        switch direction {
        case .up: return AppColors.gain
        case .down: return AppColors.loss
        case .new: return AppColors.primaryBlue
        case .other, .unchanged: return AppColors.textSecondary
        }
    }
}

#Preview {
    VStack(spacing: 0) {
        ForEach(TrillionClubSamples.nvidiaDetailLocked?.holdings ?? []) { ClubHoldingRow(position: $0) }
        ClubHoldingRow(position: .lockedPlaceholder(0), isLocked: true)
    }
    .cardSurface()
    .padding()
    .background(AppColors.background)
}
