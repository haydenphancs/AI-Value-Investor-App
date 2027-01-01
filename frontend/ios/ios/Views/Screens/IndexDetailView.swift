//
//  IndexDetailView.swift
//  ios
//
//  Main Index Detail screen displaying index information
//

import SwiftUI

struct IndexDetailView: View {
    /// The bell in `TickerDetailHeader` renders ONLY when `onNotificationTapped`
    /// is non-nil. Every detail screen passed `nil`, so it had never rendered —
    /// this is what it was waiting for.
    @State private var showPriceAlerts = false
    /// The star's popup: which portfolios to keep this asset in.
    @State private var showPortfolioPicker = false
    /// Shared with Tracking → Alerts and the bell sheet, so the bell badges the
    /// moment a rule exists anywhere. See PriceAlertStore.
    @ObservedObject private var priceAlerts = PriceAlertStore.shared

    @StateObject private var viewModel: IndexDetailViewModel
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
    /// Where the chart sits on screen, written by the chart and read by `.backSwipe`, so a
    /// horizontal pan on the chart scrolls history instead of popping the screen. A plain
    /// box, not observed: the chart moving never needs to redraw this screen.
    @State private var chartTouchRegion = ChartTouchRegion()

    let indexSymbol: String

    /// Today's rotating question set for the AI bar.
    ///
    /// Read HERE rather than in the ViewModel: `ChatStartersStore` is `@Observable`, and
    /// only a read inside a `View` body registers the dependency that redraws the row when
    /// the day's fetch lands. Falls back to the ViewModel's fixed set if the store is cold.
    ///
    /// The question names the index ("the S&P 500"), never its data code: a chip reading
    /// "What does ^GSPC actually measure?" put "^GSPC" in the user's own bubble and the
    /// chat's history title. The chat is still grounded on `indexSymbol`.
    private var rotatingAISuggestions: [IndexAISuggestion] {
        let rotated = ChatStartersStore.shared.detailStarters(
            for: .index, symbol: MarketSubjectName.indexQuestionSubject(indexSymbol)
        )
        guard !rotated.isEmpty else { return viewModel.aiSuggestions }
        return rotated.map { IndexAISuggestion(text: $0) }
    }

    init(indexSymbol: String) {
        self.indexSymbol = indexSymbol
        self._viewModel = StateObject(wrappedValue: IndexDetailViewModel(indexSymbol: indexSymbol))
    }

    // Share sheet items
    // Share sheet items.
    //
    // The body is built OUTSIDE the data binding on purpose. This used to return an EMPTY
    // array while the screen was still loading, which presents UIActivityViewController
    // with zero activity items — a blank share sheet. The symbol alone is a poor share but
    // an honest one, and the download link ShareContent appends is the part that matters.
    private var shareItems: [Any] {
        guard let indexData = viewModel.indexData else {
            return ShareContent.items(indexSymbol)
        }
        // No price: see ShareContent.
        return ShareContent.items("\(indexData.indexName) (\(indexData.symbol))")
    }

    /// What the chart frame shows while it has no bars (the chart draws it only then).
    ///
    /// - The user's range / interval change failed or came back empty: THAT answer, under the
    ///   new pill — never the previous range's bars.
    /// - Only the fast-core slice is on screen and the full response is still in flight: a
    ///   shimmer, not "No chart data" (core can land without bars on a cold daily range).
    ///   Gated on `errorMessage`, which the latest full fetch sets when it fails, so a failed
    ///   load never leaves a shimmer that cannot resolve. Not on `isLoading`: a superseded
    ///   fetch (a range tap before the full detail landed) clears that flag while the
    ///   newer one is still in flight, which flashed "No chart data" for its whole wait.
    private var chartPlaceholder: ChartPlaceholder? {
        if viewModel.chartLoadFailed {
            return .note("Chart unavailable for this range. Pull to refresh to try again.")
        }
        if viewModel.indexData == nil, viewModel.errorMessage == nil {
            return .loading
        }
        return nil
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
                    hasActiveAlerts: priceAlerts.hasActiveAlerts(ticker: indexSymbol, assetType: "index"),
                    tickerSymbol: indexSymbol,
                    tickerPrice: isTabBarPinned ? viewModel.indexData?.formattedPrice : nil
                )

                // Error banner (shown when using fallback data)
                if let error = viewModel.errorMessage {
                    HStack(spacing: AppSpacing.sm) {
                        // The offline glyph only for a connection failure: it used to sit
                        // beside every error, a rate limit and an expired session included.
                        Image(systemName: viewModel.errorIsOffline ? "wifi.slash" : "exclamationmark.triangle")
                            .font(.caption)
                        Text(error)
                            .font(AppTypography.caption)
                    }
                    .foregroundColor(AppColors.alertOrange)
                    .padding(.horizontal, AppSpacing.lg)
                    .padding(.vertical, AppSpacing.xs)
                }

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
                    if let indexData = viewModel.headerData {
                        // Full Price Header
                        TickerPriceHeader(
                            companyName: indexData.indexName,
                            symbol: indexData.symbol,
                            price: indexData.formattedPrice,
                            priceChange: indexData.formattedChange,
                            priceChangePercent: indexData.formattedChangePercent,
                            isPositive: indexData.isPositive,
                            marketStatus: indexData.marketStatus,
                            changeKnown: indexData.changeKnown,
                            extendedMove: ExtendedHoursMove.make(
                                snapshot: viewModel.extendedHours,
                                regularPrice: indexData.currentPrice,
                                changeKnown: indexData.changeKnown,
                                isDelisted: false
                            )
                        )
                        .padding(.top, AppSpacing.sm)

                        // Chart
                        TickerChartView(
                            pricePoints: indexData.chartPricePoints,
                            isPositive: indexData.chartIsPositive,
                            selectedRange: $viewModel.selectedChartRange,
                            chartSettings: viewModel.chartSettings,
                            assetContext: viewModel.chartAssetContext,
                            chartDataVersion: viewModel.chartDataVersion,
                            chartEventDates: viewModel.chartEventDates,
                            previousClose: indexData.chartPreviousClose,
                            placeholder: chartPlaceholder,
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
                        // permanent shimmer with no error and no retry. The ETF screen
                        // got this fix; this one did not — which matters more here,
                        // because `snapshots_data` is a deep REQUIRED object graph and
                        // any drift in it fails the whole decode.
                        DetailLoadFailureCard(
                            message: errorMessage,
                            isRetrying: viewModel.isLoading,
                            onRetry: { viewModel.loadIndexData() }
                        )
                    } else {
                        DetailHeaderChartSkeleton(symbol: indexSymbol)
                            .padding(.top, AppSpacing.sm)
                    }
                } tabs: {
                    IndexDetailTabBar(selectedTab: $viewModel.selectedTab)
                } content: {
                    tabContent
                }
            }

            // Bottom AI Chat Bar
            IndexDetailAIBar(
                inputText: $viewModel.aiInputText,
                indexSymbol: indexSymbol,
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
            PriceAlertsSheet(ticker: indexSymbol, assetType: "index")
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
            viewModel.loadIndexData()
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
            // UNCONDITIONAL — `indexData.marketStatus` is the last-fetched value, not the
            // clock, and gating on it latched the screen closed after an overnight
            // background (see TickerDetailView). The loop self-gates per tick.
            viewModel.startLivePriceUpdates()
        }
        // The narrow edge: the key figures scroll sideways.
        .backSwipe(edgeWidth: BackSwipe.narrowEdgeWidth) { handleBackTapped() }
        // OUTSIDE `.backSwipe`, so the modifier and the chart inside read the same box.
        .environment(\.chartTouchRegion, chartTouchRegion)
        .navigationDestination(item: $selectedSearchResult) { selection in
            AssetDetailRouter(selection: selection)
        }
        .sheet(isPresented: $showShareSheet) {
            ShareSheet(items: shareItems)
        }
        .sheet(isPresented: $showTechnicalAnalysisDetail) {
            if let detailData = viewModel.technicalAnalysisDetailData {
                TechnicalAnalysisDetailView(
                    detailData: detailData,
                    livePrice: viewModel.indexData?.currentPrice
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
        .sheet(isPresented: $showSearch) {
            TickerLiveSearchSheet(
                onTickerSelected: { selection in
                    showSearch = false
                    selectedSearchResult = selection
                },
                onDismiss: {
                    showSearch = false
                }
            )
        }
        .aiChatCover(isPresented: $showAIChat, viewModel: chatViewModel)
        // News articles, company websites and whitepapers open INSIDE the app
        // instead of ejecting to Safari (matches Webull / Robinhood).
        .inAppBrowser(link: $viewModel.browserLink)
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
                    stockId: indexSymbol,
                    context: viewModel.contextForCurrentTab,
                    contextType: .index,
                    referenceId: indexSymbol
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
            if let ticker = newValue {
                selectedSearchResult = SearchSelection(symbol: ticker, type: "stock")
                viewModel.pendingTickerNavigation = nil
            }
        }
    }

    // MARK: - Tab Content

    @ViewBuilder
    private var tabContent: some View {
        switch viewModel.selectedTab {
        case .overview:
            if let indexData = viewModel.indexData {
                IndexDetailOverviewContent(
                    indexData: indexData,
                    onAIAnalystTap: {
                        // Always presents. `false` means an earlier answer is still running: the
                        // chat opens on it with this question waiting in the input.
                        _ = chatViewModel.startNewConversation(
                            firstMessage: "Give me a comprehensive Market Deep Dive of \(MarketSubjectName.indexQuestionSubject(indexSymbol)). Analyze the current valuation, breadth and sector rotation, and the macro risks. Include what to watch this week.",
                            stockId: indexSymbol,
                            context: viewModel.contextForCurrentTab,
                            contextType: .index,
                            referenceId: indexSymbol
                        )
                        showAIChat = true
                    },
                    onWebsiteTap: viewModel.handleWebsiteTap
                )
            } else if let errorMessage = viewModel.errorMessage {
                DetailLoadFailureCard(
                    message: errorMessage,
                    isRetrying: viewModel.isLoading,
                    onRetry: { viewModel.loadIndexData() }
                )
            } else {
                DetailTabSkeleton()
            }
        case .news:
            TickerNewsContent(
                articles: viewModel.newsArticles,
                currentTicker: indexSymbol,
                isLoading: viewModel.isNewsLoading,
                hasMoreNews: viewModel.hasMoreNews,
                onArticleTap: viewModel.handleNewsArticleTap,
                onExternalLinkTap: viewModel.handleNewsExternalLink,
                // The chip carries its asset class (an ETF chip opens the ETF screen); the
                // index's own symbol answers nil and is never pushed again.
                onRelatedTickerTap: { ticker in
                    if let selection = viewModel.handleNewsTickerTap(ticker) {
                        selectedSearchResult = selection
                    }
                },
                onLoadMore: viewModel.loadMoreNews,
                // A failed load with nothing on screen is a failure card with a retry,
                // never "No News Available".
                loadFailureMessage: viewModel.newsError,
                onRetry: { Task { await viewModel.retryNews() } },
                assetType: .index,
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

    private func handleSearchTapped() {
        showSearch = true
    }

    private func handleShareTapped() {
        showShareSheet = true
    }
}

// MARK: - Preview
#Preview {
    IndexDetailView(indexSymbol: "^GSPC")
}
