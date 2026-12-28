//
//  ChartXAxisLabels.swift
//  ios
//
//  Adaptive x-axis date labels for the chart. Each label sits AT its bar's x (the same
//  `ChartFrame` mapping the canvas uses), and its format follows the span actually in view
//  — after panning a 3M chart back three years, "Jan 15" would no longer say which January.
//  Every label is in market time, New York's clock and calendar (`ChartDateFormatters`).
//

import SwiftUI

struct ChartXAxisLabels: View {
    let series: ChartSeries
    let frame: ChartFrame
    let selectedRange: ChartTimeRange
    var useIntradayTimeMapping: Bool = false
    /// The session the labels describe. Must match the one the price line above
    /// is drawn against — a 24/7 asset captioned 9:30 AM – 4:00 PM would put the
    /// wrong clock under the right chart.
    var sessionWindow: TradingDayHelper.SessionWindow = .regular
    /// The bars' size (the series as BUILT). A weekly or monthly bar is dated by its bucket's
    /// LAST trading day (`chart_helper._aggregate_prices`), which decides whether bar 0 opens
    /// a period. Nil reads as daily.
    var barInterval: ChartInterval? = nil

    var body: some View {
        if useIntradayTimeMapping {
            sessionLabels
        } else {
            GeometryReader { geometry in
                let labels = barLabels(width: geometry.size.width)
                ZStack(alignment: .topLeading) {
                    axisAnchor(width: geometry.size.width)
                    ForEach(labels, id: \.index) { label in
                        Text(label.text)
                            .font(.system(size: 10, weight: .regular))
                            .foregroundColor(AppColors.textMuted)
                            .fixedSize()
                            .alignmentGuide(.leading) { d in
                                // Centre on the bar, clamped inside the axis.
                                -min(max(label.x - d.width / 2, 0), max(geometry.size.width - d.width, 0))
                            }
                    }
                }
                .frame(width: geometry.size.width, alignment: .topLeading)
            }
            .frame(height: 14)
        }
    }

    /// A clear line as wide as the axis, FIRST in each label stack: it makes the stack's leading
    /// edge the AXIS' leading edge, which is what every label's `alignmentGuide` counts from.
    ///
    /// Without it the stack starts at its first label, and the frame around it then puts that
    /// label at the left edge, so the whole row slid left by the first label's own offset: the
    /// dates stood 6 bars off on 3M, 11 on 6M and about 6 YEARS on SPY's ALL (2026-12-27; in the
    /// app since 2026-10-21). 1D was right only because its first label belongs at the edge.
    private func axisAnchor(width: CGFloat) -> some View {
        Color.clear.frame(width: width, height: 0)
    }

    // MARK: 1D — session times, each at its own place on the axis

    private var sessionLabels: some View {
        let refDate = frame.visibleRange.first.flatMap { ChartDateFormatters.parseDate(series.dates[$0]) }
        let labels = TradingDayHelper.sessionTimeLabels(
            count: selectedRange.xAxisLabelCount,
            referenceDate: refDate,
            // Same window the line above is drawn against, or the axis
            // captions a 24/7 asset's day as 9:30 AM - 4:00 PM.
            window: sessionWindow
        )
        // New York times on every phone, so the axis names its zone once, on the last label
        // ("4:00 PM ET"): bare, a Denver reader took 9:30 AM for their own clock.
        var shown = labels
        if let last = shown.last { shown[shown.count - 1] = last + " ET" }
        return GeometryReader { geometry in
            ZStack(alignment: .topLeading) {
                axisAnchor(width: geometry.size.width)
                ForEach(Array(shown.enumerated()), id: \.offset) { index, label in
                    // The times are evenly spaced across the window, as `timeFractions` places
                    // the bars, so each label is centred at its own fraction of the axis (the
                    // first and last clamp inside it). An HStack of Spacers spread them by text
                    // width instead, and the longer "4:00 PM ET" pulled "1:50 PM" about 20
                    // minutes early.
                    let fraction: CGFloat = shown.count > 1 ? CGFloat(index) / CGFloat(shown.count - 1) : 0
                    Text(label)
                        .font(.system(size: 10, weight: .regular))
                        .foregroundColor(AppColors.textMuted)
                        .fixedSize()
                        .alignmentGuide(.leading) { d in
                            -min(max(geometry.size.width * fraction - d.width / 2, 0), max(geometry.size.width - d.width, 0))
                        }
                }
            }
            .frame(width: geometry.size.width, alignment: .topLeading)
        }
        .frame(height: 14)
    }

    // MARK: Bar-positioned labels

    private struct Label {
        let index: Int
        let x: CGFloat
        let text: String
    }

    private func barLabels(width: CGFloat) -> [Label] {
        let range = frame.visibleRange
        guard range.count > 1, range.upperBound <= series.count, width > 0 else { return [] }
        let count = max(2, selectedRange.xAxisLabelCount)
        let format = Self.format(
            first: series.dates[max(range.lowerBound, 0)],
            last: series.dates[range.upperBound - 1]
        )
        // A year or month-year label names a PERIOD, so it sits where that period starts.
        // Snapped to fixed screen fractions, CRM's ALL axis read "2007 2012 2018 2024" —
        // even on screen, 5-6-6 years apart, "2012" drawn at Dec 2012 — and a 44-month
        // window lost its last year to the duplicate filter (2026-12-21 deep check, VIEW-1).
        if format === ChartDateFormatters.year || format === ChartDateFormatters.monthYear {
            let years: Bool = format === ChartDateFormatters.year
            let boundaries = boundaryLabels(range: range, count: count, width: width,
                                            years: years, format: format)
            // The layout follows the ZOOM, as the step does: chosen from how many boundaries
            // happened to be in view, a 1-2 month window flipped between the two layouts at
            // every month start it was panned across (review round 3, FP-VIEWS-FEED-1).
            let wantsBoundaries: Bool = boundaryLayoutFromZoom(years: years, budget: count + 1)
                ?? (boundaries.count >= 2)
            if wantsBoundaries, !boundaries.isEmpty { return boundaries }
        }

        var out: [Label] = []
        var lastText: String?
        // Evenly spaced in SCREEN space, inset half a label from each edge; each snaps to
        // the bar under it.
        for k in 0..<count {
            let x = width * (CGFloat(k) + 0.5) / CGFloat(count)
            guard let i = frame.index(atX: x, width: width), i < series.count else { continue }
            guard let date = ChartDateFormatters.parseDate(series.dates[i]) else { continue }
            let text = format.string(from: date)
            if text == lastText || out.contains(where: { $0.index == i }) { continue }
            lastText = text
            out.append(Label(index: i, x: frame.x(i, width: width), text: text))
        }
        // A clock axis names its zone once, on the last label ("Mon 3 PM ET"), as the 1D axis
        // does. A date-only axis has no zone to name.
        if format === ChartDateFormatters.timeOnly || format === ChartDateFormatters.weekdayTime,
           let last = out.last {
            out[out.count - 1] = Label(index: last.index, x: last.x, text: last.text + " ET")
        }
        return out
    }

    /// Year steps and month steps, smallest first: the axis takes the smallest one whose
    /// boundaries in view fit the label budget.
    static let yearSteps = [1, 2, 5, 10, 25, 50]
    static let monthSteps = [1, 2, 3, 6, 12]
    /// Closer than this, the later of two boundary labels is dropped (a 10 pt "Mar '25" is
    /// ~40 pt wide; centred labels this far apart never touch).
    static let minBoundarySpacing: CGFloat = 44

    /// Labels at calendar boundaries: the first bar of each year (or month) that is a multiple
    /// of the chosen step, inside the visible bars. Empty when the window holds fewer than two
    /// boundaries — the caller then keeps the screen-fraction labels.
    private func boundaryLabels(range: Range<Int>, count: Int, width: CGFloat, years: Bool,
                                format: DateFormatter) -> [Label] {
        let first = series.dates[range.lowerBound], last = series.dates[range.upperBound - 1]
        guard let y0 = Int(first.prefix(4)), let y1 = Int(last.prefix(4)),
              let m0 = Int(first.dropFirst(5).prefix(2)), let m1 = Int(last.dropFirst(5).prefix(2)),
              y1 >= y0 else { return [] }
        // Periods in view, as (year, month) — month 1 for a year axis.
        var periods: [(year: Int, month: Int)] = []
        if years {
            for y in y0...y1 { periods.append((y, 1)) }
        } else {
            var (y, m) = (y0, m0)
            while (y, m) <= (y1, m1) {
                periods.append((y, m))
                (y, m) = m == 12 ? (y + 1, 1) : (y, m + 1)
            }
        }
        // The boundary bar of a period: the first bar dated in it, kept only when it is in view.
        func boundary(_ p: (year: Int, month: Int)) -> Int? {
            let key = String(format: "%04d-%02d-01", p.year, p.month)
            let i = series.lowerBound(key)
            guard range.contains(i), series.dates[i].hasPrefix(String(key.prefix(years ? 4 : 7))) else {
                return nil
            }
            // Bar 0 has no earlier bar to prove the period starts there: a listing that began
            // in July 2004 must not print "2004" at July. Only a bar that starts in the
            // period's first week (of January, on a year axis) counts — judged where its
            // BUCKET starts: a weekly bar is dated by its Friday (its Monday is ≤ 4 days
            // earlier), a monthly bar by its month's last session (the whole month).
            if i == 0 {
                let month = Int(series.dates[0].dropFirst(5).prefix(2)) ?? 0
                let day = Int(series.dates[0].dropFirst(8).prefix(2)) ?? 99
                let startsInFirstWeek: Bool
                switch barInterval {
                case .monthly?: startsInFirstWeek = true
                case .weekly?: startsInFirstWeek = day - 4 <= 7
                default: startsInFirstWeek = day <= 7
                }
                guard startsInFirstWeek, !years || month == 1 else { return nil }
            }
            return i
        }
        // The step comes from the zoom when the dates can say (fixed during a pan); else the
        // smallest step whose boundaries in view fit the budget.
        let steps: [Int] = boundaryStep(years: years, budget: count + 1).map { [$0] }
            ?? (years ? Self.yearSteps : Self.monthSteps)
        for step in steps {
            let picked = periods.filter { years ? $0.year % step == 0 : ($0.month - 1) % step == 0 }
                .compactMap(boundary)
            guard steps.count == 1 || picked.count <= count + 1 else { continue }
            var out: [Label] = []
            for i in picked {
                guard let date = ChartDateFormatters.parseDate(series.dates[i]) else { continue }
                let x = frame.x(i, width: width)
                if let previous = out.last, x - previous.x < Self.minBoundarySpacing { continue }
                out.append(Label(index: i, x: x, text: format.string(from: date)))
            }
            return out
        }
        return []
    }

    /// The boundary step from the ZOOM: the window's width in bars times the series' average
    /// calendar days per bar — both fixed while the user pans. Counting the boundaries in view
    /// instead flipped the step (1↔2 years, 3↔6 months) whenever one crossed an edge, so half
    /// the labels blinked in and out frame to frame (fix-pass review of VIEW-1). Nil when the
    /// dates cannot say.
    private func boundaryStep(years: Bool, budget: Int) -> Int? {
        guard let periods = zoomPeriods(years: years) else { return nil }
        let steps: [Int] = years ? Self.yearSteps : Self.monthSteps
        return steps.first { periods / Double($0) <= Double(budget) } ?? steps.last
    }

    /// Whether the window is wide enough for boundary labels: a little over two steps of
    /// periods, so (bar 0 aside) two or more boundaries are always in view. At exactly two, a
    /// 42-bar daily window (59 days of dates) panned to start just after a month start held
    /// ONE, and the axis showed a single label (review round 4, R3-IOS-2). Narrower, the
    /// screen-fraction labels. Nil when the dates cannot say.
    private func boundaryLayoutFromZoom(years: Bool, budget: Int) -> Bool? {
        guard let periods = zoomPeriods(years: years),
              let step = boundaryStep(years: years, budget: budget) else { return nil }
        return periods / Double(step) >= 2.1
    }

    /// The years (or months) the window's dates span at this zoom: its width in bars, less
    /// one, times the series' average calendar days per bar. Nil when the dates cannot say.
    private func zoomPeriods(years: Bool) -> Double? {
        guard series.count > 1,
              let a = ChartDateFormatters.parseDate(series.dates[0]),
              let b = ChartDateFormatters.parseDate(series.dates[series.count - 1]) else { return nil }
        let daysPerBar: Double = b.timeIntervalSince(a) / 86_400 / Double(series.count - 1)
        let barsInWindow: Double = min(frame.slotCount, Double(series.count))
        guard daysPerBar.isFinite, daysPerBar > 0, barsInWindow.isFinite, barsInWindow > 0 else {
            return nil
        }
        // N bars in view span N − 1 bars of dates.
        return max(barsInWindow - 1, 0) * daysPerBar / (years ? 365.2425 : 30.436875)
    }

    /// The label format for the dates actually in view. "This year" and "this week" are judged
    /// in market time, the zone every label prints in (`ChartDateFormatters`).
    private static func format(first: String, last: String) -> DateFormatter {
        guard let a = ChartDateFormatters.parseDate(first),
              let b = ChartDateFormatters.parseDate(last) else { return ChartDateFormatters.dayMonth }
        let days = b.timeIntervalSince(a) / 86_400
        let calendar = ChartDateFormatters.marketCalendar
        let sameYearAsNow = calendar.component(.year, from: a) == calendar.component(.year, from: Date())
            && calendar.component(.year, from: b) == calendar.component(.year, from: Date())
        switch days {
        case ..<1.5:
            return ChartDateFormatters.isIntraday(first) ? ChartDateFormatters.timeOnly : ChartDateFormatters.dayMonth
        case ..<12:
            // A week of intraday bars: "Mon 10 AM" is unambiguous only when EVERY bar is in the
            // current week. Judged on the last bar alone, a 1W window reaching into last week
            // printed two "Mon"s for two different Mondays (2026-12-21 deep check, VIEW-2).
            let now = Date()
            if ChartDateFormatters.isIntraday(first),
               calendar.isDate(a, equalTo: now, toGranularity: .weekOfYear),
               calendar.isDate(b, equalTo: now, toGranularity: .weekOfYear) {
                return ChartDateFormatters.weekdayTime
            }
            return ChartDateFormatters.dayMonth
        case ..<300:
            return sameYearAsNow ? ChartDateFormatters.dayMonth : ChartDateFormatters.monthYear
        case ..<(365 * 3.5):
            return ChartDateFormatters.monthYear
        default:
            return ChartDateFormatters.year
        }
    }
}
