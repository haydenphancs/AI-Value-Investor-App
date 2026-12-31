//
//  TradeGroupDetailView.swift
//  ios
//
//  Detail screen for a whale's trade group batch showing
//  individual trades with filter tabs and insights.
//

import SwiftUI

// MARK: - Trade Group Detail View
struct TradeGroupDetailView: View {
    @StateObject private var viewModel: TradeGroupDetailViewModel
    @Environment(\.dismiss) private var dismiss
    @Environment(\.appState) private var appState
    @State private var showPaywall = false

    /// Production path — fetches the real trade group from the backend.
    init(activity: WhaleTradeGroupActivity, whaleName: String) {
        _viewModel = StateObject(wrappedValue: TradeGroupDetailViewModel(
            activity: activity,
            whaleName: whaleName
        ))
    }

    /// From a profile — renders the group it already holds. Previews pass no `whaleId`, and
    /// then nothing is fetched.
    init(
        tradeGroup: WhaleTradeGroup,
        whaleId: String? = nil,
        whaleName: String,
        isCongressionalWhale: Bool? = nil
    ) {
        _viewModel = StateObject(wrappedValue: TradeGroupDetailViewModel(
            tradeGroup: tradeGroup,
            whaleId: whaleId,
            whaleName: whaleName,
            isCongressionalWhale: isCongressionalWhale
        ))
    }

    var body: some View {
        ZStack {
            AppColors.background
                .ignoresSafeArea()

            ScrollView(showsIndicators: false) {
                VStack(spacing: AppSpacing.xl) {
                    // Whale Name
                    Text(viewModel.whaleName)
                        .font(AppTypography.title)
                        .foregroundColor(AppColors.textPrimary)
                        .frame(maxWidth: .infinity)
                        .padding(.top, AppSpacing.lg)

                    if viewModel.showsLoadingState {
                        // Initial fetch — show a spinner instead of the empty
                        // filter tabs / "0 of N trades" header that would
                        // otherwise flash before the data arrives.
                        VStack(spacing: AppSpacing.md) {
                            ProgressView()
                                .progressViewStyle(.circular)
                            Text("Loading trades…")
                                .font(AppTypography.body)
                                .foregroundColor(AppColors.textSecondary)
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, AppSpacing.xxxl)
                    } else if let error = viewModel.loadError, viewModel.tradeGroup.trades.isEmpty {
                        VStack(spacing: AppSpacing.md) {
                            Image(systemName: "exclamationmark.triangle")
                                .font(AppTypography.iconJumbo)
                                .foregroundColor(AppColors.alertOrange)

                            Text(error)
                                .font(AppTypography.body)
                                .foregroundColor(AppColors.textSecondary)
                                .multilineTextAlignment(.center)

                            // No Retry for a PLAN refusal or a filing that is gone: the
                            // same request is guaranteed to fail the same way. The plan one
                            // gets the step that does help.
                            if viewModel.isPlanLocked {
                                actionPill("See Plans") { showPaywall = true }
                            } else if viewModel.canRetry {
                                actionPill("Retry") {
                                    Task { await viewModel.loadTradeGroup() }
                                }
                            }
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, AppSpacing.xxl)
                    } else {
                        // A refresh that failed with trades on screen. Not when the filing is
                        // gone: what is shown here was really disclosed.
                        if let error = viewModel.loadError, viewModel.canRetry {
                            InlineRetryNotice(
                                message: "\(error) Showing the last loaded trades.",
                                retryTitle: "Retry",
                                onRetry: { Task { await viewModel.loadTradeGroup() } }
                            )
                        }

                        // Filter Tabs. When the trade list is truncated to the
                        // top-N by value, a type's zero count doesn't mean the
                        // whale made none of it (small-value ones were omitted),
                        // so keep every tab visible instead of hiding it.
                        TradeFilterTabBar(
                            tabs: viewModel.filterTabs,
                            selectedFilter: viewModel.selectedFilter,
                            filterCounts: viewModel.filterCounts,
                            isTruncated: viewModel.tradeGroup.tradeCount > viewModel.tradeGroup.trades.count,
                            onSelect: { viewModel.selectFilter($0) }
                        )

                        // Insights Card
                        if !viewModel.tradeGroup.insights.isEmpty {
                            TradeGroupInsightsCard(insights: viewModel.tradeGroup.insights)
                        }

                        // Trade count label
                        if let countLabel = viewModel.countLabel {
                            Text(countLabel)
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.textMuted)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }

                        // Trade Cards
                        //
                        // Lazy: a member's filing can hold hundreds of rows. Keyed by position:
                        // one ticker can appear many times, and the rows never reorder.
                        LazyVStack(spacing: AppSpacing.md) {
                            ForEach(Array(viewModel.filteredTrades.enumerated()), id: \.offset) { _, trade in
                                TradeDetailCard(
                                    trade: trade,
                                    whaleIsCongressional: viewModel.showsCongressionalTrades,
                                    onTap: { viewModel.viewTrade(trade) }
                                )
                            }
                        }

                        // Empty state — only meaningful once the fetch finished
                        // with real data but the active filter has zero matches.
                        if viewModel.filteredTrades.isEmpty {
                            VStack(spacing: AppSpacing.md) {
                                Image(systemName: "tray")
                                    .font(AppTypography.iconJumbo)
                                    .foregroundColor(AppColors.textMuted)

                                Text("No trades in this category")
                                    .font(AppTypography.body)
                                    .foregroundColor(AppColors.textSecondary)
                            }
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, AppSpacing.xxl)
                        }
                    }

                    Spacer().frame(height: 40)
                }
                .padding(.horizontal, AppSpacing.lg)
            }
            .refreshable {
                await viewModel.refresh()
            }
            // Pushed in the Tracking tab, under the root's floating mini player.
            .miniPlayerSafeArea()
        }
        .navigationBarBackButtonHidden(true)
        // Narrow: the filter pills scroll sideways.
        .backSwipe(edgeWidth: BackSwipe.narrowEdgeWidth) { dismiss() }
        .toolbar {
            ToolbarItem(placement: .navigationBarLeading) {
                NavBackButton(weight: .medium) { dismiss() }
            }

            ToolbarItem(placement: .principal) {
                Text(viewModel.headerDate)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
            }
        }
        .navigationDestination(item: $viewModel.selectedAssetNavigation) { selection in
            AssetDetailRouter(selection: selection)
        }
        // A sheet inherits neither appState key, and PaywallView reads the custom one.
        .sheet(isPresented: $showPaywall) {
            PaywallView(context: .whaleDetail)
                .environment(\.appState, appState)
        }
        // A tap on a push or widget opens behind a sheet that stays up.
        .onPresentationReset { showPaywall = false }
        // Bought from this screen or anywhere else: the refusal no longer holds.
        .onChange(of: appState.entitlementGeneration) {
            guard viewModel.isPlanLocked else { return }
            Task { await viewModel.loadTradeGroup() }
        }
    }

    private func actionPill(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textOnAccent)
                .padding(.horizontal, AppSpacing.lg)
                .padding(.vertical, AppSpacing.sm)
                .background(AppColors.primaryFill)
                .cornerRadius(AppCornerRadius.pill)
        }
        .buttonStyle(.plain)
    }
}

// MARK: - Filter Tab Bar
struct TradeFilterTabBar: View {
    let tabs: [TradeFilterTab]
    let selectedFilter: TradeFilterTab
    let filterCounts: [TradeFilterTab: Int]
    var isTruncated: Bool = false
    var onSelect: ((TradeFilterTab) -> Void)?

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: AppSpacing.sm) {
                ForEach(tabs, id: \.self) { tab in
                    TradeFilterPill(
                        tab: tab,
                        isSelected: selectedFilter == tab,
                        count: filterCounts[tab] ?? 0,
                        isTruncated: isTruncated,
                        onTap: { onSelect?(tab) }
                    )
                }
            }
        }
    }
}

// MARK: - Filter Pill
struct TradeFilterPill: View {
    let tab: TradeFilterTab
    let isSelected: Bool
    let count: Int
    var isTruncated: Bool = false
    var onTap: (() -> Void)?

    // Hide tabs with zero trades (except "All Trades") — UNLESS the list was
    // truncated to the top-N by value, where a zero count for a type doesn't
    // prove the whale made none of it, so we keep the tab visible.
    private var shouldShow: Bool {
        tab == .all || count > 0 || isTruncated
    }

    var body: some View {
        if shouldShow {
            Button {
                onTap?()
            } label: {
                HStack(spacing: AppSpacing.xs) {
                    if let iconName = tab.iconName {
                        Image(systemName: iconName)
                            .font(AppTypography.iconXS).fontWeight(.semibold)
                            .foregroundColor(isSelected ? AppColors.textOnAccent : tab.iconColor)
                    }

                    Text(tab.rawValue)
                        .font(AppTypography.captionEmphasis)
                }
                .foregroundColor(isSelected ? AppColors.textOnAccent : AppColors.textSecondary)
                .padding(.horizontal, AppSpacing.md)
                .padding(.vertical, AppSpacing.sm)
                .background(
                    // `primaryFill`, not the TEXT-safe `primaryBlue` (#60A5FA in dark,
                    // where `textOnAccent` on it is 2.24:1).
                    isSelected
                        ? AppColors.primaryFill
                        : AppColors.cardBackgroundLight
                )
                .cornerRadius(AppCornerRadius.pill)
            }
            .buttonStyle(.plain)
        }
    }
}

// MARK: - Insights Card
struct TradeGroupInsightsCard: View {
    let insights: [String]

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            ForEach(Array(insights.enumerated()), id: \.offset) { _, insight in
                HStack(alignment: .top, spacing: AppSpacing.sm) {
                    Circle()
                        .fill(AppColors.primaryBlue)
                        .frame(width: 6, height: 6)
                        .padding(.top, 6)

                    Text(insight)
                        .font(AppTypography.body)
                        .foregroundColor(AppColors.textSecondary)
                        .lineSpacing(2)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(AppSpacing.lg)
        .cardSurface(cornerRadius: AppCornerRadius.large)
    }
}

// MARK: - Trade Detail Card
struct TradeDetailCard: View {
    let trade: WhaleTrade
    /// A row alone cannot always say: a member's trade with no bucket and no date looks like a
    /// 13F row, and its amount is then a midpoint guess.
    var whaleIsCongressional: Bool = false
    var onTap: (() -> Void)?

    private var tradedDate: String? {
        trade.tradedDateLabel(whaleIsCongressional: whaleIsCongressional)
    }

    private var amount: String? {
        trade.displayAmount(whaleIsCongressional: whaleIsCongressional)
    }

    /// The weight before and after the trade, on a 13F only. A member of Congress does not
    /// disclose what they hold, so any weight would be a guess.
    private var showsWeights: Bool {
        if whaleIsCongressional || trade.isCongressional { return false }
        return trade.previousAllocation != 0 || trade.newAllocation != 0
    }

    var body: some View {
        Button {
            onTap?()
        } label: {
            HStack(spacing: AppSpacing.md) {
                // Logo placeholder
                TradeTickerLogo(ticker: trade.ticker)

                // Ticker + allocation change
                VStack(alignment: .leading, spacing: AppSpacing.xs) {
                    Text(trade.ticker)
                        .font(AppTypography.bodyEmphasis)
                        .foregroundColor(AppColors.textPrimary)

                    if let instrument = trade.instrumentLabel {
                        Text(instrument)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textSecondary)
                    }

                    if let tradedDate {
                        Text(tradedDate)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textMuted)
                    }

                    if showsWeights {
                        AllocationChangeText(allocationChange: trade.formattedAllocationChange)
                    }
                }

                Spacer()

                // Action badge + amount (STOCK Act bucket for politicians,
                // dollar amount for 13F investors/institutions).
                VStack(alignment: .trailing, spacing: AppSpacing.xs) {
                    TradeActionBadge(action: trade.action)

                    if let amount {
                        Text(amount)
                            .font(AppTypography.bodyEmphasis)
                            .foregroundColor(AppColors.textPrimary)
                            .multilineTextAlignment(.trailing)
                    }
                }
            }
            .padding(AppSpacing.lg)
            .cardSurface(cornerRadius: AppCornerRadius.large)
        }
        .buttonStyle(.plain)
    }
}

// MARK: - Allocation Change Text
struct AllocationChangeText: View {
    let allocationChange: String
    
    var body: some View {
        // Parse the allocation change string (e.g., "0% → 1.5%")
        let components = allocationChange.components(separatedBy: "→")
        
        if components.count == 2 {
            HStack(spacing: 2) {
                Text(components[0].trimmingCharacters(in: .whitespaces))
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                
                Text("→")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                
                Text(components[1].trimmingCharacters(in: .whitespaces))
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textPrimary)
            }
        } else {
            // Fallback if format doesn't match
            Text(allocationChange)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
        }
    }
}

// MARK: - Trade Ticker Logo
struct TradeTickerLogo: View {
    let ticker: String
    /// The logo this view loaded, held so it stays on screen even after the cache evicts it,
    /// and tagged with its symbol so a card reused for another trade never draws the old logo.
    @State private var fetched: (symbol: String, image: UIImage)? = nil

    /// The FMP CDN logo's cache key (trimmed, uppercased ticker); nil for a blank ticker.
    private var logoSymbol: String? {
        CompanyLogoCache.symbol(for: ticker)
    }

    private var backgroundColor: Color {
        let colors: [Color] = [
            AppColors.primaryBlue,
            AppColors.bullish,
            AppColors.alertOrange,
            AppColors.alertPurple,
            AppColors.accentCyan
        ]
        let index = abs(ticker.hashValue) % colors.count
        return colors[index]
    }

    /// Resolved SYNCHRONOUSLY, so a rebuilt card (re-entering the trade group) draws a logo
    /// shown this session on its FIRST frame. It used to be an `AsyncImage`, which starts
    /// every new view at `.empty` (the letter tile).
    private func remoteImage(for symbol: String) -> UIImage? {
        if let cached = CompanyLogoCache.shared.image(for: symbol) { return cached }
        guard let fetched, fetched.symbol == symbol else { return nil }
        return fetched.image
    }

    var body: some View {
        ZStack {
            if let symbol = logoSymbol, let logo = remoteImage(for: symbol) {
                Image(uiImage: logo)
                    .resizable()
                    .aspectRatio(contentMode: .fit)
                    .frame(width: 48, height: 48)
                    .clipShape(RoundedRectangle(cornerRadius: AppCornerRadius.medium))
            } else {
                letterFallback
            }
        }
        .task(id: logoSymbol) {
            guard let symbol = logoSymbol,
                  let image = await CompanyLogoCache.shared.load(symbol),
                  !Task.isCancelled else { return }
            // Only on a change: a cache hit re-assigning the same logo would cost an extra body
            // pass per card appearance (a tuple @State cannot be compared for equality).
            if fetched?.symbol != symbol {
                fetched = (symbol: symbol, image: image)
            }
        }
    }

    private var letterFallback: some View {
        ZStack {
            // Opaque: the letter is TEXT, and a text colour on its own 15% tint
            // fails AA in light (test_ios_theme_parity §6c).
            RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                .fill(AppColors.cardBackgroundLight)
                .frame(width: 48, height: 48)

            Text(String(ticker.prefix(1)))
                .font(AppTypography.bodyEmphasis).fontWeight(.bold)
                .foregroundColor(backgroundColor)
        }
    }
}

// MARK: - Trade Action Badge
struct TradeActionBadge: View {
    let action: WhaleTradeAction

    var body: some View {
        // `textOnFill` on `actionFillColor`: both arms of that member are the ADAPTIVE
        // gain/loss fills, which are bright in dark, so the white this used to carry sat at
        // 2.28 (BOUGHT) / 2.77 (SOLD). It read as a fill-family pairing but the surface was
        // the TEXT family, which is why no fill rule was in jurisdiction.
        Text(action.rawValue)
            .font(AppTypography.caption).fontWeight(.bold)
            .foregroundColor(AppColors.textOnFill)
            .padding(.horizontal, AppSpacing.md)
            .padding(.vertical, AppSpacing.xs)
            .background(action.actionFillColor)
            .cornerRadius(AppCornerRadius.small)
    }
}

// MARK: - Preview
#Preview {
    NavigationStack {
        TradeGroupDetailView(
            tradeGroup: WhaleProfile.warrenBuffett.recentTradeGroups.first!,
            whaleName: "Warren Buffett")
    
    }
 
}
