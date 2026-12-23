//
//  RevenueBreakdownChartView.swift
//  ios
//
//  Molecule: Waterfall chart showing revenue sources and cost breakdown
//  Costs descend from top of revenue; loss companies show negative values
//

import SwiftUI

struct RevenueBreakdownChartView: View {
    let data: RevenueBreakdownData

    private let chartHeight: CGFloat = 320
    private let leftAxisWidth: CGFloat = 50
    private let rightAxisWidth: CGFloat = 50
    /// Points reserved beside the net bar for its "Net Profit" / "-Net Loss" caption: the
    /// 2pt gap, one captionSmall line at its 1.4× Dynamic Type cap (~17pt) and the 2pt
    /// minimum bar below. The caption is an OVERLAY — it never sizes its column — so this
    /// reservation is what keeps it inside the plot rather than clipped by it.
    private let captionAllowance: CGFloat = 22
    /// A non-zero net result never vanishes: a 0.5B loss on 50B of revenue is ~2pt tall.
    private let minimumNetBarHeight: CGFloat = 2
    /// Closest two axis labels may sit (one `caption` line) before they print on each other.
    private let minimumLabelGap: CGFloat = 16
    /// Column layout (owner 2026-12-07: "make all 4 columns have the same width"): the plot
    /// is split into equal slots — three, or four when the year has credits — and every bar
    /// is centred in its slot at one shared width, so 3 and 4 columns both sit evenly.
    /// A bar never grows past this; three columns keep the 55pt they always had.
    /// Any credit gets its own column, however small (owner 2026-12-07: "Keep its own
    /// column") — no size cutoff, so a stock's chart never flips between 3 and 4 columns.
    private let maxBarWidth: CGFloat = 55
    /// The share of its slot a bar fills; the rest is the gap. Four columns on a ~226pt
    /// plot (the small phone) → ~42pt bars with ~14pt between them.
    private let barShareOfSlot: CGFloat = 0.75
    /// A credit never vanishes: a sliver of other income still gets a visible step.
    private let minimumCreditStepHeight: CGFloat = 2
    /// In a loss year with credits, the empty band between the zero line and the green
    /// column's top IS the net loss, and the red Net Loss bar beside it is the same height,
    /// so the two read as one amount. True to scale, INTC FY2025's −267M on ~53B of revenue
    /// was under 1pt and the green column looked glued to the zero line (owner 2026-12-07:
    /// "i want to have the gap clearly between green column and the zero line"; "the ratio
    /// could be flexible"). The extra points come out of the COST column, stretched evenly
    /// over its segments (a few points on ~250), never out of the green column.
    /// 4pt, not the first 8pt: at 8 INTC's 267M loss looked almost as big as its 3.5B of
    /// other income (owner 2026-12-07: "reduce the Net Loss column a bit ... i want to feel
    /// a bit ratio here (but not exactly)") — ~3:1 against the true 13:1, the amounts
    /// printed under both columns carry the rest.
    private let minimumNetGapHeight: CGFloat = 4

    // MARK: - Bounds — sized from what is DRAWN, one rule for profit and loss
    //
    // Three or four columns are drawn: the revenue stack from 0 up to `totalRevenue`, the
    // costs, from `totalRevenue` DOWN by `drawnWaterfallTotal`, — when the year has
    // credits — a green column that rises from the costs' foot by `drawnCreditTotal` to
    // `creditStepTop` (net income, given the backend's plug), and the net bar from 0 to
    // `netProfit`. The plot must contain all of
    // it plus the net bar's caption. It used to be sized from `max(totalRevenue, totalCosts)`
    // with a floor fixed at 0 in a profit year, so:
    //   • an operating loss rescued by other income (a profit year whose drawn costs exceed
    //     revenue) ran the cost column out of the bottom of the frame, into the legend;
    //   • net income above revenue (a divestiture gain) drew the profit bar ~380pt tall in
    //     a 320pt plot, over the section header; with ZERO revenue the scale fell back to a
    //     constant 1 dollar and the bar was billions of points tall;
    //   • a small loss left no room for its caption, the over-full column was CENTRED by
    //     its frame, and the loss bar floated above the zero line.
    // Bars are now placed absolutely (offsets, not spacers), captions are overlays, and the
    // plot is `.clipped()` as a last line of defence — never as the fix.

    /// Top of the plot, in value units. The caption reservation is closed-form:
    /// (top − NI)·h ≥ l·(top − bottom)  ⇔  top ≥ (NI·h − l·bottom) / (h − l).
    /// Only a PROFIT bar carries its caption above it. NB: in a profit year
    /// `chartBottomValue` does not read this property, so the two never recurse.
    /// `creditStepTop` is net income whenever the backend sent its plug; without one (an
    /// older deploy) a tax benefit can end the credit lane higher, and the top must hold it.
    /// 2026-12-21 (RB-IOS-3): no `drawnWaterfallTotal` here. It is the cost lane's LENGTH,
    /// hung DOWN from the revenue top, so nothing is ever drawn at that level above zero:
    /// as a level it left a loss-maker's upper plot empty under labelled ticks (JOBY: 47% of
    /// the plot, "1.1B / 2025%", with the revenue stack squeezed to 8pt). The floor
    /// (`chartBottomValue`) still holds the whole cost lane.
    private var chartTopValue: Double {
        let ceiling = max(data.totalRevenue, data.netProfit, data.creditStepTop, 0) * 1.1
        guard data.isProfit else { return ceiling }
        let h = Double(chartHeight)
        let l = Double(captionAllowance)
        let needed = (data.netProfit * h - l * chartBottomValue) / (h - l)
        return needed.isFinite ? max(ceiling, needed) : ceiling
    }

    /// Bottom of the plot: below the LOWER of the reported net result and where the cost
    /// lane actually lands — in BOTH branches. The cost lane stacks only costs (a credit is
    /// income, and rises in the green lane from this foot), so with a credit it ends BELOW
    /// net income — INTC FY2025 lands at −3.745B against a −0.267B loss — and in a profit
    /// year it can still end below zero. The credit lane's foot is this same point.
    /// A loss bar's caption hangs under it; reserved in closed form:
    /// (NI − bottom)·h ≥ l·(top − bottom)  ⇔  bottom ≤ (NI·h − l·top) / (h − l).
    /// NB: in a loss year `chartTopValue` does not read this property.
    private var chartBottomValue: Double {
        let drawnCosts = data.waterfallItems.filter { !$0.isCredit }.reduce(0) { $0 + $1.value }
        let waterfallBottom = data.totalRevenue - drawnCosts
        let floor = min(data.netProfit, waterfallBottom, 0) * 1.2
        guard !data.isProfit else { return floor }
        let h = Double(chartHeight)
        // The loss bar is up to `minimumNetGapHeight` tall when it mirrors the gap, so its
        // caption hangs that much lower than the 2pt floor the allowance assumes.
        let l = Double(captionAllowance)
            + (showsNetLossGap ? Double(minimumNetGapHeight - minimumNetBarHeight) : 0)
        let needed = (data.netProfit * h - l * chartTopValue) / (h - l)
        var bottom = needed.isFinite ? min(floor, needed) : floor
        // The cost column's foot is drawn up to `maximumCostStretch` points plus
        // `longSegmentSlack` (value) below its value (the visible net-loss gap). Same form:
        // (foot − bottom)·h ≥ e·(top − bottom)  ⇔  bottom ≤ (foot·h − e·top) / (h − e).
        // Plus the credit column's amount caption, which hangs below that foot.
        let e = Double(maximumCostStretch) + (showsNetLossGap ? Double(captionAllowance) : 0)
        if e > 0 {
            let foot = waterfallBottom - longSegmentSlack
            let stretched = (foot * h - e * chartTopValue) / (h - e)
            if stretched.isFinite { bottom = min(bottom, stretched) }
        }
        return bottom
    }

    // MARK: - The visible net-loss gap (loss year with credits)

    /// True in a loss year whose green column ends at the net loss: the band above it is
    /// then the loss, drawn at least `minimumNetGapHeight` tall. That needs the backend's
    /// plug ("Interest & Other" = revenue − CoS − OpEx − tax − NI) beside a reported net
    /// income — without it the green top is unrelated to the loss (FMP with no revenue
    /// line), and the chart stays true to scale. Never in a profit year.
    private var showsNetLossGap: Bool {
        !data.isProfit && data.drawnCreditTotal > 0
            && data.otherExpense != nil && data.reportedNetIncome != nil
    }

    /// How far, in value units, the green top sits ABOVE net income when the segments sum
    /// a little over the revenue the plug was taken against (the backend's ±3% band). The
    /// stretch pays for it, so the band still equals the red bar.
    private var longSegmentSlack: Double {
        guard showsNetLossGap else { return 0 }
        let slack = data.creditStepTop - data.netProfit
        return slack.isFinite ? max(slack, 0) : 0
    }

    /// The most the gap can lengthen the cost column beyond `longSegmentSlack`, in points:
    /// the gap's floor plus every credit step's floor (each pushes the green top up into the
    /// band unless paid for).
    private var maximumCostStretch: CGFloat {
        guard showsNetLossGap else { return 0 }
        return minimumNetGapHeight + CGFloat(data.creditItems.count) * minimumCreditStepHeight
    }

    /// One credit step's height. Never thinner than the minimum, so a credit listed in the
    /// legend is always visible.
    private func creditStepHeight(_ value: Double, height: CGFloat) -> CGFloat {
        let h = CGFloat(value) * (height / chartRange)
        return h.isFinite ? max(h, minimumCreditStepHeight) : minimumCreditStepHeight
    }

    /// The net bar's height: true to scale, with a 2pt floor — or the gap's floor when it
    /// mirrors the band above the green column, so the red bar and the band match.
    private func netBarHeight(height: CGFloat) -> CGFloat {
        guard data.netProfit != 0 else { return 0 }
        let raw = CGFloat(abs(data.netProfit)) * (height / chartRange)
        let trueHeight = raw.isFinite ? raw : 0
        return max(trueHeight, showsNetLossGap ? minimumNetGapHeight : minimumNetBarHeight)
    }

    /// Points added to the cost column so the green column — at its own drawn height,
    /// rising from the cost column's foot — tops out exactly `netBarHeight` below zero.
    /// Unstretched, the green top sits `laneTopDepth` below zero (its value top, raised by
    /// any credit floor); the stretch is the difference. Negative only when the segments
    /// sum SHORT of the plug's revenue (the green top lands below net income): the column
    /// then shortens by that ≤3% instead, so the band is the red bar on both sides.
    private func costStretch(height: CGFloat) -> CGFloat {
        guard showsNetLossGap else { return 0 }
        let ppu = height / chartRange
        let trueCredits = CGFloat(data.drawnCreditTotal) * ppu
        let lane = data.creditItems.reduce(CGFloat(0)) { $0 + creditStepHeight($1.value, height: height) }
        let laneTopDepth = -CGFloat(data.creditStepTop) * ppu - (lane - trueCredits)
        let shortSlack = CGFloat(max(data.netProfit - data.creditStepTop, 0)) * ppu
        let longSlack = CGFloat(longSegmentSlack) * ppu
        let stretch = netBarHeight(height: height) - laneTopDepth
        guard stretch.isFinite, shortSlack.isFinite, longSlack.isFinite else { return 0 }
        return min(max(stretch, -shortSlack), maximumCostStretch + longSlack)
    }

    private var chartRange: Double {
        let range = chartTopValue - chartBottomValue
        return range > 0 && range.isFinite ? range : 1 // Prevent division by zero
    }

    /// True when anything is drawn below zero — the plot then carries a zero line, and
    /// every bar stands on it rather than on the frame bottom.
    private var hasNegativeRegion: Bool {
        chartBottomValue < 0
    }

    // Where is the zero line (as fraction from bottom) — derived from the bottom, not from
    // the sign of net income: a profit year can dip below zero too.
    private var zeroLinePosition: CGFloat {
        hasNegativeRegion ? CGFloat(-chartBottomValue / chartRange) : 0
    }

    // Grid values for Y-axis — aligned to NET revenue so 100% is the revenue the company
    // books (profit branch; the loss branch ladders the whole range in quarters). A gross
    // stack (INTC) rises past 100% to 133%; the eliminations step brings the waterfall
    // back down to it.
    private var gridValues: [Double] {
        // The 0–100% ladder needs its quarter steps far enough apart to read: net income
        // can now set the plot top (a gain several times revenue), which would otherwise
        // squeeze all five labels onto the zero line.
        let quarterStep = CGFloat(data.netRevenue * 0.25 / chartRange) * chartHeight
        if data.isProfit && data.netRevenue > 0 && quarterStep >= minimumLabelGap {
            let rev = data.netRevenue
            let ladder = [0, rev * 0.25, rev * 0.5, rev * 0.75, rev]
            // A profit year whose drawn waterfall dips below zero has a region under the
            // zero line: label its floor too, unless it sits so close to the "0" label that
            // the two would print on top of each other.
            let floorGap = zeroLinePosition * chartHeight
            return hasNegativeRegion && floorGap >= minimumLabelGap ? [chartBottomValue] + ladder : ladder
        }
        // No revenue, or a loss: ladder the whole range in quarters. `chartRange` never
        // collapses to 0, so the five lines (and their labels) never stack on one pixel.
        let step = chartRange / 4
        let quarters: [Double] = [
            chartBottomValue,
            chartBottomValue + step,
            chartBottomValue + step * 2,
            chartBottomValue + step * 3,
            chartTopValue
        ]
        // 2026-12-21 (RB-IOS-2): a plot that spans zero labels its break-even line. Quarters
        // of the range never land on 0, so a tick a few points off it printed its value
        // level with the unlabelled zero line and read as break-even's ("-17M" / "-32%"
        // 2.5pt under JOBY's). Zero is always a tick; a quarter line — an end included, as
        // the profit branch drops a floor label too close to its "0" — is kept only a full
        // label (`minimumLabelGap`) from every tick already kept. The quarters themselves
        // sit a quarter of the plot apart. A top AT zero is already the zero tick.
        guard chartBottomValue < 0 && chartTopValue > 0 else { return quarters }
        let pointsPerUnit: Double = Double(chartHeight) / chartRange
        let labelGap: Double = Double(minimumLabelGap)
        var kept: [Double] = [0]
        for value in quarters {
            if kept.allSatisfy({ abs($0 - value) * pointsPerUnit >= labelGap }) {
                kept.append(value)
            }
        }
        return kept.sorted()
    }

    // Percentage labels (relative to net revenue), one per grid value.
    //
    // The `totalRevenue <= 0` branch used to return the fixed 0/25/50/75/100%
    // ladder while `gridValues` took the LOSS branch, so the labels asserted
    // percentages that had nothing to do with the lines they were placed on.
    // With no revenue there is no meaningful percentage — show a dash. Every label is
    // computed from its own line (rounded), so the profit ladder still reads 0–100% and
    // the floor label under a profit year's zero line reads its real share.
    private var percentageLabels: [String] {
        guard data.netRevenue > 0 else {
            return gridValues.map { _ in "—" }
        }
        return gridValues.map { value in
            let pct = (value / data.netRevenue) * 100
            // `Int()` traps on non-finite / out-of-Int-range input. Beyond ±9,999% a dash,
            // not a clamp: a gain thousands of times revenue printed "9999%" on four lines.
            guard pct.isFinite, abs(pct) <= 9_999 else { return "—" }
            return "\(Int(pct.rounded()))%"
        }
    }

    var body: some View {
        if data.hasChartableMagnitude {
            HStack(alignment: .top, spacing: 0) {
                // Left Y-axis (absolute values)
                leftYAxis
                    .frame(width: leftAxisWidth)

                // Main chart
                chartContent
                    .frame(height: chartHeight)

                // Right Y-axis (percentages)
                rightYAxis
                    .frame(width: rightAxisWidth)
            }
            // One sentence for VoiceOver instead of ten bare axis ticks; the bars carry no
            // text of their own, so the credit lane would otherwise be silent too.
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(data.chartAccessibilityLabel)
        } else {
            noRevenuePlaceholder
        }
    }

    // Convert a data value to a Y offset (from top of chart)
    private func yPosition(for value: Double, height: CGFloat) -> CGFloat {
        CGFloat((chartTopValue - value) / chartRange) * height
    }

    // MARK: - Empty state

    /// Nothing reaches a dollar (see `RevenueBreakdownData.hasChartableMagnitude`): no axis
    /// is invented for it.
    private var noRevenuePlaceholder: some View {
        VStack(spacing: AppSpacing.sm) {
            Image(systemName: "chart.bar.xaxis")
                .font(AppTypography.heading)
                .foregroundColor(AppColors.textMuted)
            Text("No revenue reported")
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
            Text("There is no revenue, cost or profit figure to chart for this year.")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, minHeight: 120)
        .accessibilityElement(children: .combine)
    }

    // MARK: - Left Y-Axis

    private var leftYAxis: some View {
        GeometryReader { geometry in
            let height = geometry.size.height
            ForEach(Array(gridValues.enumerated()), id: \.offset) { _, value in
                Text(formatLargeNumber(value))
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .position(x: leftAxisWidth / 2, y: yPosition(for: value, height: height))
            }
        }
        .frame(width: leftAxisWidth, height: chartHeight)
        .padding(.trailing, AppSpacing.xs)
    }

    // MARK: - Right Y-Axis

    private var rightYAxis: some View {
        GeometryReader { geometry in
            let height = geometry.size.height
            // Zip instead of indexing gridValues by percentageLabels' offset —
            // they are two independently computed arrays that merely happen to
            // be the same length today, and the subscript was unchecked.
            ForEach(
                Array(zip(percentageLabels, gridValues).enumerated()),
                id: \.offset
            ) { _, pair in
                Text(pair.0)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .position(x: rightAxisWidth / 2, y: yPosition(for: pair.1, height: height))
            }
        }
        .frame(width: rightAxisWidth, height: chartHeight)
        .padding(.leading, AppSpacing.xs)
    }

    // MARK: - Chart Content

    private var chartContent: some View {
        GeometryReader { geometry in
            let width = geometry.size.width
            let height = geometry.size.height
            // One equal slot per column, each bar centred in its slot at one shared width.
            let hasCreditColumn = data.drawnCreditTotal > 0
            let columnCount: CGFloat = hasCreditColumn ? 4 : 3
            let slotWidth: CGFloat = max(width, 0) / columnCount
            let barWidth: CGFloat = min(maxBarWidth, slotWidth * barShareOfSlot)
            let netSlot: CGFloat = hasCreditColumn ? 3.5 : 2.5

            ZStack(alignment: .topLeading) {
                // Grid lines
                gridLines(height: height)

                // Zero line whenever anything is drawn below zero — profit years included
                if hasNegativeRegion {
                    zeroLine(height: height)
                }

                // Revenue stacked bar (left side) - stands on the zero line
                revenueStackedBar(height: height, barWidth: barWidth)
                    .position(x: slotWidth * 0.5, y: height / 2)

                // Cost waterfall bar - descends FROM TOP of the revenue stack
                costWaterfallBar(height: height, barWidth: barWidth)
                    .position(x: slotWidth * 1.5, y: height / 2)

                // Credit column (its own slot) - rises from the costs' foot
                if hasCreditColumn {
                    creditStepBar(height: height, barWidth: barWidth, captionMaxWidth: slotWidth)
                        .position(x: slotWidth * 2.5, y: height / 2)
                }

                // Net profit/loss bar (last slot)
                netProfitBar(height: height, barWidth: barWidth, captionMaxWidth: slotWidth)
                    .position(x: slotWidth * netSlot, y: height / 2)
            }
        }
        // Backstop only: the bounds above already contain every bar and caption. If they
        // ever stop doing so, a bar is cut at the plot edge instead of painting over the
        // header and the legend (the AVGO TestFlight overflow, in this chart's shape).
        .clipped()
    }

    // MARK: - Grid Lines

    private func gridLines(height: CGFloat) -> some View {
        ZStack(alignment: .topLeading) {
            ForEach(Array(gridValues.enumerated()), id: \.offset) { _, value in
                Rectangle()
                    .fill(AppColors.cardBackgroundLight.opacity(0.5))
                    .frame(height: 0.5)
                    .offset(y: yPosition(for: value, height: height))
            }
        }
        .frame(height: height)
    }

    // MARK: - Zero Line (whenever anything is drawn below zero)

    private func zeroLine(height: CGFloat) -> some View {
        let zeroY = height * (1 - zeroLinePosition)

        return Rectangle()
            .fill(AppColors.textMuted.opacity(0.8))
            .frame(height: 1)
            .offset(y: zeroY)
    }

    // MARK: - Revenue Stacked Bar

    private func revenueStackedBar(height: CGFloat, barWidth: CGFloat) -> some View {
        let revenueBarHeight = CGFloat(data.totalRevenue / chartRange) * height
        // The stack's top, measured from the plot top. Its bottom is then the zero line
        // wherever that sits — an offset, not a spacer, so nothing in the column can push
        // it (the old spacer only lifted the stack in a LOSS year).
        let rawTopY = yPosition(for: data.totalRevenue, height: height)
        let topY = rawTopY.isFinite ? rawTopY : height

        // Calculate segment heights proportionally within the revenue bar.
        // Guard the divisor: the backend emits a single value=0 "Total Revenue" row
        // when a ticker has no segmentation, so totalRevenue can be 0 — source.value /
        // 0 is NaN/Inf, which yields a non-finite .frame(height:) ("Invalid frame
        // dimension"). Degrade to a finite, non-negative height (matches the other
        // guarded divisors in this view: chartTopValue, chartRange, percentageLabels).
        let segments: [(color: Color, height: CGFloat)] = data.revenueSources.map { source in
            let fraction = data.totalRevenue > 0 ? source.value / data.totalRevenue : 0
            let h = CGFloat(fraction) * revenueBarHeight
            return (source.color, h.isFinite ? max(0, h) : 0)
        }

        return ZStack(alignment: .top) {
            VStack(spacing: 0) {
                ForEach(0..<segments.count, id: \.self) { index in
                    Rectangle()
                        .fill(segments[index].color)
                        .frame(width: barWidth, height: segments[index].height)
                        .overlay(alignment: .top) {
                            // 2026-12-21 (RB-IOS-5): every slice but the top one shares an
                            // edge with the slice above it, as in `creditStepBar`. "Other"
                            // and "Unallocated" are two greys ~1.3:1 apart in dark, so with
                            // no hairline their two legend rows drew one block. At most half
                            // the slice, so a sliver keeps its own colour.
                            if index > 0 {
                                Rectangle()
                                    .fill(AppColors.cardBackground)
                                    .frame(height: min(CGFloat(1), segments[index].height / 2))
                            }
                        }
                }
            }
            .clipShape(
                UnevenRoundedRectangle(
                    topLeadingRadius: 6,
                    bottomLeadingRadius: 0,
                    bottomTrailingRadius: 0,
                    topTrailingRadius: 6
                )
            )
            .offset(y: topY)
        }
        .frame(width: barWidth, height: height, alignment: .top)
    }

    // MARK: - Cost Waterfall Bar (descends from top)

    private func costWaterfallBar(height: CGFloat, barWidth: CGFloat) -> some View {
        let pixelsPerUnit = height / chartRange

        // Calculate heights
        // A cost can legitimately be NEGATIVE (FMP reports a negative
        // incomeTaxExpense as a tax benefit). A negative or non-finite
        // `.frame(height:)` is rejected by SwiftUI, so clamp to 0 here the same
        // way the revenue segments already do.
        func barHeight(_ value: Double) -> CGFloat {
            let h = CGFloat(value) * pixelsPerUnit
            return h.isFinite ? max(h, 0) : 0
        }

        // Driven by `data.costItems` rather than three hardcoded lines, so the bar and the
        // legend cannot disagree about what the segments ARE. Two consequences:
        //   • "Interest & Other" appears once the backend sends the composition;
        //   • a CREDIT is not stacked in this column — it is income, not a cost. It is drawn
        //     in the green column after it (`creditStepBar`), rising from this column's foot.
        //     Before that column existed a credit was drawn NOWHERE while the legend listed
        //     it in green (INTC FY2025's 3.5B of other income).
        // `waterfallItems`, not `costItems`: a gross stack gets the eliminations bridge as
        // its first step, so the waterfall starts at the segment total and the costs are
        // measured from reported revenue — the level the 100% grid line marks.
        let costSegments = data.waterfallItems.filter { !$0.isCredit }
        // The visible net-loss gap (`costStretch`) lengthens this column by a few points,
        // spread evenly over every segment so no single cost looks bigger than it is.
        let drawnHeight = costSegments.reduce(CGFloat(0)) { $0 + barHeight($1.value) }
        let stretch = costStretch(height: height)
        let stretchScale: CGFloat = drawnHeight > 0 ? max(drawnHeight + stretch, 0) / drawnHeight : 1

        // Top of cost bar aligns with top of revenue bar
        let rawRevenueTopY = CGFloat(chartTopValue - data.totalRevenue) * pixelsPerUnit
        let revenueTopY = rawRevenueTopY.isFinite ? max(rawRevenueTopY, 0) : 0

        // Placed by OFFSET inside a top-aligned frame: an over-full spacer stack used to be
        // centred by its frame, which slid this column's top off the revenue top it is
        // meant to line up with. The bounds guarantee it ends inside the plot.
        return ZStack(alignment: .top) {
            VStack(spacing: 0) {
                ForEach(costSegments) { item in
                    Rectangle()
                        .fill(item.chartColor)
                        .frame(width: barWidth, height: barHeight(item.value) * stretchScale)
                }
            }
            .clipShape(
                UnevenRoundedRectangle(
                    topLeadingRadius: 6,
                    bottomLeadingRadius: data.isProfit ? 0 : 6,
                    bottomTrailingRadius: data.isProfit ? 0 : 6,
                    topTrailingRadius: 6
                )
            )
            .offset(y: revenueTopY)
        }
        .frame(width: barWidth, height: height, alignment: .top)
    }

    // MARK: - Credit Column (rises from the cost column's foot)

    /// The year's credits — other income, a tax benefit, other operating income — as one
    /// green column of its own, between the costs and the net bar, at the same width as
    /// every other column. It starts where the cost column ends and
    /// rises by the credits, stacked bottom-up in waterfall order with a hairline between
    /// them; with the backend's plug its top is exactly net income, level with the net bar.
    /// In a loss year the band above it is the loss, kept at least `minimumNetGapHeight`
    /// tall (`costStretch` lowers the foot), so its top sits level with the loss bar's end.
    private func creditStepBar(height: CGFloat, barWidth: CGFloat, captionMaxWidth: CGFloat) -> some View {
        let pixelsPerUnit = height / chartRange

        // A credit step is never thinner than the minimum (`creditStepHeight`). In a profit
        // year the lane then ends up to that much above `creditStepTop`; with the visible
        // net-loss gap the cost column pays for it, so the band above stays the loss.
        func stepHeight(_ value: Double) -> CGFloat {
            creditStepHeight(value, height: height)
        }

        // The VStack draws top-down, so reversing puts the FIRST credit at the foot.
        let steps = Array(data.creditItems.reversed())
        let laneHeight = steps.reduce(CGFloat(0)) { $0 + stepHeight($1.value) }
        // The cost lane's foot: its top (the same expression `costWaterfallBar` uses) plus
        // its drawn height, so the two lanes start from one point.
        let rawCostTopY = CGFloat(chartTopValue - data.totalRevenue) * pixelsPerUnit
        let costTopY = rawCostTopY.isFinite ? max(rawCostTopY, 0) : 0
        let rawFootY = costTopY + CGFloat(data.drawnWaterfallTotal) * pixelsPerUnit
            + costStretch(height: height)
        let footY = rawFootY.isFinite ? rawFootY : height

        return ZStack(alignment: .top) {
            VStack(spacing: 0) {
                ForEach(Array(steps.enumerated()), id: \.element.id) { index, item in
                    Rectangle()
                        .fill(item.chartColor)
                        .frame(width: barWidth, height: stepHeight(item.value))
                        .overlay(alignment: .top) {
                            // Every step but the top one shares an edge with the step
                            // above it; one green would read as a single credit.
                            if index > 0 {
                                Rectangle()
                                    .fill(AppColors.cardBackground)
                                    .frame(height: 1)
                            }
                        }
                }
            }
            // Rounded at the FREE end only. In a profit year the lane's top meets the Net
            // Profit bar's rounded top; in a loss year it hangs below zero, its top sits on
            // the net line (square) and its foot level with the cost column's rounded foot.
            .clipShape(
                UnevenRoundedRectangle(
                    topLeadingRadius: data.isProfit ? 4 : 0,
                    bottomLeadingRadius: data.isProfit ? 0 : 4,
                    bottomTrailingRadius: data.isProfit ? 0 : 4,
                    topTrailingRadius: data.isProfit ? 4 : 0
                )
            )
            .offset(y: footY - laneHeight)

            // Beside the visible net-loss gap the shapes are not to scale (the band and the
            // red bar are floored at 4pt), so the true amounts are printed under both (owner
            // 2026-12-07, "Yes, build option 1"). Placed by OFFSET, its top 2pt below the
            // column's foot: an alignment-guide overlay on this clipped stack drew the
            // caption ON the column (seen on the simulator).
            if showsNetLossGap {
                Text(data.formattedCreditTotal)
                    .font(AppTypography.captionSmall)
                    .foregroundColor(AppColors.textMuted)
                    .lineLimit(1)
                    .minimumScaleFactor(0.7)
                    .frame(width: max(captionMaxWidth, 0))
                    .fixedSize(horizontal: false, vertical: true)
                    .offset(y: footY + 2)
            }
        }
        .frame(width: barWidth, height: height, alignment: .top)
    }

    // MARK: - Net Profit/Loss Bar

    /// `captionMaxWidth`: the net bar's slot. The bar is centred in the LAST slot, so a
    /// caption no wider than the slot stays inside the plot (`.clipped()` would cut it) and
    /// clear of the column before it. "-Net Loss" is ~46pt and fits every phone; at the 1.4×
    /// text cap (~64pt) in the 4-column layout it shrinks a little — and only then.
    private func netProfitBar(height: CGFloat, barWidth: CGFloat, captionMaxWidth: CGFloat) -> some View {
        // True to scale with a 2pt floor; beside a visible net-loss gap, the gap's height,
        // so the red bar and the band above the green column read as one amount.
        let netProfitHeight = netBarHeight(height: height)
        // Both bars stand on the ZERO LINE (the frame bottom only when nothing dips below
        // zero). A profit bar used to stand on the frame bottom even when the waterfall had
        // pushed the zero line up.
        let zeroY = height * (1 - zeroLinePosition)

        if data.isProfit {
            // Profit bar - grows UP from the zero line; caption overlaid above it
            return AnyView(
                ZStack(alignment: .top) {
                    // A chart fill takes the 3:1 graphic token, never a text token — the
                    // same family as the credit lane it sits level with.
                    Rectangle()
                        .fill(AppColors.gainGraphic)
                        .frame(width: barWidth, height: netProfitHeight)
                        .clipShape(
                            UnevenRoundedRectangle(
                                topLeadingRadius: 6,
                                bottomLeadingRadius: 0,
                                bottomTrailingRadius: 0,
                                topTrailingRadius: 6
                            )
                        )
                        .overlay(alignment: .top) {
                            // Bottom of the caption 2pt above the bar's top. An overlay
                            // never sizes the column, so it cannot shift the bar.
                            Text("Net Profit")
                                .font(AppTypography.captionSmall)
                                .foregroundColor(AppColors.textMuted)
                                .lineLimit(1)
                                .minimumScaleFactor(0.7)
                                .frame(width: max(captionMaxWidth, 0))
                                .fixedSize(horizontal: false, vertical: true)
                                .alignmentGuide(.top) { $0[.bottom] + 2 }
                        }
                        .offset(y: zeroY - netProfitHeight)
                }
                .frame(width: barWidth, height: height, alignment: .top)
            )
        } else {
            // Loss bar - hangs DOWN from the zero line; caption overlaid below it
            return AnyView(
                ZStack(alignment: .top) {
                    Rectangle()
                        .fill(AppColors.lossGraphic)
                        .frame(width: barWidth, height: netProfitHeight)
                        .clipShape(
                            UnevenRoundedRectangle(
                                topLeadingRadius: 0,
                                bottomLeadingRadius: 6,
                                bottomTrailingRadius: 6,
                                topTrailingRadius: 0
                            )
                        )
                        .overlay(alignment: .bottom) {
                            // Top of the caption 2pt below the bar's bottom.
                            Text(showsNetLossGap ? data.formattedNetProfit : "-Net Loss")
                                .font(AppTypography.captionSmall)
                                .foregroundColor(AppColors.textMuted)
                                .lineLimit(1)
                                .minimumScaleFactor(0.7)
                                .frame(width: max(captionMaxWidth, 0))
                                .fixedSize(horizontal: false, vertical: true)
                                .alignmentGuide(.bottom) { $0[.top] - 2 }
                        }
                        .offset(y: zeroY)
                }
                .frame(width: barWidth, height: height, alignment: .top)
            )
        }
    }

    // MARK: - Helper Functions

    private func formatLargeNumber(_ number: Double) -> String {
        // Shared formatter. This copy used `%.0f` in EVERY tier, and the y-axis ticks are
        // spaced at 0.25·max — so a $2B maximum rendered `0, 0B, 1B, 2B, 2B`, i.e. two
        // pairs of duplicate labels on a chart that looked simply broken.
        CompactNumberFormat.string(number)
    }
}

#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        ScrollView {
            VStack(spacing: AppSpacing.xxl) {
                Text("Profitable Company (Apple)")
                    .foregroundColor(AppColors.textOnAccent)
                    .font(AppTypography.headingSmall)

                RevenueBreakdownChartView(data: RevenueBreakdownData.sampleApple)
                    .padding()
                    .background(AppColors.cardBackground)
                    .cornerRadius(AppCornerRadius.large)

                Divider()
                    .overlay(AppColors.textMuted)

                Text("Loss-Making Company (Rivian)")
                    .foregroundColor(AppColors.textOnAccent)
                    .font(AppTypography.headingSmall)

                RevenueBreakdownChartView(data: RevenueBreakdownData.sampleLossCompany)
                    .padding()
                    .background(AppColors.cardBackground)
                    .cornerRadius(AppCornerRadius.large)

                // Outlier shapes: every bar and caption must stay inside its frame.
                Text("Operating loss, net profit (sample)")
                    .foregroundColor(AppColors.textOnAccent)
                    .font(AppTypography.headingSmall)

                RevenueBreakdownChartView(data: RevenueBreakdownData.sampleOperatingLossTurnedProfit)
                    .padding()
                    .background(AppColors.cardBackground)
                    .cornerRadius(AppCornerRadius.large)

                Text("Net income above revenue (sample)")
                    .foregroundColor(AppColors.textOnAccent)
                    .font(AppTypography.headingSmall)

                RevenueBreakdownChartView(data: RevenueBreakdownData.sampleGainAboveRevenue)
                    .padding()
                    .background(AppColors.cardBackground)
                    .cornerRadius(AppCornerRadius.large)

                Text("Small net loss (sample)")
                    .foregroundColor(AppColors.textOnAccent)
                    .font(AppTypography.headingSmall)

                RevenueBreakdownChartView(data: RevenueBreakdownData.sampleSmallLoss)
                    .padding()
                    .background(AppColors.cardBackground)
                    .cornerRadius(AppCornerRadius.large)

                // Credit lane: it starts at the cost column's foot and ends level with the
                // net bar.
                Text("Gross stack, loss rescued by other income (sample)")
                    .foregroundColor(AppColors.textOnAccent)
                    .font(AppTypography.headingSmall)

                RevenueBreakdownChartView(data: RevenueBreakdownData.sampleGrossLossWithCredit)
                    .padding()
                    .background(AppColors.cardBackground)
                    .cornerRadius(AppCornerRadius.large)

                Text("Two credits, stacked (sample)")
                    .foregroundColor(AppColors.textOnAccent)
                    .font(AppTypography.headingSmall)

                RevenueBreakdownChartView(data: RevenueBreakdownData.sampleMultipleCredits)
                    .padding()
                    .background(AppColors.cardBackground)
                    .cornerRadius(AppCornerRadius.large)

                Text("No revenue reported (sample)")
                    .foregroundColor(AppColors.textOnAccent)
                    .font(AppTypography.headingSmall)

                RevenueBreakdownChartView(data: RevenueBreakdownData.sampleNoRevenue)
                    .padding()
                    .background(AppColors.cardBackground)
                    .cornerRadius(AppCornerRadius.large)
            }
            .padding()
        }
    }
}
