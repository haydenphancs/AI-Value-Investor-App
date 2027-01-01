//
//  ETFDetailView.swift
//  ios
//
//  Main ETF Detail screen displaying exchange-traded fund information
//  Tabs: Overview, News
//

import SwiftUI

struct ETFDetailView: View {
    /// The bell in `TickerDetailHeader` renders ONLY when `onNotificationTapped`
    /// is non-nil. Every detail screen passed `nil`, so it had never rendered —
    /// this is what it was waiting for.
    @State private var showPriceAlerts = false
    /// The star's popup: which portfolios to keep this asset in.
    @State private var showPortfolioPicker = false
    /// Shared with Tracking → Alerts and the bell sheet, so the bell badges the
    /// moment a rule exists anywhere. See PriceAlertStore.
    @ObservedObject private var priceAlerts = PriceAlertStore.shared

    @StateObject private var viewModel: ETFDetailViewModel
    @Environment(\.dismiss) private var dismiss
    @Environment(\.appState) private var appState
    @State private var showSearch = false
    @State private var showShareSheet = false
    @State private var showAIChat = false
    @State private var isTabBarPinned: Bool = false
    @State private var selectedSearchResult: SearchSelection?
    @StateObject private var chatViewModel = ChatViewModel()
    /// Stable token keying this screen's compact-mode request + audio overlay host registration.
    @State private var compactToken = UUID().uuidString
    /// The chart's on-screen frame, shared by the chart (which writes it) and `.backSwipe`
    /// (which skips a drag that starts on it — dragging right there scrolls back in time).
    @State private var chartTouchRegion = ChartTouchRegion()

    let etfSymbol: String

    /// Today's rotating question set for the AI bar.
    ///
    /// Read HERE rather than in the ViewModel: `ChatStartersStore` is `@Observable`, and
    /// only a read inside a `View` body registers the dependency that redraws the row when
    /// the day's fetch lands. Falls back to the ViewModel's fixed set if the store is cold.
    private var rotatingAISuggestions: [ETFAISuggestion] {
        let rotated = ChatStartersStore.shared.detailStarters(for: .etf, symbol: etfSymbol)
        guard !rotated.isEmpty else { return viewModel.aiSuggestions }
        return rotated.map { ETFAISuggestion(text: $0) }
    }

    /// `initialTab` is the notification deep link's tab (`NotificationRouteContent`); every
    /// other caller keeps Overview.
    init(etfSymbol: String, initialTab: ETFDetailTab = .overview) {
        self.etfSymbol = etfSymbol
        self._viewModel = StateObject(wrappedValue: ETFDetailViewModel(
            etfSymbol: etfSymbol, initialTab: initialTab
        ))
    }

    // Share sheet items
    // Share sheet items.
    //
    // The body is built OUTSIDE the data binding on purpose. This used to return an EMPTY
    // array while the screen was still loading, which presents UIActivityViewController
    // with zero activity items — a blank share sheet. The symbol alone is a poor share but
    // an honest one, and the download link ShareContent appends is the part that matters.
    private var shareItems: [Any] {
        guard let etfData = viewModel.etfData else {
            return ShareContent.items(etfSymbol)
        }
        // No price: see ShareContent.
        return ShareContent.items("\(etfData.name) (\(etfData.symbol))")
    }

    var body: some View {
        ZStack(alignment: .bottom) {
            // Background
            AppColors.background
                .ignoresSafeArea()

            // Main Content
            VStack(spacing: 0) {
                // Navigation Header
                TickerDetailHeader(
                    onBackTapped: handleBackTapped,
                    onSearchTapped: handleSearchTapped,
                    // Bell glyph must stay identical to PriceAlertRuleRow — see
                    // TickerDetailHeader.hasActiveAlerts.
                    onNotificationTapped: { showPriceAlerts = true },
                    onFavoriteTapped: { showPortfolioPicker = true },
                    onMoreTapped: handleShareTapped,
                    isFavorite: viewModel.isFavorite,
                    hasActiveAlerts: priceAlerts.hasActiveAlerts(ticker: etfSymbol, assetType: "etf"),
                    tickerSymbol: etfSymbol,
                    tickerPrice: isTabBarPinned ? viewModel.etfData?.formattedPrice : nil
                )

                // Eager container + an overlay-pinned tab bar. The LazyVStack that used
                // to be here re-walked its predecessors every frame to place the pinned
                // section header, and a live-price tick resizes its first child — so the
                // walk restarted continuously while scrolling. See DetailScrollContainer.
                DetailScrollContainer(
                    isTabBarPinned: $isTabBarPinned,
                    onRefresh: { await viewModel.refresh() }
                ) {
                    // Content above tab bar (scrolls away)
                    // `headerData` is the full model once it lands and the fast-core
                    // slice until then — the header and chart are the only things
                    // core can fill, so ONLY this gate takes it. The tabs below keep
                    // waiting for the full response, exactly as the stock screen does.
                    if let etfData = viewModel.headerData {
                        // ETF Price Header
                        TickerPriceHeader(
                            companyName: etfData.name,
                            symbol: etfData.symbol,
                            price: etfData.formattedPrice,
                            priceChange: etfData.formattedChange,
                            priceChangePercent: etfData.formattedChangePercent,
                            isPositive: etfData.isPositive,
                            marketStatus: etfData.marketStatus,
                            changeKnown: etfData.changeKnown,
                            extendedMove: ExtendedHoursMove.make(
                                snapshot: viewModel.extendedHours,
                                regularPrice: etfData.currentPrice,
                                changeKnown: etfData.changeKnown,
                                isDelisted: false
                            )
                        )
                        .padding(.top, AppSpacing.sm)

                        // Chart
                        TickerChartView(
                            pricePoints: etfData.chartPricePoints,
                            isPositive: etfData.chartIsPositive,
                            selectedRange: $viewModel.selectedChartRange,
                            chartSettings: viewModel.chartSettings,
                            assetContext: viewModel.chartAssetContext,
                            chartDataVersion: viewModel.chartDataVersion,
                            previousClose: etfData.chartPreviousClose,
                            placeholder: chartPlaceholder(hasBars: !etfData.chartPricePoints.isEmpty),
                            history: viewModel.chartHistory.state,
                            onNeedOlderBars: { viewModel.loadOlderChartBars(userInitiated: $0) },
                            dataRange: viewModel.chartDataRange,
                            dataInterval: viewModel.chartDataInterval,
                            afterHoursTail: viewModel.extendedHours?.tail
                        )
                    } else if let errorMessage = viewModel.errorMessage {
                        // The ViewModel has been writing this message all along and
                        // nothing rendered it: on failure the screen fell through to
                        // a skeleton that never resolved, so the user sat on a
                        // permanent shimmer with no error and no retry.
                        DetailLoadFailureCard(
                            message: errorMessage,
                            isRetrying: viewModel.isLoading,
                            onRetry: { viewModel.loadETFData() }
                        )
                    } else {
                        DetailHeaderChartSkeleton(symbol: etfSymbol)
                            .padding(.top, AppSpacing.sm)
                    }
                } tabs: {
                    ETFDetailTabBar(selectedTab: $viewModel.selectedTab)
                } content: {
                    tabContent
                }
            }

            // Bottom AI Chat Bar
            ETFDetailAIBar(
                inputText: $viewModel.aiInputText,
                etfSymbol: etfSymbol,
                suggestions: rotatingAISuggestions,
                onSuggestionTap: viewModel.handleSuggestionTap,
                onSend: viewModel.handleAISend
            )

            // No blocking LoadingOverlay — it covered the header + ate the back tap.
            // The price+chart area shows a shimmer skeleton until data loads.
        }
        .portfolioPicker(
            isPresented: $showPortfolioPicker, ticker: viewModel.storedSymbol,
            onToggle: viewModel.setPortfolio
        )
        .chartIntervalMenu()
        .navigationBarHidden(true)
        .sheet(isPresented: $showPriceAlerts) {
            PriceAlertsSheet(ticker: etfSymbol, assetType: "etf",
                             currentPrice: viewModel.alertFormPrice)
                // A sheet draws ABOVE the root's error toast, so a refused add, toggle or delete
                // was never seen (`ErrorPresentationHost`).
                .errorPresentationHost()
                .environment(\.appState, appState)
        }
        // The player is the square beside "Ask Cay AI" (`ChatBarAudioControl`) while this asset
        // screen is open; forceCompact stands the root's floating player down so it never lands on
        // that bar. Also supplies the full-screen player above this fullScreenCover.
        .globalAudioOverlay(token: compactToken, forceCompact: true)
        .task {
            // Today's starter questions. One shared request per ET day across all six
            // surfaces that show a chip row — the store joins, caches and date-gates.
            Task { await ChatStartersStore.shared.prefetch() }
            viewModel.loadETFData()
            // Lazy on purpose. Hooking AppState.onAuthenticated would add a request
            // to every cold launch of a signed-in user for a feature most never use;
            // one ≤40-row response here serves the bell on every screen for 5 min.
            Task { await priceAlerts.loadIfStale() }
        }
        // News enrichment sends only while the screen is on screen: an article's full-screen
        // cover fires both too, and on the way back the stopped run starts again.
        .onAppear {
            viewModel.screenAppeared()
        }
        .onDisappear {
            viewModel.stopLivePriceUpdates()
            viewModel.screenDisappeared()
        }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.willResignActiveNotification)) { _ in
            viewModel.stopLivePriceUpdates()
        }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)) { _ in
            // Unconditional: gating this on `etfData.marketStatus` — a value captured at
            // the LAST fetch — latched the refresh off across an overnight background
            // (opened at 20:30 ET, foregrounded at 09:40 → still `.closed` → no timer →
            // last night's price under a "Market Closed" badge all session). The timer
            // self-gates per tick on the wall clock (`MarketHoursUtil.isMarketActive()`)
            // and its first live tick rewrites `marketStatus`. See
            // `ETFDetailViewModel.maybeStartStreaming` / `CommodityDetailView`.
            viewModel.startLivePriceUpdates()
        }
        // The narrow edge: the key figures scroll sideways.
        .backSwipe(edgeWidth: BackSwipe.narrowEdgeWidth) { handleBackTapped() }
        // OUTSIDE `.backSwipe`, so the modifier and the chart inside read the same box.
        .environment(\.chartTouchRegion, chartTouchRegion)
        .sheet(isPresented: $showShareSheet) {
            ShareSheet(items: shareItems)
        }
        .aiChatCover(isPresented: $showAIChat, viewModel: chatViewModel)
        // News articles, company websites and whitepapers open INSIDE the app
        // instead of ejecting to Safari (matches Webull / Robinhood).
        .inAppBrowser(link: $viewModel.browserLink)
        .navigationDestination(item: $selectedSearchResult) { selection in
            AssetDetailRouter(selection: selection)
        }
        .onChange(of: viewModel.pendingAIQuery) { oldValue, newValue in
            if let query = newValue {
                // Only present the cover if the conversation was actually SEEDED.
                // `startNewConversation` returns false when a previous turn is still
                // streaming (`guard !isAITyping`), and the result was discarded — so the
                // cover opened on the PREVIOUS conversation and the question the user
                // just typed was silently thrown away. Put it back in the input box
                // instead, so nothing is lost.
                if chatViewModel.startNewConversation(firstMessage: query, stockId: etfSymbol, context: viewModel.contextForCurrentTab, contextType: .etf, referenceId: etfSymbol) {
                    viewModel.pendingAIQuery = nil
                    showAIChat = true
                } else {
                    viewModel.aiInputText = query
                    viewModel.pendingAIQuery = nil
                }
            }
        }
        .onChange(of: viewModel.pendingTickerNavigation) { oldValue, newValue in
            if let selection = newValue {
                // The type travels WITH the symbol now — hardcoding this
                // screen's own "etf" sent every news related-ticker chip
                // (an equity symbol) to the wrong detail screen.
                selectedSearchResult = selection
                viewModel.pendingTickerNavigation = nil
            }
        }
        .fullScreenCover(isPresented: $showSearch) {
            SearchView()
        }
    }

    // MARK: - Chart placeholder

    /// What the chart frame draws in place of the canvas while it has no bars (the chart
    /// shows it only then): the failed answer to a range change — the view model clears the
    /// previous range's bars rather than leave them under the new pill — or the loading
    /// block while bars are on their way (a cold daily core carries none). Otherwise nil,
    /// and the canvas says "No chart data".
    private func chartPlaceholder(hasBars: Bool) -> ChartPlaceholder? {
        if viewModel.chartLoadFailed { return .note("Couldn't load this range") }
        if !hasBars && (viewModel.isLoading || viewModel.isChartLoading) { return .loading }
        return nil
    }

    // MARK: - Tab Content

    @ViewBuilder
    private var tabContent: some View {
        switch viewModel.selectedTab {
        case .overview:
            if let etfData = viewModel.etfData {
                ETFDetailOverviewContent(
                    etfData: etfData,
                    onDeepResearchTap: {
                        handleDeepResearchTap()
                    },
                    onWebsiteTap: viewModel.handleWebsiteTap,
                    onRelatedETFTap: viewModel.handleRelatedETFTap
                )
            } else if let errorMessage = viewModel.errorMessage {
                DetailLoadFailureCard(
                    message: errorMessage,
                    isRetrying: viewModel.isLoading,
                    onRetry: { viewModel.loadETFData() }
                )
            } else {
                DetailTabSkeleton()
            }
        case .news:
            TickerNewsContent(
                articles: viewModel.newsArticles,
                currentTicker: etfSymbol,
                isLoading: viewModel.isNewsLoading,
                hasMoreNews: viewModel.hasMoreNews,
                onArticleTap: viewModel.handleNewsArticleTap,
                onExternalLinkTap: viewModel.handleNewsExternalLink,
                onRelatedTickerTap: viewModel.handleNewsTickerTap,
                onLoadMore: { viewModel.loadMoreNews() },
                // A failed load with nothing on screen is a failure card with a retry,
                // never "No News Available".
                loadFailureMessage: viewModel.newsError,
                onRetry: { Task { await viewModel.retryNews() } },
                assetType: .etf,
                isLoadingMore: viewModel.newsPager.isLoadingMore,
                loadMoreFailureMessage: viewModel.newsPager.loadMoreFailure,
                onRetryLoadMore: { viewModel.retryMoreNews() },
                loadMoreToken: viewModel.newsPager.sentinelToken
            )
            // Defer AI enrichment to when the News tab is actually viewed.
            .onAppear { viewModel.newsTabAppeared() }
        }
    }

    private func placeholderContent(title: String, description: String) -> some View {
        VStack(spacing: AppSpacing.lg) {
            Image(systemName: "chart.bar.doc.horizontal")
                .font(AppTypography.iconHero)
                .foregroundColor(AppColors.textMuted)

            Text(title)
                .font(AppTypography.titleCompact)
                .foregroundColor(AppColors.textPrimary)

            Text(description)
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.center)

            Spacer()
                .frame(height: 150)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, AppSpacing.xxxl)
        .padding(.horizontal, AppSpacing.lg)
    }

    // MARK: - Action Handlers

    private func handleBackTapped() {
        dismiss()
    }

    /// A fund is not a company, so this goes to Cay AI — never to the Research tab.
    ///
    /// The research report is built from an FMP company profile, income statements and peers
    /// (`ticker_report_data_collector` RAISES without a profile), and the report target picker
    /// says so outright: "ETFs and crypto aren't supported here". Chat, by contrast, already has
    /// a grounded ETF branch in `ChatContextResolver` that nothing was using.
    ///
    /// This handler was previously `if let onNavigateToResearch { … }` with NO else, and no call
    /// site ever passed that closure — so the button was inert in every shipped build.
    ///
    /// Always presents. `false` means an earlier answer is still running: the chat opens on it with
    /// this question waiting in the input. Not presenting made the button look dead.
    private func handleDeepResearchTap() {
        _ = chatViewModel.startNewConversation(
            firstMessage: "Give me a comprehensive Deep Analysis of \(etfSymbol). Cover what it holds, how concentrated it is, cost, how it has tracked its benchmark, and the key risks.",
            stockId: etfSymbol,
            context: viewModel.contextForCurrentTab,
            contextType: .etf,
            referenceId: etfSymbol
        )
        showAIChat = true
    }

    private func handleSearchTapped() {
        showSearch = true
    }

    private func handleShareTapped() {
        showShareSheet = true
    }
}

// MARK: - Preview
#Preview {
    ETFDetailView(etfSymbol: "SPY")
}
