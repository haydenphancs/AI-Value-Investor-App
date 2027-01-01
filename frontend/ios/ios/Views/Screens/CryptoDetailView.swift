//
//  CryptoDetailView.swift
//  ios
//
//  Main Crypto Detail screen displaying cryptocurrency information
//  Tabs: Overview, News, Analysis
//

import SwiftUI

struct CryptoDetailView: View {
    /// The bell in `TickerDetailHeader` renders ONLY when `onNotificationTapped`
    /// is non-nil. Every detail screen passed `nil`, so it had never rendered —
    /// this is what it was waiting for.
    @State private var showPriceAlerts = false
    /// The star's popup: which portfolios to keep this asset in.
    @State private var showPortfolioPicker = false
    /// Shared with Tracking → Alerts and the bell sheet, so the bell badges the
    /// moment a rule exists anywhere. See PriceAlertStore.
    @ObservedObject private var priceAlerts = PriceAlertStore.shared

    @StateObject private var viewModel: CryptoDetailViewModel
    @StateObject private var chatViewModel = ChatViewModel()
    @Environment(\.dismiss) private var dismiss
    @Environment(\.appState) private var appState
    @State private var showMoreOptions = false
    @State private var showTechnicalAnalysisDetail = false
    /// The Analysis tab's toggles, remembered on this device (TestFlight 1.0 (9): set once,
    /// keep). They were `@Published` copies on the ViewModel with hard defaults, so every
    /// pushed coin and every relaunch reset them. The momentum key is the one the stock
    /// screen binds; this tab shows no analyst card today, but the shared content requires
    /// the binding, and a stored choice beats a `.constant` that would swallow a tap.
    @AppStorage(FearGreedTimeframe.storageKey) private var fearGreedTimeframeID: String = FearGreedTimeframe.defaultChoice.storageID
    @AppStorage(AnalystMomentumPeriod.storageKey) private var momentumPeriodID: String = AnalystMomentumPeriod.defaultChoice.storageID
    @AppStorage(SentimentTimeframe.storageKey) private var sentimentTimeframeID: String = SentimentTimeframe.defaultChoice.storageID
    @State private var showSearch = false
    @State private var showShareSheet = false
    @State private var showAIChat = false
    @State private var isTabBarPinned: Bool = false
    @State private var selectedSearchResult: SearchSelection?
    /// Stable token keying this screen's compact-mode request + audio overlay host registration.
    @State private var compactToken = UUID().uuidString
    /// Where the chart is on screen, shared by the chart (which writes it) and `.backSwipe`
    /// (which skips a drag that starts on the chart — dragging right there scrolls back in
    /// time). A plain reference box, never published.
    @State private var chartTouchRegion = ChartTouchRegion()

    let cryptoSymbol: String

    /// Today's rotating question set for the AI bar.
    ///
    /// Read HERE rather than in the ViewModel: `ChatStartersStore` is `@Observable`, and
    /// only a read inside a `View` body registers the dependency that redraws the row when
    /// the day's fetch lands. Falls back to the ViewModel's fixed set if the store is cold.
    private var rotatingAISuggestions: [CryptoAISuggestion] {
        let rotated = ChatStartersStore.shared.detailStarters(for: .crypto, symbol: cryptoSymbol)
        guard !rotated.isEmpty else { return viewModel.aiSuggestions }
        return rotated.map { CryptoAISuggestion(text: $0) }
    }

    /// `initialTab` is the notification deep link's tab (`NotificationRouteContent`); every
    /// other caller keeps Overview.
    init(cryptoSymbol: String, initialTab: CryptoDetailTab = .overview) {
        // Bare form everywhere on screen; `CryptoSymbol.pair` builds the FMP
        // pair where one is needed. Home passes "BTCUSD", search passes "BTC".
        self.cryptoSymbol = CryptoSymbol.bare(cryptoSymbol)
        self._viewModel = StateObject(wrappedValue: CryptoDetailViewModel(
            cryptoSymbol: CryptoSymbol.bare(cryptoSymbol), initialTab: initialTab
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
        guard let cryptoData = viewModel.cryptoData else {
            return ShareContent.items(cryptoSymbol)
        }
        // No price: see ShareContent.
        return ShareContent.items("\(cryptoData.name) (\(cryptoData.symbol))")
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
                    hasActiveAlerts: priceAlerts.hasActiveAlerts(ticker: cryptoSymbol, assetType: "crypto"),
                    tickerSymbol: cryptoSymbol,
                    tickerPrice: isTabBarPinned ? viewModel.cryptoData?.formattedPrice : nil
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
                    if let cryptoData = viewModel.headerData {
                        // Crypto Price Header
                        CryptoPriceHeader(
                            cryptoName: cryptoData.name,
                            symbol: cryptoData.symbol,
                            price: cryptoData.formattedPrice,
                            priceChange: cryptoData.formattedChange,
                            priceChangePercent: cryptoData.formattedChangePercent,
                            isPositive: cryptoData.isPositive,
                            marketStatus: cryptoData.marketStatus,
                            changeKnown: cryptoData.changeKnown
                        )
                        .padding(.top, AppSpacing.sm)

                        // Chart
                        TickerChartView(
                            pricePoints: cryptoData.chartPricePoints,
                            isPositive: cryptoData.chartIsPositive,
                            selectedRange: $viewModel.selectedChartRange,
                            chartSettings: viewModel.chartSettings,
                            assetContext: viewModel.chartAssetContext,
                            chartDataVersion: viewModel.chartDataVersion,
                            previousClose: cryptoData.chartPreviousClose,
                            // Drawn only while the frame has no bars: the fast core carries
                            // none, so this shimmers until the bars-only route answers, and a
                            // range tap that failed or came back empty says so instead of
                            // leaving the previous range's bars under the new pill.
                            placeholder: chartPlaceholder(hasBars: !cryptoData.chartPricePoints.isEmpty),
                            history: viewModel.chartHistory.state,
                            onNeedOlderBars: { viewModel.loadOlderChartBars(userInitiated: $0) },
                            dataRange: viewModel.chartDataRange,
                            dataInterval: viewModel.chartDataInterval
                        )

                        // The 2Y pill replaces 5Y/ALL on crypto because CoinGecko Basic
                        // serves 730 days and 401s past it (`CRYPTO_HISTORY_YEARS`).
                        // Say so where the user is looking, rather than leaving the
                        // shorter horizon to be discovered ("we have crypto for only
                        // 2 years" — TestFlight, build 1.0 (8)).
                        if viewModel.selectedChartRange == .twoYears {
                            Text("History limited to 2 years")
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.textMuted)
                                .frame(maxWidth: .infinity)
                                .padding(.top, AppSpacing.xs)
                                .accessibilityLabel("Crypto price history is limited to 2 years")
                        }
                    } else if let errorMessage = viewModel.errorMessage {
                        // The ViewModel has been writing this message all along and
                        // nothing rendered it: on failure the screen fell through to
                        // a skeleton that never resolved, so the user sat on a
                        // permanent shimmer with no error and no retry.
                        DetailLoadFailureCard(
                            message: errorMessage,
                            isRetrying: viewModel.isLoading,
                            onRetry: { viewModel.loadCryptoData() }
                        )
                    } else {
                        DetailHeaderChartSkeleton(symbol: cryptoSymbol)
                            .padding(.top, AppSpacing.sm)
                    }
                } tabs: {
                    CryptoDetailTabBar(selectedTab: $viewModel.selectedTab)
                } content: {
                    tabContent
                }
            }

            // Bottom AI Chat Bar
            CryptoDetailAIBar(
                inputText: $viewModel.aiInputText,
                cryptoSymbol: cryptoSymbol,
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
            PriceAlertsSheet(ticker: cryptoSymbol, assetType: "crypto",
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
            viewModel.loadCryptoData()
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
        // The narrow edge: the key figures scroll sideways.
        .backSwipe(edgeWidth: BackSwipe.narrowEdgeWidth) { handleBackTapped() }
        // OUTSIDE `.backSwipe`, so the modifier and the chart inside read the same box.
        .environment(\.chartTouchRegion, chartTouchRegion)
        .confirmationDialog("Options", isPresented: $showMoreOptions) {
            Button("Share") {
                handleShare()
            }
            Button("Add to Watchlist") {
                handleAddToWatchlist()
            }
            Button("Compare") {
                handleCompare()
            }
            Button("Cancel", role: .cancel) {}
        }
        .sheet(isPresented: $showShareSheet) {
            ShareSheet(items: shareItems)
        }
        .sheet(isPresented: $showTechnicalAnalysisDetail) {
            if let detailData = viewModel.technicalAnalysisDetailData {
                TechnicalAnalysisDetailView(
                    detailData: detailData,
                    livePrice: viewModel.cryptoData?.currentPrice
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
                    stockId: CryptoSymbol.pair(cryptoSymbol),
                    context: viewModel.contextForCurrentTab,
                    contextType: .crypto,
                    referenceId: cryptoSymbol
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
                // screen's own "crypto" sent every news related-ticker chip
                // (an equity symbol) to the wrong detail screen.
                selectedSearchResult = selection
                viewModel.pendingTickerNavigation = nil
            }
        }
    }

    // MARK: - Chart Placeholder

    /// What an EMPTY chart frame shows. A note when the last range / interval tap (or the
    /// first load) ended without bars — worded to be true both for a failure and for an
    /// empty answer — and a shimmer while bars are on their way. nil once bars are in hand
    /// (the chart only draws a placeholder over no bars anyway).
    private func chartPlaceholder(hasBars: Bool) -> ChartPlaceholder? {
        guard !hasBars else { return nil }
        if viewModel.chartLoadFailed {
            return .note("Chart unavailable for this range right now. Pull to refresh or try another range.")
        }
        return viewModel.isChartLoading ? .loading : nil
    }

    // MARK: - Tab Content

    @ViewBuilder
    private var tabContent: some View {
        switch viewModel.selectedTab {
        case .overview:
            if let cryptoData = viewModel.cryptoData {
                CryptoDetailOverviewContent(
                    cryptoData: cryptoData,
                    onDeepResearchTap: {
                        handleDeepResearchTap()
                    },
                    onWebsiteTap: viewModel.handleWebsiteTap,
                    onWhitepaperTap: viewModel.handleWhitepaperTap,
                    onRelatedCryptoTap: viewModel.handleRelatedCryptoTap
                )
            } else if let errorMessage = viewModel.errorMessage {
                DetailLoadFailureCard(
                    message: errorMessage,
                    isRetrying: viewModel.isLoading,
                    onRetry: { viewModel.loadCryptoData() }
                )
            } else {
                DetailTabSkeleton()
            }
        case .news:
            TickerNewsContent(
                articles: viewModel.newsArticles,
                currentTicker: cryptoSymbol,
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
                assetType: .crypto,
                isLoadingMore: viewModel.newsPager.isLoadingMore,
                loadMoreFailureMessage: viewModel.newsPager.loadMoreFailure,
                onRetryLoadMore: { viewModel.retryMoreNews() },
                loadMoreToken: viewModel.newsPager.sentinelToken
            )
            // Defer AI enrichment to when the News tab is actually viewed.
            .onAppear { viewModel.newsTabAppeared() }
        case .analysis:
            TickerAnalysisContent(
                analystRatingsData: nil,
                sentimentAnalysisData: viewModel.sentimentAnalysisData,
                technicalAnalysisData: viewModel.technicalAnalysisData,
                fearGreedData: viewModel.fearGreedData,
                isAnalystLoaded: true,
                isFearGreedLoaded: !viewModel.isFearGreedLoading,
                isSentimentLoaded: !viewModel.isSentimentLoading,
                // The view model's flag, never a literal `true`: that literal hid the
                // shimmer while the request was in flight and left the tab blank on
                // failure — no card, no message, no retry.
                isTechnicalLoaded: viewModel.isTechnicalLoaded,
                selectedMomentumPeriod: AnalystMomentumPeriod.binding($momentumPeriodID),
                selectedSentimentTimeframe: SentimentTimeframe.binding($sentimentTimeframeID),
                selectedFearGreedTimeframe: FearGreedTimeframe.binding($fearGreedTimeframeID),
                onSentimentMoreTap: viewModel.handleSentimentMore,
                onTechnicalDetailTap: {
                    showTechnicalAnalysisDetail = true
                    Task { await viewModel.retryTechnicalAnalysis(keepingHeld: true) }
                },
                technicalUnavailableMessage: viewModel.technicalUnavailableMessage,
                technicalIsRetryable: viewModel.technicalIsRetryable,
                onRetryTechnical: {
                    Task { await viewModel.retryTechnicalAnalysis() }
                }
            )
            // Prefetch the indicator readings so the first "Details" tap opens populated
            // instead of on a spinner (parity with TickerDetailView; the view model's
            // `nil && !loading` guard makes it a no-op once loaded).
            .onAppear { viewModel.fetchTechnicalAnalysisDetail() }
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

    /// Crypto stays on Cay AI: the research report needs an FMP company profile and income
    /// statements, which a coin has none of.
    ///
    /// Always presents. `false` means an earlier answer is still running: the chat opens on it with
    /// this question waiting in the input. Not presenting made the button look dead.
    private func handleDeepResearchTap() {
        _ = chatViewModel.startNewConversation(
            firstMessage: "Give me a comprehensive Deep Analysis of \(cryptoSymbol). Analyze the current price action, market position, key risks, and outlook.",
            stockId: CryptoSymbol.pair(cryptoSymbol),
            context: viewModel.contextForCurrentTab,
            contextType: .crypto,
            referenceId: cryptoSymbol
        )
        showAIChat = true
    }

    private func handleSearchTapped() {
        showSearch = true
    }

    private func handleShareTapped() {
        showShareSheet = true
    }

    private func handleShare() {
        showShareSheet = true
    }

    private func handleAddToWatchlist() {
        showPortfolioPicker = true
    }

    private func handleCompare() {
        print("Compare \(cryptoSymbol)")
    }
}

// MARK: - Preview
#Preview {
    CryptoDetailView(cryptoSymbol: "ETH")
}
