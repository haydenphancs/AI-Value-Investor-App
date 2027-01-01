//
//  CommodityDetailView.swift
//  ios
//
//  Main Commodity Detail screen displaying commodity information
//  Tabs: Overview, News, Analysis
//

import SwiftUI

struct CommodityDetailView: View {
    /// The bell in `TickerDetailHeader` renders ONLY when `onNotificationTapped`
    /// is non-nil. Every detail screen passed `nil`, so it had never rendered —
    /// this is what it was waiting for.
    @State private var showPriceAlerts = false
    /// The star's popup: which portfolios to keep this asset in.
    @State private var showPortfolioPicker = false
    /// Shared with Tracking → Alerts and the bell sheet, so the bell badges the
    /// moment a rule exists anywhere. See PriceAlertStore.
    @ObservedObject private var priceAlerts = PriceAlertStore.shared

    @StateObject private var viewModel: CommodityDetailViewModel
    @StateObject private var chatViewModel = ChatViewModel()
    @Environment(\.dismiss) private var dismiss
    @Environment(\.appState) private var appState
    @State private var showSearch = false
    @State private var showShareSheet = false
    @State private var showTechnicalAnalysisDetail = false
    @State private var showAIChat = false
    @State private var isTabBarPinned: Bool = false
    @State private var selectedSearchResult: SearchSelection?
    /// Stable token keying this screen's compact-mode request + audio overlay host registration.
    @State private var compactToken = UUID().uuidString
    /// Where the chart is on screen, shared by `.backSwipe` and the chart: a pan that starts
    /// on the chart scrolls back in time and must never also pop the screen.
    @State private var chartTouchRegion = ChartTouchRegion()

    let commoditySymbol: String

    /// Today's rotating question set for the AI bar.
    ///
    /// Read HERE rather than in the ViewModel: `ChatStartersStore` is `@Observable`, and
    /// only a read inside a `View` body registers the dependency that redraws the row when
    /// the day's fetch lands. Falls back to the ViewModel's fixed set if the store is cold.
    ///
    /// The question names the commodity ("gold"), never its data code: a chip reading
    /// "What is contango, and does GCUSD suffer from it?" put "GCUSD" in the user's own
    /// bubble and the chat's history title. The chat is still grounded on `commoditySymbol`.
    private var rotatingAISuggestions: [CommodityAISuggestion] {
        let rotated = ChatStartersStore.shared.detailStarters(
            for: .commodity, symbol: MarketSubjectName.commodityQuestionSubject(commoditySymbol)
        )
        guard !rotated.isEmpty else { return viewModel.aiSuggestions }
        return rotated.map { CommodityAISuggestion(text: $0) }
    }

    init(commoditySymbol: String) {
        self.commoditySymbol = commoditySymbol
        self._viewModel = StateObject(wrappedValue: CommodityDetailViewModel(commoditySymbol: commoditySymbol))
    }

    // Share sheet items
    // Share sheet items.
    //
    // The body is built OUTSIDE the data binding on purpose. This used to return an EMPTY
    // array while the screen was still loading, which presents UIActivityViewController
    // with zero activity items — a blank share sheet. The symbol alone is a poor share but
    // an honest one, and the download link ShareContent appends is the part that matters.
    //
    // The NAME the header shows, alone. The model's `symbol` is FMP's internal code (GCUSD,
    // CLUSD), not the fund's ticker, so "SPDR Gold Shares (GCUSD)" sent the recipient to
    // search for a code that finds nothing; the header never draws it either.
    private var shareItems: [Any] {
        guard let name = viewModel.commodityData?.name,
              !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            return ShareContent.items(commoditySymbol)
        }
        // No price: see ShareContent.
        return ShareContent.items(name)
    }

    /// What the chart frame shows on a DAILY range while it has no bars (the chart draws a
    /// placeholder only then): the failed answer to the user's range / interval change — the
    /// view model clears the previous selection's bars rather than leave them under the new
    /// pill. Otherwise nil, and the canvas says "No chart data". An intraday range keeps its
    /// own note above, whose wording already covers a failed fetch.
    private var failedRangePlaceholder: ChartPlaceholder? {
        viewModel.chartLoadFailed
            ? .note("Chart unavailable for this range. Pull to refresh to try again.")
            : nil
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
                    hasActiveAlerts: priceAlerts.hasActiveAlerts(ticker: commoditySymbol, assetType: "commodity"),
                    tickerSymbol: commoditySymbol,
                    tickerPrice: isTabBarPinned ? viewModel.commodityData?.formattedPrice : nil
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
                    if let commodityData = viewModel.headerData {
                        // Commodity Price Header
                        CommodityPriceHeader(
                            commodityName: commodityData.name,
                            symbol: commodityData.symbol,
                            price: commodityData.formattedPrice,
                            priceChange: commodityData.formattedChange,
                            priceChangePercent: commodityData.formattedChangePercent,
                            isPositive: commodityData.isPositive,
                            marketStatus: commodityData.marketStatus,
                            changeKnown: commodityData.changeKnown,
                            extendedMove: ExtendedHoursMove.make(
                                snapshot: viewModel.extendedHours,
                                regularPrice: commodityData.currentPrice,
                                changeKnown: commodityData.changeKnown,
                                isDelisted: false
                            )
                        )
                        .padding(.top, AppSpacing.sm)

                        // Chart
                        TickerChartView(
                            pricePoints: commodityData.chartPricePoints,
                            isPositive: commodityData.chartIsPositive,
                            selectedRange: $viewModel.selectedChartRange,
                            chartSettings: viewModel.chartSettings,
                            assetContext: viewModel.chartAssetContext,
                            chartDataVersion: viewModel.chartDataVersion,
                            previousClose: commodityData.chartPreviousClose,
                            // FRED-sourced WTI and Henry Hub publish one settled value per day,
                            // so the backend answers 1D/1W with no bars by design
                            // (`commodity_service`), and a remembered 1D can now be the range this
                            // screen OPENS on. The same empty answer also comes back when an
                            // ETF-backed metal's intraday fetch FAILS (the service returns [] on
                            // an upstream error), so the wording claims only what is true in
                            // both cases — never "no intraday prices" about gold.
                            placeholder: viewModel.selectedChartRange.defaultInterval.isIntraday
                                ? .note("Intraday chart unavailable for this commodity. Try 3M or longer.")
                                : failedRangePlaceholder,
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
                            onRetry: { viewModel.loadCommodityData() }
                        )
                    } else {
                        DetailHeaderChartSkeleton(symbol: commoditySymbol)
                            .padding(.top, AppSpacing.sm)
                    }
                } tabs: {
                    CommodityDetailTabBar(selectedTab: $viewModel.selectedTab)
                } content: {
                    tabContent
                }
            }

            // Bottom AI Chat Bar
            CommodityDetailAIBar(
                inputText: $viewModel.aiInputText,
                commoditySymbol: commoditySymbol,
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
            PriceAlertsSheet(ticker: commoditySymbol, assetType: "commodity")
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
            viewModel.loadCommodityData()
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
        // Socket lifecycle, mirroring IndexDetailView. Without these the connection
        // outlives the screen and keeps ticking in the background.
        .onDisappear {
            viewModel.stopLivePriceUpdates()
            viewModel.screenDisappeared()
        }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.willResignActiveNotification)) { _ in
            viewModel.stopLivePriceUpdates()
        }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)) { _ in
            // Commodities are continuously-quoted futures, so unlike the equity screens
            // there is no market-status gate here — reconnect whenever we come forward.
            viewModel.startLivePriceUpdates()
        }
        // The narrow edge: the key figures scroll sideways.
        .backSwipe(edgeWidth: BackSwipe.narrowEdgeWidth) { handleBackTapped() }
        // OUTSIDE `.backSwipe`, so the modifier and the chart inside read the same box.
        .environment(\.chartTouchRegion, chartTouchRegion)
        .sheet(isPresented: $showShareSheet) {
            ShareSheet(items: shareItems)
        }
        .sheet(isPresented: $showTechnicalAnalysisDetail) {
            if let detailData = viewModel.technicalAnalysisDetailData {
                TechnicalAnalysisDetailView(
                    detailData: detailData,
                    livePrice: viewModel.commodityData?.currentPrice
                )
            } else {
                Group {
                    if viewModel.isTechnicalDetailLoading {
                        ProgressView("Loading technical analysis...")
                    } else {
                        VStack(spacing: 10) {
                            Image(systemName: "chart.bar.xaxis")
                                .font(.system(size: 30))
                                .foregroundColor(AppColors.textMuted)
                            Text("Technical details are unavailable right now.\nPlease try again later.")
                                .font(.subheadline)
                                .foregroundColor(AppColors.textSecondary)
                                .multilineTextAlignment(.center)
                        }
                        .padding()
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(AppColors.background)
                .onAppear { viewModel.fetchTechnicalAnalysisDetail() }
            }
        }
        .fullScreenCover(isPresented: $showSearch) {
            SearchView()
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
                if chatViewModel.startNewConversation(
                    firstMessage: query,
                    stockId: commoditySymbol,
                    context: viewModel.contextForCurrentTab,
                    contextType: .commodity,
                    referenceId: commoditySymbol
                ) {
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
                // screen's own "commodity" sent every news related-ticker chip
                // (an equity symbol) to the wrong detail screen.
                selectedSearchResult = selection
                viewModel.pendingTickerNavigation = nil
            }
        }
    }

    // MARK: - Tab Content

    @ViewBuilder
    private var tabContent: some View {
        switch viewModel.selectedTab {
        case .overview:
            if let commodityData = viewModel.commodityData {
                CommodityDetailOverviewContent(
                    commodityData: commodityData,
                    onRelatedCommodityTap: viewModel.handleRelatedCommodityTap
                )
            } else if let errorMessage = viewModel.errorMessage {
                DetailLoadFailureCard(
                    message: errorMessage,
                    isRetrying: viewModel.isLoading,
                    onRetry: { viewModel.loadCommodityData() }
                )
            } else {
                DetailTabSkeleton()
            }

        case .news:
            TickerNewsContent(
                articles: viewModel.newsArticles,
                currentTicker: commoditySymbol,
                isLoading: viewModel.isNewsLoading,
                hasMoreNews: viewModel.hasMoreNews,
                onArticleTap: viewModel.handleNewsArticleTap,
                onExternalLinkTap: viewModel.handleNewsExternalLink,
                onRelatedTickerTap: viewModel.handleNewsTickerTap,
                onLoadMore: viewModel.loadMoreNews,
                // A failed load with nothing on screen is a failure card with a retry,
                // never "No News Available".
                loadFailureMessage: viewModel.newsError,
                onRetry: { Task { await viewModel.retryNews() } },
                assetType: .commodity,
                isLoadingMore: viewModel.newsPager.isLoadingMore,
                loadMoreFailureMessage: viewModel.newsPager.loadMoreFailure,
                onRetryLoadMore: { viewModel.retryMoreNews() },
                loadMoreToken: viewModel.newsPager.sentinelToken
            )
            // Defer AI enrichment to when the News tab is actually viewed.
            .onAppear { viewModel.newsTabAppeared() }

        case .analysis:
            VStack(spacing: AppSpacing.lg) {
                if let technicalData = viewModel.technicalAnalysisData {
                    TechnicalAnalysisSection(
                        technicalData: technicalData,
                        onDetailTapped: {
                            showTechnicalAnalysisDetail = true
                            Task { await viewModel.retryTechnicalAnalysis(keepingHeld: true) }
                        }
                    )
                } else if !viewModel.isTechnicalLoaded {
                    RoundedRectangle(cornerRadius: 12)
                        .cardFill()
                        .frame(height: 180)
                        .shimmer()
                } else if let message = viewModel.technicalUnavailableMessage {
                    // Loaded, but there is nothing to show. This branch did not exist:
                    // the tab rendered an entirely BLANK screen, which reads as a broken
                    // app rather than as absent data, and offered no way to recover.
                    if viewModel.technicalIsRetryable {
                        InlineRetryNotice(message: message) {
                            Task { await viewModel.retryTechnicalAnalysis() }
                        }
                    } else {
                        // Permanent for this asset — a Try Again button would promise
                        // something that can never succeed.
                        ChartUnavailableView(message: message)
                            .frame(height: 180)
                    }
                }

                // Clears the floating Ask Cay AI bar. Token, not a literal: the bar and its
                // chips are text and grow with the content size (see AppSpacing.aiBarReserve).
                Spacer()
                    .frame(height: AppSpacing.aiBarReserve)
            }
            .padding(.horizontal, AppSpacing.lg)
            .padding(.top, AppSpacing.lg)
        }
    }

    // MARK: - Action Handlers

    private func handleBackTapped() {
        dismiss()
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
    CommodityDetailView(commoditySymbol: "GCUSD")
}
