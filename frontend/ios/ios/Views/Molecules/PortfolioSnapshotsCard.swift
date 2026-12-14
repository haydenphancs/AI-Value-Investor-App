//
//  PortfolioSnapshotsCard.swift
//  ios
//
//  Molecule: the portfolio's Snapshots (2026-12-11; replaces the "Quality mix" bars). The
//  stock screen's five Snapshot ratings — Profitability, Growth, Price, Financial Health,
//  Insiders & Ownership — each averaged over the holdings' own ratings and weighted by value,
//  drawn as the same radar (`RadarChartView` through `SnapshotRadarChart.radarAxes`) above the
//  same star rows; each row opens onto the holdings behind it. The server decides every number
//  (the weighted mean and its 1-5 level, rounded half up); this card only draws them. A holding
//  with no rating is left out of an axis's average, never counted as a low one.
//
//  Open by default (owner 2026-12-12: "keep it default open"): an open card with nothing asked
//  yet asks ONCE — when it appears, and when the group changes under it (`shouldAutoLoad`). A
//  failed or incomplete answer is never re-asked on its own (Retry / Refresh / pull-to-refresh
//  do that), so a failing server is never asked in a loop. Closing and re-opening it re-asks by
//  `shouldLoadOnOpen`. States: loading, failed with Retry, ratings still loading with Refresh,
//  and the group-changed load button. An answer without the radar (a server from before it) is
//  the failed state — never the old bars, never sample data.
//

import SwiftUI

struct PortfolioSnapshotsCard: View {
    let quality: PortfolioQualityDTO?
    let phase: PortfolioQualityPhase
    /// Asks for the ratings (on open, on Retry / Refresh). nil hides the card's load control.
    var onLoad: (() -> Void)? = nil
    /// True only when the Diversification answer counted EVERY ticker (none "Not counted"): a
    /// stock with no quote never reaches the radar's own counts, so they alone can't say "all".
    var everyHoldingCounted: Bool = false

    @State private var isExpanded: Bool
    /// The star rows the user opened, by category.
    @State private var openAxes: Set<SnapshotCategory> = []
    @State private var showsInfo = false

    init(quality: PortfolioQualityDTO?, phase: PortfolioQualityPhase,
         onLoad: (() -> Void)? = nil, everyHoldingCounted: Bool = false,
         startsExpanded: Bool = false) {
        self.quality = quality
        self.phase = phase
        self.onLoad = onLoad
        self.everyHoldingCounted = everyHoldingCounted
        _isExpanded = State(initialValue: startsExpanded)
    }

    /// The star rows, in the stock screen's order.
    static let rowOrder: [SnapshotCategory] = [
        .profitability, .growth, .price, .financialHealth, .insidersOwnership,
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            header
            if isExpanded {
                expandedContent
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(AppSpacing.lg)
        .cardSurface(cornerRadius: AppCornerRadius.large)
        .sheet(isPresented: $showsInfo) {
            PortfolioSnapshotsInfoSheet()
        }
        // A widget or push tap tears down what this card presented (PresentationReset).
        .onPresentationReset {
            showsInfo = false
        }
        .onAppear { autoLoadIfOpen() }
        // The group (or its holdings) changed under an open card: its phase falls back to idle.
        .onChange(of: phase) { _, newPhase in
            if newPhase == .idle { autoLoadIfOpen() }
        }
    }

    /// An open card with nothing asked yet asks once (see the header comment).
    private func autoLoadIfOpen() {
        guard isExpanded, Self.shouldAutoLoad(phase: phase) else { return }
        onLoad?()
    }

    private var header: some View {
        Button {
            isExpanded.toggle()
            if isExpanded, Self.shouldLoadOnOpen(phase: phase, quality: quality) {
                onLoad?()
            }
        } label: {
            HStack(alignment: .center, spacing: AppSpacing.sm) {
                VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                    Text("Snapshots")
                        .font(AppTypography.headingSmall)
                        .foregroundColor(AppColors.textPrimary)
                    Text(Self.subtitleText(phase: phase, quality: quality,
                                           everyHoldingCounted: everyHoldingCounted))
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: AppSpacing.sm)
                Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                    .font(AppTypography.iconXS)
                    .foregroundColor(AppColors.textMuted)
                    .accessibilityHidden(true)
            }
            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(.isHeader)
        .accessibilityHint(isExpanded ? "Hides the portfolio Snapshots" : "Shows the portfolio Snapshots")
    }

    @ViewBuilder
    private var expandedContent: some View {
        switch phase {
        case .loading:
            HStack(spacing: AppSpacing.sm) {
                ProgressView()
                Text("Reading each holding's Snapshot ratings…")
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .accessibilityElement(children: .combine)
        case .failed:
            failedContent
        case .idle:
            // The group changed (or its holdings did) while this was open.
            retryButton(title: "Load the Snapshots")
        case .loaded:
            if let quality {
                if let axes = quality.snapshotAxes {
                    loadedContent(quality, axes: axes)
                } else {
                    failedContent
                }
            } else {
                Text("Snapshot ratings need at least two holdings with a value.")
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var failedContent: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            Text("Couldn't load the Snapshots.")
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            retryButton(title: "Retry")
        }
    }

    private func retryButton(title: String) -> some View {
        Button {
            onLoad?()
        } label: {
            Text(title)
                .font(AppTypography.labelEmphasis)
                .foregroundColor(AppColors.textPrimary)
                .padding(.horizontal, AppSpacing.lg)
                .padding(.vertical, AppSpacing.sm)
                .background(AppColors.cardBackgroundLight)
                .clipShape(Capsule())
        }
        .buttonStyle(.plain)
        .disabled(onLoad == nil)
    }

    private func loadedContent(_ quality: PortfolioQualityDTO, axes: [PortfolioSnapshotAxis]) -> some View {
        let byCategory = Self.axesByCategory(axes)
        return VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // The star rows below say the same for VoiceOver, row by row.
            RadarChartView(axes: Self.radarAxes(byCategory))
                .padding(.bottom, -AppSpacing.md)
                .padding(.bottom, -AppSpacing.sm)
                .accessibilityHidden(true)
            VStack(spacing: 0) {
                ForEach(Self.rowOrder, id: \.self) { category in
                    axisRow(category, axis: byCategory[category])
                }
            }
            Text(Self.coverageText(quality))
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
                .fixedSize(horizontal: false, vertical: true)
            if quality.isIncomplete {
                // Not read in time is not "no rating": say so, and ask again on Refresh.
                VStack(alignment: .leading, spacing: AppSpacing.sm) {
                    Text(Self.pendingText(quality.pendingCount))
                        .font(AppTypography.bodySmall)
                        .foregroundColor(AppColors.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                    retryButton(title: "Refresh")
                }
            }
            Button {
                showsInfo = true
            } label: {
                Text("What's this?")
                    .font(AppTypography.labelEmphasis)
                    .foregroundColor(AppColors.primaryBlue)
                    .frame(minHeight: 44, alignment: .leading)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityHint("Explains how the portfolio Snapshots are worked out")
        }
    }

    // MARK: - Star rows

    private func axisRow(_ category: SnapshotCategory, axis: PortfolioSnapshotAxis?) -> some View {
        let rating = Self.ratingLevel(axis)
        let holdings = axis?.holdings ?? []
        let canOpen = !holdings.isEmpty
        let isOpen = canOpen && openAxes.contains(category)
        return VStack(alignment: .leading, spacing: 0) {
            Button {
                guard canOpen else { return }
                withAnimation(.easeInOut(duration: 0.25)) {
                    if openAxes.contains(category) {
                        openAxes.remove(category)
                    } else {
                        openAxes.insert(category)
                    }
                }
            } label: {
                HStack(spacing: AppSpacing.md) {
                    SnapshotRatingIndicator(category: category, rating: rating)
                        .accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(category.rawValue)
                            .font(AppTypography.bodySmall)
                            .foregroundColor(AppColors.textPrimary)
                            .fixedSize(horizontal: false, vertical: true)
                        SnapshotStarRating(rating: rating, starSize: 10)
                            .accessibilityHidden(true)
                    }
                    Spacer(minLength: AppSpacing.sm)
                    Text(Self.axisRatingText(axis))
                        .font(AppTypography.captionEmphasis)
                        .foregroundColor(rating.isAvailable ? rating.color : AppColors.textMuted)
                        .multilineTextAlignment(.trailing)
                        .fixedSize(horizontal: false, vertical: true)
                    if canOpen {
                        Image(systemName: isOpen ? "chevron.up" : "chevron.down")
                            .font(AppTypography.iconXS).fontWeight(.semibold)
                            .foregroundColor(AppColors.textMuted)
                            .accessibilityHidden(true)
                    }
                }
                .padding(.vertical, AppSpacing.md)
                .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityElement(children: .combine)
            .accessibilityHint(canOpen ? (isOpen ? "Hides the holdings behind this rating"
                                                 : "Shows the holdings behind this rating") : "")

            if isOpen, let axis {
                holdingsList(axis)
            }

            Rectangle()
                .fill(AppColors.divider)
                .frame(height: 1)
                .accessibilityHidden(true)
        }
    }

    /// Every holding the server listed for this axis, largest first: its share of the value
    /// and its own rating ("Not rated" for a fund, a coin, or a rating that couldn't be read or
    /// rests on too little data; "Loading" for one not read in time).
    private func holdingsList(_ axis: PortfolioSnapshotAxis) -> some View {
        let texts = DiversificationCard.percentTexts(axis.holdings.map { $0.weightPct ?? .nan })
        return VStack(alignment: .leading, spacing: AppSpacing.sm) {
            ForEach(Array(axis.holdings.enumerated()), id: \.element.id) { index, holding in
                HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
                    Text("\(holding.ticker) · \(texts[index])")
                        .font(AppTypography.labelSmall)
                        .foregroundColor(AppColors.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: AppSpacing.sm)
                    Text(Self.holdingRatingText(holding))
                        .font(AppTypography.labelSmallEmphasis)
                        .foregroundColor(Self.holdingRatingColor(holding))
                        .multilineTextAlignment(.trailing)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .accessibilityElement(children: .combine)
            }
        }
        .padding(.bottom, AppSpacing.md)
        .transition(.opacity)
    }

    // MARK: - Mapping (pure)

    /// The server's axis key for each category (`RADAR_AXES` in portfolio_insights_service.py).
    static func category(forAxisKey key: String) -> SnapshotCategory? {
        switch key {
        case "profitability": return .profitability
        case "growth": return .growth
        case "price": return .price
        case "health": return .financialHealth
        case "ownership": return .insidersOwnership
        default: return nil
        }
    }

    /// The drawable axes by category (the first of a repeated key wins).
    static func axesByCategory(_ axes: [PortfolioSnapshotAxis]) -> [SnapshotCategory: PortfolioSnapshotAxis] {
        var out: [SnapshotCategory: PortfolioSnapshotAxis] = [:]
        for axis in axes {
            guard let category = category(forAxisKey: axis.key), out[category] == nil else { continue }
            out[category] = axis
        }
        return out
    }

    /// The axis's level as the stock screen names it; `.unavailable` ("--", grey stars, no
    /// radar point) when nothing is rated on it or the axis did not arrive.
    static func ratingLevel(_ axis: PortfolioSnapshotAxis?) -> SnapshotRatingLevel {
        guard let axis, axis.score != nil else { return .unavailable }
        return SnapshotRatingLevel(rawValue: axis.level) ?? .unavailable
    }

    /// The radar: each axis at its weighted mean ÷ 5, labelled and coloured by its level; an
    /// axis with nothing rated is missing (`SnapshotRadarChart.radarAxes` draws "--").
    static func radarAxes(_ byCategory: [SnapshotCategory: PortfolioSnapshotAxis]) -> [RadarAxis] {
        SnapshotRadarChart.radarAxes { category in
            let axis = byCategory[category]
            let normalized: Double? = axis?.score.map { $0 / 5.0 }
            return (rating: ratingLevel(axis), normalized: normalized)
        }
    }

    static func axisRatingText(_ axis: PortfolioSnapshotAxis?) -> String {
        let rating = ratingLevel(axis)
        if rating.isAvailable { return rating.displayName }
        // Nothing rated YET is not "no rating": its holdings are still loading (Refresh).
        if let axis, axis.pending > 0 { return "Loading" }
        return "Not rated"
    }

    static func holdingRatingText(_ holding: PortfolioSnapshotHolding) -> String {
        if holding.isPending { return "Loading" }
        guard let level = SnapshotRatingLevel(rawValue: holding.rating), level.isAvailable else {
            return "Not rated"
        }
        return level.displayName
    }

    static func holdingRatingColor(_ holding: PortfolioSnapshotHolding) -> Color {
        guard !holding.isPending, let level = SnapshotRatingLevel(rawValue: holding.rating),
              level.isAvailable else { return AppColors.textMuted }
        return level.color
    }

    /// What the radar covers. Its base is the CONSIDERED holdings (the largest few when there
    /// are more), so a capped list says so before it gives the share.
    static func coverageText(_ quality: PortfolioQualityDTO) -> String {
        var parts: [String] = []
        let capped = quality.considered < quality.scored
        if capped {
            let holdings = quality.considered == 1 ? "holding" : "holdings"
            let share = DiversificationCard.shareText(quality.consideredValuePct, isWhole: false)
            parts.append("Read for your \(quality.considered) largest \(holdings) (\(share) of value).")
        }
        if !quality.radarHasAnyRating {
            // Ratings still loading are not "none": they may arrive on Refresh.
            let yet = quality.pendingCount > 0 ? " yet" : ""
            parts.append(capped ? "None of them has a Snapshot rating to show\(yet)."
                                : "None of your holdings has a Snapshot rating to show\(yet).")
        } else if let pct = quality.radarRatedValuePct, pct.isFinite, pct >= 0 {
            let covered = DiversificationCard.shareText(pct, isWhole: quality.radarCoversEveryHolding)
            parts.append(capped ? "Ratings cover \(covered) of their value."
                                : "Ratings cover \(covered) of your holdings' value.")
        }
        parts.append("ETFs, funds and coins have no Snapshot rating. A rating that couldn't be read, or rests on too little data, shows as Not rated.")
        return parts.joined(separator: " ")
    }

    /// Without a tap, only a card with nothing asked yet asks — never a failed or incomplete one.
    static func shouldAutoLoad(phase: PortfolioQualityPhase) -> Bool {
        phase == .idle
    }

    static let defaultSubtitle = "Your stocks' Snapshot ratings, weighted by value"
    static let allStocksSubtitle = "All your stocks' Snapshot ratings, weighted by value"

    /// The header's subtitle. "All" only when it is true: a complete radar answer that read
    /// every holding (none past the server's largest-holdings cap), rated at least one, and
    /// left no ticker "Not counted" (a stock with no quote is dropped before the radar's counts,
    /// so `considered == scored` alone can't say it). Over a capped answer it names the holdings
    /// it read; before an answer it claims nothing.
    static func subtitleText(phase: PortfolioQualityPhase, quality: PortfolioQualityDTO?,
                             everyHoldingCounted: Bool) -> String {
        guard phase == .loaded, let quality, !quality.isIncomplete,
              quality.radarHasAnyRating else { return defaultSubtitle }
        if quality.considered == quality.scored, everyHoldingCounted { return allStocksSubtitle }
        if quality.considered >= 2, quality.considered < quality.scored {
            return "Your \(quality.considered) largest holdings' Snapshot ratings, weighted by value"
        }
        return defaultSubtitle
    }

    /// Opening the card asks for the ratings when there are none yet, the last ask failed, or
    /// the last answer was incomplete (ratings still loading, or no radar) — never again for a
    /// complete answer.
    static func shouldLoadOnOpen(phase: PortfolioQualityPhase, quality: PortfolioQualityDTO?) -> Bool {
        switch phase {
        case .idle, .failed: return true
        case .loaded: return quality?.isIncomplete == true
        case .loading: return false
        }
    }

    static func pendingText(_ count: Int) -> String {
        count == 1
            ? "1 rating is still loading. Refresh in a moment to read it."
            : "\(count) ratings are still loading. Refresh in a moment to read them."
    }
}

// MARK: - What's this?

/// How the portfolio Snapshots are worked out. Descriptive only: what the numbers are, never
/// what to do with them.
struct PortfolioSnapshotsInfoSheet: View {
    @Environment(\.dismiss) private var dismiss

    static let paragraphs: [String] = [
        "Each axis is the average of your stocks' own Snapshot ratings, weighted by value: the same 1-5 ratings each stock's detail screen shows. A holding worth twice as much counts twice as much.",
        "A holding with no rating on an axis is left out of that axis's average. ETFs, funds and coins have no Snapshot rating. A rating that couldn't be read, or that rests on too little data (a Price rating that compares fewer than two multiples with peers, or an Insiders & Ownership rating read during a data outage), is left out too and shows as Not rated, even where the stock's own screen shows one. When you hold many stocks, your largest holdings are read, and the card says how much of the value they cover.",
        "The level on each axis (High, Solid, Moderate, Soft or Low) is that average rounded to the nearest whole rating. Tap a row to see each holding's own rating.",
        "Price compares each stock's valuation multiples, such as P/E, with its peers'. High means lower multiples than its peers. It is not a fair value and not a view on where a price is going.",
        "These ratings describe your holdings. They are not personalized investment advice.",
    ]

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: AppSpacing.lg) {
                    ForEach(Array(Self.paragraphs.enumerated()), id: \.offset) { _, paragraph in
                        Text(paragraph)
                            .font(AppTypography.body)
                            .foregroundColor(AppColors.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(AppSpacing.lg)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .background(AppColors.background)
            .navigationTitle("Portfolio Snapshots")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") {
                        dismiss()
                    }
                    .foregroundColor(AppColors.primaryBlue)
                }
            }
        }
    }
}

// MARK: - Previews

/// Illustrative answers for the previews only. A failed load never shows any of this.
private enum PortfolioSnapshotsPreviewData {
    /// (ticker, share of the considered value, rating per axis in `snapshotAxisKeys` order).
    static let rows: [(String, Double, [Int])] = [
        ("NVDA", 34.0, [5, 5, 2, 5, 3]),
        ("INTC", 22.0, [2, 1, 4, 3, 3]),
        ("AAPL", 20.0, [5, 3, 2, 4, 3]),
        ("SPY", 14.0, [0, 0, 0, 0, 0]),
        ("BTC", 10.0, [0, 0, 0, 0, 0]),
    ]

    static func answer(pendingTicker: String? = nil) -> PortfolioQualityDTO {
        var axes: [QualityAxisDTO] = []
        for (index, key) in PortfolioQualityDTO.snapshotAxisKeys.enumerated() {
            var holdings: [QualityAxisHoldingDTO] = []
            var weighted = 0.0
            var weights = 0.0
            var pending = 0
            for (ticker, weight, ratings) in rows {
                let isPending = ticker == pendingTicker
                let rating = isPending ? 0 : ratings[index]
                pending += isPending ? 1 : 0
                holdings.append(QualityAxisHoldingDTO(ticker: ticker, weightPct: weight,
                                                      rating: rating, pending: isPending))
                if rating > 0 {
                    weighted += weight * Double(rating)
                    weights += weight
                }
            }
            let score: Double? = weights > 0 ? weighted / weights : nil
            axes.append(QualityAxisDTO(
                key: key, label: key, score: score,
                level: score.map { Int(($0 + 0.5).rounded(.down)) } ?? 0,
                ratedValuePct: weights, pending: pending, holdings: holdings
            ))
        }
        return PortfolioQualityDTO(
            computedAt: "2026-12-11T15:00:00+00:00", considered: 5, scored: 5,
            consideredValuePct: 100.0, dimensions: [], axes: axes,
            radarRatedValuePct: pendingTicker == nil ? 76.0 : 54.0
        )
    }

    /// An answer from a server that predates the radar: drawn as the failed state.
    static let withoutRadar = PortfolioQualityDTO(
        computedAt: "2026-12-11T15:00:00+00:00", considered: 5, scored: 5,
        consideredValuePct: 100.0, dimensions: []
    )
}

#Preview("Loaded") {
    ScrollView {
        PortfolioSnapshotsCard(quality: PortfolioSnapshotsPreviewData.answer(), phase: .loaded,
                               onLoad: {}, everyHoldingCounted: true, startsExpanded: true)
            .padding()
    }
    .background(AppColors.background)
}

#Preview("Ratings still loading") {
    ScrollView {
        PortfolioSnapshotsCard(quality: PortfolioSnapshotsPreviewData.answer(pendingTicker: "INTC"),
                               phase: .loaded, onLoad: {}, startsExpanded: true)
            .padding()
    }
    .background(AppColors.background)
}

#Preview("Failed, no radar, idle") {
    ScrollView {
        VStack(spacing: AppSpacing.lg) {
            PortfolioSnapshotsCard(quality: nil, phase: .failed, onLoad: {}, startsExpanded: true)
            PortfolioSnapshotsCard(quality: PortfolioSnapshotsPreviewData.withoutRadar, phase: .loaded,
                                   onLoad: {}, startsExpanded: true)
            PortfolioSnapshotsCard(quality: nil, phase: .idle, onLoad: {})
        }
        .padding()
    }
    .background(AppColors.background)
}

#Preview("What's this?") {
    PortfolioSnapshotsInfoSheet()
}
