//
//  ThemeTodayCard.swift
//  ios
//
//  Molecule: what moved in the theme's latest session, from the prices already on the page —
//  no AI and no extra request. It stands above the AI note while the numbers are about a newer
//  day than the note, which is written once, after the close (owner, 2026-12-20: "keep both of
//  them showing").
//

import SwiftUI

struct ThemeTodayCard: View {
    let move: ThemeDayMove
    /// Empty for a plan that sees part of the list: then the card names no company.
    let movers: ThemeMovers
    /// Every company in the theme, the withheld ones included.
    let companyCount: Int
    var onTickerTap: ((String) -> Void)? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            HStack(spacing: AppSpacing.sm) {
                // Worded again every minute: a page left open across the close stops saying
                // "moving". The hours know half-days and holidays.
                TimelineView(.everyMinute) { _ in
                    Label(ThemeMovers.title(day: move.day, now: Date(),
                                            isOpen: MarketHoursUtil.isRegularSessionOpen()),
                          systemImage: "chart.line.uptrend.xyaxis")
                        .font(AppTypography.labelEmphasis)
                        .foregroundColor(AppColors.primaryBlue)
                }
                Spacer(minLength: 0)
                DayChangeBadge(text: move.text, isPositive: move.isPositive)
            }
            if movers.isEmpty {
                Text("Average move of the theme's \(companyCount) companies.")
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                moverRow("Biggest gains", movers.gains, ink: AppColors.gain)
                moverRow("Biggest drops", movers.drops, ink: AppColors.loss)
            }
        }
        .padding(AppSpacing.lg)
        .frame(maxWidth: .infinity, alignment: .leading)
        .cardSurface()
    }

    @ViewBuilder
    private func moverRow(_ label: String, _ side: [ThemeMovers.Mover], ink: Color) -> some View {
        if !side.isEmpty {
            HStack(spacing: 6) {
                Text(label)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
                    .lineLimit(1)
                    .frame(width: 84, alignment: .leading)
                ForEach(side) { mover in
                    chip(mover, ink: ink)
                }
            }
        }
    }

    private func chip(_ mover: ThemeMovers.Mover, ink: Color) -> some View {
        Button { onTickerTap?(mover.ticker) } label: {
            HStack(spacing: 4) {
                Text(mover.ticker).foregroundColor(AppColors.textPrimary)
                Text(mover.text).foregroundColor(ink)
            }
            .font(AppTypography.captionEmphasis)
            .lineLimit(1)
            .minimumScaleFactor(0.8)
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            // Opaque: gain / loss ink loses its contrast on a tint.
            .background(Capsule().fill(AppColors.cardBackgroundLight))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(mover.ticker), \(mover.text)")
        .accessibilityHint("Opens \(mover.ticker)")
    }
}

#Preview {
    VStack(spacing: 16) {
        ThemeTodayCard(
            move: ThemeDayMove(text: "+1.20%", day: "2026-12-21", isPositive: true),
            movers: ThemeMovers([("MP", 6.1), ("DNN", 4.3), ("SGML", -3.2), ("FCX", 0.8)]),
            companyCount: 19)
        ThemeTodayCard(
            move: ThemeDayMove(text: "-0.84%", day: "2026-12-18", isPositive: false),
            movers: ThemeMovers([]), companyCount: 18)
    }
    .padding()
    .background(AppColors.background)
}
