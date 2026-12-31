//
//  ReportHiddenMarketSignalsSection.swift
//  ios
//
//  Organism: Hidden Market Signals deep dive — congressional trades (reused
//  from the Holders tab data, so numbers match) + short interest snapshot and
//  a 12-point trend chart + an AI insight.
//
//  Congress is Pro/Max (owner 2026-12-21, "Gate it like Holders"): for any other plan the
//  server withholds the block and raises `congress_locked`, and this section shows the
//  Holders tab's lock card (`LockedSectionCard`, its plan sheet) in its place, with the
//  report's own sentence (`congressLockedMessage`, the PDF's and the report chat's).
//

import SwiftUI
import Charts

struct ReportHiddenMarketSignalsSection: View {
    let data: ReportHiddenMarketSignals
    /// Keyed: `PaywallView` reads `\.appState`, and a sheet inherits neither environment.
    @Environment(\.appState) private var appState
    @State private var showAllCongress = false
    /// The plan sheet behind the Congress lock.
    @State private var showPaywall = false
    // When expanded, a long disclosure list scrolls INSIDE this bounded height
    // instead of stretching the report — same behavior as Insider Activity's
    // "Show N more". A short list (≤ 3) never shows the toggle, so it's unaffected.
    private let expandedListHeight: CGFloat = 420

    /// What the lock card says (owner 2026-12-21, "Pro and Max on report"): the sentence the
    /// report's PDF and chat use, the backend's `report_congress_gate.CONGRESS_LOCKED_LINE`
    /// (a test keeps the two equal). The Holders tab keeps its own
    /// (`SmartMoneySection.congressLockedMessage`).
    static let congressLockedMessage = "Congressional trades are included with Pro and Max."

    private static let dateParser: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd"
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        return f
    }()

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Always show the Congressional Trades title. When there are no recent
            // trades (e.g. PLUG — its only disclosed trades are >12 months old), an
            // explicit empty state reads as "none in the window" — unless the feed could not
            // be read, which the card says instead (`congressUnavailable`, 2026-12-20).
            // The LOCK comes first: a plan without Congress gets `congress` nil by design, and
            // the empty state would read that as "no trades" — a lie, and a lock is no failed read.
            if data.congressLocked {
                congressLockedCard()
            } else if let congress = data.congress, !congress.trades.isEmpty {
                congressCard(congress)
            } else {
                congressEmptyCard()
            }
            if let si = data.shortInterest {
                shortInterestCard(si)
            }
            // A locked plan's insight arrives EMPTY when it was written from Congress rows
            // (one sentence over Congress and short selling together), so it hides here.
            if !data.insight.isEmpty {
                insightView(data.insight)
            }
        }
        // A PLAN gate, so the plan sheet (the Holders tab's own), not the BuyCredits route a
        // 402 takes. `.environment(\.appState, appState)` is REQUIRED: PaywallView reads the
        // custom `\.appState` key and a sheet inherits neither environment automatically.
        .sheet(isPresented: $showPaywall) {
            PaywallView(context: .congressHolders)
                .environment(\.appState, appState)
        }
    }

    // MARK: - Congress

    private func congressCard(_ c: CongressSignal) -> some View {
        // "balanced" (even, or the head count and the dollars disagree) takes no side, so it
        // carries no verdict colour (2026-12-20: it was the amber of a warning).
        let netColor: Color = c.netDirection == "buy" ? AppColors.bullish
            : c.netDirection == "sell" ? AppColors.bearish : AppColors.textSecondary
        // Pills count UNIQUE politicians (num_buyers/num_sellers), matching the
        // Holders → Congress tab — a person who discloses multiple trades counts
        // once. The list below shows the individual disclosures.
        let hiddenCount = c.trades.count - 3
        return VStack(alignment: .leading, spacing: AppSpacing.sm) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Congressional Trades")
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundColor(AppColors.textSecondary)
                Text(c.period)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            }
            ReportMetricsStrip(metrics: [
                ReportMetricItem(label: c.numBuyers == 1 ? "Buyer" : "Buyers", value: "\(c.numBuyers)", valueColor: AppColors.bullish),
                ReportMetricItem(label: c.numSellers == 1 ? "Seller" : "Sellers", value: "\(c.numSellers)", valueColor: AppColors.bearish),
                ReportMetricItem(label: "Net", value: c.netDirection.capitalized, valueColor: netColor),
            ])

            // One chamber's feed failed: the counts above may miss trades.
            if data.congressUnavailable {
                Text("Congressional data may be incomplete.")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }

            // Who actually traded — top 3, expandable ("Show N more"). Uses the
            // standard report list row (Key Management style) so it matches the
            // other report lists; 3 lines: name/role/date · range/owner/price.
            // Expanded → the full list scrolls inside a bounded box so a long
            // disclosure list doesn't stretch the report; collapsed → top 3.
            if !c.trades.isEmpty {
                if showAllCongress {
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: AppSpacing.md) {
                            ForEach(c.trades) { congressRow($0) }
                        }
                    }
                    .scrollIndicators(.visible)
                    .frame(maxHeight: expandedListHeight)
                } else {
                    VStack(alignment: .leading, spacing: AppSpacing.md) {
                        ForEach(Array(c.trades.prefix(3))) { congressRow($0) }
                    }
                }
                if c.trades.count > 3 {
                    Button {
                        withAnimation(.easeInOut(duration: 0.2)) { showAllCongress.toggle() }
                    } label: {
                        HStack(spacing: AppSpacing.xxs) {
                            Text(showAllCongress ? "Show less" : "Show \(hiddenCount) more")
                                .font(AppTypography.captionEmphasis)
                            Image(systemName: showAllCongress ? "chevron.up" : "chevron.down")
                                .font(AppTypography.iconTiny).fontWeight(.semibold)
                        }
                        .foregroundColor(AppColors.primaryBlue)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, AppSpacing.xs)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // Empty state — title + a plain "none" line, so a ticker with no recent
    // congressional trades (correctly filtered out, not an error) still shows the
    // labelled section. Uses the same header style as the populated card.
    private func congressEmptyCard() -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Congressional Trades")
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundColor(AppColors.textSecondary)
                Text("Last 12 Months")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            }
            Text(data.congressUnavailable
                 ? "Congressional trading data couldn't be loaded for this report."
                 : "No congressional trades in the last 12 months.")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.vertical, AppSpacing.xs)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // Not on this plan — the Holders tab's lock card under the same title the other two
    // states carry. It renders nothing from the report's Congress block.
    private func congressLockedCard() -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Congressional Trades")
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundColor(AppColors.textSecondary)
                Text("Last 12 Months")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            }
            // `nested: true`: it sits on the deep-dive card (`cardBackground`), and a card in a
            // card must take `cardBackgroundNested` or it vanishes in dark. VoiceOver reads
            // "Congress, locked" and the message (the card's own value).
            LockedSectionCard(title: "Congress", message: Self.congressLockedMessage, nested: true) {
                showPaywall = true
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // One congressional-trade row — shared by the collapsed (top-3) and the
    // expanded scrollable list so they render identically.
    @ViewBuilder
    private func congressRow(_ trade: CongressActivity) -> some View {
        ReportListRow(
            leftPrimary: trade.name,
            leftLines: [
                ReportRowText(text: trade.role),
                ReportRowText(text: trade.formattedDate),
            ],
            rightLines: [
                ReportRowText(text: trade.formattedRange, color: trade.changeColor, isPrimary: true),
                ReportRowText(text: trade.ownerLabel, color: trade.ownerColor),
            ] + (trade.formattedPrice.isEmpty ? [] : [ReportRowText(text: trade.formattedPrice)])
        )
    }

    // MARK: - Short interest

    private func shortInterestCard(_ s: ShortInterestSignal) -> some View {
        let metrics = shortMetrics(s)
        return VStack(alignment: .leading, spacing: AppSpacing.sm) {
            Text("Short Selling")
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textSecondary)

            // Snapshot strip (TOP) — % of float · days to cover · 3-month change —
            // in one gray card with "|" dividers (same style as Capital Allocation).
            if !metrics.isEmpty {
                ReportMetricsStrip(metrics: metrics)
            }

            // 12-month dual-axis trend (the hero) — blue bars = short interest
            // (shares, left axis), white line = days to cover (right axis); legend
            // below. Falls back to a note when the FINRA settlement series is absent.
            shortChart(s)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// Current snapshot metrics for the strip — % of float, days to cover, 3-mo change.
    private func shortMetrics(_ s: ShortInterestSignal) -> [ReportMetricItem] {
        var m: [ReportMetricItem] = []
        if let pf = s.percentOfFloat {
            m.append(ReportMetricItem(label: "of Float", value: String(format: "%.1f%%", pf), valueColor: shortColor(pf)))
        }
        if let dtc = s.daysToCover {
            m.append(ReportMetricItem(label: "Days to Cover", value: String(format: "%.1f", dtc), valueColor: AppColors.textPrimary))
        }
        // Sign and colour follow the PRINTED whole percent (2026-12-20): -0.4 read a green
        // "-0%", and a flat 0 read a green "+0%".
        if let ch = s.change3m, ch.isFinite {
            let rounded: Double = ch.rounded()
            let changeColor: Color = rounded > 0 ? AppColors.bearish
                : rounded < 0 ? AppColors.bullish : AppColors.textSecondary
            m.append(ReportMetricItem(
                label: "vs 3mo",
                value: rounded == 0 ? "0%" : String(format: "%+.0f%%", rounded),
                valueColor: changeColor
            ))
        }
        return m
    }

    @ViewBuilder
    private func shortChart(_ s: ShortInterestSignal) -> some View {
        // Filter first, then index the survivors 0..<count so bars sit on an
        // EVENLY-spaced ordinal x. (FINRA settlement dates aren't perfectly
        // evenly spaced, so a raw-date x-axis gives uneven gaps between bars.)
        let valid = s.history.compactMap { p -> (Date, Double, Double?)? in
            guard let ds = p.settlementDate,
                  let d = Self.dateParser.date(from: ds),
                  let ss = p.sharesShort else { return nil }
            return (d, ss / 1_000_000, p.daysToCover)
        }
        let points: [SIPoint] = valid.enumerated().map { i, t in
            SIPoint(idx: i, date: t.0, sharesM: t.1, dtc: t.2)
        }
        // % of float per million shares — lets the LEFT axis re-label the
        // shares domain as a % scale (constant-float approximation).
        let pctPerM: Double? = {
            guard let pf = s.percentOfFloat, let ss = s.sharesShort, ss > 0 else { return nil }
            return pf / (ss / 1_000_000)
        }()
        // Days-to-cover drives the white line + right axis — independent of the
        // bars (it divides by avg volume). Hidden when too few points carry it.
        let hasDTC = points.compactMap { $0.dtc }.count >= 2

        if points.count >= 2 {
            VStack(alignment: .leading, spacing: AppSpacing.sm) {
                ShortInterestTrendChart(points: points, pctPerM: pctPerM)
                // Legend BELOW the chart, with dots (matches the other charts).
                HStack(spacing: AppSpacing.md) {
                    legendItem(color: AppColors.primaryBlue, label: pctPerM != nil ? "Short float" : "Short interest")
                    if hasDTC {
                        legendItem(color: AppColors.textSecondary, label: "Days to cover")
                    }
                }
                .frame(maxWidth: .infinity, alignment: .center)
            }
            .padding(.top, AppSpacing.xs)
        } else {
            // No FINRA settlement series for this ticker (snapshot-only source)
            // — keep the snapshot pills, but say why the trend is missing.
            Text("12-month trend data unavailable")
                .font(AppTypography.labelSmall)
                .foregroundColor(AppColors.textMuted)
                .padding(.top, AppSpacing.xs)
        }
    }

    private func legendItem(color: Color, label: String) -> some View {
        // Same dot (8×8), spacing, and font (caption) as the Bought/Sold legend
        // (SmartMoneyFlowLegendItem) in Insider Activity.
        HStack(spacing: AppSpacing.xs) {
            Circle()
                .fill(color)
                .frame(width: 8, height: 8)
            Text(label)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
        }
    }

    // MARK: - Insight

    private func insightView(_ insight: String) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            HStack(spacing: AppSpacing.xs) {
                Image(systemName: AppSymbols.ai)
                    .foregroundStyle(
                        AppColors.aiRampStart
                    )
                    .font(AppTypography.iconDefault).fontWeight(.semibold)

                Text("Insight")
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundStyle(AppGradients.ai)
            }

            Text(insight)
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .lineSpacing(3)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - Helpers

    private func shortColor(_ pctFloat: Double) -> Color {
        if pctFloat >= 10 { return AppColors.bearish }
        if pctFloat >= 5 { return AppColors.alertOrange }
        return AppColors.textPrimary
    }
}

// MARK: - Short-interest trend chart

private struct SIPoint: Identifiable {
    let id = UUID()
    let idx: Int
    let date: Date
    let sharesM: Double
    let dtc: Double?
}

/// Dual-axis combo: blue bars = short interest as % of float (left axis,
/// re-labeled off the shares domain via `pctPerM`); white line = days to
/// cover (right axis, normalized onto the shares domain via its own range).
/// Days-to-cover is independent of the bars (it divides by avg volume), so
/// the line genuinely diverges. Extracted so the type-checker can cope.
private struct ShortInterestTrendChart: View {
    let points: [SIPoint]
    let pctPerM: Double?

    private static let mmYY: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "MM/yy"
        f.locale = Locale(identifier: "en_US_POSIX")
        return f
    }()

    /// The full date for VoiceOver: two bars a month share one "12/26". In UTC, as the section's
    /// `dateParser` read it.
    private static let spokenDate: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "MMM d, yyyy"
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        return f
    }()

    var body: some View {
        let vals = points.map { $0.sharesM }
        let lo = vals.min() ?? 0
        let hi = vals.max() ?? 1
        // Zoom the Y window to the data band (short interest barely moves off a
        // high base, so a 0-based axis would be a solid block). `span` guards a
        // flat series; footroom keeps the lowest bars from being slivers.
        let span = max(hi - lo, hi * 0.08)
        let yMin = max(0, lo - span * 0.5)
        // Generous top headroom so the highest round tick (e.g. 40M / ~2.4%)
        // lands clearly ABOVE the peak instead of at the domain edge (where
        // Swift Charts drops it, leaving the top label below the peak).
        let yMax = hi + span * 0.55
        // ~24 biweekly points → thin bars; ~12 monthly → wider.
        let barWidth: MarkDimension = points.count > 14 ? .fixed(6) : .fixed(11)
        // 4 evenly-spaced x-ticks BY INDEX: far-left, ~1/3, ~2/3, far-right.
        let n = points.count
        let xTickIdx: [Int] = n >= 2
            ? Array(Set((0..<4).map { $0 * (n - 1) / 3 })).sorted()
            : Array(0..<n)

        // Days-to-cover line — its OWN scale, normalized into the shares-M
        // domain so it overlays the bars; the RIGHT axis re-labels it in days.
        let dtcPoints = points.filter { $0.dtc != nil }
        let hasDTC = dtcPoints.count >= 2
        let dtcVals = dtcPoints.compactMap { $0.dtc }
        let dLo = dtcVals.min() ?? 0
        let dHi = dtcVals.max() ?? 1
        let dSpan = max(dHi - dLo, max(dHi * 0.08, 0.0001))
        let dMin = max(0, dLo - dSpan * 0.5)
        let dMax = dHi + dSpan * 0.5
        let dRange = dMax - dMin
        let dStep: Double = dRange > 4 ? 1.0 : (dRange > 1.6 ? 0.5 : 0.25)
        let daysTicks: [Double] = {
            guard dStep > 0, dMax > dMin else { return [] }
            var out: [Double] = []
            var t = (dMin / dStep).rounded(.up) * dStep
            while t <= dMax + 0.0001 && out.count < 8 { out.append(t); t += dStep }
            return out
        }()
        func dtcToY(_ d: Double) -> Double { yMin + (d - dMin) / (dMax - dMin) * (yMax - yMin) }
        func yToDtc(_ m: Double) -> Double { dMin + (m - yMin) / (yMax - yMin) * (dMax - dMin) }
        func leftLabel(_ m: Double) -> String {
            if let k = pctPerM { return String(format: "%.1f%%", m * k) }
            return "\(Int(m))M"
        }
        let daysTickPositions = daysTicks.map { dtcToY($0) }

        return Chart {
            ForEach(points) { item in
                BarMark(
                    x: .value("Period", item.idx),
                    y: .value("Short float", item.sharesM),
                    width: barWidth
                )
                .foregroundStyle(AppColors.primaryBlue)
                .cornerRadius(3)
            }
            ForEach(hasDTC ? dtcPoints : []) { item in
                LineMark(
                    x: .value("Period", item.idx),
                    y: .value("Days to cover", dtcToY(item.dtc ?? 0))
                )
                // Was Color.white (== textPrimary, identical to the "2.1%"
                // metric) and read as too bright — use the "Short Selling"
                // header color (textSecondary) instead.
                .foregroundStyle(AppColors.textSecondary)
                .lineStyle(StrokeStyle(lineWidth: 2))
                .interpolationMethod(.catmullRom)
            }
        }
        .chartYScale(domain: yMin...yMax)
        // BarMark anchors at 0, which is below the zoomed floor — clip the plot
        // so bars fill from the baseline up instead of overflowing onto the
        // pills/insight below the chart.
        .chartPlotStyle { plotArea in
            plotArea.clipped()
        }
        .chartYAxis {
            AxisMarks(position: .leading, values: .automatic(desiredCount: 4)) { value in
                AxisGridLine().foregroundStyle(AppColors.textMuted.opacity(0.12))
                AxisValueLabel {
                    if let m = value.as(Double.self) {
                        Text(leftLabel(m))
                            .font(.system(size: 11))
                            .foregroundColor(AppColors.textMuted)
                    }
                }
            }
            if hasDTC {
                AxisMarks(position: .trailing, values: daysTickPositions) { value in
                    AxisValueLabel {
                        if let m = value.as(Double.self) {
                            Text(String(format: "%.1f", yToDtc(m)))
                                .font(.system(size: 11))
                                .foregroundColor(AppColors.textMuted)
                        }
                    }
                }
            }
        }
        // Bars fill the full width (original look) — small symmetric padding only.
        .chartXScale(range: .plotDimension(startPadding: 8, endPadding: 8))
        .chartXAxis {
            AxisMarks(values: xTickIdx) { _ in
                AxisGridLine().foregroundStyle(AppColors.textMuted.opacity(0.1))
                // Invisible: it only keeps the row's height. `dateRow` draws the dates.
                AxisValueLabel { Text(verbatim: "00/00").font(.system(size: 11)).foregroundColor(.clear) }
            }
        }
        // BEFORE the overlay: attached after it, the dates below would no longer be read.
        .chartSpeaks(spokenDates(withDays: hasDTC), scale: shortName, format: shortText)
        .chartOverlay { proxy in
            GeometryReader { geo in
                if let plot = proxy.plotFrame {
                    dateRow(ticks: xTickIdx, proxy: proxy, plot: geo[plot], size: geo.size)
                }
            }
        }
        .frame(height: 260)
    }

    /// What VoiceOver and Audio Graphs read for each settlement date: the bar in the left axis's unit
    /// and the days to cover themselves, never the height that line is drawn at (`dtcToY`).
    private func spokenDates(withDays: Bool) -> [SpokenPeriod] {
        points.map { point in
            SpokenPeriod(Self.spokenDate.string(from: point.date), [
                .onScale(shortName, point.sharesM, shortText),
                .rescaled("Days to cover", withDays ? point.dtc : nil) { String(format: "%.1f", $0) },
            ])
        }
    }

    /// The legend's word for the bars.
    private var shortName: String { pctPerM != nil ? "Short float" : "Short interest" }

    private func shortText(_ sharesM: Double) -> String {
        if let k = pctPerM { return String(format: "%.1f%%", sharesM * k) }
        return CompactNumberFormat.string(sharesM * 1_000_000)
    }

    /// The dates, each centred under its bar. Drawn here and not by Charts: on iOS 27 a label starts AT
    /// its tick whatever its `anchor` says, so "04/26" stood under a May bar (2026-12-31, the same as in
    /// `NewsSentimentTrendChart`). The first and the last stay inside the chart.
    private func dateRow(ticks: [Int], proxy: ChartProxy, plot: CGRect, size: CGSize) -> some View {
        let half: CGFloat = 16
        return ForEach(ticks, id: \.self) { i in
            if points.indices.contains(i), let x = proxy.position(forX: i) {
                Text(Self.mmYY.string(from: points[i].date))
                    .font(.system(size: 11))
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize()
                    .position(x: max(half, min(plot.minX + x, size.width - half)), y: (plot.maxY + size.height) / 2)
            }
        }
    }
}

#Preview {
    let history: [ShortInterestPoint] = (0..<12).map { (i: Int) -> ShortInterestPoint in
        let shares: Double = Double(28_000_000 + i * 900_000)
        // Wave so the preview shows days-to-cover diverging from the rising bars.
        let dtc: Double = 2.0 + sin(Double(i) * 0.7) * 0.5
        let date: String = String(format: "2025-%02d-15", i + 1)
        return ShortInterestPoint(settlementDate: date, sharesShort: shares, daysToCover: dtc)
    }
    let signal = ShortInterestSignal(
        percentOfFloat: 2.1, daysToCover: 1.6, sharesShort: 38_000_000,
        change3m: 8.0, settlementDate: "2025-12-15", history: history
    )
    let congress = CongressSignal(
        numBuyers: 4, numSellers: 1,
        totalBuysInMillions: 2.3, totalSellsInMillions: 0.4,
        netDirection: "buy", period: "Last 12 Months",
        trades: CongressActivity.sampleData
    )
    let model = ReportHiddenMarketSignals(
        congress: congress, shortInterest: signal,
        insight: "Congress is net buying while short interest climbs to 6.2% of float — a notable tension."
    )
    return ReportHiddenMarketSignalsSection(data: model)
        .padding()
        .background(AppColors.background)
}

#Preview("Snapshot only — no series") {
    let signal = ShortInterestSignal(
        percentOfFloat: 4.2, daysToCover: 2.1, sharesShort: 12_000_000,
        change3m: -3.0, settlementDate: "2025-12-15", history: []
    )
    let model = ReportHiddenMarketSignals(
        congress: nil, shortInterest: signal,
        insight: "Short interest snapshot only — no settlement series available for this ticker."
    )
    return ReportHiddenMarketSignalsSection(data: model)
        .padding()
        .background(AppColors.background)
}

#Preview("Congress locked — Free plan") {
    let signal = ShortInterestSignal(
        percentOfFloat: 2.1, daysToCover: 1.6, sharesShort: 38_000_000,
        change3m: 8.0, settlementDate: "2025-12-15", history: []
    )
    // What a Free account receives (owner 2026-12-21): no Congress block, no read failure, the
    // lock pair raised, and the insight withheld (it was written from Congress rows too).
    let model = ReportHiddenMarketSignals(
        congress: nil, shortInterest: signal, insight: "",
        congressLocked: true, congressTierRequired: "pro"
    )
    // On the deep-dive card's own surface, which the nested lock card steps up from.
    return ReportHiddenMarketSignalsSection(data: model)
        .padding()
        .background(AppColors.cardBackground)
}
