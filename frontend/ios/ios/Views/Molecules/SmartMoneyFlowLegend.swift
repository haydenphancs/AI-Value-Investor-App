//
//  SmartMoneyFlowLegend.swift
//  ios
//
//  Molecule: Legend component for Smart Money flow chart
//  Shows Buy Volume and Sell Volume indicators
//

import SwiftUI

struct SmartMoneyFlowLegend: View {
    // The caller names what its bars are: volumes in dollars (Congress), shares bought and
    // sold (Insider), or the net of a quarter (Institutions).
    var buyLabel: String = "Buy Volume"
    var sellLabel: String = "Sell Volume"
    var font: Font = AppTypography.caption
    var labelColor: Color = AppColors.textSecondary

    var body: some View {
        HStack(spacing: AppSpacing.lg) {
            SmartMoneyFlowLegendItem(
                color: HoldersColors.buyVolume,
                label: buyLabel,
                font: font,
                labelColor: labelColor
            )

            SmartMoneyFlowLegendItem(
                color: HoldersColors.sellVolume,
                label: sellLabel,
                font: font,
                labelColor: labelColor
            )
        }
        .frame(maxWidth: .infinity)
    }
}

#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        SmartMoneyFlowLegend()
            .padding()
    }
}
