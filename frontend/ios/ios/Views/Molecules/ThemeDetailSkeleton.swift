//
//  ThemeDetailSkeleton.swift
//  ios
//
//  Molecule: the Emerging Frontiers theme page BELOW its hero, while the page's first load is
//  in flight.
//
//  WHY THIS EXISTS. Opening a theme took ~2 s (owner, 2026-12-21: "improve performance or find a
//  way to make it feel instantly"), and for all of it the screen was a bare spinner on an empty
//  page. Now the hero paints at frame 0 from the tapped Home card and this stands where the
//  cards and the company list will be, shaped like them — the day's move card, the performance
//  card, then the "Companies" list in one card with hairline rows — so the page fills in place.
//
//  Inert by construction: no Button, no gesture, one VoiceOver element for the whole block. It
//  knows no domain model. Same idioms as `HomeDashboardSkeleton` and `DetailTabSkeleton`:
//  `ShimmerEffect`'s `.shimmer()`, `cardBackgroundLight` bars on card surfaces.
//

import SwiftUI

struct ThemeDetailSkeleton: View {
    /// Placeholder company rows. A theme lists more, but this fills the screen without
    /// promising a count.
    var rowCount: Int = 5

    /// `ThemeCompanyRow`'s logo tile, and where its hairline divider starts (logo + gap + padding).
    private static let logoSize: CGFloat = 40
    private static let dividerInset: CGFloat = 68

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xl) {
            moveCard
                .padding(.horizontal, AppSpacing.lg)
            performanceCard
                .padding(.horizontal, AppSpacing.lg)
            VStack(alignment: .leading, spacing: AppSpacing.md) {
                bar(width: 120, height: 20)
                companyRows
            }
            .padding(.horizontal, AppSpacing.lg)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.bottom, 40)
        .shimmer()
        // One announcement for the whole block. `children: .ignore` matters: without it the
        // label sits on a container whose bars stay individually reachable.
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Loading")
    }

    // MARK: - Cards

    /// `ThemeTodayCard`: a title with the day's badge, then a line or two about the movers.
    private var moveCard: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            HStack(spacing: AppSpacing.sm) {
                bar(width: 150, height: 16)
                Spacer(minLength: 0)
                Capsule(style: .continuous)
                    .fill(AppColors.cardBackgroundLight)
                    .frame(width: 64, height: 24)
            }
            bar(width: nil, height: 12)
            bar(width: 200, height: 12)
        }
        .padding(AppSpacing.lg)
        .frame(maxWidth: .infinity, alignment: .leading)
        .cardSurface()
    }

    /// `ThemePerformanceCard`: a heading and its basis line, three return columns, the chart.
    private var performanceCard: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            VStack(alignment: .leading, spacing: AppSpacing.xs) {
                bar(width: 190, height: 16)
                bar(width: 240, height: 10)
            }
            HStack(alignment: .top, spacing: AppSpacing.sm) {
                returnColumn(.leading)
                returnColumn(.center)
                returnColumn(.trailing)
            }
            bar(width: nil, height: 120)
        }
        .padding(AppSpacing.lg)
        .frame(maxWidth: .infinity, alignment: .leading)
        .cardSurface()
    }

    private func returnColumn(_ side: HorizontalAlignment) -> some View {
        VStack(alignment: side, spacing: AppSpacing.xs) {
            bar(width: 28, height: 10)
            bar(width: 60, height: 16)
            bar(width: 48, height: 10)
        }
        .frame(maxWidth: .infinity, alignment: Alignment(horizontal: side, vertical: .top))
    }

    /// The "Companies" card: `ThemeCompanyRow`'s geometry — a logo tile, name over ticker,
    /// price over change — with the same hairlines between rows.
    private var companyRows: some View {
        VStack(spacing: 0) {
            ForEach(0..<max(1, rowCount), id: \.self) { index in
                companyRow
                if index < max(1, rowCount) - 1 {
                    Rectangle()
                        .fill(AppColors.textPrimary.opacity(0.06))
                        .frame(height: 1)
                        .padding(.leading, Self.dividerInset)
                }
            }
        }
        .cardSurface()
    }

    private var companyRow: some View {
        HStack(spacing: AppSpacing.md) {
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(AppColors.cardBackgroundLight)
                .frame(width: Self.logoSize, height: Self.logoSize)
            VStack(alignment: .leading, spacing: AppSpacing.xs) {
                bar(width: 120, height: 14)
                bar(width: 56, height: 10)
            }
            Spacer(minLength: AppSpacing.sm)
            VStack(alignment: .trailing, spacing: AppSpacing.xs) {
                bar(width: 64, height: 14)
                bar(width: 44, height: 10)
            }
        }
        .padding(.vertical, AppSpacing.md)
        .padding(.horizontal, AppSpacing.md)
    }

    // MARK: - Bar

    /// `width == nil` fills the space offered.
    private func bar(width: CGFloat?, height: CGFloat) -> some View {
        RoundedRectangle(cornerRadius: 4, style: .continuous)
            .fill(AppColors.cardBackgroundLight)
            .frame(width: width, height: height)
            .frame(maxWidth: width == nil ? .infinity : nil, alignment: .leading)
    }
}

#Preview("Light") {
    ScrollView {
        ThemeDetailSkeleton()
            .padding(.top, AppSpacing.xl)
    }
    .background(AppColors.background)
    .environment(\.colorScheme, .light)
}

#Preview("Dark") {
    ScrollView {
        ThemeDetailSkeleton()
            .padding(.top, AppSpacing.xl)
    }
    .background(AppColors.background)
    .environment(\.colorScheme, .dark)
}
