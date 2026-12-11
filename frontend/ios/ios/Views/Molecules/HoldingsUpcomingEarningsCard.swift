//
//  HoldingsUpcomingEarningsCard.swift
//  ios
//
//  Molecule: the active portfolio's earnings reports due in the next 7 days, from the
//  Tracking feed already on screen (no request of its own). Each row opens the same earnings
//  detail an Updates card opens.
//

import SwiftUI

struct HoldingsUpcomingEarningsCard: View {
    /// `.earnings` alerts only, soonest first (`TrackingViewModel.upcomingHoldingEarnings`).
    let alerts: [AppAlert]
    var onTap: ((AppAlert) -> Void)? = nil

    /// Rows drawn before "+N more" (the rest are on Alerts › Upcoming).
    static let maxRows = 5

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xs) {
            Text("Earnings in the next 7 days")
                .font(AppTypography.captionEmphasis)
                .foregroundColor(AppColors.textSecondary)

            ForEach(Array(alerts.prefix(Self.maxRows))) { alert in
                if case .earnings(let data) = alert {
                    row(alert: alert, data: data)
                }
            }

            if alerts.count > Self.maxRows {
                // The full list is Tracking › Alerts › "Upcoming" (`AlertsTabContent`), fed by
                // the same alerts; Updates is the news feed and lists no earnings dates.
                Text("+\(alerts.count - Self.maxRows) more in Alerts › Upcoming")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(AppSpacing.lg)
        .cardSurface(cornerRadius: AppCornerRadius.large)
    }

    private func row(alert: AppAlert, data: AppAlert.EarningsData) -> some View {
        Button {
            onTap?(alert)
        } label: {
            HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
                Text(data.ticker)
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundColor(AppColors.textPrimary)
                // The feed falls back to the ticker when it has no name: never "ORCL ORCL".
                if let name = Self.distinctName(data) {
                    Text(name)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
                Spacer(minLength: AppSpacing.sm)
                Text(Self.whenText(data))
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
                    .multilineTextAlignment(.trailing)
                if onTap != nil {
                    Image(systemName: "chevron.right")
                        .font(AppTypography.iconXS)
                        .foregroundColor(AppColors.textMuted)
                        .accessibilityHidden(true)
                }
            }
            .padding(.vertical, AppSpacing.xs)
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(onTap == nil)
        .accessibilityElement(children: .combine)
        .accessibilityLabel([data.ticker, Self.distinctName(data), "reports \(Self.whenText(data))"]
            .compactMap { $0 }.joined(separator: ", "))
    }

    /// The company name when it says more than the ticker, else nil.
    static func distinctName(_ data: AppAlert.EarningsData) -> String? {
        let name = data.companyName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, name.caseInsensitiveCompare(data.ticker) != .orderedSame else { return nil }
        return name
    }

    /// "Today · after close" / "Thu, Dec 11 · before open" — the report's own New York date.
    static func whenText(_ data: AppAlert.EarningsData) -> String {
        var day = "\(data.month.capitalized) \(data.day)"
        if let raw = data.reportDate {
            var calendar = Calendar(identifier: .gregorian)
            calendar.timeZone = TimeZone(identifier: "America/New_York") ?? .current
            let parse = DateFormatter()
            parse.calendar = calendar
            parse.timeZone = calendar.timeZone
            parse.locale = Locale(identifier: "en_US_POSIX")
            parse.dateFormat = "yyyy-MM-dd"
            if let date = parse.date(from: raw) {
                if calendar.isDate(date, inSameDayAs: Date()) {
                    day = "Today"
                } else {
                    let show = DateFormatter()
                    show.calendar = calendar
                    show.timeZone = calendar.timeZone
                    show.locale = Locale(identifier: "en_US_POSIX")
                    show.dateFormat = "EEE, MMM d"
                    day = show.string(from: date)
                }
            }
        }
        switch data.reportTime {
        case .beforeOpen?: return "\(day) · before open"
        case .afterClose?: return "\(day) · after close"
        case nil: return day
        }
    }
}

#Preview {
    HoldingsUpcomingEarningsCard(
        alerts: [
            .earnings(AppAlert.EarningsData(
                ticker: "NVDA", companyName: "NVIDIA Corporation", reportTime: .afterClose,
                consensus: "", day: 11, month: "DEC", reportDate: "2026-12-11"
            )),
            .earnings(AppAlert.EarningsData(
                ticker: "ORCL", companyName: "Oracle Corporation", reportTime: nil,
                consensus: "", day: 14, month: "DEC", reportDate: "2026-12-14"
            )),
        ],
        onTap: { _ in }
    )
    .padding()
    .background(AppColors.background)
}
