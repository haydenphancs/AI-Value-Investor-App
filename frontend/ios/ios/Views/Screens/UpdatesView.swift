//
//  UpdatesView.swift
//  ios
//
//  Main Updates/News screen combining all organisms
//

import SwiftUI

struct UpdatesView: View {
    @Environment(\.appState) private var appState
    /// True only while the Updates tab is the visible one. `ContentView` keeps all
    /// five tabs alive and toggles opacity, so `.onAppear` fires once at launch
    /// for every tab — this is the only reliable "became visible" signal.
    @Environment(\.isActiveTab) private var isActiveTab
    /// Read for the snapshot-failure notice's wording only (see `snapshotRefreshFailureMessage`).
    /// `.dynamicTypeSize(...)` would be inert there: `AppTypography` scales through
    /// `UIFontMetrics`, which reads the process-wide category, not this environment value.
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @StateObject private var viewModel = UpdatesViewModel()
    @Binding var selectedTab: HomeTab
    /// `ContentView.updatesMarketFocusSeq`: bumped on every Market widget tap. A change selects
    /// the Market chip and scrolls back to the top, where the Market Insight card leads.
    var marketFocusSeq: Int = 0
    /// `ContentView.updatesTickerFocus`: set on every card-backed Holdings widget tap
    /// (`caydex://updates/<SYMBOL>`) and every price move's "Read the news". A change selects
    /// that ticker's chip and scrolls to the top, where its Insights card leads; a chip the plan
    /// locks opens the upgrade sheet; a ticker that is not a chip at all goes back through
    /// `onTickerFocusMissed` (the focus's fallback, its detail screen).
    var tickerFocus: UpdatesTickerFocus? = nil
    var onTickerFocusMissed: ((UpdatesTickerFocus) -> Void)? = nil
    @State private var showManageAssetsSheet = false
    @State private var showProfile = false
    @State private var showSearch = false
    /// Article to open in the in-app browser. The Live News cards now expand
    /// inline for the AI summary and open the publisher page in-app; the old
    /// push to `NewsDetailView` was redundant once the summary lives on the card.
    @State private var browserLink: BrowserLink?
    /// Set when the Insights card is tapped → presents the sources screen.
    @State private var insightSources: NewsInsightSummary?
    /// True from the moment the sources sheet is opened until its `onDismiss` runs. The binding
    /// (`insightSources`) is nil already while the sheet is still animating closed, so a chat
    /// presented in that window could land on a sheet still on screen (round-6 verifier).
    @State private var sourcesSheetUp = false
    /// "Ask Cay AI" from this tab — the Insights card and its detail sheet share ONE grounded
    /// chat, owned here so it never overwrites the general conversation `ContentView` owns.
    /// The news-tone chart has no Ask button of its own (owner, TestFlight 1.0 (11)): this chat
    /// is grounded on every window of it, so a tone question is asked here.
    @StateObject private var updatesChat = ChatViewModel()
    @State private var showUpdatesChat = false
    /// Set by the detail sheet's "Ask Cay AI". A full-screen cover cannot present over the
    /// sheet, so the chat opens from the sheet's `onDismiss`.
    @State private var pendingChatFocus: UpdatesChatFocus?
    /// An "Ask Cay AI" waiting for a feed from an earlier ET day to reload (`askAfterReloadingFeed`):
    /// one at a time, shown as the "Updating the news for today…" notice, and dropped by a
    /// presentation reset or an identity change (the chat then never opens).
    @State private var dayRolloverAskID: UUID?
    /// The feed a sources-sheet ask is valid for (2026-11-13): the scope and ET day on screen
    /// when the sheet opened (`openInsightSources`), or the ones a pill ask's reload verified
    /// while the sheet was up. `presentPendingChat` opens the chat only while the feed on screen
    /// is still that day's and has a card: a rollover reload can replace or remove the card
    /// behind the open sheet, and `NewsInsightSummary.id` is a fresh UUID per decode, so the
    /// card itself cannot be compared. Cleared when the sheet closes and on an identity change.
    @State private var sheetAskFeed: (scope: String, day: String?)?
    /// "No Insights card for <scope> today yet." after an ask whose reload landed today's feed
    /// with no card (2026-11-13): the tap's answer instead of silence. Shown only on its scope
    /// while no card is on screen, and cleared after a few seconds (`showNoTodayCardNotice`).
    @State private var noTodayCardNotice: (id: UUID, scope: String)?

    /// The feed's top anchor (see `marketFocusSeq`).
    private static let feedTopID = "updates.feed.top"

    var body: some View {
        NavigationStack {
            ZStack(alignment: .bottom) {
                // Background
                AppColors.background
                    .ignoresSafeArea()

                // Main Content
                VStack(spacing: 0) {
                    // Header
                    UpdatesHeader(
                        onSearchTapped: handleSearchTapped,
                        onProfileTapped: handleProfileTapped
                    )

                    // Tab Bar with tickers
                    UpdatesTabBar(
                        // Only the tabs this plan can OPEN. `filterTabs` carries the whole
                        // group so the Manage sheet below can list every ticker the user
                        // owns — managing your own watchlist is free.
                        tabs: viewModel.openableTabs,
                        selectedTab: $viewModel.selectedTab,
                        // Gated on `showsUpgradeChip`, not on the count: a top-tier
                        // subscriber over the ceiling has a positive locked count and
                        // nothing left to buy.
                        lockedCount: viewModel.showsUpgradeChip ? viewModel.lockedTickerCount : 0,
                        onManageAssets: handleManageAssets,
                        onLockedTap: { viewModel.showPaywall = true },
                        marketRevealSeq: marketFocusSeq
                    )

                    // Static "Live News" Header (non-scrolling, stays at top)
                    // The EFFECTIVE filter, not the saved one: a saved publisher this feed
                    // does not carry is not narrowing anything, and counting it would show
                    // "1 filter" over a list nothing is filtering.
                    //
                    // While the rows are the on-device snapshot it reads "News · Updated <time>"
                    // instead: nothing on screen is live yet.
                    LiveNewsHeader(
                        filterLabel: viewModel.effectiveFilterOptions.chipLabel,
                        hasActiveFilters: viewModel.effectiveFilterOptions.hasActiveFilters,
                        snapshotStatusText: viewModel.snapshotUpdatedLabel,
                        onFilterTapped: handleFilterTapped
                    )

                    // The live refresh of a snapshot failed: the stories stay, and this says so
                    // beside them. Outside the LazyVStack (a non-section child there can resize
                    // in place). The gate flags live inside `showsSnapshotRefreshFailure`, so
                    // `body` never names them before the account-gate chain below.
                    //
                    // First, while an "Ask Cay AI" waits for a feed from an earlier ET day to
                    // reload (`askAfterReloadingFeed`): the tap's visible answer. No button — the
                    // reload is already running; its failure shows the refresh notice below.
                    if dayRolloverAskID != nil {
                        InlineRetryNotice(
                            message: "Updating the news for today…",
                            systemImage: "arrow.clockwise",
                            iconColor: AppColors.textMuted
                        )
                        .padding(.horizontal, AppSpacing.lg)
                        .padding(.bottom, AppSpacing.sm)
                    } else if let notice = noTodayCardNotice,
                              notice.scope == viewModel.selectedTab?.scope,
                              viewModel.insightSummary == nil {
                        // That ask's reload landed today's feed with no Insights card: say so.
                        InlineRetryNotice(
                            message: noTodayCardMessage(scope: notice.scope),
                            systemImage: "info.circle",
                            iconColor: AppColors.textMuted
                        )
                        .padding(.horizontal, AppSpacing.lg)
                        .padding(.bottom, AppSpacing.sm)
                    } else if viewModel.showsSnapshotRefreshFailure {
                        InlineRetryNotice(
                            message: snapshotRefreshFailureMessage,
                            onRetry: { Task { await viewModel.refresh() } }
                        )
                        .padding(.horizontal, AppSpacing.lg)
                        .padding(.bottom, AppSpacing.sm)
                    } else if viewModel.showsRefreshFailure {
                        // A pull-to-refresh of live rows failed: they stay, and this says so.
                        InlineRetryNotice(
                            message: "Couldn't refresh the news.",
                            onRetry: { Task { await viewModel.refresh() } }
                        )
                        .padding(.horizontal, AppSpacing.lg)
                        .padding(.bottom, AppSpacing.sm)
                    }

                    // NOTE: the "Filter news…" keyword bar used to sit here, between the
                    // Live News header and the timeline. It was removed by request — the
                    // source/sentiment sheet behind the header's filter control is now the
                    // only way to narrow the feed, and the ViewModel's `newsSearchText`
                    // keyword path has been removed with it. It had no writer left, so
                    // `hasActiveFeedFilter` and `applyFiltersAndGroup` were carrying a
                    // permanently-false branch. Restoring the bar means restoring that path.

                    // Scrollable Content with sticky section headers.
                    //
                    // ONE LazyVStack that is the ScrollView's DIRECT child, so it
                    // actually virtualizes (realizes only near-viewport rows). The
                    // feed used to nest THREE LazyVStacks (this one → the timeline
                    // organism's pinned stack → a per-group stack), which defeated
                    // virtualization: all ~50 rows + their AsyncImages materialized
                    // at once on the main thread and re-laid-out on every regroup →
                    // a UI freeze on large cached feeds (e.g. CRM). Sections are now
                    // emitted inline via `newsSections()` — a @ViewBuilder, NOT a
                    // child View struct, so the Sections stay direct children of
                    // THIS stack and `pinnedViews` can pin their headers.
                    ScrollViewReader { scrollProxy in
                        ScrollView(showsIndicators: false) {
                            LazyVStack(spacing: 0, pinnedViews: [.sectionHeaders]) {
                                // The top of the feed, for a Market widget tap to scroll back to.
                                // Zero height and never resized, so it adds nothing to the stack's
                                // layout (a resizing LazyVStack child is the 100%-CPU hang).
                                Color.clear
                                    .frame(height: 0)
                                    .id(Self.feedTopID)

                                // Insights Summary Card (scrollable, non-section child).
                                // Tapping it opens the sources screen when the card
                                // carries sources. A snapshot card is drawn on the ACTIVE tab
                                // only, and offers no "Ask Cay AI": that chat is grounded on the
                                // server's current card, not this saved one, and a send costs a
                                // credit.
                                //
                                // The snapshot card keeps the pill's SLOT (`askCayPillReserve`, below
                                // the card): without it the live card grew by the pill row the moment
                                // it replaced the snapshot, dropping every story while the user read.
                                // `.id(summary.id)`: a new card is a remove + insert, never an in-place
                                // resize of a LazyVStack child (the 100%-CPU layout hang).
                                if let summary = viewModel.insightSummary,
                                   isActiveTab || viewModel.snapshotSavedAt == nil {
                                    VStack(alignment: .leading, spacing: AppSpacing.md) {
                                        InsightsSummaryCard(
                                            summary: summary,
                                            onOpenSources: { openInsightSources(summary) },
                                            onAskCay: viewModel.snapshotSavedAt == nil ? { openUpdatesChat(focus: .card) } : nil,
                                            checkIsDue: viewModel.feedCheckIsDue
                                        )
                                        if viewModel.snapshotSavedAt != nil {
                                            askCayPillReserve
                                        }
                                    }
                                    .padding(.horizontal, AppSpacing.lg)
                                    .padding(.vertical, AppSpacing.sm)
                                    .id(summary.id)
                                }

                                // News-tone chart — a plain child of THIS LazyVStack, like the
                                // card above: not a Section, not wrapped with `newsSections()`.
                                // `visibleTrend` holds the gates (see there).
                                if let trend = visibleTrend {
                                    NewsSentimentTrendChart(
                                        trend: trend,
                                        window: Binding(
                                            get: { viewModel.trendWindow },
                                            set: { viewModel.setTrendWindow($0) }
                                        ),
                                        buildingStalled: viewModel.trendPollExhausted
                                    )
                                    .padding(.horizontal, AppSpacing.lg)
                                    .padding(.vertical, AppSpacing.sm)
                                }

                                // The account gate is checked BEFORE loading/error, and
                                // `isReconnecting` before `requiresSignIn` — during a restore we
                                // hold a credential, so "sign in" would be a false statement
                                // (auth.md §5). Same branch order as `ReportsListSection.body`.
                                //
                                // This is what replaces `errorState`'s dead end: signed out, that
                                // read "Couldn't load the news / Sign in to use this feature." over
                                // a **Try Again** button re-firing a request `APIClient` refuses
                                // before it leaves the device.
                                if viewModel.isReconnecting {
                                    AccountGateEmptyState(
                                        headline: "Reconnecting…",
                                        subtitle: "Getting your news feed. This usually takes a moment.",
                                        mode: .reconnecting
                                    )
                                } else if viewModel.requiresSignIn {
                                    AccountGateEmptyState(
                                        headline: "Sign in to see your news",
                                        subtitle: "Your feed follows the tickers you track, so it "
                                            + "lives on your account rather than on this device.",
                                        mode: .signedOut(onSignIn: {
                                            appState.requestSignIn(for: "see your news feed")
                                        })
                                    )
                                } else if viewModel.isLoading && viewModel.groupedNews.isEmpty {
                                    // Skeleton rows, not a blocking overlay: the old
                                    // full-screen LoadingOverlay swallowed taps
                                    // (including Back) — the same problem already
                                    // fixed on the asset-detail screens.
                                    loadingSkeleton
                                } else if let message = viewModel.error, viewModel.groupedNews.isEmpty {
                                    errorState(message)
                                } else if viewModel.groupedNews.isEmpty {
                                    emptyState
                                } else {
                                    newsSections()
                                }

                                // The timeline's last row: paging state (spinner / Retry / end).
                                // Also under a filtered EMPTY list, where older pages may hold
                                // the matches. One child, fixed height (see `timelineFooterRow`).
                                timelineFooterRow

                                // Bottom spacing for tab bar
                                Spacer()
                                    .frame(height: 100)
                            }
                        }
                        .refreshable {
                            await viewModel.refresh()
                        }
                        // The tab bar switches tabs inside `withAnimation`, and the snapshot rows
                        // are gated on `isActiveTab`: without this the gate's swap is cross-faded
                        // over 0.2 s, so the first frame after a tap is half-blank. The tab's own
                        // fade (ContentView's opacity) is an ancestor and is unaffected.
                        .transaction(value: isActiveTab) { $0.animation = nil }
                        // A Market widget tap (`caydex://updates/market`): the Market chip, from the
                        // top, so the Market Insight card is what the user lands on — whichever chip
                        // they left the tab on and however far down they had scrolled.
                        .onChange(of: marketFocusSeq) { _, _ in
                            viewModel.focusMarket()
                            scrollProxy.scrollTo(Self.feedTopID, anchor: .top)
                        }
                        // A card-backed Holdings widget tap (`caydex://updates/<SYMBOL>`) or a price
                        // move's "Read the news": that ticker's chip, from the top, where its
                        // Insights card and sources are. The chip list may still be loading (a
                        // cold launch), so `focusTicker` waits for it; a chip the plan locks opens
                        // the upgrade sheet, a ticker that is not a chip at all falls back to its
                        // detail screen, and a focus the user moved on from meanwhile does nothing.
                        .onChange(of: tickerFocus) { _, focus in
                            guard let focus else { return }
                            Task { @MainActor in
                                switch await viewModel.focusTicker(focus.symbol) {
                                case .focused:
                                    scrollProxy.scrollTo(Self.feedTopID, anchor: .top)
                                case .notAChip:
                                    onTickerFocusMissed?(focus)
                                case .locked:
                                    // The plan hides this ticker: the same upgrade sheet the
                                    // "+N more" chip opens, over the Updates tab, no new words —
                                    // but only while the user is still HERE. The chips may take
                                    // seconds; a sheet requested after they left the tab or opened
                                    // something else would be queued and pop up out of nowhere.
                                    // Both read live: the binding and UIKit, never a captured
                                    // `isActiveTab`.
                                    viewModel.openPaywallForLockedFocus(
                                        focus.symbol,
                                        stillHere: selectedTab == .updates
                                            && !ModalPresentationProbe.isAnythingPresented
                                    )
                                case .dropped:
                                    break
                                }
                            }
                        }
                    }

                    // Tab Bar
                    CustomTabBar(
                        selectedTab: $selectedTab,
                        unreadNotifications: appState.unreadNotificationCount
                    )
                }
            }
            .navigationBarHidden(true)
            .task(id: isActiveTab) {
                // Before the guard: the news-tone "Building…" re-checks pause while hidden.
                viewModel.setTabActive(isActiveTab)
                // Also before the guard, on the hidden run too: the on-device snapshot is read
                // from disk (never a request) so the first visible frame after a tap already
                // has rows. The rows themselves render only once the tab is active.
                await viewModel.prepareSnapshot()
                guard isActiveTab else { return }
                // A quick tab-away during the read cancels this run; do not start a load then.
                guard !Task.isCancelled else { return }
                await viewModel.loadIfNeeded()
            }
            // A snapshot that aged past its display window while the app was in the background
            // comes down first, whichever tab is showing (Home's rule). Then the news-tone chart
            // moves to a new ET day if one began meanwhile (it re-fetches only on the active tab).
            .onReceive(
                NotificationCenter.default.publisher(
                    for: UIApplication.didBecomeActiveNotification
                )
            ) { _ in
                viewModel.expireSnapshotIfStale()
                viewModel.refreshTrendIfDayRolledOver()
                // A feed from an earlier ET day holds that day's Insights card (a web-only one
                // is shown only on the day it was written): reload it (2026-11-13).
                viewModel.reloadFeedIfDayRolledOver()
                // A feed of the same day, but minutes old: check again behind the rows.
                viewModel.refreshFeedIfAged()
                // TODAY / YESTERDAY are fixed when the rows are grouped: a new local day
                // regroups them even when no new story arrives.
                viewModel.regroupIfLocalDayChanged()
            }
            // Midnight (or a time-zone change) while the app is open: same regroup.
            .onReceive(
                NotificationCenter.default.publisher(
                    for: UIApplication.significantTimeChangeNotification
                )
            ) { _ in
                viewModel.regroupIfLocalDayChanged()
            }
            // `loadIfNeeded()` early-returns on `hasLoadedOnce`, which latches on the first
            // successful load and is never reset — and this screen is opacity-mounted, so the
            // latch survives every tab switch for the whole process. That makes the activation
            // trigger above useless after launch: without this, signing in or out left the
            // previous identity's news scopes and insight feed on screen until the app was
            // killed. `handleIdentityChange(isActiveTab:)` clears the latch, unlike every other path.
            .reloadOnIdentityChange { isActive in
                // This chat is a @StateObject on a permanently mounted tab: nothing else tears
                // it down between accounts (auth.md §7).
                await MainActor.run {
                    // An ask waiting for a day-rollover reload belongs to the previous identity.
                    dayRolloverAskID = nil
                    noTodayCardNotice = nil
                    // So does a sources-sheet ask, and the sheet itself (the previous account's
                    // card). The focus goes BEFORE the sheet: its onDismiss must not open a chat.
                    pendingChatFocus = nil
                    sheetAskFeed = nil
                    insightSources = nil
                    updatesChat.resetForIdentityChange()
                }
                await viewModel.handleIdentityChange(isActiveTab: isActive)
            }
            // Heals a gate that latched during session restore.
            //
            // `.reloadOnIdentityChange` deliberately does NOT fire on the launch hop
            // `.restoring → .authenticated` (`AppState.identityGeneration` does not move — discovering
            // an identity is not changing one), and `.task(id: isActiveTab)` has already run for the
            // tab that is on screen at launch. So nothing re-ran the load that latched the gate, and
            // the measured result was a whole tab visit of "Reconnecting…" AFTER `/users/me` had
            // already answered 200.
            //
            // Narrow on purpose: it fires only when this surface is currently gated, so a healthy
            // sign-in does not pay for a second load. Same trigger, and the same reasoning, as
            // `AlertsTabContent`'s `onChange(of: appState.auth.status)`.
            .onChange(of: appState.auth.status) { _, status in
                // A page refused while the session restored (its footer offers no Retry).
                if status == .authenticated { viewModel.sessionDidHeal() }
                guard status == .authenticated,
                      viewModel.requiresSignIn || viewModel.isReconnecting else { return }
                Task { await viewModel.refresh() }
            }
            // The active group changed on the Tracking tab. `loadIfNeeded()` cannot serve
            // this: it early-returns on `hasLoadedOnce`, which latches once and is never
            // reset, and this screen is opacity-mounted so the latch survives every tab
            // switch. Without an explicit signal the chips and the manage sheet's title
            // stayed on the previous group for the whole process.
            .onReceive(
                NotificationCenter.default.publisher(
                    for: PortfolioStore.activeGroupDidChangeNotification
                )
            ) { _ in
                Task { await viewModel.reloadForActiveGroupChange() }
            }
            // A star on a detail screen adds/removes a ticker the chip strip shows. Same
            // latch problem as above, so the same answer. Manage Assets on THIS screen
            // already reloads inline after its own request — its posts are skipped, or
            // every toggle would fetch the tabs twice.
            .onReceive(
                NotificationCenter.default.publisher(
                    for: PortfolioStore.watchlistDidChangeNotification
                )
            ) { notification in
                guard let change = WatchlistChange(notification), change.source != .updates else { return }
                Task { await viewModel.reloadForWatchlistChange() }
            }
            // The active group's tickers were reordered or edited on Tracking (Manage Tickers,
            // Edit Portfolio, the Holdings swipe): posted once per burst of confirmed writes. A
            // reorder posts no watchlist change, and the chips' Custom order is the group's
            // stored order — so the strip re-reads it.
            .onReceive(
                NotificationCenter.default.publisher(
                    for: PortfolioStore.activeGroupTickersDidChangeNotification
                )
            ) { _ in
                Task { await viewModel.reloadForWatchlistChange() }
            }
            // "Sort By" changed on Tracking: the chips follow at once (no request).
            .onReceive(
                NotificationCenter.default.publisher(for: HoldingsSort.didChangeNotification)
            ) { _ in
                viewModel.reloadHoldingsSort()
            }
            .onChange(of: viewModel.selectedTab) { oldValue, newValue in
                if let newTab = newValue {
                    viewModel.selectTab(newTab)
                }
            }
            .sheet(isPresented: $viewModel.showFilterSheet) {
                NewsFilterSheet(
                    filterOptions: $viewModel.filterOptions,
                    availableSources: viewModel.availableSources,
                    onApply: {
                        viewModel.showFilterSheet = false
                    }
                )
            }
            // A PLAN gate, so the plan sheet — NOT the `BuyCreditsView` route that a 402
            // takes. That one answers "you ran out of credits" with a one-tap top-up;
            // buying credits would not reveal a single extra ticker here.
            .sheet(isPresented: $viewModel.showPaywall) {
                PaywallView(context: .updatesTickers)
                    .environment(\.appState, appState)
            }
            .alert(
                "Couldn't update your tickers",
                isPresented: Binding(
                    get: { viewModel.watchlistError != nil },
                    set: { if !$0 { viewModel.watchlistError = nil } }
                )
            ) {
                Button("OK", role: .cancel) { viewModel.watchlistError = nil }
            } message: {
                // Watchlist writes previously failed silently: the sheet showed
                // nothing and the error leaked into the FEED's empty state.
                Text(viewModel.watchlistError ?? "")
            }
            .sheet(isPresented: $showManageAssetsSheet) {
                ManageAssetsSheet(
                    // EVERY ticker in the group, locked ones included. Feeding this the
                    // gated strip showed a Free user 1 of their 20 tickers, left the other
                    // 19 with no swipe-to-remove row anywhere, and made re-adding one
                    // surface a bare 409 for a ticker they could not see.
                    tickers: viewModel.manageableTickers,
                    groupName: viewModel.groupName,
                    onDismiss: { showManageAssetsSheet = false },
                    onAddTicker: { ticker, assetType in
                        Task { await viewModel.addTicker(ticker, assetType: assetType) }
                    },
                    onRemoveTicker: { ticker in
                        Task { await viewModel.removeTicker(ticker) }
                    }
                )
            }
            // `SearchView` is the one that matters here — it presents the ticker screen in a
            // cover of its own, so `dismiss()` there left this tab's search cover on screen.
            .onPresentationReset {
                showProfile = false
                showSearch = false
                showManageAssetsSheet = false
                // A feed article's in-app browser and the watchlist alert too: a Market widget tap
                // (`caydex://updates/market`) lands on THIS tab, and anything left up covers it.
                browserLink = nil
                viewModel.watchlistError = nil
                // An ask still waiting for a day-rollover reload must not open the chat over
                // whatever this reset is making room for.
                dayRolloverAskID = nil
                // Before `insightSources`: its onDismiss must not reopen the chat.
                pendingChatFocus = nil
                insightSources = nil
                showUpdatesChat = false
                viewModel.showFilterSheet = false
                viewModel.showPaywall = false
            }
            .fullScreenCover(isPresented: $showProfile) {
                ProfileView()
                    .environment(appState)
                    .environment(\.appState, appState)
            }
            .fullScreenCover(isPresented: $showSearch) {
                SearchView()
            }
            // Publisher articles open here, in-app, instead of pushing a
            // separate detail screen.
            .inAppBrowser(link: $browserLink)
            // Tapping the Insights card opens its sources (summary + tappable
            // source stories).
            .sheet(item: $insightSources, onDismiss: presentPendingChat) { summary in
                // The snapshot card's sheet offers no "Ask Cay AI" either (see the card above).
                if viewModel.isSnapshotInsight(summary) {
                    InsightsDetailView(summary: summary)
                } else {
                    InsightsDetailView(
                        summary: summary,
                        onAskCay: { pendingChatFocus = .card }
                    )
                }
            }
            .aiChatCover(isPresented: $showUpdatesChat, viewModel: updatesChat)
        }
    }

    // MARK: - News-tone chart

    /// The trend to draw, or nil. Hidden behind the account gate (same flags as the feed's
    /// gate below — the chart must never sit above "Sign in to see your news"), for another
    /// scope's data while a tab switch is in flight, and until the scope has a few days of
    /// scored headlines (two bars are not a trend) — UNLESS its 90-day history is being
    /// built, when the card shows "Building 90-day history…" instead of nothing.
    ///
    /// Kept OUT of `body` on purpose: `test_ios_account_gate_state` reads the gate's branch
    /// order from the first mention of each flag in `body`.
    ///
    /// Also waits for the SELECTED scope's live feed to paint (`shownFeedScope`): drawn over the
    /// skeleton, the chart was pushed down when the Insights card landed above it — one shift
    /// instead of two. Per scope, not once per identity (`hasShownFeed` alone): after a chip
    /// switch the new scope's chart sat above that scope's skeleton and then jumped. A
    /// pull-to-refresh keeps it (the same scope stays shown). Over SNAPSHOT rows it may draw once
    /// the snapshot has an Insights card: the live card replaces that card in the same slot (the
    /// pill's slot is reserved), so the chart is not pushed down, and its own arrival — it is a
    /// live answer — is not stacked onto the row swap's transaction.
    ///
    /// Two lines: the first says something the chart may sit under has painted (a live feed, or
    /// a snapshot with a card); the second that a LIVE one is this scope's (a snapshot is never
    /// live, and painting any live feed clears it).
    private var visibleTrend: SentimentTrend? {
        guard let trend = viewModel.sentimentTrend,
              viewModel.hasShownFeed || (viewModel.snapshotSavedAt != nil && viewModel.insightSummary != nil),
              viewModel.snapshotSavedAt != nil || viewModel.shownFeedScope == viewModel.selectedTab?.scope,
              !viewModel.isReconnecting, !viewModel.requiresSignIn,
              trend.scope == viewModel.selectedTab?.scope,
              trend.hasEnoughHistory() || trend.isBuildingHistory else { return nil }
        return trend
    }

    // MARK: - Snapshot card slot + failure notice

    /// The height of the Insights card's "Ask Cay AI" row, held under a SNAPSHOT card, which
    /// offers no Ask Cay. It is the same pill with the same title (its height follows Dynamic
    /// Type exactly as the real one does), spaced by the card's own `AppSpacing.md`, so the
    /// snapshot slot is as tall as the live card that replaces it. Invisible and inert: hidden,
    /// disabled, outside hit-testing and VoiceOver — a layout spacer, never a control.
    private var askCayPillReserve: some View {
        AskCayAIPill(title: "Ask Cay AI about this", action: {})
            .hidden()
            .disabled(true)
            .allowsHitTesting(false)
            .accessibilityHidden(true)
    }

    /// The snapshot-failure notice sits above the ScrollView, so it never scrolls away. At
    /// accessibility text sizes the full sentence wrapped into a band of 300+ pt on a small
    /// phone, so there it says only what failed; the header's "News · Updated <time>" already
    /// says the stories are from the last visit.
    private var snapshotRefreshFailureMessage: String {
        dynamicTypeSize.isAccessibilitySize
            ? "Couldn't refresh the news."
            : "Couldn't refresh the news. These stories are from your last visit."
    }

    // MARK: - Ask Cay AI

    /// Every "Ask Cay AI" on this tab — the Insights card and its detail sheet — OPENS one chat
    /// grounded on the selected feed, empty. `prepareGroundedConversation` makes no request and
    /// spends no credit; the user's first send does. The backend reads the feed's card,
    /// headlines and News Tone card (every window) itself (`UPDATES_SCOPE`), so nothing on
    /// screen is shipped as context text — only the chart's window, as a `window=N` token.
    private func openUpdatesChat(focus: UpdatesChatFocus) {
        guard let tab = viewModel.selectedTab else { return }
        // A feed from an earlier ET day may show a web-only card the server has stopped showing
        // (Ask Cay would call it off screen and still charge a credit): reload it first, then
        // open (`askAfterReloadingFeed`).
        guard !viewModel.feedIsFromEarlierETDay else {
            askAfterReloadingFeed(focus: focus, scope: tab.scope)
            return
        }
        updatesChat.prepareGroundedConversation(
            stockId: tab.isMarketTab ? nil : tab.scope,
            // The window the chart is DRAWING, as a control token the backend parses: that
            // window gets the day-level detail (the busiest days, the latest week against the
            // one before), on top of the totals for every window. In `context`, not
            // `referenceId`: the reference is the chat's resume key, and switching windows must
            // not wipe an open conversation.
            context: visibleTrend.map { "window=\($0.window.days)" },
            contextType: .updatesScope,
            referenceId: tab.chatReferenceId,
            starterChips: SuggestionChip.forUpdates(
                subject: tab.isMarketTab ? nil : tab.chatQuestionSubject,
                focus: focus
            )
        )
        showUpdatesChat = true
    }

    /// Opens the sources sheet on `summary`, recording the feed its card belongs to
    /// (`sheetAskFeed`) for an ask made from the sheet.
    private func openInsightSources(_ summary: NewsInsightSummary) {
        sheetAskFeed = viewModel.selectedTab.map { (scope: $0.scope, day: viewModel.shownFeedDay) }
        sourcesSheetUp = true
        insightSources = summary
    }

    /// The sources sheet's `onDismiss`. Its "Ask Cay AI" was tapped on the card the sheet opened
    /// with; while the sheet was up the app may have crossed ET midnight and a rollover reload
    /// replaced or removed that card (pre-commit review 2026-11-13: the chat then opened about a
    /// card that was gone, and the first send costs a credit). So the chat opens directly only
    /// when the feed on screen is still the one the ask was made against — the same scope and
    /// ET day, not from an earlier day — and still has a card. Otherwise the ask takes the
    /// earlier-day path (`askAfterReloadingFeed`: "Updating the news for today…", a reload, the
    /// chat on today's card or "No Insights card … today yet."). An ask that is already waiting
    /// on a reload opens the chat itself (one at a time), so this one is dropped.
    private func presentPendingChat() {
        sourcesSheetUp = false
        let askedFeed = sheetAskFeed
        sheetAskFeed = nil
        guard let focus = pendingChatFocus else { return }
        pendingChatFocus = nil
        guard dayRolloverAskID == nil else { return }
        guard let tab = viewModel.selectedTab, let asked = askedFeed, asked.scope == tab.scope else { return }
        guard viewModel.insightSummary != nil,
              !viewModel.feedIsFromEarlierETDay,
              let askedDay = asked.day,
              viewModel.shownFeedDay == askedDay else {
            askAfterReloadingFeed(focus: focus, scope: tab.scope)
            return
        }
        openUpdatesChat(focus: focus)
    }

    /// "No Insights card for <TICKER> today yet." — code-owned, never a backend string.
    private func noTodayCardMessage(scope: String) -> String {
        scope == UpdatesScope.market
            ? "No Insights card for the market today yet."
            : "No Insights card for \(scope) today yet."
    }

    /// Shows the no-card line for `scope`, and clears it after a few seconds unless a newer one
    /// replaced it.
    private func showNoTodayCardNotice(scope: String) {
        let id = UUID()
        noTodayCardNotice = (id: id, scope: scope)
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 4_000_000_000)
            if noTodayCardNotice?.id == id {
                noTodayCardNotice = nil
            }
        }
    }

    /// "Ask Cay AI" on a feed from an earlier ET day (pre-commit review 2026-11-13): the tap used
    /// to start a silent reload (the rows stay on screen, so no skeleton) and open nothing — from
    /// the detail sheet it only closed the sheet. Now it shows "Updating the news for today…",
    /// reloads, and opens the chat only once the feed on screen is today's for the SAME scope
    /// and still has an Insights card (the card asked about may have been a web-only card the
    /// server stopped showing). On a failed reload nothing opens; the refresh notice shows.
    /// One ask at a time: a second tap while one waits does nothing.
    private func askAfterReloadingFeed(focus: UpdatesChatFocus, scope: String) {
        guard dayRolloverAskID == nil else { return }
        let id = UUID()
        dayRolloverAskID = id
        noTodayCardNotice = nil
        Task { @MainActor in
            let isToday = await viewModel.reloadFeedBeforeAskCay(scope: scope)
            // Dropped meanwhile (a presentation reset, an identity change): open nothing.
            guard dayRolloverAskID == id else { return }
            dayRolloverAskID = nil
            // A failed reload shows the refresh's own failure notice.
            guard isToday else { return }
            // Today's feed landed with no Insights card (the one asked about was the old day's):
            // say so instead of leaving the tap unanswered.
            guard viewModel.insightSummary != nil else {
                showNoTodayCardNotice(scope: scope)
                return
            }
            // Something else opened while the feed reloaded (a story, the sources sheet, Search,
            // Profile, the paywall, filters, Manage Assets): never present the chat over it — a
            // second presentation is refused or queued behind the first. From the sources sheet,
            // the chat opens when that sheet closes (`presentPendingChat`), against the feed this
            // reload just verified.
            if sourcesSheetUp {
                pendingChatFocus = focus
                sheetAskFeed = (scope: scope, day: viewModel.shownFeedDay)
                return
            }
            guard !isPresentingSomething else { return }
            openUpdatesChat(focus: focus)
        }
    }

    /// Whether this screen has anything presented on top of it right now.
    private var isPresentingSomething: Bool {
        sourcesSheetUp || browserLink != nil || showSearch || showProfile || showManageAssetsSheet
            || viewModel.showPaywall || viewModel.showFilterSheet || showUpdatesChat
    }

    // MARK: - News timeline (inlined for LazyVStack virtualization)

    /// The grouped news feed as sticky-header Sections, emitted DIRECTLY into
    /// `UpdatesView`'s single `LazyVStack` (see the ScrollView above). This is a
    /// `@ViewBuilder` function, not a child `View` struct, on purpose: a
    /// View-struct boundary would make the outer `LazyVStack` realize the whole
    /// timeline eagerly (re-introducing the freeze) AND would stop `pinnedViews`
    /// from pinning these section headers. Rows stay lazy, so `.onAppear` fires
    /// only near the viewport — preserving the "reader position" signal that
    /// drives paging and visible-window AI enrichment.
    ///
    /// Snapshot rows are built on the ACTIVE tab only. This tab is opacity-mounted at launch,
    /// and every row's thumbnail is an `AsyncImage` that loads as soon as it is built — a
    /// hidden snapshot would fetch publisher images for a tab nobody opened. `isActiveTab`
    /// flips in the same update as the opacity, so the first visible frame still has rows.
    /// Live rows render as before.
    @ViewBuilder
    private func newsSections() -> some View {
        if isActiveTab || viewModel.snapshotSavedAt == nil {
            ForEach(viewModel.groupedNews) { group in
                Section {
                    ForEach(Array(group.articles.enumerated()), id: \.element.stableID) { index, article in
                        TimelineRow(
                            article: article,
                            isFirst: index == 0,
                            isLast: index == group.articles.count - 1,
                            onOpenLink: { openArticle(article) },
                            onRequestSummary: { viewModel.summarizeArticle(article) },
                            isSummarizing: viewModel.summarizingIDs.contains(article.apiId)
                        )
                        .padding(.horizontal, AppSpacing.lg)
                        .onAppear { viewModel.articleDidAppear(article) }
                    }
                } header: {
                    NewsSectionHeader(title: group.sectionTitle)
                }
            }
        }
    }

    // MARK: - States

    /// The shimmer only while the tab is ON SCREEN. `isLoading` starts true, and each shimmer
    /// card runs a `repeatForever` animation from `onAppear`, which fires for this hidden,
    /// opacity-mounted tab too — five infinite animations behind Home for a tab never opened.
    /// A tap flips `isActiveTab` in the same update, so the first visible frame shimmers.
    @ViewBuilder
    private var loadingSkeleton: some View {
        if isActiveTab {
            VStack(spacing: AppSpacing.md) {
                ForEach(0..<5, id: \.self) { _ in
                    TickerNewsShimmerCard()
                }
            }
            .padding(.horizontal, AppSpacing.lg)
            .padding(.top, AppSpacing.sm)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Loading news")
        } else {
            Color.clear.frame(height: 1)
        }
    }

    private func errorState(_ message: String) -> some View {
        VStack(spacing: AppSpacing.md) {
            Image(systemName: "wifi.exclamationmark")
                .font(AppTypography.iconXXL)
                .foregroundColor(AppColors.textMuted)

            Text("Couldn't load the news")
                .font(AppTypography.bodyEmphasis)
                .foregroundColor(AppColors.textPrimary)

            Text(message)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)

            Button("Try Again") {
                Task { await viewModel.refresh() }
            }
            .font(AppTypography.bodyEmphasis)
            .foregroundColor(AppColors.primaryBlue)
            .padding(.top, AppSpacing.xs)
        }
        .frame(maxWidth: .infinity)
        .padding(.horizontal, AppSpacing.xl)
        .padding(.vertical, AppSpacing.xxl)
    }

    private var emptyState: some View {
        VStack(spacing: AppSpacing.sm) {
            Image(systemName: "newspaper")
                .font(AppTypography.iconXXL)
                .foregroundColor(AppColors.textMuted)

            Text(viewModel.hasActiveFeedFilter
                 ? "No stories match your filters"
                 : "No recent stories")
                .font(AppTypography.bodyEmphasis)
                .foregroundColor(AppColors.textPrimary)

            Text(viewModel.hasActiveFeedFilter
                 ? "Try clearing a filter."
                 : "Check back shortly — the feed refreshes through the day.")
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.center)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, AppSpacing.xxl)
    }

    /// The timeline's paging row. Before it, a page that failed was only logged, and a reader
    /// at the end of a short (or filtered) list — every row already on screen, so no row's
    /// `onAppear` could ask again — just saw the list stop. Its own `onAppear` asks for the
    /// next page; its identity changes after each page run and each reload
    /// (`timelineFooterID`), so it asks again while it stays on screen.
    ///
    /// Present or absent, never resized: a LazyVStack child that changes height in place is
    /// the 100%-CPU layout hang, so the states swap INSIDE one fixed frame
    /// (`UpdatesTimelineFooter`). Nothing for snapshot rows, the account gate, or a load of
    /// another chip (`timelineFooter` is `.none` there).
    @ViewBuilder
    private var timelineFooterRow: some View {
        let state = viewModel.timelineFooter
        if state != .hidden {
            UpdatesTimelineFooter(
                state: state,
                hasActiveFilter: viewModel.hasActiveFeedFilter,
                onRetry: { viewModel.retryLoadMore() },
                onReload: { Task { await viewModel.refresh() } }
            )
            .id(viewModel.timelineFooterID)
            .onAppear { viewModel.timelineFooterDidAppear() }
        }
    }

    // MARK: - Action Handlers
    private func handleSearchTapped() {
        showSearch = true
    }

    private func handleProfileTapped() {
        showProfile = true
    }

    private func handleAddTicker() {
        print("Add ticker tapped")
    }

    private func handleManageAssets() {
        showManageAssetsSheet = true
    }

    private func handleFilterTapped() {
        viewModel.openFilterOptions()
    }

    private func openArticle(_ article: NewsArticle) {
        // Opens the publisher page in the in-app browser. Reached from the
        // expanded card's open-link icon and the "Read the full story" fallback.
        // (A plain tap on an un-enriched card now SUMMARISES it in-app via
        // `viewModel.summarizeArticle` rather than landing here.) `openExternal`
        // guards the scheme; a missing URL simply no-ops.
        guard let url = article.articleURL else { return }
        openExternal(url, into: &browserLink)
    }
}

// MARK: - Timeline footer

/// The Updates timeline's paging row (`UpdatesView.timelineFooterRow`): one FIXED height for
/// every state — a spinner, a failure with Retry (none while the session restores: that page
/// would be refused again), a paused walk with "Load older stories", the end of the feed — so
/// switching states never resizes a LazyVStack child in place. The height scales with Dynamic
/// Type, since what it holds is text.
private struct UpdatesTimelineFooter: View {
    let state: UpdatesViewModel.TimelineFooter
    let hasActiveFilter: Bool
    let onRetry: () -> Void
    /// Reloads page 0 (`.firstPageUnavailable`): a placeholder page has no deeper page to retry.
    let onReload: () -> Void
    @ScaledMetric(relativeTo: .body) private var height: CGFloat = 96

    // Explicit: the private @ScaledMetric would make the memberwise init private.
    init(
        state: UpdatesViewModel.TimelineFooter,
        hasActiveFilter: Bool,
        onRetry: @escaping () -> Void,
        onReload: @escaping () -> Void
    ) {
        self.state = state
        self.hasActiveFilter = hasActiveFilter
        self.onRetry = onRetry
        self.onReload = onReload
    }

    var body: some View {
        ZStack {
            switch state {
            case .hidden:
                Color.clear
            case .loading, .more:
                ProgressView()
                    .accessibilityLabel("Loading older stories")
            case .failed(let canRetry):
                if canRetry {
                    InlineRetryNotice(
                        message: "Couldn't load older stories.",
                        retryTitle: "Retry",
                        onRetry: onRetry
                    )
                } else {
                    InlineRetryNotice(
                        message: "Reconnecting to load older stories…",
                        systemImage: "arrow.triangle.2.circlepath",
                        iconColor: AppColors.textMuted,
                        onRetry: nil
                    )
                }
            case .paused(let unratedRemain):
                // Never "no matching stories" while a sentiment filter hides rows that have no
                // sentiment yet: those were never checked. The button scores the ones not sent yet
                // (a batch whose request failed is unsent again; a degraded answer is not), then
                // pages on — or, at the end of the feed, only scores.
                InlineRetryNotice(
                    message: Self.pausedMessage(unratedRemain: unratedRemain, hasActiveFilter: hasActiveFilter),
                    systemImage: "clock.arrow.circlepath",
                    iconColor: AppColors.textMuted,
                    retryTitle: unratedRemain ? "Keep looking" : "Load older stories",
                    onRetry: onRetry
                )
            case .firstPageUnavailable:
                // The server could not read its feed and sent a read-only first page: that is not
                // the end of the feed, and the retry asks for page 0 again, never a deeper page.
                InlineRetryNotice(
                    message: "Couldn't load older stories.",
                    retryTitle: "Retry",
                    onRetry: onReload
                )
            case .end:
                Text("No older stories")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            }
        }
        .padding(.horizontal, AppSpacing.lg)
        .frame(maxWidth: .infinity)
        .frame(height: height)
    }

    /// The paused footer's line. `unratedRemain` wins over the filter: rows hidden only for want
    /// of a sentiment are unknown, not unmatched.
    private static func pausedMessage(unratedRemain: Bool, hasActiveFilter: Bool) -> String {
        if unratedRemain { return "Some older stories don't have a sentiment yet." }
        return hasActiveFilter
            ? "No matching stories in the last few pages."
            : "No new stories in the last few pages."
    }
}

// MARK: - Manage Assets Sheet
struct ManageAssetsSheet: View {
    let tickers: [NewsFilterTab]
    /// The active group's name, so this sheet, Home's watchlist header and the Tracking
    /// tab all call the same list by the same word. Nil when the user has no active
    /// group and the chips fell back to their master watchlist.
    var groupName: String?
    var onDismiss: (() -> Void)?
    /// `(ticker, assetType)`. The type is the search result's own wire class and MUST
    /// travel with the symbol: `POST /watchlist` resolves an UNDECLARED bare coin symbol
    /// toward the coin by design, so "LTC" sent alone is stored as "LTCUSD / Litecoin"
    /// even though this sheet only ever offers the equity ("LTC Properties").
    var onAddTicker: ((String, String?) -> Void)?
    var onRemoveTicker: ((String) -> Void)?

    @State private var showTickerSearch = false
    /// A removal waiting for the user's yes.
    @State private var removal: HoldingRemoval?
    /// The portfolios were read since this sheet opened. This tab never reads them itself, so the
    /// ones in memory may miss an amount typed on another device.
    @State private var knowsAmounts = false

    var body: some View {
        NavigationView {
            ZStack {
                AppColors.background
                    .ignoresSafeArea()

                List {
                    Section {
                        if tickers.isEmpty {
                            Text("No tickers yet. Add one below to get a dedicated news feed for it.")
                                .font(AppTypography.bodySmall)
                                .foregroundColor(AppColors.textMuted)
                                .listRowBackground(AppColors.cardBackground)
                        }
                        ForEach(tickers) { ticker in
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(ticker.title)
                                        .font(AppTypography.body)
                                        .foregroundColor(AppColors.textPrimary)
                                    if let name = ticker.companyName, !name.isEmpty {
                                        Text(name)
                                            .font(AppTypography.caption)
                                            .foregroundColor(AppColors.textSecondary)
                                            .lineLimit(1)
                                    }
                                }

                                Spacer()

                                // Explains why this ticker has no chip in the strip. The
                                // row is still fully manageable — removing it is free —
                                // so this is an annotation, not a disabled state.
                                if ticker.isLocked {
                                    Image(systemName: "lock.fill")
                                        .font(AppTypography.iconXS)
                                        .foregroundColor(AppColors.textMuted)
                                        .accessibilityLabel("Feed locked on your plan")
                                }

                                if let change = ticker.formattedChange {
                                    Text(change)
                                        .font(AppTypography.bodySmall)
                                        .foregroundColor(ticker.isPositive ? AppColors.bullish : AppColors.bearish)
                                }
                            }
                            .listRowBackground(AppColors.cardBackground)
                        }
                        .onDelete { offsets in
                            // Actually removes from the watchlist. This used to
                            // be a `print("Delete ticker")` — the row animated
                            // away and came straight back on the next refresh.
                            for index in offsets where index < tickers.count {
                                let ticker = tickers[index].scope
                                if !knowsAmounts || PortfolioStore.shared.portfolios.contains(where: { $0.hasAmount(for: ticker) }) {
                                    removal = HoldingRemoval(everywhere: ticker) { onRemoveTicker?(ticker) }
                                } else {
                                    onRemoveTicker?(ticker)
                                }
                            }
                        }
                    }

                    Section {
                        Button(action: { showTickerSearch = true }) {
                            HStack {
                                Image(systemName: "plus.circle.fill")
                                    .font(AppTypography.iconXL)
                                    .foregroundColor(AppColors.primaryBlue)
                                Text("Add Ticker")
                                    .font(AppTypography.body)
                                    .foregroundColor(AppColors.primaryBlue)
                            }
                        }
                        .listRowBackground(AppColors.cardBackground)
                    }

                    Section {
                        // Spell out the blast radius. Removing here is a full watchlist
                        // delete, not just "take this chip off the strip" — and now that
                        // Home and Tracking follow the same list, the row disappears from
                        // three screens at once. A swipe gesture reads much lighter than
                        // that, so the copy has to carry the difference.
                        Text("Swipe left to remove a ticker. It comes off your watchlist and every list it's in.")
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textMuted)
                            .listRowBackground(Color.clear)
                    }
                }
                .listStyle(InsetGroupedListStyle())
                .scrollContentBackground(.hidden)
            }
            .navigationTitle(groupName ?? "Your Tickers")
            .navigationBarTitleDisplayMode(.inline)
            .holdingRemovalQuestion($removal)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") {
                        onDismiss?()
                    }
                    .fontWeight(.semibold)
                    .foregroundColor(AppColors.primaryBlue)
                }
            }
        }
        .presentationDetents([.medium, .large])
        .task { knowsAmounts = await PortfolioStore.shared.loadPortfolios() }
        .sheet(isPresented: $showTickerSearch) {
            TickerSearchSheet { item in
                // The sheet filters to equities, so a missing type can only be "stock".
                onAddTicker?(item.ticker, item.type ?? "stock")
                showTickerSearch = false
            }
        }
    }
}

// MARK: - Ticker Search Sheet
struct TickerSearchSheet: View {
    /// The whole item, not just the symbol — the caller needs `type` to declare the
    /// asset class on the write (see `ManageAssetsSheet.onAddTicker`).
    var onSelectTicker: ((TickerSearchItem) -> Void)?

    @State private var searchText = ""
    @State private var searchResults: [TickerSearchItem] = []
    /// On from the first letter until its search has finished, so "No results" is only ever said
    /// by a finished one.
    @State private var isSearching = false
    @State private var searchFailure: String?
    @State private var searchTask: Task<Void, Never>?
    @Environment(\.dismiss) private var dismiss

    /// Nothing typed: the shared trending chips (stocks only — this sheet feeds the equity
    /// news feed). They replaced a hardcoded list of eight whose `BRK.B` chip never worked:
    /// FMP spells it `BRK-B`, so that add silently went nowhere.
    private var trimmedSearch: String {
        searchText.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// Debounced live search. The previous implementation filtered a hardcoded
    /// list of 15 symbols, so searching for anything else returned "No results".
    private func runSearch(_ query: String) {
        searchTask?.cancel()
        searchFailure = nil
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.count >= 1 else {
            searchResults = []
            isSearching = false
            return
        }
        isSearching = true
        searchTask = Task {
            try? await Task.sleep(nanoseconds: 300_000_000)   // debounce keystrokes
            // Overtaken by the next letter, here and below: its search owns the sheet now.
            if Task.isCancelled { return }
            do {
                let results: [StockSearchResult] = try await APIClient.shared.request(
                    endpoint: .searchStocks(query: trimmed, limit: 25),
                    responseType: [StockSearchResult].self
                )
                if Task.isCancelled { return }
                searchResults = results
                    // Equities only. The endpoint also returns crypto pairs,
                    // which the watchlist news feed does not cover.
                    .filter { ($0.type ?? "stock") == "stock" }
                    .map {
                        TickerSearchItem(
                            ticker: $0.ticker,
                            companyName: $0.companyName,
                            exchange: $0.exchange ?? "",
                            // Carried, not dropped: this is what the add declares.
                            type: $0.type
                        )
                    }
                print("✅ TickerSearch: \(searchResults.count) results for '\(trimmed)'")
            } catch {
                if Task.isCancelled { return }
                searchResults = []
                searchFailure = AppError.from(error).message
                print("⚠️ TickerSearch: search failed for '\(trimmed)': \(AppError.from(error).message)")
            }
            isSearching = false
        }
    }

    var body: some View {
        NavigationView {
            ZStack {
                AppColors.background
                    .ignoresSafeArea()

                VStack(spacing: 0) {
                    // Search bar
                    HStack(spacing: AppSpacing.sm) {
                        Image(systemName: "magnifyingglass")
                            .foregroundColor(AppColors.textMuted)
                        TextField("Search ticker or company", text: $searchText)
                            .font(AppTypography.body)
                            .foregroundColor(AppColors.textPrimary)
                            .autocorrectionDisabled()
                            .textInputAutocapitalization(.characters)
                            .onChange(of: searchText) { _, newValue in
                                runSearch(newValue)
                            }

                        if isSearching {
                            ProgressView().tint(AppColors.textMuted)
                        }
                    }
                    .padding(AppSpacing.md)
                    .cardSurface(cornerRadius: AppCornerRadius.medium)
                    .padding(.horizontal, AppSpacing.lg)
                    .padding(.top, AppSpacing.sm)

                    if trimmedSearch.isEmpty {
                        // A chip adds the ticker like a result would, but is not recorded as
                        // a search pick (the list would feed itself).
                        ScrollView {
                            SearchTrendingChipsSection(
                                sections: SearchTrendingStore.shared.sections(for: .stocksOnly),
                                onItemTapped: { item in
                                    onSelectTicker?(TickerSearchItem(
                                        ticker: item.symbol,
                                        companyName: item.name.isEmpty ? item.symbol : item.name,
                                        exchange: "",
                                        type: item.type
                                    ))
                                }
                            )
                            .padding(.top, AppSpacing.md)
                        }
                        .scrollDismissesKeyboard(.interactively)
                    } else if let searchFailure {
                        InlineRetryNotice(
                            message: searchFailure,
                            onRetry: { runSearch(searchText) }
                        )
                        .padding(AppSpacing.lg)
                        Spacer()
                    } else if searchResults.isEmpty && !isSearching {
                        Spacer()
                        Text("No results found")
                            .font(AppTypography.body)
                            .foregroundColor(AppColors.textMuted)
                        Spacer()
                    } else {
                        List {
                            Section(header: Text("Results")
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.textMuted)
                            ) {
                                ForEach(searchResults) { item in
                                    Button {
                                        // A real search pick — only a result row records one.
                                        SearchTrendingStore.shared.recordPick(
                                            symbol: item.ticker, type: item.type
                                        )
                                        onSelectTicker?(item)
                                    } label: {
                                        HStack {
                                            VStack(alignment: .leading, spacing: 2) {
                                                Text(item.ticker)
                                                    .font(AppTypography.bodyEmphasis)
                                                    .foregroundColor(AppColors.textPrimary)
                                                Text(item.companyName)
                                                    .font(AppTypography.caption)
                                                    .foregroundColor(AppColors.textSecondary)
                                            }
                                            Spacer()
                                            Text(item.exchange)
                                                .font(AppTypography.caption)
                                                .foregroundColor(AppColors.textMuted)
                                        }
                                    }
                                    .listRowBackground(AppColors.cardBackground)
                                }
                            }
                        }
                        .listStyle(InsetGroupedListStyle())
                        .scrollContentBackground(.hidden)
                    }
                }
            }
            .navigationTitle("Add Ticker")
            .navigationBarTitleDisplayMode(.inline)
            .task { await SearchTrendingStore.shared.prefetch() }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") {
                        dismiss()
                    }
                    .foregroundColor(AppColors.primaryBlue)
                }
            }
        }
    }
}

// MARK: - Ticker Search Item Model
struct TickerSearchItem: Identifiable {
    let id = UUID()
    let ticker: String
    let companyName: String
    let exchange: String
    /// The `/stocks/search` wire class ("stock", "etf", "crypto", …). It used to be
    /// filtered on and then DROPPED here, so the add went out undeclared and the
    /// backend's nil→coin rule turned "LTC" (LTC Properties) into Litecoin.
    let type: String?
}

// MARK: - News Filter Sheet
struct NewsFilterSheet: View {
    @Binding var filterOptions: NewsFilterOptions
    /// Publishers actually present in the loaded feed. The previous hardcoded
    /// list ("Reuters", "CNBC", …) frequently matched NOTHING, so applying a
    /// source filter emptied the timeline for no visible reason.
    let availableSources: [String]
    var onApply: (() -> Void)?

    @State private var selectedSources: Set<String> = []
    @State private var selectedSentiments: Set<NewsSentiment> = []

    /// Case-insensitive, like `NewsFilterOptions.matches(_:)` and `restrictingSources(to:)`. One
    /// publisher can be spelled two ways ("Reuters" from FMP's `publisher`, "reuters" from its
    /// `site`), and a saved "reuters" IS filtering this feed's "Reuters" rows — an exact-case
    /// test showed no checkmark on a row that was narrowing the list.
    private func isSourceSelected(_ source: String) -> Bool {
        let key = source.lowercased()
        return selectedSources.contains { $0.lowercased() == key }
    }

    /// Unticking drops EVERY spelling of the publisher: leaving "reuters" behind after unticking
    /// "Reuters" would keep filtering with no row checked.
    private func toggleSource(_ source: String) {
        let key = source.lowercased()
        if isSourceSelected(source) {
            selectedSources = selectedSources.filter { $0.lowercased() != key }
        } else {
            selectedSources.insert(source)
        }
    }

    /// Section headers, styled to match `TickerSearchSheet`'s. `Section("…")`
    /// alone renders UIKit's default grouped header, which is a different grey
    /// and a different weight from the rest of the app's chrome.
    private func sectionHeader(_ title: String) -> some View {
        Text(title)
            .font(AppTypography.caption)
            .foregroundColor(AppColors.textMuted)
    }

    var body: some View {
        NavigationView {
            // Same construction as ManageAssetsSheet ("Your Tickers"): an opaque
            // app-background layer UNDER the list, the list's own scroll
            // background hidden, and every row painted with `cardBackground`.
            //
            // Without all three, `List` keeps its default grouped material,
            // which on a sheet is translucent — so the news timeline showed
            // through the filter sheet as a blur. The opaque `AppColors.background`
            // layer completes it. (The old `.preferredColorScheme(.dark)` /
            // `.toolbarColorScheme(.dark)` here were removed in the light-mode
            // sweep — the sheet now follows the app appearance via the window
            // override in AppearanceManager, so it themes correctly in Light too.)
            ZStack {
                AppColors.background
                    .ignoresSafeArea()

                List {
                    // Sources Section
                    Section {
                        if availableSources.isEmpty {
                            Text("No publishers in this feed yet.")
                                .font(AppTypography.bodySmall)
                                .foregroundColor(AppColors.textMuted)
                                .listRowBackground(AppColors.cardBackground)
                        }
                        ForEach(availableSources, id: \.self) { source in
                            HStack {
                                Text(source)
                                    .font(AppTypography.body)
                                    .foregroundColor(AppColors.textPrimary)

                                Spacer()

                                if isSourceSelected(source) {
                                    Image(systemName: "checkmark")
                                        .foregroundColor(AppColors.primaryBlue)
                                }
                            }
                            .contentShape(Rectangle())
                            .onTapGesture {
                                toggleSource(source)
                            }
                            .listRowBackground(AppColors.cardBackground)
                        }
                    } header: {
                        sectionHeader("Sources")
                    }

                    // Sentiment Section
                    Section {
                        ForEach(NewsSentiment.allCases, id: \.self) { sentiment in
                            HStack {
                                Text(sentiment.displayName)
                                    .font(AppTypography.body)
                                    .foregroundColor(AppColors.textPrimary)

                                Spacer()

                                if selectedSentiments.contains(sentiment) {
                                    Image(systemName: "checkmark")
                                        .foregroundColor(AppColors.primaryBlue)
                                }
                            }
                            .contentShape(Rectangle())
                            .onTapGesture {
                                if selectedSentiments.contains(sentiment) {
                                    selectedSentiments.remove(sentiment)
                                } else {
                                    selectedSentiments.insert(sentiment)
                                }
                            }
                            .listRowBackground(AppColors.cardBackground)
                        }
                    } header: {
                        sectionHeader("Sentiment")
                    }

                    // Reset Section
                    Section {
                        Button("Reset Filters") {
                            selectedSources.removeAll()
                            selectedSentiments.removeAll()
                        }
                        .foregroundColor(AppColors.bearish)
                        .listRowBackground(AppColors.cardBackground)
                    }
                }
                .listStyle(InsetGroupedListStyle())
                .scrollContentBackground(.hidden)
            }
            .navigationTitle("Filters")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") {
                        onApply?()
                    }
                    .foregroundColor(AppColors.primaryBlue)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Apply") {
                        // `selectedSources` still holds saved publishers this feed does not
                        // list (seeded in `onAppear`). Keep them: the filter is saved across
                        // tickers, and only Reset is meant to drop what the sheet cannot show.
                        filterOptions.sources = Array(selectedSources)
                        filterOptions.sentiments = Array(selectedSentiments)
                        onApply?()
                    }
                    .fontWeight(.semibold)
                    .foregroundColor(AppColors.primaryBlue)
                }
            }
        }
        .presentationDetents([.medium, .large])
        .onAppear {
            // Each saved source in this feed's own spelling (case-insensitive), so case
            // duplicates collapse into the one row they tick; a source this feed does not list
            // is kept as saved (see Apply).
            selectedSources = Set(filterOptions.sources.map { (saved: String) -> String in
                let key = saved.lowercased()
                return availableSources.first(where: { $0.lowercased() == key }) ?? saved
            })
            selectedSentiments = Set(filterOptions.sentiments)
        }
    }
}

// MARK: - Standalone Preview
struct UpdatesViewStandalone: View {
    @State private var selectedTab: HomeTab = .updates

    var body: some View {
        UpdatesView(selectedTab: $selectedTab)
    }
}

#Preview {
    UpdatesViewStandalone()
}
