//
//  SmartMoneyFlowChart.swift
//  ios
//
//  Molecule: Two-chart view for Smart Money tracking
//  Top: Stock price line chart to show price movement
//  Bottom: Buy/Sell volume bar chart to show smart money activity
//  Users can compare when smart money bought/sold relative to price movements
//

import SwiftUI
import Charts

struct SmartMoneyFlowChart: View {
    let priceData: [StockPriceDataPoint]
    let dailyPrices: [DailyPricePoint]
    let flowData: [SmartMoneyFlowDataPoint]
    /// When false, only the buy/sell volume bars render (no price line on
    /// top) — for a caller that already shows the price right alongside.
    /// Defaults true; the Holders tab and the Ticker Report's insider chart
    /// both overlay the price line on the bars.
    let showPriceChart: Bool
    /// When false, the volume bars hide their trailing magnitude y-axis (the
    /// net-flow badge conveys the totals instead). Lets the report align the
    /// bars under the analyst price line. Defaults true for the Holders tab.
    let showVolumeYAxis: Bool
    /// Per-month informative buy/sell transaction COUNTS, keyed by the SAME
    /// "MM/YYYY" month string as `flowData`. When provided, tapping a month
    /// column shows a value popup (month + buy/sell counts + shares). nil → no
    /// popup, no tap overlay (the Holders tab passes nothing, so its behavior
    /// is unchanged).
    let monthlyCounts: [String: (buy: Int, sell: Int)]?
    /// Tapped month → drives the popup. nil = hidden. Bound by the parent so a
    /// tap elsewhere in the section dismisses it (mirrors the Capital
    /// Allocation chart). Defaults to a constant when no popup is wanted.
    @Binding var selectedMonth: String?
    /// Vertical gap inserted between the price chart and the volume chart so the
    /// price axis's bottom label (e.g. "$150") and the volume axis's top label
    /// (e.g. "200K") don't crowd at the otherwise zero-spacing boundary.
    /// Defaults to 0 for any other caller. The Smart Money tab AND the Ticker
    /// Report's insider chart opt in (the report's zero gap printed "1M$40").
    let priceVolumeGap: CGFloat
    /// When true, the volume y-axis uses an EXPLICIT symmetric 5-label scale
    /// (±top, ±top/2, 0) with the top label parked at a fixed 80% of the domain,
    /// so every tab (insider / institutions / congress) shows the SAME clean
    /// headroom above the top label regardless of magnitude (±40K vs ±200K vs
    /// ±100M). Defaults false → the auto-axis. The Smart Money tab and the Ticker
    /// Report's insider chart (the same insider series) opt in.
    let uniformVolumeAxis: Bool
    /// When true, the volume bars/axis are DOLLAR-denominated (the Congress tab:
    /// STOCK Act discloses dollar ranges, not shares) and the y-axis magnitudes
    /// are prefixed with "$". Defaults false → bare magnitudes for the
    /// share-denominated Insider / Institutions (13F Form-4 share counts) tabs
    /// and the Ticker Report — unchanged.
    let isDollarDenominated: Bool
    /// What the green and the red bars are called out loud: the words of the caller's legend.
    let buyName: String
    let sellName: String

    init(
        priceData: [StockPriceDataPoint],
        dailyPrices: [DailyPricePoint],
        flowData: [SmartMoneyFlowDataPoint],
        showPriceChart: Bool = true,
        showVolumeYAxis: Bool = true,
        monthlyCounts: [String: (buy: Int, sell: Int)]? = nil,
        selectedMonth: Binding<String?> = .constant(nil),
        priceVolumeGap: CGFloat = 0,
        uniformVolumeAxis: Bool = false,
        isDollarDenominated: Bool = false,
        buyName: String = "Bought",
        sellName: String = "Sold"
    ) {
        self.priceData = priceData
        self.dailyPrices = dailyPrices
        self.flowData = flowData
        self.showPriceChart = showPriceChart
        self.showVolumeYAxis = showVolumeYAxis
        self.monthlyCounts = monthlyCounts
        self._selectedMonth = selectedMonth
        self.priceVolumeGap = priceVolumeGap
        self.uniformVolumeAxis = uniformVolumeAxis
        self.isDollarDenominated = isDollarDenominated
        self.buyName = buyName
        self.sellName = sellName
    }

    /// Measured size of the value popup, so it can be clamped within the chart
    /// edges when anchored over the tapped column.
    @State private var popupSize: CGSize = CGSize(width: 124, height: 58)

    // Chart configuration
    private let priceChartHeight: CGFloat = 80
    private let volumeChartHeight: CGFloat = 145

    /// Fixed width for the y-axis label column so the price axis ("$150") and the
    /// volume axis ("200K" / "-100M") share ONE straight left edge regardless of
    /// label width. Only applied when `uniformVolumeAxis` is on (the Smart Money
    /// tab and the report's insider chart).
    private let yAxisLabelWidth: CGFloat = 40

    /// Wider bars for quarterly (8 bars) vs monthly (12 bars)
    private var barWidth: CGFloat {
        isQuarterly ? 20 : 12
    }

    /// Whether we have enough daily data for a detailed price line
    private var useDailyPrices: Bool {
        dailyPrices.count >= 10
    }

    /// All month labels from the data
    private var allMonths: [String] {
        flowData.map { $0.month }
    }

    /// Whether data uses quarterly keys (e.g. "Q1\n'24") vs monthly ("MM/YYYY")
    private var isQuarterly: Bool {
        flowData.first?.month.hasPrefix("Q") == true
    }

    /// Show all labels for quarterly (≤8 bars), sparse for monthly (12 bars)
    private var xAxisLabels: [String] {
        if isQuarterly { return allMonths }
        let n = flowData.count
        guard n >= 4 else { return allMonths }
        // 4 evenly-spaced month labels (far-left, ~1/3, ~2/3, far-right) — was 3.
        let idxs = Array(Set((0..<4).map {
            Int((Double($0) * Double(n - 1) / 3.0).rounded())
        })).sorted()
        return idxs.map { flowData[$0].month }
    }

    /// `xAxisLabels` as a set — the x-axis label closure draws only these.
    private var xAxisLabelSet: Set<String> {
        Set(xAxisLabels)
    }

    /// Format label for x-axis display
    private func formatMonthLabel(_ month: String) -> String {
        // Quarterly keys like "Q1\n'24" — return as-is
        if month.hasPrefix("Q") { return month }

        // Monthly keys: "MM/YYYY" → "MM/YY"
        let components = month.split(separator: "/")
        guard components.count == 2,
              let year = components.last,
              year.count == 4 else {
            return month
        }
        let shortYear = year.suffix(2)
        return "\(components[0])/\(shortYear)"
    }

    var body: some View {
        VStack(spacing: 0) {
            // Top: Stock Price Line Chart (optional — hidden in the report's
            // merged chart where the price line lives above).
            if showPriceChart {
                if useDailyPrices {
                    dailyPriceChart
                } else {
                    monthlyPriceChart
                }
            }

            // Bottom: Buy/Sell Volume Bar Chart. The gap (when the caller opts
            // in) separates the volume axis's top label from the price axis's
            // bottom label — only meaningful when the price chart is above it.
            volumeChart
                .padding(.top, showPriceChart ? priceVolumeGap : 0)
        }
    }

    // MARK: - Daily Price Chart (detailed, like Earnings)

    private var dailyPriceChart: some View {
        Chart {
            // Area fill under the daily line
            ForEach(Array(dailyPrices.enumerated()), id: \.element.id) { index, point in
                AreaMark(
                    x: .value("Day", index),
                    yStart: .value("Base", dailyPriceRange.min),
                    yEnd: .value("Price", point.price)
                )
                .foregroundStyle(
                    LinearGradient(
                        colors: [
                            HoldersColors.flowLine.opacity(0.4),
                            HoldersColors.flowLine.opacity(0.05)
                        ],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                )
                .interpolationMethod(.catmullRom)
            }

            // Daily price line
            ForEach(Array(dailyPrices.enumerated()), id: \.element.id) { index, point in
                LineMark(
                    x: .value("Day", index),
                    y: .value("Price", point.price)
                )
                .foregroundStyle(HoldersColors.flowLine)
                .lineStyle(StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
                .interpolationMethod(.catmullRom)
            }
        }
        .chartXAxis(.hidden)
        .chartXScale(domain: 0...(dailyPrices.count - 1), range: .plotDimension(padding: barWidth / 2))
        .chartYAxis {
            AxisMarks(position: .trailing, values: .automatic(desiredCount: 3)) { value in
                AxisGridLine()
                    .foregroundStyle(AppColors.chartGridline)
                AxisValueLabel {
                    if let doubleValue = value.as(Double.self) {
                        Text(formatPriceValue(doubleValue))
                            .font(AppTypography.caption)
                            .foregroundStyle(AppColors.textMuted)
                            // "$12.5K" must not wrap inside the 40 pt column.
                            .lineLimit(1)
                            .minimumScaleFactor(0.7)
                            // Same fixed-width left-aligned column as the volume
                            // axis so "$150" lines up under "200K". nil width when
                            // `uniformVolumeAxis` is off (natural label widths).
                            .frame(width: uniformVolumeAxis ? yAxisLabelWidth : nil, alignment: .leading)
                    }
                }
            }
        }
        .chartYScale(domain: dailyPriceRange.min...dailyPriceRange.max)
        .chartPlotStyle { plotArea in
            plotArea.background(Color.clear)
        }
        .chartSpeaks(spokenCloses, scale: "Price", format: formatPriceValue)
        .frame(height: priceChartHeight)
    }

    // MARK: - Monthly Price Chart (fallback)

    private var monthlyPriceChart: some View {
        Chart {
            ForEach(priceData) { point in
                AreaMark(
                    x: .value("Month", point.month),
                    yStart: .value("Base", priceRange.min),
                    yEnd: .value("Price", point.price)
                )
                .foregroundStyle(
                    LinearGradient(
                        colors: [
                            HoldersColors.flowLine.opacity(0.4),
                            HoldersColors.flowLine.opacity(0.1)
                        ],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                )
                .interpolationMethod(.catmullRom)
            }

            ForEach(priceData) { point in
                LineMark(
                    x: .value("Month", point.month),
                    y: .value("Price", point.price)
                )
                .foregroundStyle(HoldersColors.flowLine)
                .lineStyle(StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
                .interpolationMethod(.catmullRom)
            }
        }
        .chartXAxis(.hidden)
        .chartXScale(domain: allMonths, range: .plotDimension(padding: barWidth / 2))
        .chartYAxis {
            AxisMarks(position: .trailing, values: .automatic(desiredCount: 3)) { value in
                AxisGridLine()
                    .foregroundStyle(AppColors.chartGridline)
                AxisValueLabel {
                    if let doubleValue = value.as(Double.self) {
                        Text(formatPriceValue(doubleValue))
                            .font(AppTypography.caption)
                            .foregroundStyle(AppColors.textMuted)
                            .lineLimit(1)
                            .minimumScaleFactor(0.7)
                            // Same fixed-width left-aligned column as the volume
                            // axis so "$150" lines up under "200K". nil width when
                            // `uniformVolumeAxis` is off (natural label widths).
                            .frame(width: uniformVolumeAxis ? yAxisLabelWidth : nil, alignment: .leading)
                    }
                }
            }
        }
        .chartYScale(domain: priceRange.min...priceRange.max)
        .chartPlotStyle { plotArea in
            plotArea.background(Color.clear)
        }
        .chartSpeaks(spokenCloses, scale: "Price", format: formatPriceValue)
        .frame(height: priceChartHeight)
    }

    // MARK: - Volume Chart (Bottom)

    private var volumeChart: some View {
        Chart {
            // Buy volume bars (positive, green) - above zero line
            ForEach(flowData) { point in
                BarMark(
                    x: .value("Month", point.month),
                    y: .value("Buy", displayVolume(point.buyVolume)),
                    width: .fixed(barWidth)
                )
                .foregroundStyle(HoldersColors.buyVolume)
                // Dim the non-selected months while a month is tapped (mirrors
                // the Institutions chart). selectedMonth stays nil on the
                // Holders tab, so those bars never dim.
                .opacity(selectedMonth == nil || selectedMonth == point.month ? 1.0 : 0.4)
                .cornerRadius(2)
                // Outlier label sits ABOVE a (positive) buy bar — outside the
                // column, not overlapping it — with the ↑ pointing to the
                // clipped top edge.
                .annotation(position: .top, spacing: 2) {
                    clippedBarLabel(point.buyVolume, arrow: "↑")
                }
            }

            // Sell volume bars (negative, red) - below zero line
            ForEach(flowData) { point in
                BarMark(
                    x: .value("Month", point.month),
                    y: .value("Sell", -displayVolume(point.sellVolume)),
                    width: .fixed(barWidth)
                )
                .foregroundStyle(HoldersColors.sellVolume)
                .opacity(selectedMonth == nil || selectedMonth == point.month ? 1.0 : 0.4)
                .cornerRadius(2)
                // Outlier label sits BELOW a (negative) sell bar — at the bottom
                // of the column, above the month axis label, not overlapping the
                // bar — with the ↓ pointing to the clipped bottom edge.
                .annotation(position: .bottom, spacing: 2) {
                    clippedBarLabel(point.sellVolume, arrow: "↓")
                }
            }

            // Zero line
            // The chart's whole meaning is "above zero = buying, below = selling",
            // so this is a reference AXIS, not a decorative gridline. At
            // cardBackgroundLight@0.3 it composited to 1.03:1 and did not draw.
            RuleMark(y: .value("Zero", 0))
                .foregroundStyle(AppColors.borderStrong)
                .lineStyle(StrokeStyle(lineWidth: 1))

            // No-activity months — a thin gray dash at the zero line so an empty
            // month reads as "no trades that month", not a rendering gap.
            ForEach(flowData.filter { $0.buyVolume <= 0 && $0.sellVolume <= 0 }) { point in
                RectangleMark(
                    x: .value("Month", point.month),
                    y: .value("Zero", 0),
                    width: .fixed(barWidth),
                    height: .fixed(2)
                )
                .foregroundStyle(AppColors.textMuted.opacity(0.55))
                .cornerRadius(1)
            }
        }
        .chartXScale(domain: allMonths, range: .plotDimension(padding: barWidth / 2))
        .chartXAxis {
            // The label is gated on the tick set too: on a categorical (String) axis
            // Swift Charts runs this closure for EVERY month despite `values:`, so all
            // 13 "MM/YY" labels drew on top of each other (RKLB report, 2026-12-10).
            AxisMarks(values: xAxisLabels) { value in
                AxisValueLabel {
                    if let stringValue = value.as(String.self),
                       xAxisLabelSet.contains(stringValue) {
                        Text(formatMonthLabel(stringValue))
                            // size 10 to match the Capital Allocation chart axis.
                            .font(.system(size: 11))
                            .foregroundStyle(AppColors.textMuted)
                    }
                }
            }
        }
        .chartYAxis {
            if showVolumeYAxis {
                if uniformVolumeAxis {
                    // Explicit symmetric labels → identical across all tabs.
                    AxisMarks(position: .trailing, values: explicitVolumeAxisValues) { value in
                        AxisGridLine()
                            .foregroundStyle(AppColors.chartGridline)
                        AxisValueLabel {
                            if let doubleValue = value.as(Double.self) {
                                Text(formatVolumeValue(doubleValue))
                                    .font(.system(size: 11))
                                    .foregroundStyle(AppColors.textMuted)
                                    // "-$200K" must not wrap inside the 40 pt column.
                                    .lineLimit(1)
                                    .minimumScaleFactor(0.7)
                                    // Fixed-width left-aligned column → the volume
                                    // labels share one straight left edge with the
                                    // price axis ("2" of 200K sits under "$").
                                    .frame(width: yAxisLabelWidth, alignment: .leading)
                            }
                        }
                    }
                } else {
                    AxisMarks(position: .trailing, values: .automatic(desiredCount: 4)) { value in
                        AxisGridLine()
                            .foregroundStyle(AppColors.chartGridline)
                        AxisValueLabel {
                            if let doubleValue = value.as(Double.self) {
                                Text(formatVolumeValue(doubleValue))
                                    // size 10 to match the Capital Allocation chart axis.
                                    .font(.system(size: 11))
                                    .foregroundStyle(AppColors.textMuted)
                            }
                        }
                    }
                }
            }
        }
        .chartYScale(domain: -volumeDomainMax...volumeDomainMax)
        .chartPlotStyle { plotArea in
            plotArea.background(Color.clear)
        }
        .chartSpeaks(spokenMonths, scale: "Volume", format: spokenVolume)
        .chartOverlay { proxy in
            GeometryReader { geo in
                if monthlyCounts != nil {
                    // Tap layer — tap a month to toggle its popup; tap it again
                    // (or elsewhere in the section) to hide. Discrete tap (not a
                    // drag) so it coexists with the report ScrollView.
                    Rectangle()
                        .fill(.clear)
                        .contentShape(Rectangle())
                        .gesture(
                            SpatialTapGesture().onEnded { tap in
                                guard let plot = proxy.plotFrame else { return }
                                let x = tap.location.x - geo[plot].origin.x
                                let hit = proxy.value(atX: x, as: String.self)
                                selectedMonth = (hit == selectedMonth) ? nil : hit
                            }
                        )

                    // Value popup anchored OVER the tapped column (clamped to the
                    // chart's edges so it never spills off-screen). Purely visual
                    // — `allowsHitTesting(false)` lets taps reach the layer above,
                    // so a column under the popup is still tappable.
                    if let sel = selectedMonth,
                       flowData.contains(where: { $0.month == sel }),
                       let plot = proxy.plotFrame,
                       let xInPlot = proxy.position(forX: sel) {
                        let columnX = geo[plot].origin.x + xInPlot
                        let half = popupSize.width / 2
                        let centerX = min(max(columnX, half + 4), geo.size.width - half - 4)
                        insiderPopup(month: sel)
                            .background(
                                GeometryReader { g in
                                    Color.clear.preference(
                                        key: InsiderPopupSizeKey.self, value: g.size
                                    )
                                }
                            )
                            .position(x: centerX, y: popupSize.height / 2 + 4)
                            .allowsHitTesting(false)
                            .transition(.scale.combined(with: .opacity))
                    }
                }
            }
            .onPreferenceChange(InsiderPopupSizeKey.self) { popupSize = $0 }
        }
        .frame(height: volumeChartHeight)
        .animation(.spring(response: 0.3, dampingFraction: 0.75), value: selectedMonth)
    }

    /// What VoiceOver and Audio Graphs read: the real volumes, never the height a bar is drawn at
    /// (`displayVolume` lifts a small one and cuts an outlier). A side with no bar is not said; a
    /// month with neither, the gray dash, says both zeros.
    private var spokenMonths: [SpokenPeriod] {
        flowData.map { point in
            let isQuiet: Bool = point.buyVolume <= 0 && point.sellVolume <= 0
            return SpokenPeriod(spokenMonth(point.month), [
                .onScale(buyName, isQuiet || point.buyVolume > 0 ? point.buyVolume : nil, spokenVolume),
                .onScale(sellName, isQuiet || point.sellVolume > 0 ? point.sellVolume : nil, spokenVolume),
            ])
        }
    }

    /// "Jun 2025", or "Q1 '25" without the line break of its axis label.
    private func spokenMonth(_ month: String) -> String {
        formatPopupMonth(month).replacingOccurrences(of: "\n", with: " ")
    }

    /// The same for the price line: the last close of each month (of each quarter above quarterly
    /// bars), under its own date. The line is drawn over counted days, so on its own it said
    /// "0 to 25".
    private var spokenCloses: [SpokenPeriod] {
        guard useDailyPrices else {
            return priceData.map { spokenClose(spokenMonth($0.month), $0.price) }
        }
        return dailyPrices.indices
            .filter { $0 == dailyPrices.count - 1 || barPeriod(at: $0) != barPeriod(at: $0 + 1) }
            .map { spokenClose(ProfileDateFormat.display(dailyPrices[$0].date), dailyPrices[$0].price) }
    }

    private func spokenClose(_ day: String, _ price: Double) -> SpokenPeriod {
        SpokenPeriod(day, [.onScale("Price", price, formatPriceValue)])
    }

    /// The month of a "2026-03-31" close, "2026-03", or its quarter under quarterly bars.
    private func barPeriod(at index: Int) -> String {
        let date: String = dailyPrices[index].date
        guard isQuarterly, let month = Int(date.dropFirst(5).prefix(2)) else { return String(date.prefix(7)) }
        return "\(date.prefix(4))-Q\((month + 2) / 3)"
    }

    /// `formatVolumeLabel`, with a volume under 1,000 in full: "82", not "0.1K".
    private func spokenVolume(_ millions: Double) -> String {
        let whole: Double = (millions * 1_000_000).rounded()
        return whole < 1_000 ? volumeUnitPrefix + String(format: "%.0f", whole) : formatVolumeLabel(millions)
    }

    // MARK: - Insider value popup (tap a month)

    private func insiderPopup(month: String) -> some View {
        let counts = monthlyCounts?[month]
        return VStack(alignment: .leading, spacing: 3) {
            Text(formatPopupMonth(month))
                .font(AppTypography.captionEmphasis)
                .foregroundColor(AppColors.textPrimary)
            insiderPopupRow(color: HoldersColors.buyVolume, label: "Bought", count: counts?.buy ?? 0)
            insiderPopupRow(color: HoldersColors.sellVolume, label: "Sold", count: counts?.sell ?? 0)
        }
        .padding(.horizontal, AppSpacing.sm)
        .padding(.vertical, AppSpacing.xs)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                .cardFill()
                .shadow(color: AppColors.shadowAmbient, radius: 6, x: 0, y: 3)
        )
        .overlay(
            RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                .strokeBorder(AppColors.cardBackgroundLight, lineWidth: 1)
        )
        .fixedSize()
    }

    /// One popup row: "{count} Bought" / "{count} Sold", color-coded by direction
    /// to match the bars (green = bought, red = sold).
    private func insiderPopupRow(color: Color, label: String, count: Int) -> some View {
        Text("\(count) \(label)")
            .font(AppTypography.captionEmphasis)
            .foregroundColor(color)
    }

    /// "MM/YYYY" → "MMM yyyy" (e.g. "06/2025" → "Jun 2025") for the popup header.
    private func formatPopupMonth(_ month: String) -> String {
        let parts = month.split(separator: "/")
        guard parts.count == 2, let m = Int(parts[0]), (1...12).contains(m) else { return month }
        let names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                     "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        return "\(names[m - 1]) \(parts[1])"
    }

    // MARK: - Computed Properties

    private var priceRange: (min: Double, max: Double) {
        let prices = priceData.map { $0.price }
        let minPrice = (prices.min() ?? 0)
        let maxPrice = (prices.max() ?? 1)
        return Self.paddedRange(minPrice, maxPrice)
    }

    private var dailyPriceRange: (min: Double, max: Double) {
        let prices = dailyPrices.map { $0.price }
        let minPrice = (prices.min() ?? 0)
        let maxPrice = (prices.max() ?? 1)
        return Self.paddedRange(minPrice, maxPrice)
    }

    /// 10% padded (min, max) with a guaranteed POSITIVE span. When every price is
    /// identical (or there's a single point) the raw padding is 0, which would
    /// hand `.chartYScale` a zero-height domain (v...v) → the price line/area
    /// normalizes as 0/0 and renders blank. Synthesize a nonzero pad so a flat
    /// series draws as a flat mid-height line instead of vanishing.
    private static func paddedRange(_ minPrice: Double, _ maxPrice: Double) -> (min: Double, max: Double) {
        let raw = (maxPrice - minPrice) * 0.1
        let pad = raw > 0 ? raw : max(abs(maxPrice) * 0.1, 1)
        return (minPrice - pad, maxPrice + pad)
    }

    // One month can dwarf the other 11 — e.g. an executive's planned
    // multi-million-share sale among otherwise sub-150K months. Scaling the
    // axis to that single outlier squashes every normal month onto the floor,
    // so they all read as identical slivers (the bug this chart "looked like").
    // Fix: when the largest magnitude exceeds `outlierFactor`× the next, scale
    // the axis to the SECOND-largest. The outlier then overflows the axis,
    // renders clipped at the edge, and carries a value label — while the normal
    // months reclaim the full chart height and become legible.
    private static let outlierFactor: Double = 4

    /// Y-axis half-extent (±). Outlier-aware: drops the one dominant bar from
    /// the scale so the rest are readable. Falls back to the old
    /// `largest × 1.15` when there is no dominant outlier, so normal tickers
    /// render exactly as before.
    private var axisMax: Double {
        let mags = flowData
            .flatMap { [$0.buyVolume, $0.sellVolume] }
            .filter { $0 > 0 }
            .sorted(by: >)
        guard let largest = mags.first else { return 1 }
        if mags.count >= 2 {
            let second = mags[1]
            if second > 0 && largest > Self.outlierFactor * second {
                return second * 1.30   // fit the rest; let the outlier clip
            }
        }
        return largest * 1.15
    }

    /// True when a bar's real magnitude overflows the (outlier-capped) axis —
    /// it draws clipped at the edge and shows its true value as a label.
    private func isClipped(_ value: Double) -> Bool {
        value > axisMax
    }

    /// True when ANY bar overflows the outlier-capped axis (its true magnitude
    /// is drawn as a label just OUTSIDE the bar). Drives the extra y-scale
    /// headroom below so that label doesn't collide with the month-axis labels.
    private var hasClippedBar: Bool {
        flowData.contains { isClipped($0.buyVolume) || isClipped($0.sellVolume) }
    }

    /// Y half-extent for the SCALE — distinct from `axisMax`, which caps the bar
    /// HEIGHT. A clipped outlier's value label sits just outside the bar (.top
    /// for buys, .bottom for sells); without headroom it spills onto the month
    /// labels. Extending the scale past the bar cap parks the clipped tip short
    /// of the plot edge, leaving room for the label INSIDE the plot. No clip →
    /// unchanged, so normal tickers render exactly as before.
    private var yScaleMax: Double {
        hasClippedBar ? axisMax * 1.30 : axisMax
    }

    // ── Uniform volume axis (Smart Money tab) ───────────────────────────
    // The auto-axis lands the top label at a magnitude-dependent height, so
    // ±40K (congress), ±200K (insider) and ±100M (institutions) each crowd the
    // price axis differently. These three keep the axis IDENTICAL across tabs:
    // explicit ±top / ±top/2 / 0 labels, top parked at 80% of the domain.

    /// Domain half-extent for the volume chart. Uniform mode parks the top label
    /// at 80% (consistent headroom); otherwise the legacy outlier-aware scale.
    private var volumeDomainMax: Double {
        // The domain MUST cover the bar cap (axisMax). volumeTopLabel is a
        // rounded-DOWN nice number, so volumeTopLabel/0.80 can land BELOW
        // axisMax — then the tallest (most important) bar, capped at axisMax by
        // displayVolume, overflows the plotted domain and renders clamped flush
        // against the ceiling with no clip label (isClipped compares to axisMax,
        // not the domain). max(..., yScaleMax) guarantees the top bar fits AND, when a bar
        // is clipped, keeps the outlier-label headroom the auto-axis has (axisMax × 1.30):
        // with plain axisMax that label could spill onto the month axis.
        uniformVolumeAxis ? max(volumeTopLabel / 0.80, yScaleMax) : yScaleMax
    }

    /// Nice, round top label (with a clean half) ≈ the outlier-capped bar max.
    /// NB: volumes are in MILLION-share units, so a normal magnitude can be a
    /// small fraction (e.g. 0.04 == 40K shares). niceStep already guards x > 0,
    /// so there must be NO integer floor here — a `max(…, 1)` would clamp every
    /// shares-scale tab up to a 2M axis and squash the bars to slivers.
    private var volumeTopLabel: Double {
        niceStep(axisMax / 2) * 2
    }

    /// Explicit symmetric labels — same five-tick shape as the congress axis.
    private var explicitVolumeAxisValues: [Double] {
        let t = volumeTopLabel
        return [-t, -t / 2, 0, t / 2, t]
    }

    /// Nearest "nice" number (1 / 2 / 5 × 10ⁿ) to `x`.
    private func niceStep(_ x: Double) -> Double {
        guard x > 0, x.isFinite else { return 1 }
        let exponent = floor(log10(x))
        let base = pow(10, exponent)
        let fraction = x / base   // 1..<10
        let nice: Double = fraction < 1.5 ? 1 : (fraction < 3.5 ? 2 : (fraction < 7.5 ? 5 : 10))
        return nice * base
    }

    // A month with real but tiny volume — e.g. a single 480-share insider buy
    // among millions of shares of selling — would round to a 0-height bar and
    // vanish. Floor every NON-ZERO bar to this fraction of the axis so "activity
    // happened" is always visible. Magnitudes below the floor all render at the
    // SAME minimal height (a presence marker, not a true-to-scale bar). Truly-
    // empty months stay at 0 and get the gray no-activity dash.
    private static let minBarHeightRatio: Double = 0.04

    /// Plotted bar height: the true value, floored to a visible minimum when
    /// non-zero, and capped at the axis so a dominant outlier clips cleanly at
    /// the edge (its true magnitude is shown via the clipped-bar label). Zero
    /// stays zero.
    private func displayVolume(_ value: Double) -> Double {
        guard value > 0 else { return 0 }
        let floored = max(value, axisMax * Self.minBarHeightRatio)
        return min(floored, axisMax)
    }

    // MARK: - Formatting

    /// Price-axis label. Whole thousands repeated or misstated the ticks of any stock over
    /// $1,000 ("$1K" for both $1,200 and $1,400) and whole dollars those of a narrow range
    /// ("$1" for both $0.60 and $0.80, "$10" for both 10 and 10.50), so each range prints what
    /// its ticks need (2026-12-20).
    private func formatPriceValue(_ value: Double) -> String {
        guard value.isFinite else { return "" }
        if value >= 100_000 {
            return String(format: "$%.0fK", value / 1000)
        }
        if value >= 10_000 {
            return "$" + ChartDomain.trimmedNumber(value / 1000, places: 1) + "K"
        }
        let whole: Double = value.rounded()
        if whole >= 1_000 {
            let usStyle = FloatingPointFormatStyle<Double>(locale: Locale(identifier: "en_US"))
            return "$" + whole.formatted(usStyle.precision(.fractionLength(0)))
        }
        if value < 1_000, abs(value - whole) >= 0.005 {
            return String(format: "$%.2f", value)
        }
        return String(format: "$%.0f", value)
    }

    /// "$" prefix for the Congress tab (dollar-denominated bars); empty for the
    /// share-denominated Insider / Institutions tabs. Without it a $3M congress
    /// tick and a 3M-share tick render identically ("3M").
    private var volumeUnitPrefix: String { isDollarDenominated ? "$" : "" }

    private func formatVolumeValue(_ value: Double) -> String {
        let absValue = abs(value)
        // The minus stands before the unit: "-$200K", not "$-200K".
        let p = (value < 0 ? "-" : "") + volumeUnitPrefix
        if absValue >= 1000 {
            return String(format: "\(p)%.0fB", absValue / 1000)
        } else if absValue >= 1 {
            return String(format: "\(p)%.0fM", absValue)
        } else if absValue >= 0.01 {
            // Thousands unit. For share tabs this is a share count — NOT dollars
            // (Form-4 share volumes); for the Congress tab the "$" prefix marks
            // it as dollars. The old unconditional "$%.0fK" mislabeled shares.
            return String(format: "\(p)%.0fK", absValue * 1000)
        } else if absValue > 0 {
            return String(format: "\(p)%.1fK", absValue * 1000)
        }
        return "0"
    }

    /// One-decimal magnitude for the clipped-bar label so a dominant outlier
    /// reads "8.7M" rather than `formatVolumeValue`'s rounded "9M".
    private func formatVolumeLabel(_ value: Double) -> String {
        let absValue = abs(value)
        let p = volumeUnitPrefix
        if absValue >= 1000 {
            return String(format: "\(p)%.1fB", value / 1000)
        } else if absValue >= 1 {
            return String(format: "\(p)%.1fM", value)
        } else if absValue >= 0.01 {
            return String(format: "\(p)%.0fK", value * 1000)
        }
        return formatVolumeValue(value)
    }

    /// Label drawn only on a bar that overflows the outlier-capped axis: its
    /// TRUE magnitude plus an arrow toward the clipped edge (e.g. "8.7M↓").
    /// Empty for normal bars so every other month renders unchanged.
    ///
    /// Ink is `textPrimary`, NOT white. This is an `.annotation(position:.top/.bottom)`
    /// — it is drawn OUTSIDE the column (see the call sites), so its backdrop is
    /// the CARD, not the bar. A white label measured 1.00:1 on a light card and
    /// rendered as blank space; the older "white for contrast against the
    /// coloured bar" note described an overlay this never was.
    @ViewBuilder
    private func clippedBarLabel(_ value: Double, arrow: String) -> some View {
        if isClipped(value) {
            Text("\(formatVolumeLabel(value))\(arrow)")
                .font(.system(size: 11, weight: .bold))
                .foregroundStyle(AppColors.textPrimary)
                .fixedSize()
        }
    }
}

// Captures the value popup's rendered size so it can be clamped within the
// chart's edges when anchored over the tapped column.
private struct InsiderPopupSizeKey: PreferenceKey {
    static var defaultValue: CGSize = .zero
    static func reduce(value: inout CGSize, nextValue: () -> CGSize) {
        value = nextValue()
    }
}

#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        VStack(spacing: AppSpacing.xl) {
            // Outlier case (ORCL): one ~8.7M month clips at the edge with a
            // value label; the 11 normal months stay legible.
            Text("Dominant-outlier month")
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)

            SmartMoneyFlowChart(
                priceData: [],
                dailyPrices: [],
                flowData: SmartMoneyFlowDataPoint.insiderOutlierSampleData,
                showPriceChart: false
            )

            // Normal case: no outlier → renders exactly as before.
            Text("Smart Money vs Price")
                .font(AppTypography.headingSmall)
                .foregroundColor(AppColors.textPrimary)

            SmartMoneyFlowChart(
                priceData: StockPriceDataPoint.sampleData,
                dailyPrices: [],
                flowData: SmartMoneyFlowDataPoint.insiderSampleData
            )
        }
        .padding()
    }
}
