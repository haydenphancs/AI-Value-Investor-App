//
//  AlertCardView.swift
//  ios
//
//  Molecule: Unified alert card that renders based on AppAlert case
//

import SwiftUI

struct AlertCardView: View {
    let alert: AppAlert
    var onTap: (() -> Void)?

    var body: some View {
        // Renders through the shared `ActivityRow` so the digest, the notifications and
        // the price rules are one visual grammar. This view now supplies only what is
        // SPECIFIC to a digest item: its glyph, its tint and its trailing detail.
        ActivityRow(
            systemName: alert.iconName,
            iconColor: alert.iconColor,
            title: alert.title,
            // An earnings card with results says who reported and when, and draws the figures
            // as a grid under it (owner, 2026-12-07): as a sentence they wrapped mid-pair.
            // An upcoming one leaves its date to the badge beside it.
            subtitle: earningsLead ?? upcomingText ?? alert.description,
            // The red LIVE label on the left (owner request 2026-10-29): only while the
            // server says the report is live, or wears its LIVE label on its own day to midnight
            // ET (2026-11-20) — never inferred from the date on the device.
            leadingBadge: alert.showsLiveLabel ? .live : nil,
            detail: resultsGrid,
            onTap: onTap,
            trailing: { trailingView }
        )
    }

    /// The earnings card's lead sentence while its results are drawn as the grid, else nil.
    private var earningsLead: String? {
        guard case .earnings(let data) = alert else { return nil }
        return AppAlert.earningsCardLead(data)
    }

    /// An upcoming earnings card's sentence without its date (the badge shows it), else nil.
    private var upcomingText: String? {
        guard case .earnings(let data) = alert else { return nil }
        return AppAlert.earningsUpcomingCardText(data)
    }

    /// Revenue over EPS, each estimate against its actual — exactly when the lead replaces the
    /// sentence, so the figures are always stated once, either way.
    private var resultsGrid: AnyView? {
        guard case .earnings(let data) = alert, earningsLead != nil else { return nil }
        return AnyView(EarningsResultsGrid(revenue: data.revenueOutcome, eps: data.epsOutcome,
                                           status: data.status))
    }

    @ViewBuilder
    private var trailingView: some View {
        switch alert {
        case .earnings(let data):
            // Once the grid draws the results it takes the full width (the subtitle still
            // states the date). Before that, the date badge as always.
            if earningsLead == nil {
                EventDateBadge(day: data.formattedDay, month: data.formattedMonth)
            }
        case .market(let data):
            EventDateBadge(day: data.formattedDay, month: data.formattedMonth)
        case .whaleTrade(let data):
            amountTrailing(amount: data.totalAmount, action: data.action)
        case .analystRating(let data):
            analystRatingTrailing(data)
        case .insiderTransaction(let data):
            amountTrailing(amount: data.totalAmount, action: data.action)
        }
    }

    private func amountTrailing(amount: String, action: WhaleAction) -> some View {
        VStack(alignment: .trailing, spacing: AppSpacing.xs) {
            Text(amount)
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(action.color)
            Text(action.rawValue)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
        }
    }

    private func analystRatingTrailing(_ data: AppAlert.AnalystRatingAlertData) -> some View {
        VStack(alignment: .trailing, spacing: AppSpacing.xs) {
            Text("\(data.items.count)")
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textPrimary)
            Text("CHANGES")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
        }
    }
}

#Preview {
    VStack(spacing: AppSpacing.md) {
        ForEach(AppAlert.sampleData) { alert in
            AlertCardView(alert: alert)
        }
    }
    .padding()
    .background(AppColors.background)
}
