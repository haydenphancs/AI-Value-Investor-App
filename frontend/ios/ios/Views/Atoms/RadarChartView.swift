//
//  RadarChartView.swift
//  ios
//
//  Atom: a radar chart over three or more axes, clockwise from the top, with grid rings,
//  spokes, a filled polygon, a dot per value and a two-line label per axis. It knows no
//  domain model: each axis brings its title, its value label, that label's colour and a
//  `normalized` 0…1 position. A MISSING axis (`normalized` nil, or not a finite number) keeps
//  its label, gets no dot, and the polygon joins its two neighbours across it — it is never
//  pulled to the centre, which would draw a zero that was never measured.
//
//  Extracted on 2026-12-11 from `SnapshotRadarChart` (the stock screen's Snapshots) so the
//  portfolio's Snapshots card draws the same chart; the sizes, rings, colours and label
//  placement are the ones that chart had, unchanged.
//

import SwiftUI

/// One axis of a `RadarChartView`.
struct RadarAxis {
    let title: String
    let valueLabel: String
    let valueColor: Color
    /// 0…1 from the centre to the outer ring. nil = no value on this axis.
    let normalized: Double?

    /// What the chart plots: clamped to 0…1, or nil when missing or not finite (a NaN or an
    /// infinity is "no value" — never a point at the centre or off the chart).
    var plotted: Double? {
        guard let normalized, normalized.isFinite else { return nil }
        return min(max(normalized, 0), 1)
    }
}

struct RadarChartView: View {
    let axes: [RadarAxis]

    private let chartSize: CGFloat = 200
    private let rings = 5
    private let startAngle: CGFloat = -.pi / 2

    private var sides: Int { axes.count }

    /// A radar needs at least a triangle. Below that nothing is drawn: the geometry is
    /// undefined, and `i % 0` in `polygonPath` would trap.
    private var isPlottable: Bool { axes.count >= 3 }

    var body: some View {
        if isPlottable {
            chart
        }
    }

    private var chart: some View {
        let frameSize = chartSize + 100
        return ZStack {
            radarGrid(frameSize: frameSize)
            dataPolygon(frameSize: frameSize)
            scoreDots(frameSize: frameSize)
            axisLabels(frameSize: frameSize)
        }
        .frame(width: frameSize, height: frameSize)
        .frame(maxWidth: .infinity)
    }

    // MARK: - Grid

    private func radarGrid(frameSize: CGFloat) -> some View {
        Canvas { context, size in
            let center = CGPoint(x: size.width / 2, y: size.height / 2)
            let radius = chartSize / 2

            // Alternating pale bands between rings
            for ring in stride(from: rings, through: 1, by: -1) {
                guard ring % 2 == 1 else { continue }
                let outerR = radius * CGFloat(ring) / CGFloat(rings)
                var bandPath = polygonPath(center: center, radius: outerR, sides: sides)
                if ring > 1 {
                    let innerR = radius * CGFloat(ring - 1) / CGFloat(rings)
                    bandPath.addPath(polygonPath(center: center, radius: innerR, sides: sides))
                }
                context.fill(bandPath, with: .color(AppColors.textSecondary.opacity(0.03)), style: FillStyle(eoFill: true))
            }

            for ring in 1...rings {
                let r = radius * CGFloat(ring) / CGFloat(rings)
                let path = polygonPath(center: center, radius: r, sides: sides)
                context.stroke(path, with: .color(AppColors.textMuted.opacity(0.12)), lineWidth: 0.5)
            }

            for i in 0..<sides {
                let angle = angleForIndex(i, total: sides)
                let endPoint = CGPoint(
                    x: center.x + radius * cos(angle),
                    y: center.y + radius * sin(angle)
                )
                var spoke = Path()
                spoke.move(to: center)
                spoke.addLine(to: endPoint)
                context.stroke(spoke, with: .color(AppColors.textMuted.opacity(0.12)), lineWidth: 0.5)
            }
        }
        .frame(width: frameSize, height: frameSize)
    }

    // MARK: - Data Polygon

    private func dataPolygon(frameSize: CGFloat) -> some View {
        Canvas { context, size in
            let center = CGPoint(x: size.width / 2, y: size.height / 2)
            let radius = chartSize / 2
            guard axes.contains(where: { $0.plotted != nil }) else { return }

            // Each plotted axis at its fixed angle; a missing one is skipped, not zeroed.
            let path = dataPolygonPath(center: center, radius: radius)
            context.fill(path, with: .color(AppColors.primaryBlue.opacity(0.2)))
            context.stroke(path, with: .color(AppColors.primaryBlue), style: StrokeStyle(lineWidth: 2))
        }
        .frame(width: frameSize, height: frameSize)
    }

    // MARK: - Score Dots

    private func scoreDots(frameSize: CGFloat) -> some View {
        let radius = chartSize / 2
        // Identified by position: two axes may share a title, a position cannot repeat.
        return ForEach(Array(axes.enumerated()), id: \.offset) { index, axis in
            if let value = axis.plotted {
                let angle = angleForIndex(index, total: sides)
                let r = radius * CGFloat(value)

                Circle()
                    .fill(AppColors.primaryBlue)
                    .frame(width: 6, height: 6)
                    .shadow(color: AppColors.primaryBlue.opacity(0.6), radius: 4)
                    .offset(
                        x: r * cos(angle),
                        y: r * sin(angle)
                    )
            }
        }
    }

    // MARK: - Axis Labels

    private func axisLabels(frameSize: CGFloat) -> some View {
        let labelRadius = chartSize / 2 + 36
        return ForEach(Array(axes.enumerated()), id: \.offset) { index, axis in
            let angle = angleForIndex(index, total: sides)

            VStack(spacing: 1) {
                Text(axis.title)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
                    .multilineTextAlignment(.center)
                Text(axis.valueLabel)
                    .font(AppTypography.captionEmphasis)
                    .foregroundColor(axis.valueColor)
            }
            .frame(width: 80)
            .offset(
                x: labelRadius * cos(angle),
                y: labelRadius * sin(angle)
            )
        }
    }

    // MARK: - Geometry Helpers

    private func angleForIndex(_ index: Int, total: Int) -> CGFloat {
        guard total > 0 else { return 0 }
        return startAngle + CGFloat(index) * (2 * .pi / CGFloat(total))
    }

    private func polygonPath(center: CGPoint, radius: CGFloat, sides: Int) -> Path {
        var path = Path()
        guard sides > 0 else { return path }
        for i in 0...sides {
            let angle = angleForIndex(i % sides, total: sides)
            let point = CGPoint(
                x: center.x + radius * cos(angle),
                y: center.y + radius * sin(angle)
            )
            if i == 0 { path.move(to: point) } else { path.addLine(to: point) }
        }
        path.closeSubpath()
        return path
    }

    /// The polygon through the plotted axes only, each at its fixed angle.
    private func dataPolygonPath(center: CGPoint, radius: CGFloat) -> Path {
        var path = Path()
        var firstPoint = true
        for (index, axis) in axes.enumerated() {
            guard let value = axis.plotted else { continue }
            let angle = angleForIndex(index, total: sides)
            let r = radius * CGFloat(value)
            let point = CGPoint(
                x: center.x + r * cos(angle),
                y: center.y + r * sin(angle)
            )
            if firstPoint {
                path.move(to: point)
                firstPoint = false
            } else {
                path.addLine(to: point)
            }
        }
        path.closeSubpath()
        return path
    }
}

#Preview {
    // Illustrative values: one missing axis ("--", no dot), one past the outer ring (clamped).
    RadarChartView(axes: [
        RadarAxis(title: "First", valueLabel: "High", valueColor: AppColors.gain, normalized: 1.0),
        RadarAxis(title: "Second", valueLabel: "Moderate", valueColor: AppColors.caution, normalized: 0.62),
        RadarAxis(title: "Third", valueLabel: "--", valueColor: AppColors.textMuted, normalized: nil),
        RadarAxis(title: "Fourth", valueLabel: "Soft", valueColor: AppColors.loss, normalized: 0.4),
        RadarAxis(title: "Fifth", valueLabel: "High", valueColor: AppColors.gain, normalized: 1.4),
    ])
    .padding()
    .background(AppColors.cardBackground)
}
