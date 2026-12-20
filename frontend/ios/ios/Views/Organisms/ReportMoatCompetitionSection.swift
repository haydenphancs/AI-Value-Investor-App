//
//  ReportMoatCompetitionSection.swift
//  ios
//
//  Organism: Industry & Competitive Moat deep dive content.
//  Market dynamics overview + Pentagon radar chart for competitive dimensions + peer comparison bars + moat rating.
//

import SwiftUI

struct ReportMoatCompetitionSection: View {
    let data: ReportMoatCompetitionData
    @State private var showCompetitorsInfo = false

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            // Market Dynamics Section
            marketDynamicsSection

            Divider()
                .overlay(AppColors.cardBackgroundLight)
                .padding(.vertical, AppSpacing.sm)

            // Moat Rating + Legend — only over a drawable radar; below a triangle the chart
            // shows its own "unavailable" state and a chip would grade pillars nobody sees.
            if data.dimensions.count >= 3 {
                moatRatingHeader
            }

            // Radar Chart
            radarChartSection

            // Durability Insight
            durabilityInsight

            // Peer Comparison
            peerComparisonSection
        }
    }

    // MARK: - Market Dynamics Section

    private var marketDynamicsSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            // Industry name — centered, styled to match the "Insider
            // Activity" subsection header (`bodySmallEmphasis` 14pt
            // semibold, `textSecondary` muted-white) so subsection
            // anchors read consistently across the report. The "Market
            // Dynamics" subtitle and the small "Industry" caption are
            // intentionally removed — the parent card header ("Industry
            // & Competitive Moat") already names the topic, so the
            // industry string only needs to identify *which* industry.
            Text(data.marketDynamics.industry)
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textSecondary)
                .frame(maxWidth: .infinity, alignment: .center)
                .multilineTextAlignment(.center)

            // 3-column metrics — `.top` alignment so the value rows of all
            // three columns share a baseline. Owner decisions 2026-10-22: the
            // measured growth over its real window; the server's projection (this
            // year → +5) or the measured value at its own year; no source line on
            // the card (the PDF carries them) — and no calendar is read here.
            HStack(alignment: .top, spacing: AppSpacing.sm) {
                growthColumn
                    .frame(maxWidth: 70)

                columnDivider

                marketSizeColumn
                    .frame(maxWidth: .infinity)

                columnDivider

                concentrationColumn
                    .frame(maxWidth: 92)
            }
            .padding(.top, AppSpacing.sm)

            scopeCaption
        }
    }

    // Column 1: average yearly growth — label above the value because
    // "Avg/yr 2017–24" on one line (73pt) is wider than the 70pt column; the
    // window rides below as the subtitle. Neutral ink: a realized industry rate
    // is not a verdict, and a -0.2% in red read as "shrinking".
    private var growthColumn: some View {
        let md = data.marketDynamics
        return marketMetricColumn(
            label: "Avg/yr",
            value: md.formattedGrowth,
            valueColor: md.shownGrowthRate == nil ? AppColors.textMuted : AppColors.textPrimary,
            subtitle: md.growthWindowLabel
        )
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(md.growthAccessibilityLabel)
    }

    private var columnDivider: some View {
        // `.background` is inert on a Divider; `.overlay` paints it.
        Divider()
            .frame(height: 40)
            .overlay(AppColors.divider)
    }

    // Column 2: market size. The arrow pair is ONLY the server's projection
    // (this year → +5) or a company quote's STATED target; otherwise one value
    // at its own year.
    private var marketSizeColumn: some View {
        VStack(alignment: .center, spacing: AppSpacing.xxs) {
            // "US industry revenue" (the server's words), else the scope-prefixed
            // legacy header; plain "Market Size (TAM)" for a company quote. One
            // line, scaled to fit: a wrapped header would push this column's value
            // below the other two columns' values.
            Text(data.marketDynamics.tamHeaderLabel)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
                .lineLimit(1)
                .minimumScaleFactor(0.75)

            if data.marketDynamics.tamIsAvailable {
                marketSizeValues
            } else {
                Text("—")
                    .font(AppTypography.labelSmall).fontWeight(.bold)
                    .foregroundColor(AppColors.textMuted)
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(data.marketDynamics.marketSizeAccessibilityLabel)
    }

    @ViewBuilder
    private var marketSizeValues: some View {
        let md = data.marketDynamics
        if let pair = md.marketSizePair {
            HStack(spacing: AppSpacing.xxs) {
                metricValueText(pair.fromValue)
                Text("→")
                    .font(AppTypography.labelSmall).fontWeight(.bold)
                    .foregroundColor(AppColors.textSecondary)
                metricValueText(pair.toValue)
            }
            .lineLimit(1)
            .minimumScaleFactor(0.7)
            HStack(spacing: AppSpacing.xxs) {
                yearText(pair.fromYear)
                Spacer()
                    .frame(width: 14)
                yearText(pair.toYear)
            }
            .lineLimit(1)
            .minimumScaleFactor(0.7)
        } else {
            metricValueText(md.formattedCurrentTAM)
            if let year = md.measuredYearLabel {
                yearText(year)
            }
        }
    }

    private func metricValueText(_ value: String) -> some View {
        Text(value)
            .font(AppTypography.labelSmall).fontWeight(.bold)
            .foregroundColor(AppColors.textPrimary)
    }

    private func yearText(_ value: String) -> some View {
        Text(value)
            .font(AppTypography.caption)
            .foregroundColor(AppColors.textMuted)
    }

    // Column 3: Concentration — plain text, same labelSmall bold as the
    // other values (no badge, no colour). It is REVENUE shares of the
    // industry's US-listed constituents, so it tops out at "Oligopoly"; "—"
    // when it could not be measured.
    private var concentrationColumn: some View {
        let md = data.marketDynamics
        return marketMetricColumn(
            label: "Concentration",
            value: md.concentration.rawValue,
            valueColor: md.concentration == .unknown ? AppColors.textMuted : AppColors.textPrimary,
            subtitle: md.concentrationSubtitle
        )
    }

    // What the figure covers — US-located businesses' revenue, or a company's
    // own figure. A definition, not a source: the card shows no source line
    // (owner, 2026-10-22). Wraps rather than truncating.
    @ViewBuilder
    private var scopeCaption: some View {
        if let caption = data.marketDynamics.scopeCaption {
            Text(caption)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
                .multilineTextAlignment(.center)
                .frame(maxWidth: .infinity)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func marketMetricColumn(
        label: String,
        value: String,
        valueColor: Color,
        subtitle: String?,
        isBadge: Bool = false
    ) -> some View {
        VStack(alignment: .center, spacing: AppSpacing.xxs) {
            Text(label)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)

            if isBadge {
                Text(value)
                    .font(AppTypography.caption).fontWeight(.bold)
                    .foregroundColor(valueColor)
                    .padding(.horizontal, AppSpacing.sm)
                    .padding(.vertical, AppSpacing.xs)
                    // Opaque: a text colour on its own 15% tint fails AA in light
                    // (test_ios_theme_parity §6c).
                    .background(
                        Capsule()
                            .fill(AppColors.cardBackgroundLight)
                    )
                    .lineLimit(1)
                    .minimumScaleFactor(0.8)
            } else {
                Text(value)
                    .font(AppTypography.labelSmall).fontWeight(.bold)
                    .foregroundColor(valueColor)
            }

            if let subtitle = subtitle {
                Text(subtitle)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .lineLimit(1)
                    .minimumScaleFactor(0.8)
            }
        }
        .frame(maxWidth: .infinity)
    }

    // MARK: - Moat Rating Header

    private var moatRatingHeader: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            // Top row: Badge + Legend
            HStack(spacing: AppSpacing.md) {
                // Moat badge — title case to match the Concentration badge
                // ("Monopoly", "Oligopoly") in the Market Dynamics row.
                Text(data.overallRating.rawValue)
                    .font(AppTypography.caption).fontWeight(.bold)
                    .foregroundColor(data.overallRating.color)
                    .padding(.horizontal, AppSpacing.sm)
                    .padding(.vertical, AppSpacing.xs)
                    // Opaque: `accentYellow` on its own 15% tint is 4.41:1 in light even on a
                    // white card, 3.90 on `cardBackgroundLight` (test_ios_theme_parity §6c).
                    .background(
                        Capsule()
                            .fill(AppColors.cardBackgroundLight)
                    )

                Spacer()

                // Legend
                VStack(alignment: .trailing, spacing: AppSpacing.xxs) {
                    legendItem(label: "Company") {
                        RoundedRectangle(cornerRadius: 1)
                            .fill(AppColors.primaryBlue)
                            .frame(width: 12, height: 3)
                    }
                    // Dashed like the radar's Peer Avg outline, in the same 3:1 colour.
                    legendItem(label: "Peer Avg") {
                        Path { path in
                            path.move(to: CGPoint(x: 0, y: 1.5))
                            path.addLine(to: CGPoint(x: 12, y: 1.5))
                        }
                        .stroke(ReportMoatRadarChart.peerStrokeColor,
                                style: StrokeStyle(lineWidth: 1.5, dash: [4, 3]))
                        .frame(width: 12, height: 3)
                    }
                    if hasPlaceholderPeer {
                        legendItem(label: "Not measured") {
                            Circle()
                                .strokeBorder(AppColors.textMuted, lineWidth: 1.5)
                                .frame(width: 8, height: 8)
                                .frame(width: 12, height: 8)
                        }
                    }
                }
            }

            // Primary Driver — qualitative tone moved into the AI Insight
            // below (durability_note prompt is fed a moat-strength hint
            // so the generated copy naturally conveys "strong defense" /
            // "elite fortress" / etc.).
            primaryDriverRow
        }
    }

    /// The radar's one hollow point: a peer average on the 5.0 placeholder.
    private var hasPlaceholderPeer: Bool {
        data.dimensions.contains(where: \.peerIsPlaceholder)
    }

    /// Reads off the same measured pillars as the chip. With none, says so — never
    /// "No Moat · Primary Driver: Unknown", which would be a verdict on estimates.
    @ViewBuilder
    private var primaryDriverRow: some View {
        if data.overallRating == .notMeasured {
            Text("No pillar measured from filings yet")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
                .fixedSize(horizontal: false, vertical: true)
        } else if let driver = data.primaryDriver,
                  data.overallRating != .none || driver.score > 0 {
            HStack(spacing: AppSpacing.xs) {
                // Below the narrow bar the top pillar drives nothing: name it plainly.
                Text(data.overallRating == .none ? "Strongest pillar:" : "Primary Driver:")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)

                Text(driver.name)
                    .font(AppTypography.caption)
                    .fontWeight(.semibold)
                    .foregroundColor(AppColors.textPrimary)

                Text("(\(String(format: "%.1f", driver.score))/10)")
                    .font(AppTypography.caption)
                    .foregroundColor(data.overallRating.color)
            }
        }
    }

    private func legendItem<Swatch: View>(
        label: String,
        @ViewBuilder swatch: () -> Swatch
    ) -> some View {
        HStack(spacing: AppSpacing.xs) {
            swatch()
            Text(label)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
                .frame(minWidth: 55, alignment: .leading)
        }
    }

    // MARK: - Radar Chart

    private var radarChartSection: some View {
        // The radar chart frame is 340pt while the actual chart is 200pt,
        // leaving ~70pt of empty margin above and below for axis labels.
        // Asymmetric negative padding: a small top pull keeps breathing
        // room under the "Primary Driver" caption (which sits close to
        // the "Switching Costs" top-axis label), while a larger bottom
        // pull tightens the visible gap before the durability Insight.
        // Labels continue to draw inside the chart's own frame — no
        // clipping risk from negative padding here.
        ReportMoatRadarChart(dimensions: data.dimensions)
            // `minWidth: 0`: the chart's fixed 340pt canvas is wider than the card on most
            // phones, and without it the whole report grew past the screen edge while this
            // module was open. Only the canvas's empty margin overhangs the card's padding.
            .frame(minWidth: 0, maxWidth: .infinity)
            .padding(.top, -AppSpacing.md)
            // -44 is past the largest AppSpacing token (xxxl=32); the
            // bottom of the chart frame holds the largest dead-space
            // gap (Cost Advantage / Brand Power labels sit shallow
            // inside it), so an extra-tight pull here lands cleanly
            // above the Insight box.
            .padding(.bottom, -44)
    }

    // MARK: - Durability Insight

    private var durabilityInsight: some View {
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

            Text(data.durabilityNote)
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .lineSpacing(3)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - Peer Comparison

    private var peerComparisonSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            // The title sits on what it heads — the caption, or the empty message —
            // never on a row of its own (owner 2026-10-30, RKLB: it read as the
            // Insight paragraph's last line, ~27pt clear of its own caption).
            if data.competitors.isEmpty {
                VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                    competitorsTitle
                    Text("No competitor data available")
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                }
            } else {
                competitorOrderLegend
                ForEach(data.competitors) { competitor in
                    ReportPeerComparisonRow(competitor: competitor)
                }
            }
        }
        // A floor for the break from the Insight above: at larger type sizes the title
        // and caption fill the legend's 44pt row and leave no spare height over it.
        .padding(.top, AppSpacing.xs)
        .sheet(isPresented: $showCompetitorsInfo) {
            CompetitorsInfoSheet(order: data.competitorOrder)
        }
    }

    private var competitorsTitle: some View {
        Text("Competitors")
            // Match the "Software - Infrastructure" industry subtitle: same
            // font/size (bodySmallEmphasis) AND the same secondary (gray)
            // color, so the two section labels read identically.
            .font(AppTypography.bodySmallEmphasis)
            .foregroundColor(AppColors.textSecondary)
    }

    /// The list's header: the title over what the row order and the score mean
    /// (TestFlight #57: "Is NVIDIA the main competitor? How did we get the competitors?").
    /// The caption follows the report's own order marker, so a threat-ordered report
    /// never claims "most direct first".
    ///
    /// The title shares the info button's 44pt row. On a row of its own above, that
    /// button's spare height opened ~15pt between the title and its caption; bottom
    /// alignment moves the spare height above the title, where it widens the break
    /// from the Insight instead.
    private var competitorOrderLegend: some View {
        HStack(alignment: .bottom, spacing: AppSpacing.xs) {
            VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                competitorsTitle
                Text(data.competitorOrder.caption)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)

            Button {
                showCompetitorsInfo = true
            } label: {
                Image(systemName: "info.circle")
                    .font(AppTypography.iconSmall).fontWeight(.medium)
                    .foregroundColor(AppColors.textMuted)
                    // Size the box to the minimum target first (slop alone is clipped by
                    // a parent that fits it tightly); `.bottomTrailing` keeps the glyph on
                    // the caption's line, flush with the rows' right edge.
                    .frame(width: HitSlop.minimumTarget, height: HitSlop.minimumTarget,
                           alignment: .bottomTrailing)
                    .hitSlop(reaching: HitSlop.minimumTarget)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("How competitors are chosen")
        }
    }

    // MARK: - Competitive Insight

    private var competitiveInsightSection: some View {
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

            Text(data.competitiveInsight)
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .lineSpacing(3)
        }
        .padding(AppSpacing.md)
    }
}

#Preview {
    ScrollView {
        ReportMoatCompetitionSection(
            data: TickerReportData.sampleOracle.moatCompetition
        )
        .padding()
    }
    .background(AppColors.cardBackground)
}

private func moatPreviewData(
    _ marketDynamics: MarketDynamics,
    dimensions: [MoatDimension]? = nil
) -> ReportMoatCompetitionData {
    let oracle = TickerReportData.sampleOracle.moatCompetition
    return ReportMoatCompetitionData(
        marketDynamics: marketDynamics,
        dimensions: dimensions ?? oracle.dimensions,
        durabilityNote: oracle.durabilityNote,
        competitors: oracle.competitors,
        competitiveInsight: oracle.competitiveInsight
    )
}

#Preview("Projected (A&D)") {
    ScrollView {
        ReportMoatCompetitionSection(data: moatPreviewData(.sampleProjected))
            .padding()
    }
    .background(AppColors.cardBackground)
}

#Preview("Global chip market") {
    ScrollView {
        ReportMoatCompetitionSection(data: moatPreviewData(.sampleGlobalChips))
            .frame(width: 311)
    }
    .background(AppColors.cardBackground)
}

#Preview("Measured industry figure") {
    ScrollView {
        ReportMoatCompetitionSection(data: moatPreviewData(.sampleMeasured))
            .padding()
    }
    .background(AppColors.cardBackground)
}

#Preview("Not measured (no pillar scored from filings)") {
    ScrollView {
        ReportMoatCompetitionSection(data: moatPreviewData(
            .sampleMeasured, dimensions: MoatDimension.sampleAllEstimated
        ))
        .padding()
    }
    .background(AppColors.cardBackground)
}

#Preview("Measured only (Banks)") {
    ScrollView {
        ReportMoatCompetitionSection(data: moatPreviewData(.sampleBanksMeasuredOnly))
            .padding()
    }
    .background(AppColors.cardBackground)
}

// The card's real width on a 375pt phone (two 16pt paddings each side). Larger type sizes:
// check in the Simulator (content size) — AppTypography reads the process category, so a
// preview's dynamicTypeSize environment does not resize it.
#Preview("Projected, 375pt phone (311pt card)") {
    ScrollView {
        ReportMoatCompetitionSection(data: moatPreviewData(.sampleProjected))
            .frame(width: 311)
    }
    .background(AppColors.cardBackground)
}
