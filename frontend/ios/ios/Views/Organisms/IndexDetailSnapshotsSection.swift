//
//  IndexDetailSnapshotsSection.swift
//  ios
//
//  Organism: Unified Snapshots section for Index Detail
//  Combines Valuation, Sector Performance, and Macro Forecast
//  in a single container matching the Ticker Detail pattern.
//

import SwiftUI

struct IndexDetailSnapshotsSection: View {
    let snapshotsData: IndexSnapshotsData
    var onAIAnalystTap: (() -> Void)?
    @State private var showInfoSheet: Bool = false

    private var formattedDate: String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.dateFormat = "MM/dd/yyyy"
        // The New York day `parseNewYorkDay` read: parsed and printed in the same zone.
        formatter.timeZone = TimeZone(identifier: "America/New_York")
        return formatter.string(from: snapshotsData.generatedDate)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Section header
            VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                HStack {
                    Text("Market Snapshots")
                        .font(AppTypography.heading)
                        .foregroundColor(AppColors.textPrimary)

                    Spacer()

                    Button(action: { showInfoSheet = true }) {
                        Text("What's this?")
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textMuted)
                    }
                    .buttonStyle(PlainButtonStyle())
                }

                Text("For all indices")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)

                Text("Updated on \(formattedDate) ET")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            }

            // Expandable snapshot cards
            VStack(spacing: 0) {
                ValuationSnapshotCard(valuation: snapshotsData.valuation)
                SectorPerformanceSnapshotCard(sectorPerformance: snapshotsData.sectorPerformance)
                MacroForecastSnapshotCard(macroForecast: snapshotsData.macroForecast)
            }

            // AI Analyst button
            AIDeepResearchButton {
                onAIAnalystTap?()
            }

            // Disclaimer — this section renders AI-derived verdicts on a NAMED security, so
            // it carries the notice itself rather than relying on the screen that hosts it.
            // The structurally identical Ticker and Crypto sections have always had this;
            // ETF and Index were the two that shipped without it.
            AnalysisDisclaimerText()
        }
        .padding(AppSpacing.lg)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.large)
                .cardFill()
        )
        .sheet(isPresented: $showInfoSheet) {
            IndexSnapshotsInfoSheet()
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
    }
}

// MARK: - ──────────────────────────────────────────────
// MARK:   1. VALUATION SNAPSHOT CARD
// MARK: - ──────────────────────────────────────────────

struct ValuationSnapshotCard: View {
    let valuation: IndexValuationSnapshot
    @State private var isExpanded: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Header
            Button(action: {
                withAnimation(.easeInOut(duration: 0.25)) {
                    isExpanded.toggle()
                }
            }) {
                HStack(spacing: AppSpacing.md) {
                    // `valuation.level` is nil when the backend could not compute the P/E.
                    // Rendering a neutral icon and NO badge is the whole point: the 0
                    // sentinel used to resolve to a green "Bargain" here.
                    ZStack {
                        RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                            .fill(valuation.level?.bgColor ?? AppColors.cardBackgroundNested)
                            .frame(width: 36, height: 36)

                        Image(systemName: valuation.level?.iconName ?? "questionmark.circle.fill")
                            .font(AppTypography.iconDefault).fontWeight(.semibold)
                            .foregroundColor(valuation.level?.color ?? AppColors.textMuted)
                    }

                    Text("Valuation")
                        .font(AppTypography.bodySmallEmphasis)
                        .foregroundColor(AppColors.textPrimary)

                    Spacer()

                    // Valuation level badge — omitted entirely when the level is unknown.
                    if let level = valuation.level {
                        Text(level.rawValue)
                            .font(AppTypography.caption)
                            .foregroundColor(level.color)
                            .padding(.horizontal, AppSpacing.sm)
                            .padding(.vertical, AppSpacing.xxs)
                            // Opaque, not `level.bgColor` (the ink's own 15% tint: 4.16–4.39:1
                            // in light even on a white card — test_ios_theme_parity §6c).
                            .background(AppColors.cardBackgroundLight)
                            .cornerRadius(AppCornerRadius.small)
                    }

                    Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                        .font(AppTypography.iconXS).fontWeight(.semibold)
                        .foregroundColor(AppColors.textMuted)
                }
                .padding(.vertical, AppSpacing.md)
                .contentShape(Rectangle())
            }
            .buttonStyle(PlainButtonStyle())

            if isExpanded {
                VStack(alignment: .leading, spacing: AppSpacing.lg) {
                    // Tier bar — omitted when there is no level, rather than drawn with the
                    // marker parked at zero inside the "Bargain" quarter.
                    if let gauge = valuation.gaugePosition {
                        ValuationTierBar(tiers: valuation.tiers, gaugePosition: gauge)
                    }

                    // Key metrics row
                    HStack(spacing: 0) {
                        // One US-market composite, the same on every index screen — never
                        // this index's own P/E (no licensed source), so the label says so.
                        ValuationMetricPill(label: "Market P/E (TTM)", value: valuation.peDisplay)
                        Spacer()
                        ValuationMetricPill(label: "Fwd P/E", value: valuation.forwardPEDisplay)
                        Spacer()
                        ValuationMetricPill(label: "10Y Avg", value: valuation.historicalAvgDisplay)
                    }

                    // Story
                    Text(valuation.resolvedStory)
                        .font(AppTypography.body)
                        .foregroundColor(AppColors.textSecondary)
                        .lineSpacing(4)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.bottom, AppSpacing.md)
                .transition(.opacity)
            }

            // Divider
            Rectangle()
                .fill(AppColors.cardBackgroundLight)
                .frame(height: 1)
        }
    }
}

// MARK: - Valuation Tier Bar
struct ValuationTierBar: View {
    let tiers: [ValuationTier]
    let gaugePosition: Double

    var body: some View {
        VStack(spacing: AppSpacing.sm) {
            GeometryReader { geometry in
                let width = geometry.size.width
                ZStack(alignment: .leading) {
                    HStack(spacing: 2) {
                        ForEach(tiers) { tier in
                            RoundedRectangle(cornerRadius: 3)
                                .fill(tier.level.color.opacity(tier.isActive ? 0.6 : 0.15))
                                .frame(height: 8)
                        }
                    }

                    // Card-coloured with a ring, not white: an inactive tier is
                    // a 0.15-alpha wash, so a white marker sat at ~1.28:1 on a
                    // light card. This reads as a knob in both modes whatever
                    // tier it lands on.
                    Circle()
                        .fill(AppColors.cardBackground)
                        .frame(width: 14, height: 14)
                        .overlay(Circle().strokeBorder(AppColors.borderStrong, lineWidth: 1.5))
                        .shadow(color: AppColors.shadowKey, radius: 2, x: 0, y: 1)
                        .offset(x: max(0, min(width - 14, width * gaugePosition - 7)))
                }
            }
            .frame(height: 14)

            HStack(spacing: 2) {
                ForEach(tiers) { tier in
                    VStack(spacing: 2) {
                        Text(tier.level.rawValue)
                            .font(.system(size: 9, weight: tier.isActive ? .bold : .regular))
                            .foregroundColor(tier.isActive ? tier.level.color : AppColors.textMuted)
                        Text(tier.rangeLabel)
                            .font(.system(size: 8))
                            .foregroundColor(AppColors.textMuted)
                    }
                    .frame(maxWidth: .infinity)
                }
            }
        }
    }
}

// MARK: - Valuation Metric Pill
struct ValuationMetricPill: View {
    let label: String
    let value: String

    var body: some View {
        VStack(spacing: 2) {
            Text(value)
                .font(AppTypography.labelSmallEmphasis)
                .foregroundColor(AppColors.textPrimary)
            Text(label)
                .font(AppTypography.captionSmall)
                .foregroundColor(AppColors.textMuted)
        }
        .padding(.horizontal, AppSpacing.md)
        .padding(.vertical, AppSpacing.sm)
        .cardSurface(AppColors.cardBackgroundNested, cornerRadius: AppCornerRadius.medium)  // nested in a card: light edge free, dark separates by surface
    }
}

// MARK: - ──────────────────────────────────────────────
// MARK:   2. SECTOR PERFORMANCE SNAPSHOT CARD
// MARK: - ──────────────────────────────────────────────

struct SectorPerformanceSnapshotCard: View {
    let sectorPerformance: IndexSectorPerformanceSnapshot
    @State private var isExpanded: Bool = false

    private let columns = [
        GridItem(.flexible(), spacing: AppSpacing.sm),
        GridItem(.flexible(), spacing: AppSpacing.sm)
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Header
            Button(action: {
                withAnimation(.easeInOut(duration: 0.25)) {
                    isExpanded.toggle()
                }
            }) {
                HStack(spacing: AppSpacing.md) {
                    ZStack {
                        RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                            .fill(AppColors.primaryBlue.opacity(0.15))
                            .frame(width: 36, height: 36)

                        Image(systemName: "chart.pie.fill")
                            .font(AppTypography.iconDefault).fontWeight(.semibold)
                            .foregroundColor(AppColors.primaryBlue)
                    }

                    Text("Sector Performance")
                        .font(AppTypography.bodySmallEmphasis)
                        .foregroundColor(AppColors.textPrimary)

                    Spacer()

                    // Advancing/declining badge. An inset chip, not a nested card, so it sits on
                    // `cardBackgroundLight` — the surface every text token is audited against
                    // (gain 4.75/6.20, loss 4.86/5.10). A `primaryBlue.opacity(0.15)` tint here
                    // put gain/loss under 4.5:1 in three of four cells, and no guard sees a tint.
                    // Hidden with no sector data, where "0 up · 0 down" would state a flat market.
                    if !sectorPerformance.sectors.isEmpty {
                        HStack(spacing: AppSpacing.xs) {
                            Text("\(sectorPerformance.advancingSectors) up")
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.gain)
                            Text("\u{00B7}")
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.textMuted)
                            Text("\(sectorPerformance.decliningSectors) down")
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.loss)
                        }
                        .padding(.horizontal, AppSpacing.sm)
                        .padding(.vertical, AppSpacing.xxs)
                        .background(AppColors.cardBackgroundLight)
                        .cornerRadius(AppCornerRadius.small)
                    }

                    Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                        .font(AppTypography.iconXS).fontWeight(.semibold)
                        .foregroundColor(AppColors.textMuted)
                }
                .padding(.vertical, AppSpacing.md)
                .contentShape(Rectangle())
            }
            .buttonStyle(PlainButtonStyle())

            if isExpanded {
                VStack(alignment: .leading, spacing: AppSpacing.lg) {
                    // Sector grid
                    LazyVGrid(columns: columns, spacing: AppSpacing.sm) {
                        ForEach(sectorPerformance.sectors) { sector in
                            SectorPerformanceBlock(sector: sector)
                        }
                    }

                    // Story
                    Text(sectorPerformance.resolvedStory)
                        .font(AppTypography.body)
                        .foregroundColor(AppColors.textSecondary)
                        .lineSpacing(4)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.bottom, AppSpacing.md)
                .transition(.opacity)
            }

            // Divider
            Rectangle()
                .fill(AppColors.cardBackgroundLight)
                .frame(height: 1)
        }
    }
}

// MARK: - Sector Performance Block
struct SectorPerformanceBlock: View {
    let sector: SectorPerformanceEntry

    /// `sector.color` without its alpha. The model fades a sub-1% move to 70%, which is an
    /// intensity cue for a fill and illegible as TEXT: `gain@0.7` on its own tint measured
    /// ~3:1. Always opaque. Split on the value the chip PRINTS (`shownChange`, two places):
    /// a sector that reads "0.00%" is flat and asserts no direction, where `> 0` on the raw
    /// value painted it in loss red; the counts above treat it as neither up nor down too.
    private var ink: Color {
        if sector.shownChange > 0 { return AppColors.gain }
        if sector.shownChange < 0 { return AppColors.loss }
        return AppColors.textSecondary
    }

    var body: some View {
        HStack {
            Text(sector.sector)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textPrimary)
                .lineLimit(1)

            Spacer()

            Text(sector.formattedChange)
                .font(AppTypography.labelSmallEmphasis)
                .foregroundColor(ink)
        }
        .padding(.horizontal, AppSpacing.md)
        .padding(.vertical, AppSpacing.sm)
        // Opaque, not `sector.bgColor`: gain/loss on their own 15% tint are 4.39/4.34:1 in
        // light even on a white card (test_ios_theme_parity §6c).
        .background(AppColors.cardBackgroundLight)
        .cornerRadius(AppCornerRadius.medium)
    }
}

// MARK: - ──────────────────────────────────────────────
// MARK:   3. MACRO FORECAST SNAPSHOT CARD
// MARK: - ──────────────────────────────────────────────

struct MacroForecastSnapshotCard: View {
    let macroForecast: IndexMacroForecastSnapshot
    @State private var isExpanded: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Header
            Button(action: {
                withAnimation(.easeInOut(duration: 0.25)) {
                    isExpanded.toggle()
                }
            }) {
                HStack(spacing: AppSpacing.md) {
                    ZStack {
                        RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                            .fill(AppColors.accentCyan.opacity(0.15))
                            .frame(width: 36, height: 36)

                        Image(systemName: "globe.americas.fill")
                            .font(AppTypography.iconDefault).fontWeight(.semibold)
                            .foregroundColor(AppColors.accentCyan)
                    }

                    Text("Economic Outlook")
                        .font(AppTypography.bodySmallEmphasis)
                        .foregroundColor(AppColors.textPrimary)

                    Spacer()

                    // Indicator count badge. None when the readings aren't available: the card's
                    // own sentence says so, and "0 indicators" reads as a finding.
                    let count = macroForecast.indicators.count
                    if count > 0 {
                        Text(count == 1 ? "1 indicator" : "\(count) indicators")
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.accentCyan)
                            .padding(.horizontal, AppSpacing.sm)
                            .padding(.vertical, AppSpacing.xxs)
                            // Opaque: `accentCyan` on its own 15% tint is 4.35:1 in light
                            // (test_ios_theme_parity §6c).
                            .background(AppColors.cardBackgroundLight)
                            .cornerRadius(AppCornerRadius.small)
                    }

                    Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                        .font(AppTypography.iconXS).fontWeight(.semibold)
                        .foregroundColor(AppColors.textMuted)
                }
                .padding(.vertical, AppSpacing.md)
                .contentShape(Rectangle())
            }
            .buttonStyle(PlainButtonStyle())

            if isExpanded {
                VStack(alignment: .leading, spacing: AppSpacing.lg) {
                    // Story
                    Text(macroForecast.resolvedStory)
                        .font(AppTypography.body)
                        .foregroundColor(AppColors.textSecondary)
                        .lineSpacing(4)
                        .fixedSize(horizontal: false, vertical: true)

                    // Indicator items
                    VStack(spacing: AppSpacing.sm) {
                        ForEach(macroForecast.indicators) { indicator in
                            MacroForecastItemCard(indicator: indicator)
                        }
                    }
                }
                .padding(.bottom, AppSpacing.md)
                .transition(.opacity)
            }

            // Divider
            Rectangle()
                .fill(AppColors.cardBackgroundLight)
                .frame(height: 1)
        }
    }
}

// MARK: - Macro Forecast Item Card
struct MacroForecastItemCard: View {
    let indicator: MacroForecastItem

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            HStack(spacing: AppSpacing.sm) {
                Image(systemName: indicator.signal.iconName)
                    .font(AppTypography.iconSmall).fontWeight(.semibold)
                    .foregroundColor(indicator.signal.color)

                Text(indicator.title)
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundColor(AppColors.textPrimary)

                Spacer()

                Text(indicator.signal.rawValue)
                    .font(AppTypography.captionSmallEmphasis)
                    .foregroundColor(indicator.signal.color)
                    .padding(.horizontal, AppSpacing.sm)
                    .padding(.vertical, 2)
                    // `cardBackground`, not `cardBackgroundLight`: this card IS
                    // `cardBackgroundLight`, so the chip steps the other way to stay visible
                    // (with `cardFill`'s edge in light). The `signal.bgColor` tint it replaces
                    // was 3.68–3.89:1 in light here (test_ios_theme_parity §6c).
                    .background(
                        RoundedRectangle(cornerRadius: AppCornerRadius.small)
                            .cardFill()
                    )
            }

            Text(indicator.description)
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .lineSpacing(3)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(AppSpacing.md)
        .background(AppColors.cardBackgroundLight)
        .cornerRadius(AppCornerRadius.medium)
    }
}

// MARK: - ──────────────────────────────────────────────
// MARK:   INDEX SNAPSHOTS INFO SHEET
// MARK: - ──────────────────────────────────────────────

struct IndexSnapshotsInfoSheet: View {
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationView {
            ScrollView {
                VStack(alignment: .leading, spacing: AppSpacing.xl) {
                    // What are Snapshots?
                    VStack(alignment: .leading, spacing: AppSpacing.md) {
                        HStack(spacing: AppSpacing.sm) {
                            Image(systemName: "camera.viewfinder")
                                .font(AppTypography.iconMedium)
                                .foregroundColor(AppColors.neutral)
                            Text("What are Index Snapshots?")
                                .font(AppTypography.headingSmall)
                                .foregroundColor(AppColors.textPrimary)
                        }

                        Text("Index Snapshots provide a quick, comprehensive view of the overall market health. Each snapshot evaluates a different dimension — from valuation levels and sector breadth to macroeconomic indicators — giving you an instant read on market conditions.")
                            .font(AppTypography.body)
                            .foregroundColor(AppColors.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }

                    // Snapshot Categories
                    VStack(alignment: .leading, spacing: AppSpacing.md) {
                        HStack(spacing: AppSpacing.sm) {
                            Image(systemName: "square.stack.3d.up.fill")
                                .font(AppTypography.iconMedium)
                                .foregroundColor(AppColors.neutral)
                            Text("Snapshot Categories")
                                .font(AppTypography.headingSmall)
                                .foregroundColor(AppColors.textPrimary)
                        }

                        VStack(alignment: .leading, spacing: AppSpacing.md) {
                            SnapshotBulletPoint(
                                icon: "tag.fill",
                                title: "Valuation",
                                description: "Shows a US market P/E, the average of the sector median P/Es and the same on every index screen, beside its own 10-year average."
                            )

                            SnapshotBulletPoint(
                                icon: "chart.pie.fill",
                                title: "Sector Performance",
                                description: "Shows which sectors are leading or lagging, helping you spot rotation trends and opportunities."
                            )

                            SnapshotBulletPoint(
                                icon: "globe.americas.fill",
                                title: "Macro Forecast",
                                description: "Official US readings on interest rates, Treasury yields, inflation and unemployment, each with its date, and an AI view of what they mean for the market."
                            )
                        }
                    }

                    // Pro Tips
                    VStack(alignment: .leading, spacing: AppSpacing.md) {
                        HStack(spacing: AppSpacing.sm) {
                            Image(systemName: AppSymbols.ai)
                                .font(AppTypography.iconMedium)
                                .foregroundColor(AppColors.neutral)
                            Text("Pro Tips")
                                .font(AppTypography.headingSmall)
                                .foregroundColor(AppColors.textPrimary)
                        }

                        VStack(alignment: .leading, spacing: AppSpacing.md) {
                            ProTipCard(
                                icon: "arrow.triangle.2.circlepath",
                                tip: "Use sector performance to identify rotation. Money flowing out of defensive sectors into growth sectors often signals bullish sentiment."
                            )

                            ProTipCard(
                                icon: "calendar",
                                tip: "Snapshots are refreshed with AI analysis. Check the updated date to ensure you're viewing the latest market read."
                            )

                            ProTipCard(
                                icon: "chart.bar.fill",
                                tip: "The market P/E is the same on every index screen. It averages the sector median P/Es, so it differs from any single index's own P/E."
                            )
                        }
                    }
                }
                .padding(AppSpacing.lg)
            }
            .background(AppColors.background)
            .navigationTitle("About Market Snapshots")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .navigationBarTrailing) {
                    Button("Done") {
                        dismiss()
                    }
                    .foregroundColor(AppColors.primaryBlue)
                }
            }
        }
    }
}

// MARK: - Preview

#Preview {
    ScrollView {
        IndexDetailSnapshotsSection(snapshotsData: IndexSnapshotsData.sampleData)
            .padding(.horizontal, AppSpacing.lg)
    }
    .background(AppColors.background)
}
