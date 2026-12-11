//
//  DonutChartView.swift
//  ios
//
//  Atom: A reusable donut/ring chart component for displaying
//  proportional data like sector allocation or portfolio distribution.
//

import SwiftUI

// MARK: - Donut Chart Segment
struct DonutChartSegment: Identifiable {
    let id: String
    let value: Double
    let color: Color
    let label: String

    init(id: String = UUID().uuidString, value: Double, color: Color, label: String) {
        self.id = id
        self.value = value
        self.color = color
        self.label = label
    }
}

// MARK: - Donut Chart View
struct DonutChartView: View {
    let segments: [DonutChartSegment]
    let lineWidth: CGFloat
    let showLabels: Bool
    /// The legend's value text per segment, when the caller rounds the set as a whole (so the
    /// legend never reads "100%" beside "<1%"). Ignored unless it has one entry per segment.
    let valueTexts: [String]?

    private var total: Double {
        segments.reduce(0) { $0 + $1.value }
    }

    init(
        segments: [DonutChartSegment],
        lineWidth: CGFloat = 24,
        showLabels: Bool = true,
        valueTexts: [String]? = nil
    ) {
        self.segments = segments
        self.lineWidth = lineWidth
        self.showLabels = showLabels
        self.valueTexts = valueTexts
    }

    var body: some View {
        HStack(spacing: AppSpacing.xl) {
            // Donut Chart
            ZStack {
                // Background ring
                Circle()
                    .stroke(
                        AppColors.cardBackgroundLight,
                        lineWidth: lineWidth
                    )

                // Segment rings
                ForEach(Array(segments.enumerated()), id: \.element.id) { index, segment in
                    DonutSegmentShape(
                        startAngle: startAngle(for: index),
                        endAngle: endAngle(for: index)
                    )
                    .stroke(
                        segment.color,
                        style: StrokeStyle(
                            lineWidth: lineWidth,
                            lineCap: .butt
                        )
                    )
                }
            }
            .rotationEffect(.degrees(-90))
            .frame(width: 100, height: 100)
            .padding(lineWidth / 2)
            // The ring repeats the legend beside it: VoiceOver reads the legend rows instead
            // (only while a legend is drawn; without one the ring stays reachable).
            .accessibilityHidden(showLabels)

            // Legend
            if showLabels {
                let texts = valueTexts?.count == segments.count ? valueTexts : nil
                VStack(alignment: .leading, spacing: AppSpacing.sm) {
                    ForEach(Array(segments.enumerated()), id: \.element.id) { index, segment in
                        DonutChartLegendItem(
                            color: segment.color,
                            label: segment.label,
                            value: segment.value / total * 100,
                            valueText: texts?[index]
                        )
                    }
                }
            }
        }
    }

    // MARK: - Angle Calculations

    private func startAngle(for index: Int) -> Angle {
        let precedingTotal = segments.prefix(index).reduce(0) { $0 + $1.value }
        return Angle(degrees: (precedingTotal / total) * 360)
    }

    private func endAngle(for index: Int) -> Angle {
        let includingTotal = segments.prefix(index + 1).reduce(0) { $0 + $1.value }
        return Angle(degrees: (includingTotal / total) * 360)
    }
}

// MARK: - Donut Segment Shape
struct DonutSegmentShape: Shape {
    let startAngle: Angle
    let endAngle: Angle

    func path(in rect: CGRect) -> Path {
        var path = Path()
        let center = CGPoint(x: rect.midX, y: rect.midY)
        let radius = min(rect.width, rect.height) / 2

        path.addArc(
            center: center,
            radius: radius,
            startAngle: startAngle,
            endAngle: endAngle,
            clockwise: false
        )

        return path
    }
}

// MARK: - Legend Item
struct DonutChartLegendItem: View {
    let color: Color
    let label: String
    let value: Double
    /// The caller's own text for the value (see `DonutChartView.valueTexts`).
    var valueText: String? = nil

    var body: some View {
        HStack(spacing: AppSpacing.sm) {
            Circle()
                .fill(color)
                .frame(width: 8, height: 8)

            Text(label)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)

            Spacer(minLength: AppSpacing.sm)

            Text(formattedValue)
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textPrimary)
        }
        // One VoiceOver stop per slice ("Technology, 44%"), not a label and a number apart.
        .accessibilityElement(children: .combine)
    }

    /// A listed segment always has positive weight (the server drops zero-value
    /// holdings before allocating), so a slice that rounds to 0 is a REAL sliver, not
    /// nothing — "0%" beside a coin the user knows they hold read as "not counted"
    /// (TestFlight 1.0 (8)). Sub-half-percent slices say so instead.
    private var formattedValue: String {
        if let valueText { return valueText }
        return value < 0.5 ? "<1%" : String(format: "%.0f%%", value)
    }
}

// MARK: - Preview
#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        VStack(spacing: AppSpacing.xxl) {
            // Standard donut chart
            DonutChartView(
                segments: [
                    DonutChartSegment(value: 42, color: AppColors.primaryBlue, label: "Tech"),
                    DonutChartSegment(value: 31, color: AppColors.bullish, label: "Finance"),
                    DonutChartSegment(value: 27, color: AppColors.alertOrange, label: "Energy")
                ]
            )
            .padding()
            .background(AppColors.cardBackground)
            .cornerRadius(AppCornerRadius.large)

            // Smaller donut chart
            DonutChartView(
                segments: [
                    DonutChartSegment(value: 65, color: AppColors.primaryBlue, label: "Tech"),
                    DonutChartSegment(value: 20, color: AppColors.bullish, label: "Healthcare"),
                    DonutChartSegment(value: 15, color: AppColors.alertOrange, label: "Finance")
                ],
                lineWidth: 16
            )
            .padding()
            .background(AppColors.cardBackground)
            .cornerRadius(AppCornerRadius.large)
        }
        .padding()
    }
}
