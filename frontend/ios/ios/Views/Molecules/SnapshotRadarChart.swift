//
//  SnapshotRadarChart.swift
//  ios
//
//  Molecule: Pentagon radar chart for Snapshot quant ratings.
//  Displays 5 snapshot categories as a filled polygon with grid rings.
//
//  The drawing is the `RadarChartView` atom (extracted 2026-12-11); this view maps the
//  stock's five ratings onto it. `radarAxes(_:)` is the one mapping — axis order, label and
//  colour — that the portfolio's Snapshots card (`PortfolioSnapshotsCard`) uses too, so both
//  radars read alike.
//

import SwiftUI

struct SnapshotRadarChart: View {
    let snapshots: [SnapshotItem]

    /// Ordered categories for the pentagon axes (clockwise from top)
    static let orderedCategories: [SnapshotCategory] = [
        .profitability,      // top
        .growth,             // upper-right
        .insidersOwnership,  // lower-right
        .financialHealth,    // lower-left
        .price               // upper-left
    ]

    /// One radar axis per category, in `orderedCategories` order. The label and its colour
    /// are the rating's own (`displayName`, `color`); an unavailable rating is a MISSING axis
    /// ("--" in `textMuted`, no dot, the polygon skips it) whatever `normalized` says.
    /// `normalized` places an available one: the stock passes rating ÷ 5, the portfolio its
    /// value-weighted mean ÷ 5.
    static func radarAxes(
        _ value: (SnapshotCategory) -> (rating: SnapshotRatingLevel, normalized: Double?)
    ) -> [RadarAxis] {
        orderedCategories.map { category in
            let entry = value(category)
            return RadarAxis(
                title: category.rawValue,
                valueLabel: entry.rating.displayName,
                valueColor: entry.rating.color,
                normalized: entry.rating.isAvailable ? entry.normalized : nil
            )
        }
    }

    /// The stock's axes: each category's rating ÷ 5; a category with no snapshot is missing.
    private var axes: [RadarAxis] {
        Self.radarAxes { category in
            let rating = snapshots.first(where: { $0.category == category })?.rating ?? .unavailable
            let normalized: Double? = Double(rating.rawValue) / 5.0
            return (rating: rating, normalized: normalized)
        }
    }

    var body: some View {
        RadarChartView(axes: axes)
    }
}

#Preview {
    SnapshotRadarChart(snapshots: SnapshotItem.sampleData)
        .padding()
        .background(AppColors.cardBackground)
}
