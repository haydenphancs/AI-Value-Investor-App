//
//  ReportKeyManagementTable.swift
//  ios
//
//  Molecule: Key management table with two sub-sections — Top Individual Holders
//  (people only: 5%+ owners from 13D/G filings; a fund is never listed) and Officers (sorted by role
//  rank: CEO → CFO → COO → …).
//

import SwiftUI

struct ReportKeyManagementTable: View {
    let management: ReportKeyManagement

    // Each sub-list shows 3 by default; the rest collapse behind "Show N more"
    // (same pattern as the Hidden Market Signals congress list).
    private let collapsedCount = 3
    // When expanded, a long roster scrolls INSIDE this bounded height instead of
    // stretching the whole report — same behavior as Insider Activity's "Show N
    // more" (and the Holders tab's RecentActivitiesSection). A short list (≤
    // collapsedCount) never shows the toggle, so it's unaffected.
    private let expandedListHeight: CGFloat = 420
    @State private var showAllTopHolders = false
    @State private var showAllOfficers = false

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            Text("Key Management")
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textSecondary)

            if !management.topHolders.isEmpty {
                managerSubsection("Top Individual Holders", management.topHolders, expanded: $showAllTopHolders)
            }

            if !management.officers.isEmpty {
                managerSubsection("Officers", management.officers, expanded: $showAllOfficers)
            }

            // Ownership insight
            VStack(alignment: .leading, spacing: AppSpacing.sm) {
                HStack(spacing: AppSpacing.xs) {
                    Image(systemName: AppSymbols.ai)
                        .foregroundStyle(
                            AppColors.aiRampStart
                        )
                        .font(AppTypography.iconDefault).fontWeight(.semibold)

                    Text("Insight")
                        .font(AppTypography.bodySmallEmphasis)
                        .foregroundStyle(AppGradients.ai)
                }

                Text(management.ownershipInsight)
                    .font(AppTypography.body)
                    .foregroundColor(AppColors.textSecondary)
                    .lineSpacing(3)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func sectionHeader(_ title: String) -> some View {
        Text(title)
            .font(AppTypography.caption)
            .fontWeight(.semibold)
            .foregroundColor(AppColors.textMuted)
            .padding(.top, AppSpacing.xs)
    }

    /// One labeled sub-list capped at `collapsedCount`, with a "Show N more" /
    /// "Show less" toggle when there are extra rows.
    @ViewBuilder
    private func managerSubsection(
        _ title: String,
        _ managers: [KeyManager],
        expanded: Binding<Bool>
    ) -> some View {
        sectionHeader(title)
        // Expanded → the full list scrolls inside a bounded box so a long
        // officer/holder roster doesn't lengthen the whole report; collapsed →
        // top `collapsedCount` inline.
        if expanded.wrappedValue {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: AppSpacing.md) {
                    ForEach(managers) { managerRow($0) }
                }
            }
            .scrollIndicators(.visible)
            .frame(maxHeight: expandedListHeight)
        } else {
            ForEach(Array(managers.prefix(collapsedCount))) { managerRow($0) }
        }
        if managers.count > collapsedCount {
            showMoreButton(hidden: managers.count - collapsedCount, expanded: expanded)
        }
    }

    private func showMoreButton(hidden: Int, expanded: Binding<Bool>) -> some View {
        Button {
            withAnimation(.easeInOut(duration: 0.2)) { expanded.wrappedValue.toggle() }
        } label: {
            HStack(spacing: AppSpacing.xxs) {
                Text(expanded.wrappedValue ? "Show less" : "Show \(hidden) more")
                    .font(AppTypography.captionEmphasis)
                Image(systemName: expanded.wrappedValue ? "chevron.up" : "chevron.down")
                    .font(AppTypography.iconTiny).fontWeight(.semibold)
            }
            .foregroundColor(AppColors.primaryBlue)
            .frame(maxWidth: .infinity)
            .padding(.vertical, AppSpacing.xs)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func managerRow(_ manager: KeyManager) -> some View {
        VStack(spacing: AppSpacing.xs) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                    HStack(spacing: AppSpacing.xs) {
                        Text(manager.name)
                            .font(AppTypography.label)
                            .foregroundColor(AppColors.textPrimary)
                        if let chip = manager.percentOwnershipLabel {
                            // 13G beneficial ownership chip — only
                            // shows for 5%+ filers (Ellison-style).
                            Text(chip)
                                .font(AppTypography.caption)
                                .fontWeight(.semibold)
                                .foregroundColor(AppColors.bullish)
                                .padding(.horizontal, AppSpacing.sm)
                                .padding(.vertical, 2)
                                .background(
                                    // Opaque: `gain` on its own 15% tint is 4.39:1
                                    // in light (test_ios_theme_parity §6c).
                                    Capsule()
                                        .fill(AppColors.cardBackgroundLight)
                                )
                        }
                    }
                    // "10% Owner through Neos Partners, LP" needs a second line on a phone, and
                    // the end of it says whose shares these are.
                    Text(manager.title)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                        .lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: .infinity, alignment: .leading)

                VStack(alignment: .trailing, spacing: AppSpacing.xxs) {
                    // Officers: "pct% / shares" (e.g. "0.43% / 1.0M"). Top
                    // holders: just shares (their % is the green chip on the left).
                    Text(manager.ownershipPrimaryText)
                        .font(AppTypography.label)
                        .fontWeight(.medium)
                        .foregroundColor(AppColors.textPrimary)
                        .lineLimit(1)
                        .minimumScaleFactor(0.7)
                    Text(manager.ownershipValue)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                }
                .frame(width: 120, alignment: .trailing)
            }

            Divider()
                .overlay(AppColors.textMuted.opacity(0.15))
        }
    }
}

#Preview {
    ReportKeyManagementTable(management: TickerReportData.sampleOracle.keyManagement)
        .padding()
        .background(AppColors.cardBackground)
}
