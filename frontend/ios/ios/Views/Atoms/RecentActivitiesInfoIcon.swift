//
//  RecentActivitiesInfoIcon.swift
//  ios
//
//  Atom: Info icon button for Recent Activities section
//  Tappable icon that triggers educational sheet
//

import SwiftUI

struct RecentActivitiesInfoIcon: View {
    let onTap: () -> Void

    var body: some View {
        Button(action: onTap) {
            // Same glyph, colour and tap box as AnalysisSectionHeader's `.info` icon (the
            // Valuation card): it sits at the trailing end of the section's title row.
            Image(systemName: "info.circle")
                .font(AppTypography.iconDefault).fontWeight(.medium)
                .foregroundColor(AppColors.textSecondary)
                .frame(width: HitSlop.minimumTarget, height: 24, alignment: .trailing)
                .hitSlop()
        }
        .buttonStyle(.plain)
    }
}

#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        RecentActivitiesInfoIcon {
            print("Info tapped")
        }
    }
}
