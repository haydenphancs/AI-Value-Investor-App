//
//  ETFDetailSnapshotsSection.swift
//  ios
//
//  Organism: Snapshots section for ETF Detail with rich expandable cards
//  Categories: Identity & Rating, Strategy, Net Yield, Holdings & Risk
//

import SwiftUI

struct ETFDetailSnapshotsSection: View {
    let etfData: ETFDetailData
    var onDeepResearchTap: (() -> Void)?
    @State private var showInfoSheet: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Section title with info button
            HStack {
                Text("Snapshots")
                    .font(AppTypography.heading)
                    .foregroundColor(AppColors.textPrimary)

                Spacer()

                Button(action: {
                    showInfoSheet = true
                }) {
                    Text("What's Snapshots?")
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                }
                .buttonStyle(PlainButtonStyle())
            }

            // Snapshot cards
            VStack(spacing: 0) {
                ETFIdentityRatingCard(etfData: etfData)
                ETFStrategyCard(strategy: etfData.strategy)
                ETFNetYieldCard(netYield: etfData.netYield, symbol: etfData.symbol)
                ETFHoldingsRiskCard(holdingsRisk: etfData.holdingsRisk, symbol: etfData.symbol)
            }

            // AI Deep Research button
            AIDeepResearchButton {
                onDeepResearchTap?()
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
            ETFSnapshotsInfoSheet()
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
    }
}

// MARK: - Snapshot Card Header (shared expandable header)

struct ETFSnapshotCardHeader: View {
    let category: ETFSnapshotCategory
    let isExpanded: Bool
    var onTap: (() -> Void)?

    var body: some View {
        Button(action: {
            onTap?()
        }) {
            HStack(spacing: AppSpacing.md) {
                ZStack {
                    RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                        .fill(category.iconColor.opacity(0.15))
                        .frame(width: 36, height: 36)

                    Image(systemName: category.iconName)
                        .font(AppTypography.iconDefault).fontWeight(.semibold)
                        .foregroundColor(category.iconColor)
                }

                Text(category.rawValue)
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundColor(AppColors.textPrimary)

                Spacer()

                Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                    .font(AppTypography.iconXS).fontWeight(.semibold)
                    .foregroundColor(AppColors.textMuted)
            }
            .padding(.vertical, AppSpacing.md)
            .contentShape(Rectangle())
        }
        .buttonStyle(PlainButtonStyle())
    }
}

// MARK: - 1. Identity & Rating Card

struct ETFIdentityRatingCard: View {
    let etfData: ETFDetailData
    @State private var isExpanded: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ETFSnapshotCardHeader(
                category: .identityAndRating,
                isExpanded: isExpanded,
                onTap: {
                    withAnimation(.easeInOut(duration: 0.2)) {
                        isExpanded.toggle()
                    }
                }
            )

            if isExpanded {
                VStack(alignment: .leading, spacing: AppSpacing.md) {
                    // Top row: Symbol + Name | Price
                    HStack(alignment: .top) {
                        VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                            Text(etfData.symbol)
                                .font(AppTypography.titleLarge)
                                .foregroundColor(AppColors.textPrimary)
                            Text(etfData.name)
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.textSecondary)
                                .lineLimit(2)
                        }

                        Spacer()

                        Text(etfData.formattedPrice)
                            .font(AppTypography.title)
                            .foregroundColor(AppColors.textPrimary)
                    }

                    // Tags row (same style as Strategy tags)
                    HStack(spacing: AppSpacing.sm) {
                        ETFSnapshotTag(text: "Score: \(etfData.identityRating.score)/\(etfData.identityRating.maxScore)")
                        ETFSnapshotTag(text: etfData.identityRating.volatilityLabel)
                    }
                }
                .padding(.bottom, AppSpacing.md)
            }

            // `divider`, not `cardBackgroundLight`: these sit inside `cardBackgroundNested`
            // cards, and those two tokens share the #252B3B DARK arm — so the hairline was
            // 1.0000:1 and drew nothing there. `divider` is alpha over whatever it sits on,
            // so it separates on both arms regardless of which card hosts it.
            Rectangle()
                .fill(AppColors.divider)
                .frame(height: 1)
        }
    }
}

// MARK: - 2. Strategy Card

struct ETFStrategyCard: View {
    let strategy: ETFStrategy
    @State private var isExpanded: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ETFSnapshotCardHeader(
                category: .strategy,
                isExpanded: isExpanded,
                onTap: {
                    withAnimation(.easeInOut(duration: 0.2)) {
                        isExpanded.toggle()
                    }
                }
            )

            if isExpanded {
                VStack(alignment: .leading, spacing: AppSpacing.md) {
                    // The hook
                    Text("\"\(strategy.hook)\"")
                        .font(AppTypography.body)
                        .foregroundColor(AppColors.textSecondary)
                        .italic()
                        .lineSpacing(4)
                        .fixedSize(horizontal: false, vertical: true)

                    // Tags: known facts only, so there may be none (an empty row would leave a gap).
                    if !strategy.tags.isEmpty {
                        HStack(spacing: AppSpacing.sm) {
                            ForEach(strategy.tags, id: \.self) { tag in
                                ETFSnapshotTag(text: tag)
                            }
                        }
                    }
                }
                .padding(.bottom, AppSpacing.md)
            }

            // `divider`, not `cardBackgroundLight`: these sit inside `cardBackgroundNested`
            // cards, and those two tokens share the #252B3B DARK arm — so the hairline was
            // 1.0000:1 and drew nothing there. `divider` is alpha over whatever it sits on,
            // so it separates on both arms regardless of which card hosts it.
            Rectangle()
                .fill(AppColors.divider)
                .frame(height: 1)
        }
    }
}

// MARK: - 3. Net Yield Card

struct ETFNetYieldCard: View {
    let netYield: ETFNetYield
    let symbol: String
    @State private var isExpanded: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ETFSnapshotCardHeader(
                category: .netYield,
                isExpanded: isExpanded,
                onTap: {
                    withAnimation(.easeInOut(duration: 0.2)) {
                        isExpanded.toggle()
                    }
                }
            )

            if isExpanded {
                VStack(alignment: .leading, spacing: AppSpacing.lg) {
                    // Cost vs Dividend side-by-side (equal height)
                    HStack(alignment: .top, spacing: AppSpacing.md) {
                        // Cost side
                        VStack(alignment: .leading, spacing: AppSpacing.sm) {
                            Text("Cost")
                                .font(AppTypography.caption)
                                .fontWeight(.semibold)
                                .foregroundColor(AppColors.bearish)

                            Text("Fee: \(netYield.formattedExpenseRatio)")
                                .font(AppTypography.bodySmallEmphasis)
                                .foregroundColor(AppColors.textPrimary)

                            Text(netYield.feeContext)
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.textMuted)
                                .fixedSize(horizontal: false, vertical: true)

                            Spacer(minLength: 0)
                        }
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
                        .padding(AppSpacing.md)
                        // `.cardFill`, not a bare `.fill` + an overlay stroke. The stroke
                        // was inert in dark (its token shares the #252B3B arm with this
                        // fill) and was the ONLY light separation, since a bare `.fill`
                        // draws no `cardEdge`. `.cardFill` gives light a real edge (1.34
                        // vs the stroke's 1.14) and lets dark separate by fill step.
                        .background(
                            RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                                .cardFill(AppColors.cardBackgroundNested)
                        )

                        // Dividend side
                        VStack(alignment: .leading, spacing: AppSpacing.sm) {
                            Text("Dividend")
                                .font(AppTypography.caption)
                                .fontWeight(.semibold)
                                .foregroundColor(AppColors.bullish)

                            Text("Yield: \(netYield.formattedDividendYield)")
                                .font(AppTypography.bodySmallEmphasis)
                                .foregroundColor(AppColors.textPrimary)

                            Text("Pays \(netYield.payFrequency)")
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.textMuted)

                            Text(netYield.yieldContext)
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.textMuted)
                                .fixedSize(horizontal: false, vertical: true)

                            Spacer(minLength: 0)
                        }
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
                        .padding(AppSpacing.md)
                        // `.cardFill`, not a bare `.fill` + an overlay stroke. The stroke
                        // was inert in dark (its token shares the #252B3B arm with this
                        // fill) and was the ONLY light separation, since a bare `.fill`
                        // draws no `cardEdge`. `.cardFill` gives light a real edge (1.34
                        // vs the stroke's 1.14) and lets dark separate by fill step.
                        .background(
                            RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                                .cardFill(AppColors.cardBackgroundNested)
                        )
                    }

                    // The verdict
                    HStack(alignment: .top, spacing: AppSpacing.sm) {
                        Image(systemName: "lightbulb.fill")
                            .font(AppTypography.iconSmall)
                            .foregroundColor(AppColors.neutral)

                        Text(netYield.verdict)
                            .font(AppTypography.labelSmall)
                            .fontWeight(.medium)
                            .foregroundColor(AppColors.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    
                    .frame(maxWidth: .infinity, alignment: .leading)

                    // Dividend History row
                    ETFDividendHistoryRow(
                        lastPayment: netYield.lastDividendPayment,
                        symbol: symbol,
                        dividendHistory: netYield.dividendHistory
                    )
                }
                .padding(.bottom, AppSpacing.md)
            }

            // `divider`, not `cardBackgroundLight`: these sit inside `cardBackgroundNested`
            // cards, and those two tokens share the #252B3B DARK arm — so the hairline was
            // 1.0000:1 and drew nothing there. `divider` is alpha over whatever it sits on,
            // so it separates on both arms regardless of which card hosts it.
            Rectangle()
                .fill(AppColors.divider)
                .frame(height: 1)
        }
    }
}

// MARK: - Dividend History Row

struct ETFDividendHistoryRow: View {
    let lastPayment: ETFDividendPayment
    let symbol: String
    let dividendHistory: [ETFDividendPayment]
    @State private var showDividendHistory = false

    /// A row is a payment only when its ex-date is known; "—" means nothing was found.
    private var hasPayment: Bool { Self.isKnown(lastPayment.exDividendDate) }
    private var hasPayDate: Bool { Self.isKnown(lastPayment.payDate) }

    private static func isKnown(_ value: String) -> Bool {
        let trimmed = value.trimmingCharacters(in: .whitespaces)
        return !trimmed.isEmpty && trimmed != "—"
    }

    var body: some View {
        Button(action: {
            showDividendHistory = true
        }) {
            VStack(alignment: .leading, spacing: AppSpacing.sm) {
                // Title row with chevron
                HStack {
                    HStack(spacing: AppSpacing.xs) {
                        Image(systemName: "calendar.badge.clock")
                            .font(AppTypography.iconSmall)
                            .foregroundColor(AppColors.primaryBlue)

                        Text("Dividend History")
                            .font(AppTypography.labelSmall)
                            .fontWeight(.semibold)
                            .foregroundColor(AppColors.textPrimary)
                    }

                    Spacer()

                    Image(systemName: "chevron.right")
                        .font(AppTypography.iconXS).fontWeight(.semibold)
                        .foregroundColor(AppColors.textMuted)
                }

                // Last payment details. The backend DERIVES the history from price data
                // (the per-payment feed is unlicensed): ex-dates are exact, amounts are
                // estimates marked "≈", and pay dates cannot be recovered ("—") — so the
                // Pay Date column is shown only when one actually arrives.
                if !hasPayment {
                    Text("No recent dividend payments found.")
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                } else {
                    HStack(spacing: AppSpacing.sm) {
                        // Dividend Per Share
                        VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                            Text("Per Share")
                                .font(AppTypography.captionSmall)
                                .foregroundColor(AppColors.textMuted)
                            Text(lastPayment.dividendPerShare)
                                .font(AppTypography.caption)
                                .fontWeight(.semibold)
                                .foregroundColor(AppColors.bullish)
                        }

                        Spacer()

                        // Ex-Dividend Date
                        VStack(alignment: hasPayDate ? .center : .trailing, spacing: AppSpacing.xxs) {
                            Text("Ex-Div Date")
                                .font(AppTypography.captionSmall)
                                .foregroundColor(AppColors.textMuted)
                            Text(lastPayment.exDividendDate)
                                .font(AppTypography.caption)
                                .fontWeight(.medium)
                                .foregroundColor(AppColors.textSecondary)
                        }

                        if hasPayDate {
                            Spacer()

                            // Pay Date
                            VStack(alignment: .trailing, spacing: AppSpacing.xxs) {
                                Text("Pay Date")
                                    .font(AppTypography.captionSmall)
                                    .foregroundColor(AppColors.textMuted)
                                Text(lastPayment.payDate)
                                    .font(AppTypography.caption)
                                    .fontWeight(.medium)
                                    .foregroundColor(AppColors.textSecondary)
                            }
                        }
                    }
                }
            }
            .padding(AppSpacing.md)
            // See the sibling rows above: bare `.fill` + inert stroke → `.cardFill`.
            .background(
                RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                    .cardFill(AppColors.cardBackgroundNested)
            )
        }
        .buttonStyle(PlainButtonStyle())
        .sheet(isPresented: $showDividendHistory) {
            ETFDividendHistoryView(
                symbol: symbol,
                preloadedDividends: dividendHistory
            )
        }
    }
}

// MARK: - 4. Holdings & Risk Card

struct ETFHoldingsRiskCard: View {
    let holdingsRisk: ETFHoldingsRisk
    let symbol: String
    @State private var isExpanded: Bool = false
    @State private var liveData: ETFHoldingsRisk?
    @State private var isLoading: Bool = false

    private let repository: StockRepository = .shared

    /// Display whichever data we have — live from dedicated endpoint, or preloaded from parent —
    /// but never a live copy that knows LESS than the preloaded one. `/holdings-risk` could be
    /// built from a degraded fundamentals bundle (an FMP 429) and cached for a day, server-side
    /// and on the device: no holdings, no sectors, top-N 0. Taken blindly it replaced the
    /// detail's correct breakdown the moment the card was expanded.
    private var displayData: ETFHoldingsRisk {
        guard let live = liveData else { return holdingsRisk }
        return Self.knownPartCount(live) >= Self.knownPartCount(holdingsRisk) ? live : holdingsRisk
    }

    /// Parts that carry measured data. The allocation is not counted: the backend always fills it.
    private static func knownPartCount(_ data: ETFHoldingsRisk) -> Int {
        (data.topHoldings.isEmpty ? 0 : 1)
            + (data.topSectors.isEmpty ? 0 : 1)
            + (data.concentration.topN > 0 ? 1 : 0)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ETFSnapshotCardHeader(
                category: .holdingsAndRisk,
                isExpanded: isExpanded,
                onTap: {
                    withAnimation(.easeInOut(duration: 0.2)) {
                        isExpanded.toggle()
                    }
                    if isExpanded && liveData == nil {
                        fetchLiveData()
                    }
                }
            )

            if isExpanded {
                VStack(alignment: .leading, spacing: AppSpacing.lg) {
                    // Asset Allocation
                    ETFAssetAllocationBar(allocation: displayData.assetAllocation)

                    // Top Sectors
                    ETFSectorsView(sectors: displayData.topSectors)

                    // Top Holdings (scrollable row)
                    ETFTopHoldingsRow(holdings: displayData.topHoldings)

                    // Concentration Meter
                    ETFConcentrationMeter(concentration: displayData.concentration)
                }
                .padding(.bottom, AppSpacing.md)
                .overlay(alignment: .topTrailing) {
                    if isLoading {
                        ProgressView()
                            .tint(AppColors.textMuted)
                            .scaleEffect(0.7)
                            .padding(AppSpacing.sm)
                    }
                }
            }

            // `divider`, not `cardBackgroundLight`: these sit inside `cardBackgroundNested`
            // cards, and those two tokens share the #252B3B DARK arm — so the hairline was
            // 1.0000:1 and drew nothing there. `divider` is alpha over whatever it sits on,
            // so it separates on both arms regardless of which card hosts it.
            Rectangle()
                .fill(AppColors.divider)
                .frame(height: 1)
        }
    }

    private func fetchLiveData() {
        isLoading = true
        Task {
            do {
                let dto = try await repository.getETFHoldingsRisk(symbol: symbol)
                await MainActor.run {
                    self.liveData = dto.toDisplayModel()
                    self.isLoading = false
                }
                print("[HoldingsRisk] Live data loaded for \(symbol)")
            } catch {
                print("[HoldingsRisk] Failed for \(symbol): \(error)")
                await MainActor.run {
                    self.isLoading = false
                }
            }
        }
    }
}

// MARK: - Asset Allocation Stacked Bar

struct ETFAssetAllocationBar: View {
    let allocation: ETFAssetAllocation

    private var segments: [(label: String, value: Double, color: Color)] {
        [
            ("Equities", allocation.equities, AppColors.bullish),
            ("Bonds", allocation.bonds, AppColors.primaryBlue),
            ("Crypto", allocation.crypto, Color.purple),
            ("Commodities", allocation.commodities, Color.orange),
            ("Cash", allocation.cash, AppColors.textMuted)
        ].filter { $0.value >= 0.1 }  // Hide segments below 0.1%
    }

    /// The fund's total assets, or nil for a placeholder or the "0.00" a fund with no
    /// measured AUM is formatted as — zero is not a size, so it is not printed as one.
    private var totalAssetsText: String? {
        let text = allocation.totalAssets.trimmingCharacters(in: .whitespacesAndNewlines)
        return ["", "—", "-", "0.00", "$0.00", "0"].contains(text) ? nil : text
    }

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            // Title with total assets
            HStack {
                Text("Asset Allocation")
                    .font(AppTypography.labelSmall)
                    .fontWeight(.semibold)
                    .foregroundColor(AppColors.textPrimary)

                Spacer()

                if let totalAssetsText {
                    Text(totalAssetsText)
                        .font(AppTypography.labelSmall)
                        .fontWeight(.semibold)
                        .foregroundColor(AppColors.textSecondary)
                }
            }

            // No bucket at or above 0.1% (an unknown asset class) → say so, never an empty bar.
            if segments.isEmpty {
                Text("Allocation not available")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            } else {
                allocationBar
            }
        }
    }

    /// The stacked bar and its legend. Two views: inside the body's VStack they lay out as two
    /// children, exactly as before.
    @ViewBuilder
    private var allocationBar: some View {
        // Stacked bar
        GeometryReader { geometry in
            HStack(spacing: 1) {
                ForEach(Array(segments.enumerated()), id: \.offset) { _, segment in
                    let width = (segment.value / 100.0) * geometry.size.width
                    RoundedRectangle(cornerRadius: 2)
                        .fill(segment.color)
                        .frame(width: max(width, 2))
                }
            }
        }
        .frame(height: 8)
        .clipShape(Capsule())

        // Legend
        HStack(spacing: AppSpacing.md) {
            Spacer()
            ForEach(Array(segments.enumerated()), id: \.offset) { _, segment in
                HStack(spacing: AppSpacing.xxs) {
                    Circle()
                        .fill(segment.color)
                        .frame(width: 8, height: 8)
                    Text("\(segment.label) \(String(format: "%.1f", segment.value))%")
                        .font(AppTypography.captionSmall)
                        .foregroundColor(AppColors.textMuted)
                }
            }
            Spacer()
        }
    }
}

// MARK: - Sectors View

struct ETFSectorsView: View {
    let sectors: [ETFSectorWeight]

    // "Others" = 100% minus the sum of the visible sectors
    private var othersWeight: Double {
        let sum = sectors.reduce(0) { $0 + $1.weight }
        return max(100.0 - sum, 0)
    }

    private var allRows: [(name: String, weight: Double, isOther: Bool)] {
        var rows: [(name: String, weight: Double, isOther: Bool)] = sectors.map {
            ($0.name, $0.weight, false)
        }
        // "Others" is the remainder AFTER real sectors. With none (bond, gold and other funds
        // FMP reports as one "Cash & Others" row, which the backend drops) it would be a made-up
        // "Others 100.0%" split for a fund that has no sector breakdown.
        if !sectors.isEmpty && othersWeight > 0.1 {
            rows.append(("Others", othersWeight, true))
        }
        return rows
    }

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            Text("Sectors")
                .font(AppTypography.labelSmall)
                .fontWeight(.semibold)
                .foregroundColor(AppColors.textPrimary)

            if sectors.isEmpty {
                Text("Sector data not available")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            } else {
                VStack(spacing: AppSpacing.xs) {
                    ForEach(Array(allRows.enumerated()), id: \.offset) { _, row in
                        HStack(spacing: AppSpacing.sm) {
                            Text(row.name)
                                .font(AppTypography.caption)
                                .foregroundColor(row.isOther ? AppColors.textMuted : AppColors.textSecondary)
                                .frame(width: 110, alignment: .leading)

                            // Bar scaled to 100% of portfolio
                            GeometryReader { geometry in
                                let barWidth = (row.weight / 100.0) * geometry.size.width
                                ZStack(alignment: .leading) {
                                    RoundedRectangle(cornerRadius: 3)
                                        .fill(AppColors.cardBackgroundLight)
                                        .frame(height: 6)

                                    RoundedRectangle(cornerRadius: 3)
                                        .fill(row.isOther ? AppColors.textMuted.opacity(0.5) : AppColors.primaryBlue.opacity(0.7))
                                        .frame(width: max(barWidth, 4), height: 6)
                                }
                            }
                            .frame(height: 6)

                            Text(String(format: "%.1f%%", row.weight))
                                .font(AppTypography.captionEmphasis)
                                .foregroundColor(row.isOther ? AppColors.textMuted : AppColors.textPrimary)
                                .frame(width: 44, alignment: .trailing)
                        }
                    }
                }
            }
        }
    }
}

// MARK: - Top Holdings Scrollable Row

struct ETFTopHoldingsRow: View {
    let holdings: [ETFTopHolding]

    var body: some View {
        // No holdings (the holdings read failed, or a trust with no rows) → no row at all, not
        // "The Ingredients" over an empty strip. The concentration insight below says why.
        if !holdings.isEmpty {
            VStack(alignment: .leading, spacing: AppSpacing.sm) {
                Text("The Ingredients")
                    .font(AppTypography.labelSmall)
                    .fontWeight(.semibold)
                    .foregroundColor(AppColors.textPrimary)

                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: AppSpacing.sm) {
                        ForEach(holdings) { holding in
                            ETFHoldingSquare(holding: holding)
                        }
                    }
                }
            }
        }
    }
}

struct ETFHoldingSquare: View {
    let holding: ETFTopHolding

    var body: some View {
        VStack(spacing: AppSpacing.xs) {
            // Logo placeholder
            ZStack {
                RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                    .fill(AppColors.cardBackgroundLight)
                    .frame(width: 48, height: 48)

                Text(String(holding.symbol.prefix(2)))
                    .font(AppTypography.iconDefault).fontWeight(.bold)
                    .foregroundColor(AppColors.textPrimary)
            }

            Text(holding.symbol)
                .font(AppTypography.captionSmallEmphasis)
                .foregroundColor(AppColors.textPrimary)

            Text(holding.formattedWeight)
                .font(AppTypography.captionSmall)
                .foregroundColor(AppColors.textMuted)
        }
        .frame(width: 60)
    }
}

// MARK: - Concentration Meter

struct ETFConcentrationMeter: View {
    let concentration: ETFConcentration

    // Normalized position (0 to 1) for the meter
    private var meterPosition: Double {
        min(max(concentration.weight / 50.0, 0), 1)
    }

    /// A measured top-N weight. The backend sends top_n 0 / weight 0 when it has NO holdings,
    /// "instead of mislabeling an unknown fund as well diversified" — and `level` maps weight 0
    /// to `.low`, so this card drew "Top 0 Weight: 0%" with a green "Well Diversified" badge
    /// right above "Holdings data isn't available". A zero, non-finite or over-100% weight is
    /// not a measurement either.
    private var hasMeasuredWeight: Bool {
        concentration.topN > 0
            && concentration.weight.isFinite
            && concentration.weight > 0
            && concentration.weight <= 100.5
    }

    private var insightText: String {
        concentration.insight.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var body: some View {
        if hasMeasuredWeight || !insightText.isEmpty {
            VStack(alignment: .leading, spacing: AppSpacing.sm) {
                // No measurement → the insight alone (it says why); never a badge or meter.
                if hasMeasuredWeight {
                    labelRow
                    meterBar
                }
                if !insightText.isEmpty {
                    insightRow
                }
            }
        }
    }

    private var labelRow: some View {
        HStack {
            Text("Top \(concentration.topN) Weight: \(concentration.formattedWeight)")
                .font(AppTypography.labelSmall)
                .fontWeight(.semibold)
                .foregroundColor(AppColors.textPrimary)

            Spacer()

            Text(concentration.level.label)
                .font(AppTypography.caption)
                .fontWeight(.semibold)
                .foregroundColor(concentration.level.color)
        }
    }

    private var meterBar: some View {
        GeometryReader { geometry in
            ZStack(alignment: .leading) {
                // Background gradient (green -> yellow -> red)
                LinearGradient(
                    colors: [AppColors.bullish, AppColors.neutral, AppColors.bearish],
                    startPoint: .leading,
                    endPoint: .trailing
                )
                .frame(height: 8)
                .clipShape(Capsule())
                .opacity(0.3)

                // Filled portion
                LinearGradient(
                    colors: [AppColors.bullish, concentration.level.color],
                    startPoint: .leading,
                    endPoint: .trailing
                )
                .frame(width: meterPosition * geometry.size.width, height: 8)
                .clipShape(Capsule())

                // Indicator
                Circle()
                    .fill(AppColors.mediaSurface)
                    .frame(width: 14, height: 14)
                    .shadow(color: AppColors.shadowKey, radius: 2, x: 0, y: 1)
                    .offset(x: (meterPosition * geometry.size.width) - 7)
            }
        }
        .frame(height: 14)
    }

    private var insightRow: some View {
        HStack(alignment: .top, spacing: AppSpacing.sm) {
            Image(systemName: "lightbulb.fill")
                .font(AppTypography.iconSmall)
                .foregroundColor(AppColors.neutral)

            Text(insightText)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

// MARK: - Reusable Badge & Tag Components

struct ETFSnapshotBadge: View {
    let text: String
    let color: Color

    var body: some View {
        Text(text)
            .font(AppTypography.captionEmphasis)
            .foregroundColor(color)
            .padding(.horizontal, AppSpacing.sm)
            .padding(.vertical, AppSpacing.xxs)
            // Opaque: a text colour on its own 15% tint fails AA in light
            // (test_ios_theme_parity §6c). The hue stays in the stroke.
            .background(
                Capsule()
                    .fill(AppColors.cardBackgroundLight)
            )
            .overlay(
                Capsule()
                    .stroke(color.opacity(0.3), lineWidth: 1)
            )
    }
}

struct ETFSnapshotTag: View {
    let text: String

    var body: some View {
        Text(text)
            .font(AppTypography.captionEmphasis)
            .foregroundColor(AppColors.textSecondary)
            .padding(.horizontal, AppSpacing.md)
            .padding(.vertical, AppSpacing.xs)
            .background(
                Capsule()
                    .fill(AppColors.cardBackgroundLight)
            )
    }
}

// MARK: - ETF Snapshots Info Sheet

struct ETFSnapshotsInfoSheet: View {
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
                            Text("What are Snapshots?")
                                .font(AppTypography.headingSmall)
                                .foregroundColor(AppColors.textPrimary)
                        }

                        Text("Snapshots provide a quick, comprehensive view of an ETF's key dimensions. Each snapshot covers a different aspect of the fund, giving you an instant understanding of its identity, strategy, yield, and risk profile.")
                            .font(AppTypography.body)
                            .foregroundColor(AppColors.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }

                    // Snapshot Categories
                    VStack(alignment: .leading, spacing: AppSpacing.md) {
                        HStack(spacing: AppSpacing.sm) {
                            Image(systemName: "square.grid.2x2.fill")
                                .font(AppTypography.iconMedium)
                                .foregroundColor(AppColors.neutral)
                            Text("Snapshot Categories")
                                .font(AppTypography.headingSmall)
                                .foregroundColor(AppColors.textPrimary)
                        }

                        VStack(alignment: .leading, spacing: AppSpacing.md) {
                            SnapshotBulletPoint(
                                icon: "shield.checkered",
                                title: "Identity & Rating",
                                description: "Who is this fund? The issuer, quality score, and volatility classification at a glance."
                            )

                            SnapshotBulletPoint(
                                icon: "scope",
                                title: "Strategy",
                                description: "What does this fund do? A plain-English explanation of the fund's goal and investment approach."
                            )

                            SnapshotBulletPoint(
                                icon: "percent",
                                title: "Net Yield",
                                description: "What you pay vs. what you earn. Expense ratio, dividend yield, and the bottom-line verdict."
                            )

                            SnapshotBulletPoint(
                                icon: "chart.bar.doc.horizontal.fill",
                                title: "Holdings & Risk",
                                description: "What's inside the box? Asset allocation, sector exposure, top holdings, and concentration risk."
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
                                tip: "Compare expense ratios across similar ETFs. Even small differences compound significantly over long holding periods."
                            )

                            ProTipCard(
                                icon: "chart.pie.fill",
                                tip: "Check top holdings concentration. An ETF with 40% in its top 10 holdings behaves differently than one evenly spread across 500."
                            )

                            ProTipCard(
                                icon: "shield.fill",
                                tip: "Always review Holdings & Risk before investing. Understand what you actually own inside the fund."
                            )
                        }
                    }
                }
                .padding(AppSpacing.lg)
            }
            .background(AppColors.background)
            .navigationTitle("About Snapshots")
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

// MARK: - Previews

#Preview {
    ScrollView {
        ETFDetailSnapshotsSection(etfData: ETFDetailData.sampleSPY)
    }
    .background(AppColors.background)
}

#Preview("Info Sheet") {
    ETFSnapshotsInfoSheet()
}
