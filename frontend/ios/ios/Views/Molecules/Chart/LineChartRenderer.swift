//
//  LineChartRenderer.swift
//  ios
//
//  Line chart with the current-price dot
//

import SwiftUI

/// ⚠️ DELIBERATELY has no Differentiate Without Color cue, and this is the reasoning
/// rather than an oversight — `test_ios_a11y_parity.py` exempts it by name.
///
/// The obvious cue for a line is a dash, and DASH IS ALREADY TAKEN here: the extended-hours
/// segments are drawn `dash: [4, 2]`. A second meaning on the same channel makes both
/// unreadable, which is worse than the problem being solved. Unlike
/// `CandlestickChartRenderer` — where extended hours could move onto opacity because it
/// was already half-encoded there — this renderer has no free channel: opacity is also
/// taken (0.35 on the same line), and width carries the same distinction.
///
/// It is acceptable because this is the DETAIL chart, and the direction it encodes is
/// stated in text directly above it: the price header renders a signed change and an
/// arrow. The chart is not the only carrier of the claim.
struct LineChartRenderer: View {
    let series: ChartSeries
    let frame: ChartFrame
    let yRange: ChartYRange
    let lineColor: Color
    /// Mute + dash the pre/after-hours segments (1D with extended bars only).
    var showExtendedHours: Bool = false
    /// The gray after-hours tail after the session (1D, after the bell). Never with
    /// `showExtendedHours`: the canvas passes one or the other.
    var afterHoursTail: ChartAfterHoursTail? = nil

    var body: some View {
        Canvas { context, size in
            let range = frame.drawRange
            guard !range.isEmpty, range.upperBound <= series.count else { return }
            let coord = ChartCoordinateSystem(width: size.width, height: size.height, yRange: yRange, frame: frame)
            let style = StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round)

            if let tail = afterHoursTail {
                // The session in its own colour, then the after-hours run in gray, solid, the
                // same width — the Tracking card's look. Gray never covers market hours.
                let (regular, tailPoints) = tail.split(range: range, series: series, coord: coord)
                if !regular.isEmpty {
                    context.stroke(ChartPath.line(range: regular, coord: coord) { series.close[$0] },
                                   with: .color(lineColor), style: style)
                }
                if tailPoints.count > 1 {
                    var path = Path()
                    path.addLines(tailPoints)
                    context.stroke(path, with: .color(ChartAfterHoursTail.tone), style: style)
                }
            } else if showExtendedHours {
                let (regular, extended) = ChartSegments.split(range: range, series: series, coord: coord)
                context.stroke(regular, with: .color(lineColor), style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
                context.stroke(extended, with: .color(lineColor.opacity(0.35)),
                               style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round, dash: [4, 2]))
            } else {
                let path = ChartPath.line(range: range, coord: coord) { series.close[$0] }
                context.stroke(path, with: .color(lineColor), style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
            }

            // Current price dot — only when the NEWEST bar is in view. After panning back
            // into history the last drawn bar is a historical close, not the current price.
            // Gray when the newest bar is an after-hours bar of the tail: the dot is that print.
            if range.upperBound == series.count, let last = series.close.last {
                let x = coord.xPosition(for: series.count - 1)
                let y = coord.yPosition(for: last)
                let onTail = afterHoursTail.map { series.count - 1 >= $0.start } ?? false
                context.fill(Path(ellipseIn: CGRect(x: x - 4, y: y - 4, width: 8, height: 8)),
                             with: .color(onTail ? ChartAfterHoursTail.tone : lineColor))
            }
        }
    }
}

/// Regular vs pre/after-hours line segments (1D only, where every bar is drawn). Each
/// segment repeats the boundary point of its neighbour so the line stays connected.
enum ChartSegments {
    static func split(range: Range<Int>, series: ChartSeries, coord: ChartCoordinateSystem) -> (regular: Path, extended: Path) {
        var regular = Path(), extended = Path()
        var regularOpen = false, extendedOpen = false
        func point(_ i: Int) -> CGPoint {
            CGPoint(x: coord.xPosition(for: i), y: coord.yPosition(for: series.close[i]))
        }
        for i in range {
            let isExt = series.isExtended[i]
            let p = point(i)
            if isExt {
                if !extendedOpen {
                    if i > range.lowerBound { extended.move(to: point(i - 1)); extended.addLine(to: p) } else { extended.move(to: p) }
                    extendedOpen = true
                } else {
                    extended.addLine(to: p)
                }
                if regularOpen { regular.addLine(to: p); regularOpen = false }
            } else {
                if !regularOpen {
                    if i > range.lowerBound { regular.move(to: point(i - 1)); regular.addLine(to: p) } else { regular.move(to: p) }
                    regularOpen = true
                } else {
                    regular.addLine(to: p)
                }
                if extendedOpen { extended.addLine(to: p); extendedOpen = false }
            }
        }
        return (regular, extended)
    }
}

/// The 1D chart's gray after-hours tail (owner, 2026-12-08: "Gray after-hours tail"): the
/// trading that FOLLOWS the bell, drawn after the session in the Tracking card's tail tone.
/// Built by `TickerChartView` only while the tail is in the series.
struct ChartAfterHoursTail: Equatable {
    /// Index of the first after-hours bar; every bar before it is the regular session.
    let start: Int
    /// The bell (16:00 ET; 13:00 on a half-day) as a minute of the day, and its x as a share of
    /// the width on the session axis.
    let bellMinute: Int
    let bellFraction: CGFloat
    /// The bars' interval: the session's final bar is stamped one interval before the bell.
    let intervalMinutes: Int

    /// `SparklineView.tailTone`: the card and the chart wear the same gray.
    static let tone: Color = AppColors.textMuted

    /// The regular bars to draw in the line's colour, and the gray run's points. The gray
    /// starts at the session's final bar when it is the bell's bar; when the session ended
    /// early (a stock halted at 14:30 that trades again only after hours, or a thin tape with
    /// no trade in the last bar) the gap up to the bell stays EMPTY and the gray starts AT the
    /// bell, at the last regular close — gray is after-hours only (owner, 2026-11-11: "the
    /// green/red is during market, after that is a gray color"); joining it back to 14:30
    /// would draw gray over market hours.
    func split(range: Range<Int>, series: ChartSeries, coord: ChartCoordinateSystem) -> (regular: Range<Int>, tail: [CGPoint]) {
        let upper = min(range.upperBound, series.count)
        guard range.lowerBound < upper else { return (range.lowerBound..<range.lowerBound, []) }
        let cut = min(max(start, range.lowerBound), upper)
        let regular = range.lowerBound..<cut
        guard cut < upper else { return (regular, []) }
        var points: [CGPoint] = []
        points.reserveCapacity(upper - cut + 1)
        let anchor = cut - 1
        if anchor >= range.lowerBound {
            let last = CGPoint(x: coord.xPosition(for: anchor), y: coord.yPosition(for: series.close[anchor]))
            let finalBarMinute = bellMinute - max(intervalMinutes, 1)
            if series.minuteOfDay[anchor] >= finalBarMinute {
                points.append(last)
            } else {
                points.append(CGPoint(x: bellFraction * coord.width, y: last.y))
            }
        }
        for i in cut..<upper {
            points.append(CGPoint(x: coord.xPosition(for: i), y: coord.yPosition(for: series.close[i])))
        }
        return (regular, points)
    }
}
