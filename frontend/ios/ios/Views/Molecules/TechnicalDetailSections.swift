//
//  TechnicalDetailSections.swift
//  ios
//
//  Section cards for Technical Analysis Detail view
//

import SwiftUI

// MARK: - Moving Averages Section
struct MovingAveragesSection: View {
    let indicators: [MovingAverageIndicator]
    let summary: IndicatorSummary

    var body: some View {
        TechnicalSectionCard(title: "Moving Averages") {
            VStack(spacing: 0) {
                // Summary badges
                HStack {
                    IndicatorSummaryBadges(summary: summary)
                    Spacer()
                }
                .padding(.bottom, AppSpacing.md)

                // Indicator rows
                ForEach(indicators) { indicator in
                    TechnicalIndicatorRow(
                        name: indicator.name,
                        value: indicator.formattedValue,
                        signal: indicator.signal,
                        isComputed: indicator.value != nil
                    )

                    if indicator.id != indicators.last?.id {
                        Divider()
                            .overlay(AppColors.cardBackgroundLight)
                    }
                }
            }
        }
    }
}

// MARK: - Oscillators Section
struct OscillatorsSection: View {
    let indicators: [OscillatorIndicator]
    let summary: IndicatorSummary

    var body: some View {
        TechnicalSectionCard(title: "Oscillators") {
            VStack(spacing: 0) {
                // Summary badges
                HStack {
                    IndicatorSummaryBadges(summary: summary)
                    Spacer()
                }
                .padding(.bottom, AppSpacing.md)

                // Indicator rows
                ForEach(indicators) { indicator in
                    TechnicalIndicatorRow(
                        name: indicator.name,
                        value: indicator.formattedValue,
                        signal: indicator.signal,
                        isComputed: indicator.value != nil
                    )

                    if indicator.id != indicators.last?.id {
                        Divider()
                            .overlay(AppColors.cardBackgroundLight)
                    }
                }
            }
        }
    }
}

// MARK: - Empty level note
/// What a level card says when the backend sent no levels. It used to render a bare
/// title (developer, 2026-09-21: *"check fibonacci retracement? i don't see any"*): the
/// crypto price source has no intraday high/low, so classic pivots — and the support /
/// resistance derived from them — cannot be computed honestly. Say so.
struct TechnicalLevelsUnavailableNote: View {
    var reason: String = "Needs a finished day\u{2019}s high and low price, which we don\u{2019}t have for this asset."

    var body: some View {
        Text(reason)
            .font(AppTypography.caption)
            .foregroundColor(AppColors.textMuted)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.vertical, AppSpacing.sm)
    }
}

// MARK: - Pivot Points Section
struct PivotPointsSection: View {
    let pivotData: PivotPointsData

    var body: some View {
        TechnicalSectionCard(title: "Pivot Points", subtitle: pivotData.method) {
            VStack(spacing: 0) {
                if pivotData.levels.isEmpty {
                    TechnicalLevelsUnavailableNote()
                }
                ForEach(pivotData.levels) { level in
                    PivotPointRow(
                        name: level.name,
                        value: level.formattedValue,
                        valueColor: level.valueColor
                    )

                    if level.id != pivotData.levels.last?.id {
                        Divider()
                            .overlay(AppColors.cardBackgroundLight)
                    }
                }
            }
        }
    }
}

// MARK: - Volume Analysis Section
struct VolumeAnalysisSection: View {
    let volumeData: VolumeAnalysisData

    var body: some View {
        TechnicalSectionCard(title: "Volume Analysis") {
            VStack(spacing: AppSpacing.md) {
                // Volume cards
                HStack(spacing: AppSpacing.md) {
                    VolumeCard(
                        title: "Current Volume",
                        value: volumeData.formattedCurrentVolume,
                        subtitle: volumeData.formattedVolumeChange,
                        subtitleColor: volumeData.volumeChangeColor
                    )

                    VolumeCard(
                        title: "Avg Volume (30d)",
                        value: volumeData.formattedAvgVolume,
                        subtitle: "Daily Average",
                        subtitleColor: AppColors.textMuted
                    )
                }

                Divider()
                    .overlay(AppColors.cardBackgroundLight)

                // Volume metrics
                VolumeMetricRow(
                    label: "Volume Trend",
                    value: volumeData.volumeTrend.rawValue,
                    valueColor: volumeData.volumeTrend.color,
                    showArrow: volumeData.volumeTrend != .stable,
                    isUp: volumeData.volumeTrend == .increasing
                )

                Divider()
                    .overlay(AppColors.cardBackgroundLight)

                VolumeMetricRow(
                    label: "OBV",
                    value: volumeData.formattedOBV,
                    valueColor: volumeData.obvColor
                )

                // MFI needs intraday high/low. Where the price source has none the
                // backend flags it unknown and the wire still carries a 50.0 for the
                // non-Optional Double — rendering that would state a confident
                // "Neutral 50" that was never measured. Hide the row instead.
                if volumeData.moneyFlowIndexKnown {
                    Divider()
                        .overlay(AppColors.cardBackgroundLight)

                    VolumeMetricRow(
                        label: "Money Flow Index",
                        value: volumeData.formattedMFI,
                        valueColor: AppColors.textPrimary
                    )
                }
            }
        }
    }
}

// MARK: - Volume Card
struct VolumeCard: View {
    let title: String
    let value: String
    let subtitle: String
    let subtitleColor: Color

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xs) {
            Text(title)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)

            Text(value)
                .font(AppTypography.titleCompact)
                .fontWeight(.bold)
                .foregroundColor(AppColors.textPrimary)

            Text(subtitle)
                .font(AppTypography.caption)
                .foregroundColor(subtitleColor)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(AppSpacing.md)
        .cardSurface(AppColors.cardBackgroundNested, cornerRadius: AppCornerRadius.medium)  // nested in a card: light edge free, dark separates by surface
    }
}

// MARK: - Fibonacci Retracement Section
struct FibonacciRetracementSection: View {
    let fibData: FibonacciRetracementData

    var body: some View {
        TechnicalSectionCard(title: "Fibonacci Retracement", subtitle: fibData.timeframe) {
            VStack(spacing: 0) {
                if fibData.levels.isEmpty {
                    // Drawn from closing extremes when there is no intraday range, so an
                    // empty card now means a flat or too-short 52-week window.
                    TechnicalLevelsUnavailableNote(
                        reason: "Not enough 52-week price range to draw a retracement."
                    )
                }
                ForEach(fibData.levels) { level in
                    FibonacciLevelRow(
                        percentage: level.percentage,
                        value: level.formattedValue,
                        isKeyLevel: level.isKey
                    )

                    if level.id != fibData.levels.last?.id {
                        Divider()
                            .overlay(AppColors.cardBackgroundLight)
                    }
                }
            }
        }
    }
}

// MARK: - Key Support & Resistance Section
struct SupportResistanceSection: View {
    let srData: SupportResistanceData

    var body: some View {
        TechnicalSectionCard(title: "Key Support & Resistance") {
            VStack(spacing: AppSpacing.md) {
                if srData.resistanceLevels.isEmpty && srData.supportLevels.isEmpty {
                    TechnicalLevelsUnavailableNote()
                }
                // Resistance levels
                if !srData.resistanceLevels.isEmpty {
                VStack(alignment: .leading, spacing: AppSpacing.xs) {
                    Text("Resistance Levels")
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)

                    ForEach(srData.resistanceLevels) { level in
                        SupportResistanceLevelRow(
                            name: level.name,
                            value: level.value,
                            strength: level.strength
                        )

                        if level.id != srData.resistanceLevels.last?.id {
                            Divider()
                                .overlay(AppColors.cardBackgroundLight)
                        }
                    }
                }
                }

                // Current price
                HStack {
                    Spacer()
                    VStack(spacing: AppSpacing.xxs) {
                        Text(srData.formattedCurrentPrice)
                            .font(AppTypography.titleCompact)
                            .fontWeight(.bold)
                            .foregroundColor(AppColors.textPrimary)

                        Text("Current Price")
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textMuted)
                    }
                    Spacer()
                }
                .padding(.vertical, AppSpacing.md)
                .cardSurface(AppColors.cardBackgroundNested, cornerRadius: AppCornerRadius.medium)  // nested in a card: light edge free, dark separates by surface

                // Support levels
                if !srData.supportLevels.isEmpty {
                VStack(alignment: .leading, spacing: AppSpacing.xs) {
                    Text("Support Levels")
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)

                    ForEach(srData.supportLevels) { level in
                        SupportResistanceLevelRow(
                            name: level.name,
                            value: level.value,
                            strength: level.strength
                        )

                        if level.id != srData.supportLevels.last?.id {
                            Divider()
                                .overlay(AppColors.cardBackgroundLight)
                        }
                    }
                }
                }
            }
        }
    }
}

// MARK: - Generic Section Card
struct TechnicalSectionCard<Content: View>: View {
    let title: String
    let subtitle: String?
    let content: Content

    init(title: String, subtitle: String? = nil, @ViewBuilder content: () -> Content) {
        self.title = title
        self.subtitle = subtitle
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            // Header
            HStack {
                Text(title)
                    .font(AppTypography.headingSmall)
                    .foregroundColor(AppColors.textPrimary)

                Spacer()

                if let subtitle = subtitle {
                    Text(subtitle)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                }
            }

            content
        }
        .padding(AppSpacing.lg)
        .cardSurface(cornerRadius: AppCornerRadius.large)
    }
}

#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        ScrollView {
            VStack(spacing: AppSpacing.lg) {
                MovingAveragesSection(
                    indicators: Array(MovingAverageIndicator.sampleData.prefix(3)),
                    summary: MovingAverageIndicator.sampleSummary
                )

                OscillatorsSection(
                    indicators: Array(OscillatorIndicator.sampleData.prefix(3)),
                    summary: OscillatorIndicator.sampleSummary
                )

                PivotPointsSection(pivotData: PivotPointsData.sampleData)

                VolumeAnalysisSection(volumeData: VolumeAnalysisData.sampleData)

                FibonacciRetracementSection(fibData: FibonacciRetracementData.sampleData)

                SupportResistanceSection(srData: SupportResistanceData.sampleData)
            }
            .padding()
        }
    }
}
