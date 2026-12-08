//
//  EarningsResultsGrid.swift
//  ios
//
//  Molecule: the earnings card's results, one grid row per metric, Revenue first (owner,
//  2026-12-07: "REV on the top, EPS below it"):
//
//      Revenue   Est $3.15B  vs  Real $3.16B  |  ▲ <0.1%
//      EPS       Est $1.10   vs  Real $1.11   |  ▲ +0.9%
//
//  It replaced the trailing "EPS ▲ / REV ▲" chips and the results half of the card's sentence,
//  which wrapped so "est" began the next line and read as "est EPS $1.11". The estimate is
//  muted; the actual and its percentage take the verdict's colour (`EarningsMetricOutcome.color`,
//  text-safe `gain` / `loss`), and never colour alone: the ▲ / ▼ glyph and, for VoiceOver, the
//  words "beat" / "missed". Each metric is independent: whichever is out first shows first, the
//  other reads "Waiting…" while the report is LIVE, "Confirming…" while a guard holds it.
//
//  Too narrow for one line (a small phone, a large text size), each metric takes two lines
//  instead: nothing is truncated.
//

import SwiftUI

struct EarningsResultsGrid: View {
    let revenue: EarningsMetricOutcome
    let eps: EarningsMetricOutcome
    let status: EarningsLiveStatus

    /// One metric's row: its label, its outcome and its own format.
    private struct Line: Identifiable {
        let id: String
        let label: String
        let outcome: EarningsMetricOutcome
        let format: (Double) -> String
        /// The estimate printed beside the actual. None for a GAAP EPS: the consensus is
        /// adjusted, so it is not this figure's estimate (`earningsResultsLine`).
        var estimate: Double? { outcome.isGAAP ? nil : outcome.estimate }
    }

    /// Revenue, then EPS. A metric the card's sentence would leave out (no figure, none held,
    /// none coming and no consensus: a finished report the feed lacks it for) is left out here.
    private var lines: [Line] {
        let all: [Line] = [
            Line(id: "revenue", label: "Rev", outcome: revenue,
                 format: EarningsFigureFormat.revenueRow(actual: revenue.actual,
                                                         estimate: revenue.estimate,
                                                         beatOrMiss: revenue.isBeatOrMiss)),
            Line(id: "eps", label: eps.isGAAP ? "GAAP EPS" : "EPS", outcome: eps,
                 format: EarningsFigureFormat.epsRow(actual: eps.actual, estimate: eps.estimate,
                                                     beatOrMiss: eps.isBeatOrMiss)),
        ]
        return all.filter { line in
            line.outcome.hasLanded || line.outcome.isChecking
                || status == .live || line.estimate != nil
        }
    }

    var body: some View {
        // One line per metric (owner, 2026-12-07: "Revenue Est Real and % change are the same
        // row"), at the LARGEST size that fits the card ("i still see more space on the right.
        // so, make the size bigger"): 15, 14, 13, 12 pt, then tighter gaps, then 11 pt. Two
        // lines per metric only when even 11 pt cannot fit (a very large text size).
        ViewThatFits(in: .horizontal) {
            wide(.xxLarge)
            wide(.xLarge)
            wide(.large)
            wide(.medium)
            wide(.mediumTight)
            wide(.small)
            stacked
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(spoken)
    }

    // MARK: - Layouts

    /// One size step of the one-line grid: its two fonts and the gap between columns.
    private struct Tier {
        let emphasis: Font
        let regular: Font
        let gap: CGFloat

        static let xxLarge = Tier(emphasis: AppTypography.bodyEmphasis,
                                  regular: AppTypography.body, gap: 6)
        static let xLarge = Tier(emphasis: AppTypography.bodySmallEmphasis,
                                 regular: AppTypography.bodySmall, gap: 6)
        static let large = Tier(emphasis: AppTypography.labelEmphasis,
                                regular: AppTypography.label, gap: 6)
        static let medium = Tier(emphasis: AppTypography.labelSmallEmphasis,
                                 regular: AppTypography.labelSmall, gap: 6)
        static let mediumTight = Tier(emphasis: AppTypography.labelSmallEmphasis,
                                      regular: AppTypography.labelSmall, gap: 4)
        static let small = Tier(emphasis: AppTypography.captionEmphasis,
                                regular: AppTypography.caption, gap: 4)
    }

    /// One line per metric, the columns aligned across the two rows.
    private func wide(_ tier: Tier) -> some View {
        Grid(alignment: .leading, horizontalSpacing: tier.gap,
             verticalSpacing: AppSpacing.xs) {
            ForEach(lines) { line in
                GridRow {
                    labelText(line, tier: tier)
                    estimateText(line, tier: tier)
                    separator(line.estimate == nil ? "" : "vs", tier: tier)
                    actualText(line, tier: tier)
                    separator("|", tier: tier)
                    change(line.outcome, tier: tier)
                }
            }
        }
        .fixedSize()
    }

    /// Two lines per metric: the label and its change, then the estimate against the actual.
    private var stacked: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            ForEach(lines) { line in
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        labelText(line)
                        change(line.outcome)
                    }
                    HStack(spacing: 6) {
                        estimateText(line)
                        if line.estimate != nil { separator("vs") }
                        actualText(line)
                    }
                }
                .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    // MARK: - Cells

    private func labelText(_ line: Line, tier: Tier = .medium) -> some View {
        Text(line.label)
            .font(tier.emphasis)
            .foregroundColor(AppColors.textSecondary)
            .lineLimit(1)
    }

    @ViewBuilder
    private func estimateText(_ line: Line, tier: Tier = .medium) -> some View {
        if let estimate = line.estimate {
            Text("Est \(line.format(estimate))")
                .font(tier.regular)
                // The subtitle's own ink (owner, 2026-12-07: "the same thickness as 'TOL
                // reported DEC 7'"): still gray, but not the fainter muted tier.
                .foregroundColor(AppColors.textSecondary)
                .lineLimit(1)
        } else {
            Text("")
        }
    }

    /// The actual in the verdict's colour; until it lands, what it is waiting on, muted.
    private func actualText(_ line: Line, tier: Tier = .medium) -> some View {
        let outcome = line.outcome
        let text: String
        if let actual = outcome.actual {
            text = "Real \(line.format(actual))"
        } else if outcome.isChecking {
            text = "Confirming…"
        } else {
            text = status == .live ? "Waiting…" : "—"
        }
        return Text(text)
            .font(tier.emphasis)
            .foregroundColor(outcome.hasLanded ? outcome.color : AppColors.textMuted)
            .lineLimit(1)
    }

    private func separator(_ text: String, tier: Tier = .medium) -> some View {
        Text(text)
            .font(tier.regular)
            .foregroundColor(AppColors.textMuted)
            .lineLimit(1)
    }

    /// Arrow and percentage, both in the verdict's colour.
    private func change(_ outcome: EarningsMetricOutcome, tier: Tier = .medium) -> some View {
        HStack(spacing: tier.gap > 4 ? 3 : 2) {
            if let arrow = outcome.arrowSymbol {
                Image(systemName: arrow)
                    .font(.system(size: 8, weight: .bold))
                    .foregroundColor(outcome.color)
            }
            Text(value(outcome))
                .font(tier.emphasis)
                .foregroundColor(outcome.hasLanded ? outcome.color : AppColors.textMuted)
                .lineLimit(1)
        }
    }

    /// The percentage when there is one; "GAAP" / "In" when the figure is out but not
    /// comparable; "…" while it is on its way (or held for confirmation); else "—".
    private func value(_ outcome: EarningsMetricOutcome) -> String {
        guard outcome.hasLanded else { return status == .live || outcome.isChecking ? "…" : "—" }
        if outcome.isGAAP { return "GAAP" }
        if let text = outcome.surpriseText { return text }
        return outcome.word ?? "In"
    }

    private var spoken: String {
        func say(_ name: String, _ o: EarningsMetricOutcome) -> String {
            guard o.hasLanded else {
                if o.isChecking { return "\(name) being confirmed" }
                // The card's own rule (`earningsResultsLine`). Never "not reported": a finished
                // report can lack one figure in the feed, and the company did report.
                return status == .live || o.estimate != nil
                    ? "\(name) not out yet" : "\(name) not available"
            }
            if o.isGAAP { return "\(name) reported on a GAAP basis" }
            // The size alone after "by": the verb says which way, and "missed by -26.8%" read
            // aloud is a double negative. The push says "missed consensus by 27%".
            let size: String? = o.surpriseText.map { text in
                String(text.drop(while: { $0 == "+" || $0 == "-" }))
            }
            let by: String = size.map { " by \($0)" } ?? ""
            switch o.result {
            case .beat: return "\(name) beat\(by)"
            case .missed: return "\(name) missed\(by)"
            case .matched: return "\(name) in line"
            case .pending, .noEstimate: return "\(name) reported"
            }
        }
        return say("Revenue", revenue) + ". " + say("Earnings per share", eps) + "."
    }
}

#Preview {
    VStack(alignment: .leading, spacing: 20) {
        // Both beat (the MRVL card).
        EarningsResultsGrid(
            revenue: EarningsMetricOutcome(estimate: 3.15e9, actual: 3.16e9, surprisePct: 0.05),
            eps: EarningsMetricOutcome(estimate: 1.10, actual: 1.11, surprisePct: 0.91),
            status: .reported
        )
        // A revenue beat beside an EPS miss.
        EarningsResultsGrid(
            revenue: EarningsMetricOutcome(estimate: 16.6e9, actual: 17.1e9, surprisePct: 3.01),
            eps: EarningsMetricOutcome(estimate: 0.41, actual: 0.30, surprisePct: -26.8),
            status: .reported
        )
        // LIVE: EPS in, revenue still coming.
        EarningsResultsGrid(
            revenue: EarningsMetricOutcome(estimate: 16.6e9, actual: nil, surprisePct: nil),
            eps: EarningsMetricOutcome(estimate: 0.41, actual: 0.44, surprisePct: 7.32),
            status: .live
        )
        // A GAAP EPS (no comparable estimate) and a held revenue figure.
        EarningsResultsGrid(
            revenue: EarningsMetricOutcome(estimate: 2.47e9, actual: nil, surprisePct: nil,
                                           isChecking: true),
            eps: EarningsMetricOutcome(estimate: 0.41, actual: 0.86, surprisePct: nil, isGAAP: true),
            status: .reported
        )
    }
    .padding()
    .background(AppColors.cardBackground)
}
