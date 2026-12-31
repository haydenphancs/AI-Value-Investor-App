//
//  ReportForecastChart.swift
//  ios
//
//  Molecule: Revenue forecast bar chart with EPS line overlay. Now a FALLBACK —
//  the Future Forecast module shows the inline ReportEarningsTimelinePanel when
//  the report carries annual_timeline; this renders only for older reports that
//  predate it. Company Guidance was lifted up to ReportFutureForecastSection so
//  it shows in both paths.
//

import SwiftUI
import Charts

struct ReportForecastChart: View {
    let forecast: ReportRevenueForecast

    /// Scale EPS values into the revenue axis range so dots sit inside the bars.
    ///
    /// Uses MAGNITUDES with a floor of 1, which the mainline `EarningsTimelineChart`
    /// already does (`maxAbsRevenue` / `maxAbsEPS`). The plain `max()` here had two
    /// failure modes on real companies, and this chart is still live for every saved
    /// report that predates the `annual_timeline` payload:
    ///
    ///   * **max EPS == 0** (a company with no EPS estimates on any projected year):
    ///     `max()` returns 0.0, not nil, so the fallback never fired and the divide
    ///     produced `+inf`. Each point then plotted `0 * inf` = **NaN**, and NaN in a
    ///     Swift Charts value is undefined behaviour — a blank or broken plot.
    ///   * **max EPS < 0** (every projected year at a loss — routine for
    ///     pre-profitability names): the factor went NEGATIVE, mirroring the entire
    ///     EPS series so losses rendered as gains above the axis.
    private var epsScaleFactor: Double {
        let maxRevenue = max(forecast.projections.map { abs($0.revenue) }.max() ?? 1, 1)
        let maxEPS = max(forecast.projections.map { abs($0.eps) }.max() ?? 1, 1)
        // Place highest EPS dot at ~70% of max bar height
        return (maxRevenue * 0.70) / maxEPS
    }

    /// What VoiceOver and Audio Graphs read: the labels printed at each bar and dot, never the
    /// height the EPS line is drawn at (`epsScaleFactor`). The server sends 0 for a year with no
    /// estimate, so a 0 is not said.
    private var spokenYears: [SpokenPeriod] {
        forecast.projections.map { year in
            SpokenPeriod(year.period, [
                .onScale("Revenue", year.revenue == 0 ? nil : year.revenue) { _ in year.revenueLabel },
                .rescaled("EPS", year.eps == 0 ? nil : year.eps) { _ in year.epsLabel },
            ])
        }
    }

    /// A revenue on the bars' axis as its bar prints it: the number alone does not carry its unit.
    private func revenueText(_ value: Double) -> String {
        forecast.projections.first { $0.revenue == value }?.revenueLabel ?? String(format: "%.1f", value)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Chart
            Chart {
                // Revenue bars
                ForEach(forecast.projections) { projection in
                    BarMark(
                        x: .value("Period", projection.period),
                        y: .value("Revenue", projection.revenue),
                        width: .ratio(0.4)
                    )
                    .foregroundStyle(
                        projection.isForecast
                            ? AppColors.primaryBlue.opacity(0.6)
                            : AppColors.primaryBlue
                    )
                    .cornerRadius(AppCornerRadius.small)
                    .annotation(position: .top, spacing: 4) {
                        VStack(spacing: 1) {
                            if let yoy = projection.revenueYoYText {
                                Text(yoy)
                                    .font(AppTypography.caption)
                                    .foregroundColor(projection.revenueYoYColor)
                            }
                            Text(projection.revenueLabel)
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.textSecondary)
                        }
                    }
                }
                
                // EPS line (scaled to revenue axis) - as a continuous series
                ForEach(forecast.projections) { projection in
                    LineMark(
                        x: .value("Period", projection.period),
                        y: .value("EPS", projection.eps * epsScaleFactor)
                    )
                    .foregroundStyle(AppColors.accentYellow)
                    .lineStyle(StrokeStyle(lineWidth: 2))
                    .interpolationMethod(.linear)
                }
                
                // EPS dots
                ForEach(forecast.projections) { projection in
                    PointMark(
                        x: .value("Period", projection.period),
                        y: .value("EPS", projection.eps * epsScaleFactor)
                    )
                    .foregroundStyle(AppColors.accentYellow)
                    .symbolSize(40)
                    .annotation(position: .bottom, spacing: 4) {
                        VStack(spacing: 1) {
                            Text(projection.epsLabel)
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.accentYellow)
                            if let yoy = projection.epsYoYText {
                                Text(yoy)
                                    .font(AppTypography.caption)
                                    .foregroundColor(projection.epsYoYColor)
                            }
                        }
                    }
                }
            }
            .chartYAxis(.hidden)
            .chartXAxis {
                AxisMarks(values: .automatic) { _ in
                    AxisValueLabel()
                        .font(AppTypography.caption)
                        .foregroundStyle(AppColors.textSecondary)
                }
            }
            .chartSpeaks(spokenYears, scale: "Revenue", format: revenueText)
            .frame(height: 140)

            // Legend row
            HStack(spacing: AppSpacing.lg) {
                HStack(spacing: AppSpacing.xs) {
                    RoundedRectangle(cornerRadius: 2)
                        .fill(AppColors.primaryBlue)
                        .frame(width: 12, height: 12)
                    Text("Revenue")
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textSecondary)
                }

                HStack(spacing: AppSpacing.xs) {
                    Circle()
                        .fill(AppColors.accentYellow)
                        .frame(width: 8, height: 8)
                    Text("EPS")
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textSecondary)
                }
            }
            .frame(maxWidth: .infinity)
        }
    }
}

#Preview {
    ReportForecastChart(forecast: TickerReportData.sampleOracle.revenueForecast)
        .padding()
        .background(AppColors.cardBackground)
}
