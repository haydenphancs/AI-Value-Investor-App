//
//  AlertHeroHeader.swift
//  ios
//
//  Molecule: the top of an alert screen — an icon in a tinted circle, a title, and one line
//  under it. The same layout `AlertDetailView` and `NotificationDetailView` draw inline, so a
//  screen reached straight from a push (`EarningsLiveScreen`, owner 2026-12-03) opens on the
//  same header as the sheet it replaces.
//

import SwiftUI

struct AlertHeroHeader: View {
    let iconName: String
    let iconColor: Color
    let title: String
    let subtitle: String

    var body: some View {
        VStack(spacing: AppSpacing.xl) {
            ZStack {
                Circle()
                    .fill(iconColor.opacity(0.15))
                    .frame(width: 72, height: 72)

                Image(systemName: iconName)
                    .font(AppTypography.iconDisplay).fontWeight(.semibold)
                    .foregroundColor(iconColor)
            }
            .accessibilityHidden(true)

            VStack(spacing: AppSpacing.sm) {
                Text(title)
                    .font(AppTypography.titleCompact)
                    .foregroundColor(AppColors.textPrimary)
                    .multilineTextAlignment(.center)

                Text(subtitle)
                    .font(AppTypography.body)
                    .foregroundColor(AppColors.textSecondary)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, AppSpacing.lg)
            }
            .accessibilityElement(children: .combine)
        }
    }
}

#Preview {
    AlertHeroHeader(iconName: "bell.fill", iconColor: AppColors.primaryBlue,
                    title: "Earnings Results", subtitle: "CRM reported DEC 2, 2026")
        .padding()
        .background(AppColors.background)
}
