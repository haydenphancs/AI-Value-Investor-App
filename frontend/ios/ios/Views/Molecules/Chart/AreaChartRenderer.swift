//
//  AreaChartRenderer.swift
//  ios
//
//  Area chart with prominent gradient fill
//

import SwiftUI

struct AreaChartRenderer: View {
    let series: ChartSeries
    let frame: ChartFrame
    let yRange: ChartYRange
    let lineColor: Color
    /// Mute the pre/after-hours runs (1D with extended bars only).
    var showExtendedHours: Bool = false
    /// The gray after-hours tail after the session (1D, after the bell) — see
    /// `ChartAfterHoursTail`. Never with `showExtendedHours`.
    var afterHoursTail: ChartAfterHoursTail? = nil

    var body: some View {
        Canvas { context, size in
            let range = frame.drawRange
            guard !range.isEmpty, range.upperBound <= series.count else { return }
            let coord = ChartCoordinateSystem(width: size.width, height: size.height, yRange: yRange, frame: frame)
            let top = CGPoint(x: 0, y: 0), bottom = CGPoint(x: 0, y: size.height)
            let fill = Gradient(colors: [lineColor.opacity(0.4), lineColor.opacity(0.05)])
            let mutedFill = Gradient(colors: [lineColor.opacity(0.15), lineColor.opacity(0.02)])

            if let tail = afterHoursTail {
                let (regular, tailPoints) = tail.split(range: range, series: series, coord: coord)
                if !regular.isEmpty {
                    let line = ChartPath.line(range: regular, coord: coord) { series.close[$0] }
                    var area = line
                    area.addLine(to: CGPoint(x: coord.xPosition(for: regular.upperBound - 1), y: size.height))
                    area.addLine(to: CGPoint(x: coord.xPosition(for: regular.lowerBound), y: size.height))
                    area.closeSubpath()
                    context.fill(area, with: .linearGradient(fill, startPoint: top, endPoint: bottom))
                    context.stroke(line, with: .color(lineColor), style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round))
                }
                if tailPoints.count > 1, let first = tailPoints.first, let last = tailPoints.last {
                    let tone = ChartAfterHoursTail.tone
                    var line = Path()
                    line.addLines(tailPoints)
                    var area = line
                    area.addLine(to: CGPoint(x: last.x, y: size.height))
                    area.addLine(to: CGPoint(x: first.x, y: size.height))
                    area.closeSubpath()
                    let grayFill = Gradient(colors: [tone.opacity(0.15), tone.opacity(0.02)])
                    context.fill(area, with: .linearGradient(grayFill, startPoint: top, endPoint: bottom))
                    context.stroke(line, with: .color(tone), style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round))
                }
            } else if showExtendedHours {
                for (run, extended) in runs(range) {
                    let area = areaPath(run, coord: coord, height: size.height)
                    context.fill(area, with: .linearGradient(extended ? mutedFill : fill, startPoint: top, endPoint: bottom))
                }
                let (regular, extended) = ChartSegments.split(range: range, series: series, coord: coord)
                context.stroke(regular, with: .color(lineColor), style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round))
                context.stroke(extended, with: .color(lineColor.opacity(0.35)),
                               style: StrokeStyle(lineWidth: 1, lineCap: .round, lineJoin: .round, dash: [4, 2]))
            } else {
                let line = ChartPath.line(range: range, coord: coord) { series.close[$0] }
                var area = line
                let lastX = coord.xPosition(for: range.upperBound - 1)
                let firstX = coord.xPosition(for: range.lowerBound)
                area.addLine(to: CGPoint(x: lastX, y: size.height))
                area.addLine(to: CGPoint(x: firstX, y: size.height))
                area.closeSubpath()
                context.fill(area, with: .linearGradient(fill, startPoint: top, endPoint: bottom))
                context.stroke(line, with: .color(lineColor), style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round))
            }

            // ONE bar (a session's first print, a fresh listing) is a zero-length line over a
            // zero-width area: the chart drew nothing at all. Mark it with the line chart's dot
            // — gray when that bar is the after-hours tail (2026-12-21 deep check, DRAW-6).
            if range.count == 1, range.upperBound == series.count, let last = series.close.last {
                let x = coord.xPosition(for: series.count - 1)
                let y = coord.yPosition(for: last)
                let onTail = afterHoursTail.map { series.count - 1 >= $0.start } ?? false
                context.fill(Path(ellipseIn: CGRect(x: x - 4, y: y - 4, width: 8, height: 8)),
                             with: .color(onTail ? ChartAfterHoursTail.tone : lineColor))
            }
        }
    }

    /// Contiguous regular / extended runs, each widened by one bar at a boundary so the
    /// fills meet without a seam.
    private func runs(_ range: Range<Int>) -> [(Range<Int>, Bool)] {
        var out: [(Range<Int>, Bool)] = []
        var i = range.lowerBound
        while i < range.upperBound {
            let ext = series.isExtended[i]
            let start = i
            while i < range.upperBound && series.isExtended[i] == ext { i += 1 }
            let lo = max(range.lowerBound, start - (start > range.lowerBound ? 1 : 0))
            let hi = min(range.upperBound, i + (i < range.upperBound ? 1 : 0))
            out.append((lo..<hi, ext))
        }
        return out
    }

    private func areaPath(_ run: Range<Int>, coord: ChartCoordinateSystem, height: CGFloat) -> Path {
        var path = Path()
        guard let first = run.first, let last = run.last else { return path }
        path.move(to: CGPoint(x: coord.xPosition(for: first), y: height))
        for j in run {
            path.addLine(to: CGPoint(x: coord.xPosition(for: j), y: coord.yPosition(for: series.close[j])))
        }
        path.addLine(to: CGPoint(x: coord.xPosition(for: last), y: height))
        path.closeSubpath()
        return path
    }
}
