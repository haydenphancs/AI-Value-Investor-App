//
//  ChartTickLabels.swift
//  ios
//
//  Atom: a y-axis label column for a chart with a manual axis. One label per tick, each
//  centred on that tick's own gridline (not spread by Spacers), so a label always names the
//  line beside it. Ticks come from `ChartDomain.snappedTicks`.
//

import SwiftUI

struct ChartTickLabels: View {
    let ticks: [Double]
    let domain: ClosedRange<Double>
    let height: CGFloat
    let label: (Double) -> String

    var body: some View {
        // The clear anchor pins the stack to the plot's 0…height; the fixed-size labels give
        // the column its own width.
        ZStack(alignment: .topLeading) {
            Color.clear
                .frame(width: 0, height: height)
            ForEach(ticks, id: \.self) { tick in
                Text(label(tick))
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .lineLimit(1)
                    .fixedSize()
                    .alignmentGuide(VerticalAlignment.top) { d in
                        d.height / 2 - centerY(tick, textHeight: d.height)
                    }
            }
        }
        .frame(height: height, alignment: .topLeading)
    }

    /// Points from the top of the plot, kept far enough inside that the end labels are whole.
    private func centerY(_ value: Double, textHeight: CGFloat) -> CGFloat {
        let span: Double = domain.upperBound - domain.lowerBound
        guard span > 0 else { return height / 2 }
        let raw: CGFloat = CGFloat((domain.upperBound - value) / span) * height
        let half: CGFloat = textHeight / 2
        return Swift.min(Swift.max(raw, half), height - half)
    }
}

#Preview {
    let domain: ClosedRange<Double> = -20...64
    return ChartTickLabels(
        ticks: ChartDomain.snappedTicks(in: domain, plotHeight: 220, step: { _ in 1 }),
        domain: domain,
        height: 220,
        label: { String(format: "%.0f%%", $0) }
    )
    .padding()
    .background(AppColors.background)
}
