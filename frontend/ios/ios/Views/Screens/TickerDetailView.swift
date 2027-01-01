//
//  TickerDetailView.swift
//  ios
//
//  Main Ticker Detail screen displaying stock information
//

import SwiftUI

struct TickerDetailView: View {
    /// The bell in `TickerDetailHeader` renders ONLY when `onNotificationTapped`
    /// is non-nil. Every detail screen passed `nil`, so it had never rendered —
    /// this is what it was waiting for.
    @State private var showPriceAlerts = false
    /// The star's popup: which portfolios to keep this asset in.
    @State private var showPortfolioPicker = false
    /// Shared with Tracking → Alerts and the bell sheet, so the bell badges the
    /// moment a rule exists anywhere. See PriceAlertStore.
    @ObservedObject private var priceAlerts = PriceAlertStore.shared

    @StateObject private var viewModel: TickerDetailViewModel
    @Environment(\.dismiss) private var dismiss
    @State private var showUpgradesDowngrades = false
    @State private var showTechnicalAnalysisDetail = false
    /// The Analysis tab's 6M/1Y and 24H/7D toggles, remembered on this device (TestFlight
    /// 1.0 (9): set once, keep). They were `@Published` copies on the ViewModel with hard
    /// defaults, so every pushed ticker and every relaunch reset them; here every screen in
    /// the stack reads the one stored value. Ids, not labels — see each type's `storageID`.
    @AppStorage(AnalystMomentumPeriod.storageKey) private var momentumPeriodID: String = AnalystMomentumPeriod.defaultChoice.storageID
    @AppStorage(SentimentTimeframe.storageKey) private var sentimentTimeframeID: String = SentimentTimeframe.defaultChoice.storageID
    @State private var showSearch = false
    @State private var showShareSheet = false
    @State private var showAIChat = false
    @State private var isTabBarPinned: Bool = false
    @State private var scrollOffset: CGFloat = 0
    @State private var selectedSearchResult: SearchSelection?
    @StateObject private var chatViewModel = ChatViewModel()
    /// Stable token keying this screen's compact-mode request + audio overlay host registration.
    @State private var compactToken = UUID().uuidString
    /// Where the chart is on screen, written by the chart and read by `.backSwipe`: a pan
    /// that starts on the chart scrolls back in time and must never also pop the screen.
    @State private var chartTouchRegion = ChartTouchRegion()

    let tickerSymbol: String

    /// Today's rotating question set for the AI bar.
    ///
    /// Read HERE rather than in the ViewModel: `ChatStartersStore` is `@Observable`, and
    /// only a read inside a `View` body registers the dependency that redraws the row when
    /// the day's fetch lands.
    ///
    /// ⚠️ Only the DEFAULT tab rotates. `.financials`, `.analysis`, `.news` and `.holders`
    /// each carry a hand-written set aimed at what that tab is showing ("Is margin
    /// improving?" under Financials), which is better targeted than any general rotation —
    /// so those are left alone deliberately.
    private var rotatingAISuggestions: [TickerAISuggestion] {
        guard viewModel.usesDefaultSuggestions else { return viewModel.aiSuggestions }
        let rotated = ChatStartersStore.shared.detailStarters(for: .ticker, symbol: tickerSymbol)
        guard !rotated.isEmpty else { return viewModel.aiSuggestions }
        return rotated.map { TickerAISuggestion(text: $0) }
    }

    /// The Research route is parked on AppState rather than injected as a closure — see
    /// `AppState.pendingResearchTicker`. The closure form only ever worked from Tracking.
    @Environment(AppState.self) private var appState

    /// `destination` is the notification deep link: which tab, and which sub-tab inside
    /// it. Defaults to `.default` so every non-notification call site is unchanged.
    init(
        tickerSymbol: String,
        destination: TickerDestination = .default
    ) {
        self.tickerSymbol = tickerSymbol
        self._viewModel = StateObject(wrappedValue: TickerDetailViewModel(
            tickerSymbol: tickerSymbol,
            initialTab: destination.tab ?? .overview,
            initialHoldersSection: destination.section
        ))
    }
    
    // Share sheet items.
    //
    // The body is built OUTSIDE the data binding on purpose. This used to return an EMPTY
    // array while the screen was still loading, which presents UIActivityViewController
    // with zero activity items — a blank share sheet. The symbol alone is a poor share but
    // an honest one, and the download link ShareContent appends is the part that matters.
    private var shareItems: [Any] {
        guard let tickerData = viewModel.tickerData else {
            return ShareContent.items(tickerSymbol)
        }
        // No price: see ShareContent. A delisted listing says so ("Delisted from NASDAQ · Nov 9,
        // 2026"), because the name alone would read as a stock that still trades.
        let name: String = "\(tickerData.companyName) (\(tickerData.symbol))"
        let status: String = tickerData.delisting.map { "\n\($0.headline)" } ?? ""
        return ShareContent.items(name + status)
    }

    /// The price beside the symbol in the pinned nav bar. Compact surfaces say "Delisted"
    /// for a delisted listing (the row, the tile, this bar); only the full header shows the
    /// last close, with its label.
    private var pinnedPriceLabel: String? {
        guard let data = viewModel.tickerData else { return nil }
        if data.delisting != nil { return DelistedListing.pillText }
        return data.formattedPrice
    }

    /// The symbol the delisted notice names: the loaded model's, else the route's.
    private var displaySymbol: String {
        viewModel.tickerData?.symbol ?? viewModel.coreData?.symbol ?? tickerSymbol
    }

    /// Says why the price no longer moves, between the header and the chart, for a listing
    /// the backend confirmed is delisted. An existing atom with no action and a muted icon:
    /// it is information, not a failure. The copy never gives a reason.
    @ViewBuilder
    private var delistedNotice: some View {
        if let delisting = viewModel.delisting {
            InlineRetryNotice(
                message: delisting.notice(symbol: displaySymbol),
                systemImage: "info.circle",
                iconColor: AppColors.textMuted
            )
            .padding(.horizontal, AppSpacing.lg)
            .padding(.top, AppSpacing.md)
        }
    }

    // MARK: - Chart (one view for both models)

    // ONE `TickerChartView` draws the fast core's bars and then the full overview's. It used
    // to be two call sites, one per header branch, so the core→full swap built a NEW chart:
    // the user's pan, pinch and paged-in history were thrown away the moment the overview
    // landed. These pick the model; the chart keeps its identity.

    /// The full model's bars once it has landed, else the fast core's.
    private var chartPricePoints: [StockPricePoint] {
        if let tickerData = viewModel.tickerData { return tickerData.chartPricePoints }
        if let core = viewModel.coreData { return core.chartPricePoints }
        return []
    }

    /// Chart tint — from the series itself when the day change is unknown (see each model).
    private var chartIsPositive: Bool {
        if let tickerData = viewModel.tickerData { return tickerData.chartIsPositive }
        if let core = viewModel.coreData { return core.chartIsPositive }
        return true
    }

    var body: some View {
        ZStack(alignment: .bottom) {
            // Background
            AppColors.background
                .ignoresSafeArea()

            // Main Content
            VStack(spacing: 0) {
                // Navigation Header (always visible - back, ticker symbol, search, bell, star, more)
                // Shows price alongside ticker symbol when tab bar is pinned
                TickerDetailHeader(
                    onBackTapped: handleBackTapped,
                    onSearchTapped: handleSearchTapped,
                    // Bell glyph must stay identical to PriceAlertRuleRow — see
                    // TickerDetailHeader.hasActiveAlerts.
                    onNotificationTapped: { showPriceAlerts = true },
                    onFavoriteTapped: { showPortfolioPicker = true },
                    onMoreTapped: handleShareTapped,
                    isFavorite: viewModel.isFavorite,
                    hasActiveAlerts: priceAlerts.hasActiveAlerts(ticker: tickerSymbol, assetType: "stock"),
                    tickerSymbol: tickerSymbol,
                    tickerPrice: isTabBarPinned ? pinnedPriceLabel : nil
                )

                // Eager container + an overlay-pinned tab bar. The LazyVStack that used
                // to be here re-walked its predecessors every frame to place the pinned
                // section header, and a live-price tick resizes its first child — so the
                // walk restarted continuously while scrolling. See DetailScrollContainer.
                DetailScrollContainer(
                    isTabBarPinned: $isTabBarPinned,
                    onRefresh: { await viewModel.refresh() }
                ) {
                    // Content above tab bar (scrolls away). Prefer the full
                    // tickerData; fall back to the fast `coreData` (price+chart)
                    // the instant it lands; else an instant shimmer skeleton —
                    // so the screen never shows a blank/blocking state.
                    if let tickerData = viewModel.tickerData {
                        // Full Ticker Price Header
                        TickerPriceHeader(
                            companyName: tickerData.companyName,
                            symbol: tickerData.symbol,
                            price: tickerData.formattedPrice,
                            priceChange: tickerData.formattedChange,
                            priceChangePercent: tickerData.formattedChangePercent,
                            isPositive: tickerData.isPositive,
                            marketStatus: tickerData.marketStatus,
                            changeKnown: tickerData.changeKnown,
                            delisting: tickerData.delisting,
                            extendedMove: ExtendedHoursMove.make(
                                snapshot: viewModel.extendedHours,
                                regularPrice: tickerData.currentPrice,
                                changeKnown: tickerData.changeKnown,
                                isDelisted: tickerData.delisting != nil
                            )
                        )
                        .padding(.top, AppSpacing.sm)
                    } else if let core = viewModel.coreData {
                        // Fast core: real price + chart, before the full overview lands.
                        TickerPriceHeader(
                            companyName: core.companyName,
                            symbol: core.symbol,
                            price: core.formattedPrice,
                            priceChange: core.formattedChange,
                            priceChangePercent: core.formattedChangePercent,
                            isPositive: core.isPositive,
                            marketStatus: core.marketStatus,
                            changeKnown: core.changeKnown,
                            delisting: core.delisting,
                            extendedMove: ExtendedHoursMove.make(
                                snapshot: viewModel.extendedHours,
                                regularPrice: core.currentPrice,
                                changeKnown: core.changeKnown,
                                isDelisted: core.delisting != nil
                            )
                        )
                        .padding(.top, AppSpacing.sm)
                    } else if let errorMessage = viewModel.errorMessage {
                        DetailLoadFailureCard(
                            message: errorMessage,
                            isRetrying: viewModel.isLoading,
                            onRetry: { viewModel.loadTickerData() }
                        )
                    } else {
                        DetailHeaderChartSkeleton(symbol: tickerSymbol)
                            .padding(.top, AppSpacing.sm)
                    }

                    // Delisted: why the price no longer moves. Outside the header branches,
                    // so it shows for the fast core and the full model alike.
                    delistedNotice

                    // Chart — outside the header branches on purpose, so it is the SAME view
                    // before and after the core→full swap (see `chartPricePoints`).
                    if viewModel.tickerData != nil || viewModel.coreData != nil {
                        TickerChartView(
                            pricePoints: chartPricePoints,
                            isPositive: chartIsPositive,
                            selectedRange: $viewModel.selectedChartRange,
                            chartSettings: viewModel.chartSettings,
                            assetContext: viewModel.chartAssetContext,
                            chartDataVersion: viewModel.chartDataVersion,
                            chartEventDates: viewModel.chartEventDates,
                            previousClose: viewModel.chartPreviousClose,
                            // Drawn only while there are no bars: a failed switch to a new
                            // range, or the 2–5 s a remembered 3M+ waits for the full overview
                            // (the fast core carries bars on 1D/1W only). See the VM property.
                            placeholder: viewModel.chartPlaceholder,
                            history: viewModel.chartHistory.state,
                            onNeedOlderBars: { viewModel.loadOlderChartBars(userInitiated: $0) },
                            dataRange: viewModel.chartDataRange,
                            dataInterval: viewModel.chartDataInterval,
                            afterHoursTail: viewModel.extendedHours?.tail,
                            overnightBars: viewModel.overnightBars,
                            offersOvernight: viewModel.offersOvernight,
                            sessionIsComplete: viewModel.chartSessionIsComplete
                        )
                    }
                } tabs: {
                    TickerDetailTabBar(selectedTab: $viewModel.selectedTab)
                } content: {
                    tabContent
                }
            }

            // Bottom AI Chat Bar (always visible)
            TickerDetailAIBar(
                inputText: $viewModel.aiInputText,
                tickerSymbol: tickerSymbol,
                suggestions: rotatingAISuggestions,
                onSuggestionTap: viewModel.handleSuggestionTap,
                onSend: viewModel.handleAISend
            )

            // NOTE: no blocking LoadingOverlay — it covered the header and ate the
            // back tap. The header/tabs/AI bar render instantly; the price+chart
            // area shows a shimmer skeleton (see the content gate above) until the
            // fast core, then the full overview, arrives.
        }
        .portfolioPicker(
            isPresented: $showPortfolioPicker, ticker: viewModel.storedSymbol,
            onToggle: viewModel.setPortfolio
        )
        .chartIntervalMenu()
        .navigationBarHidden(true)
        .sheet(isPresented: $showPriceAlerts) {
            // A delisted listing gets no add form: its price no longer moves (Phase 2).
            PriceAlertsSheet(ticker: tickerSymbol, assetType: "stock",
                             currentPrice: viewModel.tickerData?.currentPrice ?? viewModel.coreData?.currentPrice,
                             isDelisted: viewModel.delisting != nil)
                // A sheet draws ABOVE the root's error toast, so a refused add, toggle or delete
                // was never seen (`ErrorPresentationHost`).
                .errorPresentationHost()
                .environment(\.appState, appState)
        }
        // The player is the square beside "Ask Cay AI" (`ChatBarAudioControl`) while this stock
        // screen is open; forceCompact stands the root's floating player down so it never lands on
        // that bar. Also supplies the full-screen player above this fullScreenCover.
        .globalAudioOverlay(token: compactToken, forceCompact: true)
        .task {
            // Today's starter questions. One shared request per ET day across all six
            // surfaces that show a chip row — the store joins, caches and date-gates.
            Task { await ChatStartersStore.shared.prefetch() }
            viewModel.loadTickerData()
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
            // UNCONDITIONAL. `tickerData.marketStatus` is the value captured at the LAST
            // fetch, not the clock: open AAPL at 20:30 ET (closed), background overnight,
            // foreground at 09:40 — the model still said closed, nothing re-armed, and the
            // header kept last night's price under a "Market Closed" badge for the whole
            // session until a pull-to-refresh. The poll loops gate every tick on
            // `MarketHoursUtil.isMarketActive()` (the wall clock), so arming while closed
            // costs one sleep per minute and the first live tick heals the badge.
            viewModel.startLivePriceUpdates()
        }
        // The narrow edge: the key figures scroll sideways.
        .backSwipe(edgeWidth: BackSwipe.narrowEdgeWidth) { handleBackTapped() }
        // OUTSIDE `.backSwipe`, so the modifier and the chart inside read the same box.
        .environment(\.chartTouchRegion, chartTouchRegion)
        .sheet(isPresented: $showShareSheet) {
            ShareSheet(items: shareItems)
        }
        .sheet(isPresented: $showUpgradesDowngrades) {
            if let ratingsData = viewModel.analystRatingsData {
                UpgradesDowngradesView(actions: ratingsData.actions)
            }
        }
        .sheet(isPresented: $showTechnicalAnalysisDetail) {
            if let detailData = viewModel.technicalAnalysisDetailData {
                TechnicalAnalysisDetailView(
                    detailData: detailData,
                    livePrice: viewModel.tickerData?.currentPrice ?? viewModel.coreData?.currentPrice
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
        .navigationDestination(item: $selectedSearchResult) { selection in
            AssetDetailRouter(selection: selection)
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
                if chatViewModel.startNewConversation(firstMessage: query, stockId: tickerSymbol, context: viewModel.contextForCurrentTab, contextType: .stock, referenceId: tickerSymbol) {
                    viewModel.pendingAIQuery = nil
                    showAIChat = true
                } else {
                    viewModel.aiInputText = query
                    viewModel.pendingAIQuery = nil
                }
            }
        }
        // A plan change (purchase, restore, background profile refresh) must reach the
        // Holders tab: the Congress segment is server-redacted for Free and the DTO is
        // cached client-side for 24h. Keyed on `entitlementGeneration`, never `user.tier`
        // — `user.tier` hydrates from its `.free` default on every session restore.
        // The overview too (owner, 2026-10-25: the Caydex Fair Value Estimate on the
        // Analysis tab is Pro and Max only, server-side): its Price snapshot is redacted
        // for Free and cached client-side for 120 s, so without this a user who just
        // bought Pro from the Valuation lock kept seeing the lock.
        .onChange(of: appState.entitlementGeneration) {
            Task { await viewModel.refreshHoldersAfterEntitlementChange() }
            Task { await viewModel.refreshOverviewAfterEntitlementChange() }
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
            if let tickerData = viewModel.tickerData {
                TickerDetailOverviewContent(
                    tickerData: tickerData,
                    onDeepResearchTap: {
                        handleDeepResearchTap()
                    },
                    onWebsiteTap: viewModel.handleWebsiteTap,
                    onRelatedTickerTap: viewModel.handleRelatedTickerTap
                )
            } else if let snapshot = viewModel.snapshotOverview {
                // This account's last overview of the ticker, from the device, while the live
                // one loads (or after it failed). Every quote-derived figure is withheld ("—")
                // and the label says how old the rest is: never a stale price shown as live.
                VStack(spacing: 0) {
                    snapshotNotice(
                        viewModel.snapshotLabel(.overview),
                        pendingNote: "Live prices are loading.",
                        failureMessage: viewModel.errorMessage,
                        onRetry: { viewModel.loadTickerData() }
                    )
                    .padding(.horizontal, AppSpacing.lg)
                    .padding(.top, AppSpacing.lg)
                    TickerDetailOverviewContent(
                        tickerData: snapshot,
                        onDeepResearchTap: {
                            handleDeepResearchTap()
                        },
                        onWebsiteTap: viewModel.handleWebsiteTap,
                        onRelatedTickerTap: viewModel.handleRelatedTickerTap
                    )
                }
            } else if let errorMessage = viewModel.errorMessage {
                // Settled and failed. Without this the Overview tab body was blank —
                // indistinguishable from "still loading" and from "no data exists".
                DetailLoadFailureCard(
                    message: errorMessage,
                    isRetrying: viewModel.isLoading,
                    onRetry: { viewModel.loadTickerData() }
                )
            } else {
                DetailTabSkeleton()
            }
        case .news:
            TickerNewsContent(
                articles: viewModel.newsArticles,
                currentTicker: tickerSymbol,
                isLoading: viewModel.isNewsLoading,
                hasMoreNews: viewModel.hasMoreNews,
                onArticleTap: { article in viewModel.handleNewsArticleTap(article) },
                onExternalLinkTap: { article in viewModel.handleNewsExternalLink(article) },
                // The chip carries its asset class (an ETF chip opens the ETF screen); the
                // screen's own symbol answers nil and is never pushed again.
                onRelatedTickerTap: { ticker in
                    if let selection = viewModel.handleNewsTickerTap(ticker) {
                        selectedSearchResult = selection
                    }
                },
                onLoadMore: { viewModel.loadMoreNews() },
                // A failed fetch with nothing on screen is a failure card with a retry,
                // never "No News Available".
                loadFailureMessage: viewModel.newsError,
                onRetry: { Task { await viewModel.retryNews() } },
                assetType: .stock,
                isLoadingMore: viewModel.newsPager.isLoadingMore,
                loadMoreFailureMessage: viewModel.newsPager.loadMoreFailure,
                onRetryLoadMore: { viewModel.retryMoreNews() },
                loadMoreToken: viewModel.newsPager.sentinelToken
            )
            // Enrichment is deferred to here: this view is in the tree only when
            // the News tab is selected, so AI spend happens when news is read,
            // not on every ticker open.
            .onAppear { viewModel.newsTabAppeared() }
        case .analysis:
            snapshotNotice(
                viewModel.analysisSnapshotLabel, pendingNote: "Refreshing.",
                failureMessage: viewModel.snapshotRefreshFailed([.analyst, .technical])
                    ? Self.snapshotRefreshFailedMessage : nil,
                onRetry: { Task { await viewModel.retryAnalysisRefresh() } }
            )
                .padding(.horizontal, AppSpacing.lg)
                .padding(.top, AppSpacing.lg)
            TickerAnalysisContent(
                analystRatingsData: viewModel.analystRatingsData,
                sentimentAnalysisData: viewModel.sentimentAnalysisData,
                technicalAnalysisData: viewModel.technicalAnalysisData,
                valuationSnapshot: viewModel.valuationSnapshot,
                currentPrice: viewModel.tickerData?.currentPrice,
                valuationPriceHistory: viewModel.valuationPriceHistory,
                valuationPriceHistoryLabel: viewModel.valuationPriceHistoryLabel,
                // Two sources feed the closes: earnings' daily history, else the 13F payload's
                // (holders). The spinner waits for THOSE two only, never for all six
                // Financials sections; "no history" is a verdict once both have settled.
                isValuationPriceHistoryLoading: viewModel.isValuationPriceHistoryLoading,
                // The tabs no longer wait for the overview: hold the Valuation card's slot
                // until it lands, so it does not pop in above cards already on screen.
                isValuationSnapshotLoading: viewModel.isValuationSnapshotPending,
                isAnalystLoaded: viewModel.isAnalystLoaded,
                isSentimentLoaded: viewModel.isSentimentLoaded,
                isTechnicalLoaded: viewModel.isTechnicalLoaded,
                selectedMomentumPeriod: AnalystMomentumPeriod.binding($momentumPeriodID),
                selectedSentimentTimeframe: SentimentTimeframe.binding($sentimentTimeframeID),
                onAnalystRatingsMoreTap: viewModel.handleAnalystRatingsMore,
                onAnalystActionsTap: {
                    showUpgradesDowngrades = true
                },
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
            // Prefetch the indicator readings (RSI, MACD, Stoch, MA levels) so the
            // Analysis-tab Cay AI chips are grounded on numbers, not only signal words.
            // Cached in the repository; a no-op once loaded (`fetchTechnicalAnalysisDetail`
            // guards on its own state).
            .onAppear { viewModel.fetchTechnicalAnalysisDetail() }
        case .financials:
            snapshotNotice(
                viewModel.financialsSnapshotLabel, pendingNote: "Refreshing.",
                failureMessage: viewModel.snapshotRefreshFailed(TickerDetailSnapshotPart.financialSections)
                    ? Self.snapshotRefreshFailedMessage : nil,
                onRetry: { Task { await viewModel.retryFinancials() } }
            )
                .padding(.horizontal, AppSpacing.lg)
                .padding(.top, AppSpacing.lg)
            TickerFinancialsContent(
                earningsData: viewModel.earningsData,
                growthData: viewModel.growthData,
                profitPowerData: viewModel.profitPowerData,
                signalOfConfidenceData: viewModel.signalOfConfidenceData,
                revenueBreakdownData: viewModel.revenueBreakdownData,
                healthCheckData: viewModel.healthCheckData,
                isLoaded: viewModel.isFinancialsLoaded,
                // The Financials fetches' own failure only: the six always run (never behind
                // the overview), so the overview's failure says nothing about this tab.
                loadFailureMessage: viewModel.financialsError,
                failedSectionNames: viewModel.financialsFailedSections,
                isRetrying: viewModel.isRetryingFinancials,
                // Each section's slot shows a skeleton until ITS fetch answers.
                pendingSections: viewModel.pendingFinancialsSections,
                // The six Financials fetches only — NOT `loadTickerData()`, which joins a load
                // still busy with holders / technical / news and so did nothing at all.
                onRetry: { Task { await viewModel.retryFinancials() } },
                onEarningsDetailTap: viewModel.handleEarningsDetail,
                onGrowthDetailTap: viewModel.handleGrowthDetail,
                onProfitPowerDetailTap: viewModel.handleProfitPowerDetail,
                onSignalOfConfidenceDetailTap: viewModel.handleSignalOfConfidenceDetail,
                onRevenueBreakdownDetailTap: viewModel.handleRevenueBreakdownDetail,
                onHealthCheckDetailTap: viewModel.handleHealthCheckDetail,
                growthIsDegraded: viewModel.growthIsDegraded,
                profitPowerIsDegraded: viewModel.profitPowerIsDegraded,
                growthPeerUnavailable: viewModel.growthPeerUnavailable,
                profitPowerPeerUnavailable: viewModel.profitPowerPeerUnavailable,
                healthCheckPeerUnavailable: viewModel.healthCheckPeerUnavailable,
                // 2026-12-21 (FIN-STATE-1 / FIN-STATE-2): a partial Health Check rating and an
                // unchecked buyback figure are labelled on their cards.
                healthCheckIsDegraded: viewModel.healthCheckIsDegraded,
                signalOfConfidenceBuybacksUnchecked: viewModel.signalOfConfidenceBuybacksUnchecked
            )
        case .holders:
            if let holdersData = viewModel.holdersData {
                snapshotNotice(
                    viewModel.snapshotLabel(.holders), pendingNote: "Refreshing.",
                    failureMessage: viewModel.snapshotRefreshFailed([.holders])
                        ? Self.snapshotRefreshFailedMessage : nil,
                    onRetry: { Task { await viewModel.reloadHolders() } }
                )
                    .padding(.horizontal, AppSpacing.lg)
                    .padding(.top, AppSpacing.lg)
                TickerHoldersContent(
                    holdersData: holdersData,
                    initialActivitiesTab: viewModel.initialHoldersSection
                )
            } else if !viewModel.isHoldersLoaded {
                placeholderContent(title: "Holders", description: "Loading holders data...")
            } else {
                // Settled with no data. Distinguishing this from "still loading"
                // is the whole point of `isHoldersLoaded`: a failed fetch used to
                // sit on "Loading holders data..." forever with no way to retry.
                holdersUnavailableContent(
                    message: viewModel.holdersError
                        ?? "Ownership data isn't available for this symbol."
                )
            }
        }
    }

    /// The notice's failure line when a tab's live refresh failed under a snapshot card.
    private static let snapshotRefreshFailedMessage = "Couldn\u{2019}t refresh."

    /// The label over a part painted from the on-device snapshot: when it is from, and
    /// either that the live answer is on its way or, after a failed refresh, the failure
    /// with a retry. Nothing at all when `label` is nil (the part is live).
    @ViewBuilder
    private func snapshotNotice(
        _ label: String?, pendingNote: String,
        failureMessage: String? = nil, onRetry: (() -> Void)? = nil
    ) -> some View {
        if let label {
            if let failureMessage {
                InlineRetryNotice(
                    message: "\(failureMessage) Showing what this screen last loaded (\(label)).",
                    onRetry: onRetry
                )
            } else {
                InlineRetryNotice(
                    message: "\(label). \(pendingNote)",
                    systemImage: "clock",
                    iconColor: AppColors.textMuted
                )
            }
        }
    }

    private func holdersUnavailableContent(message: String) -> some View {
        VStack(spacing: AppSpacing.lg) {
            Image(systemName: "chart.bar.doc.horizontal")
                .font(AppTypography.iconHero)
                .foregroundColor(AppColors.textMuted)

            Text("Holders")
                .font(AppTypography.titleCompact)
                .foregroundColor(AppColors.textPrimary)

            Text(message)
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.center)

            Button {
                Task { await viewModel.reloadHolders() }
            } label: {
                Text("Try Again")
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundColor(AppColors.primaryBlue)
                    .padding(.horizontal, AppSpacing.lg)
                    .padding(.vertical, AppSpacing.sm)
                    .overlay(
                        RoundedRectangle(cornerRadius: 8)
                            .stroke(AppColors.primaryBlue.opacity(0.5), lineWidth: 1)
                    )
            }

            Spacer()
                .frame(height: 150)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, AppSpacing.xxxl)
        .padding(.horizontal, AppSpacing.lg)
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

    /// A stock is the ONE asset class the research report supports, so this always goes to the
    /// Research tab — never to chat.
    ///
    /// It used to go to Research only when an `onNavigateToResearch` closure had been injected,
    /// and exactly one of ~14 call sites injected it (Tracking). Reaching NOC from Home, Search,
    /// Themes, Signals or a notification hit the `else` and opened a chat instead, which is what
    /// the TestFlight report described. Parking the intent on AppState works from all of them.
    ///
    /// Getting to the Research tab is only half of it — the user has to be able to SEE it.
    ///
    /// `dismiss()` closes exactly ONE presentation level, and this screen is presented from ~14
    /// places of which only the Tracking tab reaches it by a push. Everywhere else it sits under
    /// one or two `fullScreenCover`s (Home has no root `NavigationStack`, so theme → ticker,
    /// signals → ticker and search → ticker are all two covers deep). Dismissing one level
    /// switched the tab BEHIND a cover that was still on screen, which is indistinguishable from
    /// the button doing nothing — the second TestFlight report on this button, after the first
    /// one fixed the route.
    ///
    /// So: park the intent, then ask every tab root to take its own presentations down.
    ///
    /// ⚠️ **No `dismiss()` here, deliberately.** It looks like it belongs — it was here — and it
    /// is both redundant and actively harmful:
    ///
    ///  * Redundant, because the reset already covers BOTH shapes. A presented ticker screen
    ///    goes when its root's cover binding is nil'd; a PUSHED one (Tracking, the only tab that
    ///    pushes) goes when that tab's `.navigationDestination` item is nil'd, which its reset
    ///    block does for all four.
    ///  * Harmful, because it is a SECOND dismissal request, issued from inside, in the same
    ///    runloop as the root's. UIKit refuses a dismissal on a controller whose transition is
    ///    already in flight, and the request that loses is the outer one — stranding e.g.
    ///    `ThemeDetailView` on screen with its binding already nil, which is unrecoverable
    ///    (re-tapping the same card assigns an equal `item`, so it is not a change).
    ///
    /// Order is load-bearing: park the ticker FIRST so `ContentView` has switched to Research
    /// before the covers animate away, leaving no frame where the user sees Home.
    private func handleDeepResearchTap() {
        appState.pendingResearchTicker = tickerSymbol
        appState.dismissAllPresentations()
    }

    private func handleSearchTapped() {
        showSearch = true
    }

    private func handleShareTapped() {
        showShareSheet = true
    }
}

// MARK: - Tab Bar Position Preference Key

// MARK: - Preview
#Preview {
    TickerDetailView(tickerSymbol: "AAPL")
}
