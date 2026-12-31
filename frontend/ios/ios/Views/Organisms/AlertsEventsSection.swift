//
//  AlertsEventsSection.swift
//  ios
//
//  Organism: the "Upcoming & Events" digest — earnings dates, whale trades, analyst grade
//  changes and insider transactions computed over the tracking feed.
//
//  It is NOT notifications and NOT price-alert rules. It used to be titled "Alerts & Upcoming
//  Events" and live in the ASSETS tab, which made three different features share one word
//  across two tabs. It sits in Tracking → Alerts now, titled for what it actually is.
//
//  Rendered inside the Alerts tab's single `LazyVStack`, so the stack here is a plain `VStack`
//  on purpose — a nested lazy stack renders eagerly and buys nothing for a bounded list.
//

import SwiftUI

struct AlertsEventsSection: View {
    var title: String = "Upcoming"
    var emptyMessage: String = "Nothing scheduled for what you track."
    var emptyIcon: String = "calendar"
    let alerts: [AppAlert]
    /// An answer is on its way, so an empty list says nothing yet.
    var isLoading: Bool = false
    /// In place of `emptyMessage` when there is no answer: empty is then not known to be none.
    var problem: InlineRetryNotice?
    var onAlertTapped: ((AppAlert) -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            SectionHeader(title: title)
                .padding(.horizontal, AppSpacing.lg)

            if alerts.isEmpty && isLoading {
                ProgressView()
                    .tint(AppColors.textSecondary)
                    .frame(maxWidth: .infinity)
            } else if alerts.isEmpty, let problem {
                problem
                    .padding(.horizontal, AppSpacing.lg)
            } else if alerts.isEmpty {
                // This section used to render its header unconditionally over nothing, which
                // reads as a broken screen rather than a quiet week.
                InlineRetryNotice(
                    message: emptyMessage,
                    systemImage: emptyIcon,
                    iconColor: AppColors.textMuted
                )
                .padding(.horizontal, AppSpacing.lg)
            } else {
                VStack(spacing: AppSpacing.md) {
                    ForEach(alerts) { alert in
                        AlertCardView(alert: alert) {
                            onAlertTapped?(alert)
                        }
                    }
                }
                .padding(.horizontal, AppSpacing.lg)
            }
        }
    }
}

#Preview {
    ScrollView {
        VStack(spacing: AppSpacing.lg) {
            AlertsEventsSection(alerts: AppAlert.sampleData)
            AlertsEventsSection(alerts: [])
            AlertsEventsSection(alerts: [], isLoading: true)
            AlertsEventsSection(alerts: [], problem: InlineRetryNotice(message: "No connection.", onRetry: {}))
        }
        .padding(.top, AppSpacing.lg)
    }
    .background(AppColors.background)
}
