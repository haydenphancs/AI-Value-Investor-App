//
//  PortfolioQualityMixCard.swift
//  ios
//
//  Molecule: the holdings' quality mix — how much of the value sits in companies rated
//  Solid or High / Moderate / Soft or Low on Financial Health, Growth and Profitability (the
//  same 1-5 ratings each stock's detail screen shows). Loaded only when the user opens it.
//  A rating that could not be read is "Not rated", never a low rating.
//

import SwiftUI

struct PortfolioQualityMixCard: View {
    let quality: PortfolioQualityDTO?
    let phase: PortfolioQualityPhase
    /// Asks for the mix (on open, on Retry). nil hides the card's load control.
    var onLoad: (() -> Void)? = nil

    @State private var isExpanded: Bool

    init(quality: PortfolioQualityDTO?, phase: PortfolioQualityPhase,
         onLoad: (() -> Void)? = nil, startsExpanded: Bool = false) {
        self.quality = quality
        self.phase = phase
        self.onLoad = onLoad
        _isExpanded = State(initialValue: startsExpanded)
    }

    /// Ordinal shades, deliberately not gain/loss green and red: these describe ratings,
    /// they are not a verdict on the holding.
    private static func bucketColor(_ key: String) -> Color {
        switch key {
        case "strong":   return AppColors.primaryGraphic
        case "moderate": return AppColors.accentGraphic
        case "soft":     return AppColors.alertPurple
        default:         return AppColors.neutral
        }
    }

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
                    Text("Quality mix")
                        .font(AppTypography.headingSmall)
                        .foregroundColor(AppColors.textPrimary)
                    Text("Financial health, growth and profitability ratings, by value")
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
        .accessibilityHint(isExpanded ? "Hides the quality mix" : "Shows the quality mix")
    }

    @ViewBuilder
    private var expandedContent: some View {
        switch phase {
        case .loading:
            HStack(spacing: AppSpacing.sm) {
                ProgressView()
                Text("Reading each holding's ratings…")
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
            }
            .accessibilityElement(children: .combine)
        case .failed:
            VStack(alignment: .leading, spacing: AppSpacing.sm) {
                Text("Couldn't load the quality mix.")
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                retryButton(title: "Retry")
            }
        case .idle:
            // The group changed (or its holdings did) while this was open.
            retryButton(title: "Load the quality mix")
        case .loaded:
            if let quality {
                loadedContent(quality)
            } else {
                Text("Quality ratings need at least two holdings with a value.")
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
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

    private func loadedContent(_ quality: PortfolioQualityDTO) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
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
            ForEach(quality.dimensions) { dimension in
                dimensionRow(dimension)
            }
            Text(footnote(quality))
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func dimensionRow(_ dimension: QualityDimensionDTO) -> some View {
        // A bucket with holdings is shown even when its weight rounds to 0.0 on the server
        // ($300 of a coin beside $1M of stock): it reads "<1%", and the rest ">99%" — never a
        // holding that vanishes while the footnote still counts it.
        let shown = Self.shownBuckets(dimension.buckets)
        let texts = DiversificationCard.percentTexts(shown.map(\.weightPct))
        return VStack(alignment: .leading, spacing: AppSpacing.xs) {
            Text(dimension.label)
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textPrimary)
            stackedBar(shown)
                .accessibilityHidden(true)
            // The legend carries the meaning; the bar's colours only repeat it.
            ForEach(Array(shown.enumerated()), id: \.element.id) { index, bucket in
                HStack(spacing: AppSpacing.sm) {
                    Circle()
                        .fill(Self.bucketColor(bucket.key))
                        .frame(width: 8, height: 8)
                        .accessibilityHidden(true)
                    Text(bucket.label)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textSecondary)
                    if let tickers = bucket.tickers, !tickers.isEmpty {
                        Text(Self.tickerList(tickers))
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textMuted)
                            .lineLimit(1)
                            .truncationMode(.tail)
                    }
                    Spacer(minLength: AppSpacing.sm)
                    Text(texts[index])
                        .font(AppTypography.captionEmphasis)
                        .foregroundColor(AppColors.textPrimary)
                }
                .accessibilityElement(children: .combine)
            }
        }
    }

    private func stackedBar(_ buckets: [QualityBucketDTO]) -> some View {
        let total = buckets.reduce(0) { $0 + $1.weightPct }
        return GeometryReader { geo in
            HStack(spacing: 1) {
                ForEach(buckets) { bucket in
                    Rectangle()
                        .fill(Self.bucketColor(bucket.key))
                        .frame(width: total > 0
                               ? max(0, (geo.size.width - CGFloat(max(0, buckets.count - 1))) * CGFloat(bucket.weightPct / total))
                               : 0)
                }
            }
        }
        .frame(height: 8)
        .clipShape(Capsule())
    }

    private func footnote(_ quality: PortfolioQualityDTO) -> String {
        let share = DiversificationCard.shareText(quality.consideredValuePct,
                                                  isWhole: quality.considered >= quality.scored)
        let holdings = quality.considered == 1 ? "holding" : "holdings"
        let scope = quality.considered < quality.scored
            ? "Your \(quality.considered) largest \(holdings) (\(share) of value)."
            : "All \(quality.considered) \(holdings)."
        return scope + " Ratings are the ones on each stock's detail screen. ETFs, funds and coins have none, and a rating that couldn't be read shows as Not rated."
    }

    /// Opening the card asks for the mix when there is none yet, the last ask failed, or
    /// the last answer still had ratings loading — never again for a complete answer.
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

    /// The buckets one dimension draws: any with a holding in it (or a positive weight), and
    /// a finite, non-negative weight.
    static func shownBuckets(_ buckets: [QualityBucketDTO]) -> [QualityBucketDTO] {
        buckets.filter { bucket in
            bucket.weightPct.isFinite && bucket.weightPct >= 0
                && (bucket.count > 0 || bucket.weightPct > 0)
        }
    }

    private static func tickerList(_ tickers: [String]) -> String {
        let head = tickers.prefix(3).joined(separator: ", ")
        return tickers.count > 3 ? "\(head) +\(tickers.count - 3)" : head
    }
}

#Preview {
    let sample = PortfolioQualityDTO(
        computedAt: "2026-12-10T15:00:00+00:00",
        considered: 10,
        scored: 13,
        consideredValuePct: 92.4,
        dimensions: [
            QualityDimensionDTO(key: "health", label: "Financial Health", buckets: [
                QualityBucketDTO(key: "strong", label: "Solid or High", count: 5, weightPct: 61.2, tickers: ["NVDA", "AAPL", "MSFT", "GOOGL", "META"]),
                QualityBucketDTO(key: "moderate", label: "Moderate", count: 2, weightPct: 20.1, tickers: ["AMD", "INTC"]),
                QualityBucketDTO(key: "soft", label: "Soft or Low", count: 1, weightPct: 3.7, tickers: ["SMCI"]),
                QualityBucketDTO(key: "not_rated", label: "Not rated", count: 2, weightPct: 15.0, tickers: ["SPY", "BTC"]),
            ], pending: nil),
        ]
    )
    let stillLoading = PortfolioQualityDTO(
        computedAt: "2026-12-10T15:00:00+00:00",
        considered: 3,
        scored: 3,
        consideredValuePct: 100.0,
        dimensions: [
            QualityDimensionDTO(key: "growth", label: "Growth", buckets: [
                QualityBucketDTO(key: "strong", label: "Solid or High", count: 1, weightPct: 55.0, tickers: ["NVDA"]),
                QualityBucketDTO(key: "not_rated", label: "Not rated", count: 2, weightPct: 45.0, tickers: ["AMD", "SMCI"]),
            ], pending: 2),
        ]
    )
    return ScrollView {
        VStack(spacing: AppSpacing.lg) {
            PortfolioQualityMixCard(quality: sample, phase: .loaded, onLoad: {}, startsExpanded: true)
            PortfolioQualityMixCard(quality: stillLoading, phase: .loaded, onLoad: {}, startsExpanded: true)
            PortfolioQualityMixCard(quality: nil, phase: .failed, onLoad: {}, startsExpanded: true)
            PortfolioQualityMixCard(quality: nil, phase: .idle, onLoad: {})
        }
        .padding()
    }
    .background(AppColors.background)
}
