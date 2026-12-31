//
//  RecentActivitiesFlowLegend.swift
//  ios
//
//  Molecule: Legend for the bar of institutions that added (green) and trimmed (red)
//

import SwiftUI

struct RecentActivitiesFlowLegend: View {
    var body: some View {
        HStack(spacing: AppSpacing.lg) {
            legendItem(color: AppColors.bullish, label: "Institutions that added", dotOnRight: false)
            Spacer()
            legendItem(color: AppColors.bearish, label: "Institutions that trimmed", dotOnRight: true)
        }
    }

    private func legendItem(color: Color, label: String, dotOnRight: Bool) -> some View {
        HStack(spacing: AppSpacing.xs) {
            if !dotOnRight {
                Circle()
                    .fill(color)
                    .frame(width: 8, height: 8)
            }

            Text(label)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)

            if dotOnRight {
                Circle()
                    .fill(color)
                    .frame(width: 8, height: 8)
            }
        }
    }
}

#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        RecentActivitiesFlowLegend()
    }
}
