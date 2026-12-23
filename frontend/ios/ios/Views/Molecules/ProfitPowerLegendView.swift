//
//  ProfitPowerLegendView.swift
//  ios
//
//  Molecule: Complete legend showing all margin types for Profit Power chart
//  Displays in a two-row layout matching the design reference
//

import SwiftUI

struct ProfitPowerLegendView: View {
    /// "Industry" / "Sector" — the peer group the dashed benchmark line actually
    /// represents. The backend has always sent `peer_group_level`, but the label
    /// was hardcoded to "Sector", so an industry-level benchmark was mislabelled.
    var peerWord: String = "Sector"
    /// False when the chart draws no peer line for the selected period — e.g. a peer
    /// group with no benchmark rows for those periods yet. A legend entry for a line that
    /// is not there reads as a bug.
    var showsPeerLine: Bool = true
    /// 2026-12-21 (PP-IOS-3): one flag per COMPANY line, false when the chart draws no such
    /// line for the selected period. A bank, insurer or broker has no gross or FCF margin by
    /// design, and the legend still listed both. Default true, so other callers are unchanged.
    var showsGross: Bool = true
    var showsOperating: Bool = true
    var showsFCF: Bool = true
    var showsNet: Bool = true

    var body: some View {
        VStack(spacing: AppSpacing.md) {
            // First row: Gross Margin, Operating Margin, FCF Margin — each only when drawn.
            // A row with no entry is left out, so it leaves no empty gap.
            if showsGross || showsOperating || showsFCF {
                HStack(spacing: AppSpacing.xl) {
                    if showsGross {
                        ProfitPowerLegendItem(marginType: .grossMargin)
                    }
                    if showsOperating {
                        ProfitPowerLegendItem(marginType: .operatingMargin)
                    }
                    if showsFCF {
                        ProfitPowerLegendItem(marginType: .fcfMargin)
                    }
                }
            }

            // Second row: Net Margin, peer-group Average
            if showsNet || showsPeerLine {
                HStack(spacing: AppSpacing.xl) {
                    if showsNet {
                        ProfitPowerLegendItem(marginType: .netMargin)
                    }
                    if showsPeerLine {
                        ProfitPowerLegendItem(
                            marginType: .sectorAverage,
                            labelOverride: "\(peerWord) Average\nNet Margin"
                        )
                    }
                }
            }
        }
    }
}

#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        VStack(spacing: AppSpacing.xl) {
            ProfitPowerLegendView()
            ProfitPowerLegendView(peerWord: "Industry")
            ProfitPowerLegendView(peerWord: "Industry", showsPeerLine: false)
            // A bank-shaped series: no gross or FCF line is drawn, so neither is listed.
            ProfitPowerLegendView(peerWord: "Industry", showsGross: false, showsFCF: false)
        }
        .padding()
    }
}
