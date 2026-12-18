//
//  ExtendedHoursPriceLine.swift
//  ios
//
//  Molecule: the detail header's second line outside the regular session (owner,
//  2026-12-08: "Second line") — "☾ After hours $182.20 -1.18 (-0.64%)", or "☀ Pre-market …"
//  before the open. The big price above it stays the regular close; this line is the move
//  since the bell, measured from that very price (`ExtendedHoursMove`).
//

import SwiftUI

struct ExtendedHoursPriceLine: View {
    let move: ExtendedHoursMove

    /// The header's own day-change colours; a flat move asserts no direction.
    private var moveColor: Color {
        switch move.direction {
        case .up:   return AppColors.bullish
        case .down: return AppColors.bearish
        case .flat: return AppColors.textSecondary
        }
    }

    var body: some View {
        // Never truncated with "…": a narrower layout drops the words first, then the dollar
        // move — the price and the percentage always stay.
        ViewThatFits(in: .horizontal) {
            line(showLabel: true, showAmount: true)
            line(showLabel: false, showAmount: true)
            line(showLabel: false, showAmount: false)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(move.spokenDescription)
    }

    private func line(showLabel: Bool, showAmount: Bool) -> some View {
        HStack(spacing: 4) {
            Image(systemName: move.session.symbolName)
                .font(AppTypography.iconTiny)
                .foregroundColor(AppColors.textSecondary)

            if showLabel {
                Text(move.label)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
            }

            Text(move.formattedPrice)
                .font(AppTypography.labelSmall)
                .fontWeight(.semibold)
                .foregroundColor(AppColors.textPrimary)

            Text(showAmount ? "\(move.formattedChange) (\(move.formattedPercent))" : move.formattedPercent)
                .font(AppTypography.labelSmall)
                .fontWeight(.semibold)
                .foregroundColor(moveColor)
        }
        .lineLimit(1)
        .fixedSize(horizontal: true, vertical: false)
    }
}

#Preview {
    VStack(alignment: .trailing, spacing: AppSpacing.lg) {
        ExtendedHoursPriceLine(move: ExtendedHoursMove(
            session: .afterHours, price: 182.20, change: -1.18, changePercent: -0.64))
        ExtendedHoursPriceLine(move: ExtendedHoursMove(
            session: .preMarket, price: 184.05, change: 0.67, changePercent: 0.37))
        ExtendedHoursPriceLine(move: ExtendedHoursMove(
            session: .afterHours, price: 1234.56, change: 0, changePercent: 0))
        ExtendedHoursPriceLine(move: ExtendedHoursMove(
            session: .overnight, price: 133.77, change: -4.17, changePercent: -3.02))
        // A narrow column: the words drop first, never the numbers.
        ExtendedHoursPriceLine(move: ExtendedHoursMove(
            session: .afterHours, price: 12345.67, change: -123.45, changePercent: -0.99))
            .frame(width: 170, alignment: .trailing)
    }
    .padding()
    .background(AppColors.background)
}
