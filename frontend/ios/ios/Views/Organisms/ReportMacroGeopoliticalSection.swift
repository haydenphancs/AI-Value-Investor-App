//
//  ReportMacroGeopoliticalSection.swift
//  ios
//
//  Organism: Macro-Economic & Geopolitical deep dive content.
//  Intelligence briefing design: DEFCON-style threat level bar,
//  severity-ranked risk-factor rows (top 3 + "show more"), and a
//  classified-style AI intelligence brief.
//

import SwiftUI

struct ReportMacroGeopoliticalSection: View {
    let data: ReportMacroData

    @State private var showAllFactors = false

    private let collapsedCount = 3
    // When expanded, a long risk-factor list scrolls INSIDE this bounded height
    // instead of stretching the report — same behavior as Insider Activity's
    // "Show N more". A short list (≤ collapsedCount) never shows the toggle.
    private let expandedListHeight: CGFloat = 420

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xxl) {
            // Threat Level Bar
            threatLevelSection

            // Risk factors (severity-ranked, expandable rows)
            if !data.riskFactors.isEmpty {
                riskFactorsSection
            }

            // Intelligence Brief
            intelligenceBriefSection
        }
    }

    // MARK: - Threat Level

    private var threatLevelSection: some View {
        // Just the DEFCON bar — the old AI headline was redundant now that
        // the individual risk factors are listed below it.
        // A level nobody measured (no economic indicator could be read) arrives as "low",
        // because the wire has no "unknown" value: never draw it as a confident LOW
        // (2026-12-21; the PDF and the chat leave it out on the same rule). The brief
        // below says why.
        Group {
            if data.levelMeasured {
                ReportThreatLevelBar(level: data.overallThreatLevel)
            } else {
                unmeasuredLevelRow
            }
        }
        .padding(AppSpacing.md)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                .cardFill(AppColors.cardBackgroundNested)   // nested in a card: step the surface up in dark
                .overlay(
                    RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                        .stroke(threatLevelEdge, lineWidth: 1)
                )
        )
    }

    /// The level's hue only for a measured level; an unmeasured one keeps a neutral edge
    /// (a green "low" edge would say LOW without the bar).
    private var threatLevelEdge: Color {
        data.levelMeasured ? data.overallThreatLevel.color.opacity(0.2) : AppColors.border
    }

    /// Muted stand-in for the DEFCON bar: the same "THREAT LEVEL" label, no level, no hue.
    private var unmeasuredLevelRow: some View {
        HStack(spacing: AppSpacing.xs) {
            Text("THREAT LEVEL")
                .font(AppTypography.captionEmphasis)
                .foregroundColor(AppColors.textMuted)
                .tracking(1.5)

            Text("· Not measured")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Threat level not measured")
    }

    // MARK: - Risk Factors

    // Most material first: highest severity, then highest impact.
    private var sortedFactors: [MacroRiskFactor] {
        data.riskFactors.sorted {
            if $0.severity.numericLevel != $1.severity.numericLevel {
                return $0.severity.numericLevel > $1.severity.numericLevel
            }
            return $0.impact > $1.impact
        }
    }

    private var riskFactorsSection: some View {
        let factors = sortedFactors
        let hiddenCount = factors.count - collapsedCount

        return VStack(alignment: .leading, spacing: AppSpacing.sm) {
            // Flat rows in the standard report-list style (matches Key
            // Management / Recent Transactions / Congress) — each row carries
            // its own hairline divider, no outer card. Expanded → the full list
            // scrolls inside a bounded box so a long list doesn't stretch the
            // report; collapsed → top `collapsedCount`.
            if showAllFactors {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: AppSpacing.md) {
                        ForEach(factors) { factor in
                            ReportRiskFactorCard(factor: factor)
                        }
                    }
                }
                .scrollIndicators(.visible)
                .frame(maxHeight: expandedListHeight)
            } else {
                VStack(alignment: .leading, spacing: AppSpacing.md) {
                    ForEach(Array(factors.prefix(collapsedCount))) { factor in
                        ReportRiskFactorCard(factor: factor)
                    }
                }
            }

            // Show more / less — only when there's something hidden.
            if factors.count > collapsedCount {
                Button {
                    withAnimation(.easeInOut(duration: 0.2)) { showAllFactors.toggle() }
                } label: {
                    HStack(spacing: AppSpacing.xxs) {
                        Text(showAllFactors ? "Show less" : "Show \(hiddenCount) more")
                            .font(AppTypography.captionEmphasis)
                        Image(systemName: showAllFactors ? "chevron.up" : "chevron.down")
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

    // MARK: - Intelligence Brief

    private var intelligenceBriefSection: some View {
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

            Text(data.intelligenceBrief)
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .lineSpacing(3)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

#Preview {
    ScrollView {
        ReportMacroGeopoliticalSection(
            data: TickerReportData.sampleOracle.macroData
        )
        .padding()
    }
    .background(AppColors.cardBackground)
}

#Preview("Level not measured") {
    ScrollView {
        ReportMacroGeopoliticalSection(
            data: ReportMacroData(
                overallThreatLevel: .low,
                headline: "Macro data unavailable — economic indicators could not be read, so no macro assessment was made.",
                riskFactors: [],
                intelligenceBrief: "Economic indicators could not be read at compute time, so this report contains no macro assessment. Treat the macro backdrop as unknown rather than benign.",
                lastUpdated: "Updated Dec 21, 2026"
            )
        )
        .padding()
    }
    .background(AppColors.cardBackground)
}
