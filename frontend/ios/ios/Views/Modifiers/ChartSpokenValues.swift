//
//  ChartSpokenValues.swift
//  ios
//
//  Modifier: what VoiceOver and Audio Graphs read on a chart whose marks are not drawn at their
//  real numbers.
//

import Accessibility
import Charts
import SwiftUI

// WHY THIS EXISTS (2026-12-31, measured on iOS 26.5 and macOS 27.2)
// ----------------------------------------------------------------
// Swift Charts reads out the number a mark is PLOTTED at. A line rescaled onto the bars' axis, a
// bar lifted to a visible minimum or a value pinned to the plot's edge was therefore heard as a
// number that is nowhere on the screen: a 2.7 days-to-cover point said "82.9", a -5.1k% margin
// "-1,850".
//
// `.accessibilityLabel` / `.accessibilityValue` on the marks do NOT repair it. They are spoken only
// for a mark that is alone in its column; as soon as a second mark shares the column (bars + a
// line, a line + its dots) Swift Charts reads its own summary of the plotted numbers and drops
// them without a warning. So the whole chart says its numbers here: one stop per period, with the
// text the chart prints, and an Audio Graph built from the real numbers.

/// One number of one period, as the chart prints it ("YoY", "71.0%").
struct SpokenFigure {
    let name: String
    let text: String
    /// The real number, for the Audio Graph. nil for a series drawn on a scale of its own: an Audio
    /// Graph has one scale, so that series is spoken and never played on the wrong one.
    let plotted: Double?

    /// A series drawn on the chart's own scale. nil, so that nothing is said, without a number.
    static func onScale(_ name: String, _ value: Double?, _ format: (Double) -> String) -> SpokenFigure? {
        guard let value, value.isFinite else { return nil }
        return SpokenFigure(name: name, text: format(value), plotted: value)
    }

    /// A series RESCALED to fit the chart (a % line over $ bars). nil without a number.
    static func rescaled(_ name: String, _ value: Double?, _ format: (Double) -> String) -> SpokenFigure? {
        guard let value, value.isFinite else { return nil }
        return SpokenFigure(name: name, text: format(value), plotted: nil)
    }
}

/// One column of the chart. A missing figure is left out: it is neither "0" nor "—" out loud.
struct SpokenPeriod {
    let name: String
    let figures: [SpokenFigure]

    init(_ name: String, _ figures: [SpokenFigure?]) {
        self.name = name
        self.figures = figures.compactMap { $0 }
    }
}

extension View {
    /// Replaces everything a `Chart` says about its marks. `scale` names what its axis measures
    /// and `format` is how the chart prints a number on it.
    ///
    /// Attach it to the `Chart` BEFORE `.chartOverlay`: a text in an overlay attached earlier is
    /// taken for one of the marks' own and is no longer read.
    func chartSpeaks(
        _ periods: [SpokenPeriod], scale: String, format: @escaping (Double) -> String
    ) -> some View {
        modifier(ChartSpokenValues(periods: periods, scale: scale, format: format))
    }
}

private struct ChartSpokenValues: ViewModifier {
    let periods: [SpokenPeriod]
    let scale: String
    let format: (Double) -> String

    /// The room the axis labels take around the plot. Without it the stops would spread over the
    /// labels too, and a finger on one bar would hear its neighbour.
    @State private var axisRoom = EdgeInsets()

    func body(content: Content) -> some View {
        content
            .chartBackground { proxy in
                GeometryReader { geometry in
                    Color.clear
                        .onChange(of: Self.axisRoom(proxy, geometry), initial: true) { _, room in
                            axisRoom = room
                        }
                }
            }
            .accessibilityChildren { SpokenColumns(periods: periods).padding(axisRoom) }
            .accessibilityChartDescriptor(SpokenAudioGraph(periods: periods, scale: scale, format: format))
    }

    private static func axisRoom(_ proxy: ChartProxy, _ geometry: GeometryProxy) -> EdgeInsets {
        guard let anchor = proxy.plotFrame else { return EdgeInsets() }
        let plot: CGRect = geometry[anchor]
        return EdgeInsets(
            top: plot.minY, leading: plot.minX,
            bottom: geometry.size.height - plot.maxY, trailing: geometry.size.width - plot.maxX
        )
    }
}

/// The stops themselves: equal columns, as the marks have. A period with nothing to say keeps its
/// column. A chart drawn by hand lays this over its own columns and hides the texts it repeats.
struct SpokenColumns: View {
    let periods: [SpokenPeriod]

    var body: some View {
        HStack(spacing: 0) {
            ForEach(Array(periods.enumerated()), id: \.offset) { _, period in
                if period.figures.isEmpty {
                    Color.clear
                } else {
                    Color.clear
                        .accessibilityElement()
                        .accessibilityLabel(period.name)
                        .accessibilityValue(
                            period.figures.map { "\($0.name) \($0.text)" }.joined(separator: ", ")
                        )
                }
            }
        }
    }
}

/// The same periods as sound: one series per name, on the chart's own scale only.
private struct SpokenAudioGraph: AXChartDescriptorRepresentable {
    let periods: [SpokenPeriod]
    let scale: String
    let format: (Double) -> String

    func makeChartDescriptor() -> AXChartDescriptor {
        var names: [String] = []
        var points: [String: [AXDataPoint]] = [:]
        var values: [Double] = []
        for period in periods {
            for figure in period.figures {
                guard let value = figure.plotted else { continue }
                if points[figure.name] == nil { names.append(figure.name) }
                points[figure.name, default: []].append(AXDataPoint(x: period.name, y: value))
                values.append(value)
            }
        }

        // Two periods can print one label; an axis lists each of its categories once.
        var categories: [String] = []
        for period in periods where !categories.contains(period.name) { categories.append(period.name) }

        let low: Double = values.min() ?? 0
        let high: Double = values.max() ?? 1
        return AXChartDescriptor(
            title: nil,
            summary: nil,
            xAxis: AXCategoricalDataAxisDescriptor(title: "Period", categoryOrder: categories),
            yAxis: AXNumericDataAxisDescriptor(
                title: scale, range: low...(high > low ? high : low + 1), gridlinePositions: [],
                valueDescriptionProvider: format
            ),
            additionalAxes: [],
            series: names.map { name in
                AXDataSeriesDescriptor(name: name, isContinuous: false, dataPoints: points[name] ?? [])
            }
        )
    }

    /// Yield ↔ Capital and Annual ↔ Quarterly change the numbers of a chart already on screen.
    func updateChartDescriptor(_ descriptor: AXChartDescriptor) {
        let current = makeChartDescriptor()
        descriptor.xAxis = current.xAxis
        descriptor.yAxis = current.yAxis
        descriptor.series = current.series
    }
}

#Preview {
    // Bars in $, a % line drawn at 60% of the bars' height: the stops say 71.0%, never 6.
    let periods: [String] = ["2020", "2021", "2022", "2023"]
    let sales: [Double] = [3.28, 5.61, 6.11, 6.13]
    let growth: [Double?] = [10.4, 71.0, nil, 0.3]
    return Chart {
        ForEach(periods.indices, id: \.self) { i in
            BarMark(x: .value("Period", periods[i]), y: .value("Value", sales[i]))
                .foregroundStyle(AppColors.growthBarBlue)
            if let percent = growth[i] {
                PointMark(x: .value("Period", periods[i]), y: .value("YoY", percent / 71 * 4))
                    .foregroundStyle(AppColors.growthYoYYellow)
            }
        }
    }
    .chartSpeaks(periods.indices.map { i in
        SpokenPeriod(periods[i], [
            .onScale("Value", sales[i]) { String(format: "%.2f", $0) },
            .rescaled("YoY", growth[i]) { String(format: "%.1f%%", $0) },
        ])
    }, scale: "Value", format: { String(format: "%.2f", $0) })
    .frame(height: 220)
    .padding()
    .background(AppColors.background)
}
