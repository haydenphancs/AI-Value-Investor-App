//
//  RecentActivitiesFlowBar.swift
//  ios
//
//  Molecule: how many institutions added (green) and trimmed (red) in a quarter.
//  Both are counts from the 13F filings; no filing gives the amounts bought and sold.
//

import SwiftUI

struct RecentActivitiesFlowBar: View {
    let added: Int
    let trimmed: Int

    private let barHeight: CGFloat = 36
    private let cornerRadius: CGFloat = 8
    /// Room for "12,345", so the smaller side always keeps its figure.
    private let minSideWidth: CGFloat = 72

    private func addedWidth(in width: CGFloat) -> CGFloat {
        guard added > 0 else { return 0 }
        guard trimmed > 0 else { return width }
        let share: CGFloat = CGFloat(added) / CGFloat(added + trimmed)
        let low: CGFloat = min(minSideWidth, width / 2)
        return min(max(width * share, low), width - low)
    }

    var body: some View {
        GeometryReader { geometry in
            let leading: CGFloat = addedWidth(in: geometry.size.width)
            HStack(spacing: 0) {
                if added > 0 {
                    side(count: added, fill: AppColors.gainFill, alignment: .leading)
                        .frame(width: leading)
                }
                if trimmed > 0 {
                    side(count: trimmed, fill: AppColors.lossFill, alignment: .trailing)
                        .frame(width: max(geometry.size.width - leading, 0))
                }
            }
            .frame(height: barHeight)
            .clipShape(RoundedRectangle(cornerRadius: cornerRadius))
        }
        .frame(height: barHeight)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(added) institutions added, \(trimmed) trimmed")
    }

    private func side(count: Int, fill: Color, alignment: Alignment) -> some View {
        ZStack(alignment: alignment) {
            Rectangle()
                .fill(fill)

            Text(count.formatted())
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textOnFill)
                .lineLimit(1)
                .padding(.horizontal, AppSpacing.md)
        }
    }
}

#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        VStack(spacing: AppSpacing.xl) {
            RecentActivitiesFlowBar(added: 2789, trimmed: 3396)
            RecentActivitiesFlowBar(added: 12345, trimmed: 3)
            RecentActivitiesFlowBar(added: 0, trimmed: 14)
        }
        .padding()
    }
}
