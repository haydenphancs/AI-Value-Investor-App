//
//  RecentActivitiesNetFlowBadge.swift
//  ios
//
//  Molecule: Badge displaying the net flow summary
//  Shows quarter and net flow value with appropriate color
//

import SwiftUI

struct RecentActivitiesNetFlowBadge: View {
    let summary: RecentActivitiesFlowSummary

    var body: some View {
        if let net = summary.formattedNetFlow {
            HStack(spacing: AppSpacing.sm) {
                Text(summary.netFlowLabel)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)

                Text(net)
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundColor(summary.netFlowColor)
            }
        }
    }
}

#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        VStack(spacing: AppSpacing.lg) {
            RecentActivitiesNetFlowBadge(
                summary: RecentActivitiesFlowSummary(
                    periodDescription: "Oct - Dec 2025",
                    quarterDescription: "Q4",
                    netFlowInBillions: 0.3
                )
            )

            RecentActivitiesNetFlowBadge(
                summary: RecentActivitiesFlowSummary(
                    periodDescription: "Jul - Sep 2025",
                    quarterDescription: "Q3",
                    netFlowInBillions: -0.6,
                    listedHoldersOnly: true
                )
            )
        }
    }
}
