//
//  ChartDomain.swift
//  ios
//
//  Shared, degenerate-proof Y-domain math for the financial charts.
//
//  Every chart on the Financials tab used to build its own `min...max` domain
//  inline, and each got the same edge cases wrong in a slightly different way:
//
//   * An EMPTY series fell back to invented bounds (`?? 1`, `?? 50`) and drew a
//     fabricated axis — "1.1 / 0.8 / 0.4 / 0" — with no data behind it.
//   * A series that is legitimately ALL ZERO (a company that pays no dividend
//     and buys back no stock — very common) produced `max == min == 0`, which
//     yields `.chartYScale(domain: 0...0)`, duplicate grid values under
//     `ForEach(id: \.self)`, and a `range / 5` step of 0. `stride(by: 0)` is a
//     hard precondition failure — a crash, not a glitch.
//   * A series that is entirely NEGATIVE inverted the domain, because the
//     "add headroom" step multiplied: `-5 * 1.1 == -5.5`, which is BELOW the
//     minimum.
//
//  `ChartDomain.make` is the single place those cases are handled. It always
//  returns `lower < upper`, both finite.
//

import Foundation

enum ChartDomain {

    /// Smallest span we will ever hand to a chart. Anything tighter renders as
    /// a single line and makes normalisation divide by ~0.
    static let minimumSpan: Double = 1.0

    /// Build a safe closed range from raw values.
    ///
    /// - Parameters:
    ///   - values: the data. Non-finite entries (NaN/Inf) are discarded.
    ///   - includeZero: pin the domain to include 0 (bar charts must; line
    ///     charts of a tight percentage band need not).
    ///   - headroomFraction: proportional padding added OUTWARD at each open
    ///     end, applied additively so sign never flips the direction.
    ///   - fallback: domain to use when there is no usable data at all.
    static func make(
        _ values: [Double],
        includeZero: Bool = true,
        headroomFraction: Double = 0.15,
        fallback: ClosedRange<Double> = 0...1
    ) -> ClosedRange<Double> {
        let finite = values.filter { $0.isFinite }
        guard var lower = finite.min(), var upper = finite.max() else {
            return fallback
        }

        if includeZero {
            lower = Swift.min(lower, 0)
            upper = Swift.max(upper, 0)
        }

        // Additive headroom: `value * 1.1` moves a NEGATIVE bound the wrong way.
        let span = upper - lower
        let pad = Swift.max(span * headroomFraction, span == 0 ? minimumSpan / 2 : 0)
        if upper > 0 || span == 0 { upper += pad }
        if lower < 0 { lower -= pad }

        // Still degenerate (all values identical, e.g. every yield is 0)?
        // Open it up symmetrically so the scale, the grid step and any
        // normalisation denominator are all non-zero.
        if upper - lower < minimumSpan {
            let mid = (upper + lower) / 2
            lower = mid - minimumSpan / 2
            upper = mid + minimumSpan / 2
            if includeZero {
                lower = Swift.min(lower, 0)
                upper = Swift.max(upper, minimumSpan)
            }
        }

        return lower...upper
    }

    /// Outlier-robust variant of `make`: values beyond Tukey's FAR-OUT fences
    /// (q1 − 3·IQR, q3 + 3·IQR) do not set the domain, so one extreme point (a
    /// −150,000% margin on a ~$1M-revenue quarter) cannot flatten every ordinary
    /// series into a sliver. Callers MUST draw values through `clamp(_:to:)` and
    /// mark the pinned ones (`isOffScale`) — the domain no longer contains them.
    ///
    /// With fewer than 4 finite values, or nothing beyond the fences, the result
    /// is exactly `make(values, …)`, so ordinary data keeps the same axis.
    static func robust(
        _ values: [Double],
        includeZero: Bool = true,
        headroomFraction: Double = 0.15,
        fallback: ClosedRange<Double> = 0...1
    ) -> ClosedRange<Double> {
        let finite = values.filter { $0.isFinite }.sorted()
        let n = finite.count
        guard n >= 4, let lo = finite.first, let hi = finite.last else {
            return make(finite, includeZero: includeZero,
                        headroomFraction: headroomFraction, fallback: fallback)
        }
        let q1 = finite[n / 4]
        // Cap q3 below the max so a single extreme value cannot become q3 itself
        // (same small-n guard as MetricHistoryChart.yDomain).
        let q3 = finite[Swift.min((n * 3) / 4, n - 2)]
        let iqr = Swift.max(q3 - q1, abs(q3) * 0.1, minimumSpan)
        let fencedLo = Swift.max(lo, q1 - 3 * iqr)
        let fencedHi = Swift.min(hi, q3 + 3 * iqr)
        return make([fencedLo, fencedHi], includeZero: includeZero,
                    headroomFraction: headroomFraction, fallback: fallback)
    }

    /// Pin `value` into `domain` (non-finite → the domain's lower bound is NOT
    /// returned; callers skip non-finite values before drawing).
    static func clamp(_ value: Double, to domain: ClosedRange<Double>) -> Double {
        Swift.min(Swift.max(value, domain.lowerBound), domain.upperBound)
    }

    /// True when `value` lies outside `domain` and is therefore drawn pinned to
    /// an edge — the cue to draw an off-scale marker beside it.
    static func isOffScale(_ value: Double, in domain: ClosedRange<Double>) -> Bool {
        value.isFinite && (value < domain.lowerBound || value > domain.upperBound)
    }

    /// `count` evenly spaced interior grid values for a domain.
    ///
    /// Returns `[]` rather than crashing when the domain is degenerate — the
    /// old inline version did `stride(from:to:by: range/5)`, and a zero stride
    /// is a `_precondition` failure. Values are distinct, so they remain safe
    /// as `ForEach(id: \.self)` identities.
    static func gridValues(in domain: ClosedRange<Double>, count: Int) -> [Double] {
        guard count > 0 else { return [] }
        let span = domain.upperBound - domain.lowerBound
        guard span.isFinite, span > 0 else { return [] }
        let step = span / Double(count + 1)
        guard step > 0 else { return [] }
        return (1...count).map { domain.lowerBound + step * Double($0) }
    }

    /// ONE tick list for a chart's gridlines AND its y-axis labels, top → bottom — the rule
    /// `GrowthChartView.yTicks` set, for charts whose label prints at a fixed step.
    ///
    /// Two formulas (gridlines at thirds of each side of zero, labels at thirds of the whole
    /// span) put labels beside gridlines they did not name, and a rounding label on an exact
    /// third repeated itself: Debt/Equity 0.5 read "1x 0x 0x 0x" (2026-12-20). Every candidate
    /// is snapped to the value its label will PRINT before the spacing check, so a label is
    /// exact, sits on its own line and never repeats. The domain ends snap toward zero, so
    /// nothing leaves the plot.
    ///
    /// - Parameter step: the precision the label prints at for a given magnitude.
    static func snappedTicks(
        in domain: ClosedRange<Double>,
        plotHeight: Double,
        minGap: Double = 24,
        step: (Double) -> Double
    ) -> [Double] {
        let lo: Double = domain.lowerBound
        let hi: Double = domain.upperBound
        let span: Double = hi - lo
        guard span.isFinite, span > 0, plotHeight > 0 else { return [] }

        func snap(_ value: Double, _ rule: FloatingPointRoundingRule) -> Double {
            let size: Double = step(abs(value))
            guard size.isFinite, size > 0 else { return value }
            // The nudge keeps 0.3 / 0.1 (2.9999…96) from falling a whole step short.
            let units: Double = value / size * (1 + 1e-12)
            return units.rounded(rule) * size
        }

        var candidates: [Double] = []
        if hi > 0 { candidates.append(Swift.min(snap(hi, .towardZero), hi)) }
        if lo < 0 { candidates.append(Swift.max(snap(lo, .towardZero), lo)) }
        if hi > 0 {
            candidates.append(snap(2 * hi / 3, .toNearestOrAwayFromZero))
            candidates.append(snap(hi / 3, .toNearestOrAwayFromZero))
        }
        if lo < 0 {
            candidates.append(snap(lo / 3, .toNearestOrAwayFromZero))
            candidates.append(snap(2 * lo / 3, .toNearestOrAwayFromZero))
        }

        var ticks: [Double] = domain.contains(0) ? [0] : []
        for candidate in candidates where candidate.isFinite && domain.contains(candidate) {
            let clearsAll: Bool = ticks.allSatisfy { kept in
                abs(kept - candidate) / span * plotHeight >= minGap
            }
            if clearsAll { ticks.append(candidate) }
        }
        return ticks.sorted(by: >)
    }

    /// Decimals an axis needs for thirds of `domain` to print as different numbers.
    static func tickDecimals(for domain: ClosedRange<Double>) -> Int {
        let span: Double = domain.upperBound - domain.lowerBound
        if span < 1 { return 2 }
        return span < 6 ? 1 : 0
    }

    /// 2026-12-21 (PP-IOS-2): `value` moved onto the number its label PRINTS — a multiple of
    /// `step(|value|)` — for a chart that keeps its own tick positions (Profit Power's fifths)
    /// rather than taking `snappedTicks`' thirds. The same snap `snappedTicks` gives each
    /// candidate: `.toNearestOrAwayFromZero` for a line inside the plot, `.towardZero` for a
    /// domain end so its label never names a value beyond the plot. A non-finite value, or a
    /// step that is not a positive number, comes back unchanged; zero never comes back as -0.
    static func snappedLabelValue(
        _ value: Double,
        _ rule: FloatingPointRoundingRule,
        step: (Double) -> Double
    ) -> Double {
        guard value.isFinite else { return value }
        let size: Double = step(abs(value))
        guard size.isFinite, size > 0 else { return value }
        // The nudge `snappedTicks` applies: 0.3 / 0.1 is 2.9999…96, a whole step short.
        let scaled: Double = value / size * (1 + 1e-12)
        let snapped: Double = scaled.rounded(rule) * size
        return snapped == 0 ? 0 : snapped
    }

    /// 2026-12-21 (PP-IOS-2): `values` in their order, each kept once (-0 counts as 0) and
    /// only inside `domain` — snapping can land two ticks on one number, and a repeated value
    /// is not a valid `ForEach(id: \.self)` identity.
    static func distinctTicks(_ values: [Double], in domain: ClosedRange<Double>) -> [Double] {
        var kept: [Double] = []
        for value in values {
            guard value.isFinite, domain.contains(value), !kept.contains(value) else { continue }
            kept.append(value == 0 ? 0 : value)
        }
        return kept
    }

    /// `value` with at most `places` decimals and no trailing zeros ("12.5", "25", "-1.25"),
    /// so a tick's label is the tick itself. Never "-0".
    static func trimmedNumber(_ value: Double, places: Int) -> String {
        var text: String = String(format: "%.\(Swift.max(places, 0))f", value)
        if text.contains(".") {
            while text.hasSuffix("0") { text.removeLast() }
            if text.hasSuffix(".") { text.removeLast() }
        }
        return text == "-0" ? "0" : text
    }

    /// Normalise `value` into 0...1 within `domain`, clamped. Returns
    /// `defaultValue` for a non-finite input or a degenerate domain rather than
    /// propagating a NaN into a `.frame`/`.offset` (which SwiftUI rejects).
    static func normalize(
        _ value: Double,
        in domain: ClosedRange<Double>,
        default defaultValue: Double = 0.5
    ) -> Double {
        let span = domain.upperBound - domain.lowerBound
        guard value.isFinite, span.isFinite, span > 0 else { return defaultValue }
        return Swift.min(Swift.max((value - domain.lowerBound) / span, 0), 1)
    }

    /// Bucket index for a tap at `x` across `width` split into `count` columns.
    /// Nil when the geometry or the count makes the answer meaningless — the
    /// call sites did `Int(x / pointWidth)` BEFORE range-checking, and
    /// `Int(.infinity)` / `Int(.nan)` traps.
    static func columnIndex(atX x: CGFloat, width: CGFloat, count: Int) -> Int? {
        guard count > 0, width.isFinite, width > 0, x.isFinite, x >= 0 else { return nil }
        let columnWidth = width / CGFloat(count)
        guard columnWidth > 0 else { return nil }
        let raw = (x / columnWidth).rounded(.down)
        guard raw.isFinite, raw >= 0, raw < CGFloat(count) else { return nil }
        return Int(raw)
    }
}
