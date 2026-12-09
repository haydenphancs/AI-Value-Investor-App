//
//  SignalOfConfidenceInfoIcon.swift
//  ios
//
//  Atom: Info icon button for Signal of Confidence section
//

import SwiftUI

struct SignalOfConfidenceInfoIcon: View {
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            // Same glyph, colour and tap box as AnalysisSectionHeader's `.info` icon (the
            // Valuation card): it sits at the trailing end of the card's title row.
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

        SignalOfConfidenceInfoIcon {
            print("Info tapped")
        }
    }
}
