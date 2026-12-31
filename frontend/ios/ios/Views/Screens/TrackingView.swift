//
//  TrackingView.swift
//  ios
//
//  Main Tracking screen with Assets and Whales tabs
//

import SwiftUI

// MARK: - Navigation Models
/// Wrapper for trade group navigation. Carries the activity feed item so the
/// destination view can render its header immediately and then fetch the full
/// per-ticker trades from `GET /whales/{whaleId}/trade-groups/{groupId}`.
struct TradeGroupNavigation: Identifiable, Hashable {
    let activity: WhaleTradeGroupActivity

    var id: String { activity.id }
    var whaleName: String { activity.entityName }

    init(activity: WhaleTradeGroupActivity) {
        self.activity = activity
    }

    static func == (lhs: TradeGroupNavigation, rhs: TradeGroupNavigation) -> Bool {
        lhs.id == rhs.id
    }

    func hash(into hasher: inout Hasher) {
        hasher.combine(id)
    }
}

// MARK: - TrackingContentView (Used in TabView)
struct TrackingContentView: View {
    @Environment(\.appState) private var appState
    @StateObject private var viewModel = TrackingViewModel()
    @State private var showProfile = false
    @State private var showSearch = false

    /// Chosen in the alert-detail sheet while it is still on screen. A `fullScreenCover` cannot
    /// be presented while its sheet is up, so the hand-off happens in the sheet's `onDismiss`.
    @State private var pendingAlertDestination: AlertDestination?

    /// Drives the cover. See `AlertDestinationCover` for why a cover and not a push.
    @State private var openedAlertDestination: AlertDestination?

    var body: some View {
        NavigationStack {
            ZStack {
                // Background
                AppColors.background
                    .ignoresSafeArea()

                // Main Content
                VStack(spacing: 0) {
                    // Header with Search and Tab Control
                    TrackingHeader(
                        selectedTab: $viewModel.selectedTab,
                        onSearchTapped: handleSearchTapped,
                        onProfileTapped: handleProfileTapped
                    )

                    // Tab Content
                    Group {
                        switch viewModel.selectedTab {
                        case .assets:
                            AssetsTabContent(viewModel: viewModel)
                        case .whales:
                            WhalesTabContent(viewModel: viewModel)
                        case .alerts:
                            AlertsTabContent(trackingViewModel: viewModel)
                        }
                    }
                }

                // Loading overlay
                // NO LoadingOverlay here, deliberately.
                //
                // It is `ZStack { Color.black.opacity(0.3).ignoresSafeArea(); ProgressView() }`
                // with no `.allowsHitTesting(false)`, so it dimmed the whole tab AND ate every
                // tap for the 0.5–1s of the first load — the same trap removed from the five
                // asset-detail screens (see project_ticker_detail_instant_load). The header,
                // sub-tabs and portfolio bar always rendered outside the data gate; they were
                // only ever covered. The Assets list now shows `TrackedAssetsSkeleton` in place
                // of a full-screen spinner.
            }
            .sheet(isPresented: $viewModel.showAddAssetSheet) {
                AddAssetSheet(
                    onAssetAdded: { _ in
                        Task { await viewModel.refresh() }
                    },
                    onDismiss: {
                        viewModel.showAddAssetSheet = false
                    }
                )
            }
            .sheet(isPresented: $viewModel.showPortfolioConfigSheet) {
                PortfolioConfigSheet(viewModel: viewModel)
            }
            .sheet(isPresented: $viewModel.showNewPortfolioSheet) {
                NewPortfolioSheet(viewModel: viewModel)
            }
            .sheet(isPresented: $viewModel.showEditPortfolioSheet) {
                EditPortfolioSheet(viewModel: viewModel)
                    // A sheet draws ABOVE the root's error toast, so a failed edit reported
                    // from inside it was never seen (`ErrorPresentationHost`). Re-inject
                    // explicitly: a broken chain falls silently into a throwaway AppState.
                    .errorPresentationHost()
                    .environment(\.appState, appState)
            }
            .sheet(isPresented: $viewModel.showManageTickersSheet) {
                ManageTickersSheet(viewModel: viewModel)
                    .errorPresentationHost()
                    .environment(\.appState, appState)
            }
            .navigationDestination(item: $viewModel.selectedAssetNavigation) { selection in
                AssetDetailRouter(selection: selection)
            }
            .navigationDestination(item: $viewModel.selectedSearchResult) { selection in
                AssetDetailRouter(selection: selection)
            }
            .navigationDestination(item: $viewModel.selectedWhaleId) { whaleId in
                WhaleProfileView(whaleId: whaleId)
            }
            .navigationDestination(item: $viewModel.selectedTradeGroup) { tradeData in
                TradeGroupDetailView(
                    activity: tradeData.activity,
                    whaleName: tradeData.whaleName
                )
            }
            // ⚠️ The detail's destinations do NOT push within this sheet. They did, which put
            // `TickerDetailView` (seven `.sheet` modifiers) and `WhaleProfileView` (five) inside
            // a sheet, where their own sheets cannot present — a tester found the ticker screen's
            // search icon doing nothing. They open in a cover with its own `NavigationStack` now,
            // exactly as Home's Daily Scanners opens a ticker. See `AlertDestinationCover`.
            .sheet(item: $viewModel.selectedAlert, onDismiss: {
                openedAlertDestination = pendingAlertDestination
                pendingAlertDestination = nil
            }) { alert in
                NavigationStack {
                    AlertDetailView(alert: alert) { destination in
                        pendingAlertDestination = destination
                        viewModel.selectedAlert = nil
                    }
                }
            }
            .alertDestinationCover($openedAlertDestination)
            .fullScreenCover(isPresented: $showProfile) {
                ProfileView()
                    .environment(appState)
                    .environment(\.appState, appState)
            }
            .sheet(isPresented: $showSearch) {
                TickerLiveSearchSheet(
                    onTickerSelected: { selection in
                        showSearch = false
                        viewModel.selectedSearchResult = selection
                    },
                    onDismiss: {
                        showSearch = false
                    },
                    isInWatchlist: { ticker in viewModel.isOnWatchlist(ticker) },
                    onAddToWatchlist: { result in viewModel.addTickerFromSearch(result) }
                )
                .errorPresentationHost()   // a star that could not save says so above the sheet
                .environment(\.appState, appState)
            }
        }
    }

    // MARK: - Action Handlers
    private func handleSearchTapped() {
        showSearch = true
    }

    private func handleProfileTapped() {
        showProfile = true
    }
}

// MARK: - TrackingContentViewWithBinding (Used when tab navigation needed)
struct TrackingContentViewWithBinding: View {
    @Environment(\.appState) private var appState
    /// `ContentView` has always injected this (`selectedTab == .tracking`); this screen was
    /// simply the one tab that never read it, which is why it had no activation trigger.
    @Environment(\.isActiveTab) private var isActiveTab
    @StateObject private var viewModel = TrackingViewModel()
    @Binding var selectedTab: HomeTab
    @State private var showProfile = false
    @State private var showSearch = false

    /// Chosen in the alert-detail sheet while it is still on screen. A `fullScreenCover` cannot
    /// be presented while its sheet is up, so the hand-off happens in the sheet's `onDismiss`.
    @State private var pendingAlertDestination: AlertDestination?

    /// Drives the cover. See `AlertDestinationCover` for why a cover and not a push.
    @State private var openedAlertDestination: AlertDestination?

    var body: some View {
        NavigationStack {
            ZStack {
                // Background
                AppColors.background
                    .ignoresSafeArea()

                // Main Content
                VStack(spacing: 0) {
                    // Header with Search and Tab Control
                    TrackingHeader(
                        selectedTab: $viewModel.selectedTab,
                        onSearchTapped: handleSearchTapped,
                        onProfileTapped: handleProfileTapped
                    )

                    // Tab Content
                    Group {
                        switch viewModel.selectedTab {
                        case .assets:
                            AssetsTabContent(viewModel: viewModel)
                        case .whales:
                            WhalesTabContent(viewModel: viewModel)
                        case .alerts:
                            AlertsTabContent(trackingViewModel: viewModel)
                        }
                    }
                }

                // Loading overlay
                // NO LoadingOverlay here, deliberately.
                //
                // It is `ZStack { Color.black.opacity(0.3).ignoresSafeArea(); ProgressView() }`
                // with no `.allowsHitTesting(false)`, so it dimmed the whole tab AND ate every
                // tap for the 0.5–1s of the first load — the same trap removed from the five
                // asset-detail screens (see project_ticker_detail_instant_load). The header,
                // sub-tabs and portfolio bar always rendered outside the data gate; they were
                // only ever covered. The Assets list now shows `TrackedAssetsSkeleton` in place
                // of a full-screen spinner.
            }
            .sheet(isPresented: $viewModel.showAddAssetSheet) {
                AddAssetSheet(
                    onAssetAdded: { _ in
                        Task { await viewModel.refresh() }
                    },
                    onDismiss: {
                        viewModel.showAddAssetSheet = false
                    }
                )
            }
            .sheet(isPresented: $viewModel.showPortfolioConfigSheet) {
                PortfolioConfigSheet(viewModel: viewModel)
            }
            .sheet(isPresented: $viewModel.showNewPortfolioSheet) {
                NewPortfolioSheet(viewModel: viewModel)
            }
            .sheet(isPresented: $viewModel.showEditPortfolioSheet) {
                EditPortfolioSheet(viewModel: viewModel)
                    // A sheet draws ABOVE the root's error toast, so a failed edit reported
                    // from inside it was never seen (`ErrorPresentationHost`). Re-inject
                    // explicitly: a broken chain falls silently into a throwaway AppState.
                    .errorPresentationHost()
                    .environment(\.appState, appState)
            }
            .sheet(isPresented: $viewModel.showManageTickersSheet) {
                ManageTickersSheet(viewModel: viewModel)
                    .errorPresentationHost()
                    .environment(\.appState, appState)
            }
            .navigationDestination(item: $viewModel.selectedAssetNavigation) { selection in
                AssetDetailRouter(selection: selection)
            }
            .navigationDestination(item: $viewModel.selectedSearchResult) { selection in
                AssetDetailRouter(selection: selection)
            }
            .navigationDestination(item: $viewModel.selectedWhaleId) { whaleId in
                WhaleProfileView(whaleId: whaleId)
            }
            .navigationDestination(item: $viewModel.selectedTradeGroup) { tradeData in
                TradeGroupDetailView(
                    activity: tradeData.activity,
                    whaleName: tradeData.whaleName
                )
            }
            // ⚠️ The detail's destinations do NOT push within this sheet. They did, which put
            // `TickerDetailView` (seven `.sheet` modifiers) and `WhaleProfileView` (five) inside
            // a sheet, where their own sheets cannot present — a tester found the ticker screen's
            // search icon doing nothing. They open in a cover with its own `NavigationStack` now,
            // exactly as Home's Daily Scanners opens a ticker. See `AlertDestinationCover`.
            .sheet(item: $viewModel.selectedAlert, onDismiss: {
                openedAlertDestination = pendingAlertDestination
                pendingAlertDestination = nil
            }) { alert in
                NavigationStack {
                    AlertDetailView(alert: alert) { destination in
                        pendingAlertDestination = destination
                        viewModel.selectedAlert = nil
                    }
                }
            }
            .alertDestinationCover($openedAlertDestination)
            // Tracking is the one tab that reaches the ticker screen by a PUSH inside its own
            // stack, so its list is the longest: the `.navigationDestination` items as well
            // as the covers. Nil-ing the OUTERMOST item pops the whole chain — whale → trade
            // group → ticker is three pushes and one assignment retires all of them. The two
            // "See All" lists are such an outermost push, and only from here: once a page opened
            // from one covers it, the list itself no longer hears this reset.
            //
            // `pendingAlertDestination` FIRST, and it is not cosmetic: the alert sheet's
            // `onDismiss` does `openedAlertDestination = pendingAlertDestination`, which runs
            // AFTER the animation. Clearing `selectedAlert` without clearing the pending value
            // would re-present the destination cover on top of the Research tab.
            //
            // The six view-model sheets as well (add asset, sort, the three portfolio editors,
            // manage tickers): none has an `onDismiss`, so closing one only drops its draft. The
            // whale paywall is presented by `WhalesTabContent` / `AllWhalesView`, which clear it.
            .onPresentationReset {
                pendingAlertDestination = nil
                openedAlertDestination = nil
                viewModel.selectedAlert = nil
                viewModel.selectedAssetNavigation = nil
                viewModel.selectedSearchResult = nil
                viewModel.selectedWhaleId = nil
                viewModel.selectedTradeGroup = nil
                viewModel.showAllWhales = false
                viewModel.showAllTrades = false
                showProfile = false
                showSearch = false
                viewModel.showAddAssetSheet = false
                viewModel.showPortfolioConfigSheet = false
                viewModel.showNewPortfolioSheet = false
                viewModel.showEditPortfolioSheet = false
                viewModel.showManageTickersSheet = false
            }
            .fullScreenCover(isPresented: $showProfile) {
                ProfileView()
                    .environment(appState)
                    .environment(\.appState, appState)
            }
            .sheet(isPresented: $showSearch) {
                TickerLiveSearchSheet(
                    onTickerSelected: { selection in
                        showSearch = false
                        viewModel.selectedSearchResult = selection
                    },
                    onDismiss: {
                        showSearch = false
                    },
                    isInWatchlist: { ticker in viewModel.isOnWatchlist(ticker) },
                    onAddToWatchlist: { result in viewModel.addTickerFromSearch(result) }
                )
                .errorPresentationHost()   // a star that could not save says so above the sheet
                .environment(\.appState, appState)
            }
        }
        // This tab is the most exposed of the four. ⚠️ This note used to say watchlist and
        // portfolios were `.guestAllowed` and partitioned per install. They are
        // `.signInRequired` (`APIEndpoint.swift`), and have been since the account-only wall
        // on 2026-09-07 — the per-install guest partition still exists in the database
        // (auth.md §1a explains why it must not be deleted) but nothing writes to it from
        // here any more. What survives unchanged is the reason for the reload below: this
        // screen had no reload trigger of any kind — it reads `isActiveTab` nowhere, and
        // AppState's session-end
        // teardown does not reach into ViewModels. Signing in or out left the previous
        // identity's holdings on screen until the user happened to pull-to-refresh.
        .reloadOnIdentityChange { isActive in await viewModel.handleIdentityChange(isActiveTab: isActive) }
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
            guard status == .authenticated, viewModel.isAnySurfaceGated else { return }
            Task { await viewModel.refresh() }
        }
        // A purchase landed. Every whale's lock, and which follows the feed serves, come from
        // the server's plan check, so the roster kept its locks (and a paid tap kept opening
        // the paywall) until a pull-to-refresh.
        .onChange(of: appState.entitlementGeneration) {
            viewModel.reloadWhalesAfterPlanChange()
        }
        // The first-visit load, which used to happen in `TrackingViewModel.init` — i.e. at
        // app launch, for every user, whether or not they ever opened this tab, and while
        // auth was still restoring. Same `.task(id: isActiveTab)` idiom as HomeDashboardView,
        // UpdatesView and ResearchView.
        .onChange(of: isActiveTab, initial: true) { _, isActive in
            viewModel.isTrackingTabActive = isActive
        }
        .task(id: isActiveTab) {
            // Leaving the tab STOPS the 30-second price poll. `.task(id:)` re-runs its
            // body whenever `isActiveTab` flips, so this branch IS the teardown — a
            // trailing `defer` would fire the moment the load returned and kill the timer
            // it had just started.
            //
            // `stopPriceRefreshTimer()` had no caller anywhere, so the poll ran for the
            // life of the process: re-fetching `/tracking/assets` every 30 s from every
            // other tab, in the background, and after sign-out.
            //
            // Both branches then read this account's saved Holdings from DISK (never the
            // network), so the first frame after the tap already has rows. The hidden tab does
            // not draw them (`AssetsTabContent` renders snapshot rows only while active).
            guard isActiveTab else {
                viewModel.stopPriceRefreshTimer()
                await viewModel.prepareSnapshot()
                return
            }
            await viewModel.prepareSnapshot()
            // A quick tab-away during the disk read cancels this run; never start a load from
            // a cancelled one.
            guard !Task.isCancelled else { return }
            await viewModel.loadIfNeeded()
        }
        // A snapshot on screen that aged past its 96 h window while the app sat in the
        // background comes down on return, whichever tab is showing.
        .onReceive(
            NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)
        ) { _ in
            viewModel.expireSnapshotIfStale()
            // Back in the app with this tab on screen: the portfolio cards' numbers may be old.
            guard isActiveTab else { return }
            viewModel.refreshPortfolioCardsIfDue()
            viewModel.refreshWhalesIfDue()
        }
    }

    // MARK: - Action Handlers
    private func handleSearchTapped() {
        showSearch = true
    }

    private func handleProfileTapped() {
        showProfile = true
    }
}

// MARK: - Assets Tab Content

/// The inputs that decide WHOSE Portfolio Insights switch `AssetsTabContent` shows; a change
/// re-reads the stored value (display only).
private struct InsightsAccountTrigger: Equatable {
    let profileId: String?
    let launchCredentialSubject: String?
    let status: AuthStatus
}

struct AssetsTabContent: View {
    @ObservedObject var viewModel: TrackingViewModel
    /// Read for two things: raising the sign-in prompt from the account-gate state below, and
    /// WHOSE Portfolio Insights switch to show (`insightsAccountTrigger`).
    @Environment(\.appState) private var appState
    /// The saved snapshot's rows are drawn only while this tab is on screen. `ContentView`
    /// flips this in the same update as the tab's opacity, so the first visible frame after
    /// the tap already has them — and a hidden tab never builds that List at launch.
    @Environment(\.isActiveTab) private var isActiveTab

    // Which custom header popup (portfolio switcher / sort+manage) is open.
    // Hosted here, above the list, via an anchor-preference overlay so the
    // popup floats over the scroll content and a tap anywhere dismisses it.
    @State private var activeHeaderMenu: PortfolioHeaderMenu?
    /// A removal waiting for the user's yes.
    @State private var removal: HoldingRemoval?

    var body: some View {
        ScrollView(showsIndicators: false) {
            // Tight spacing between sections. Previously used negative padding
            // on children to shorten just this one gap, but that overlapped
            // the inner List's gesture recognizer with the next section and
            // froze the outer scroll. A smaller uniform spacing is safer.
            // A plain VStack, NOT LazyVStack - see HomeDashboardView.content for the full write-up.
            // The direct children here are a fixed, hand-written list, so laziness bought nothing,
            // while a lazy stack whose child RESIZES IN PLACE re-walks its predecessor chain and can
            // wedge the main thread at 100% inside LazySubviewPlacements -> _ViewList_Node.applyNodes.
            //
            // 3-way skeleton/placeholder/list swap; AssetsListSection rewrites its own measured height.
            VStack(spacing: AppSpacing.md) {
                // Active portfolio name (left) + "..." management menu (right).
                // Replaces the old Sort button — sort now lives inside the menu.
                PortfolioHeaderBar(viewModel: viewModel, activeMenu: $activeHeaderMenu)
                    .padding(.top, AppSpacing.sm)

                // Assets List Section — scoped to the active portfolio.
                // An empty list is ambiguous on its own ("you own nothing" vs
                // "we couldn't load it"), so the two states are told apart here:
                // a load failure shows the AppError copy + Retry, a genuinely
                // empty portfolio invites the user to add a ticker.
                if viewModel.filteredAssets.isEmpty && viewModel.assetsIsReconnecting {
                    // Checked BEFORE `requiresSignIn`, and before the skeleton: during a
                    // restore we cannot prove the session, but we DO hold a credential, so
                    // "sign in" would be a false statement (auth.md §5). Same branch order as
                    // `ReportsListSection.body`.
                    AccountGateEmptyState(
                        headline: "Reconnecting…",
                        subtitle: "Getting your watchlist and portfolio. This usually takes a moment.",
                        mode: .reconnecting
                    )
                } else if viewModel.filteredAssets.isEmpty && viewModel.assetsRequiresSignIn {
                    // NOT `AssetsPlaceholderCard`: signed out, that read "Couldn't load your
                    // holdings / Sign in to use this feature." beside a Retry button that
                    // re-fires a request `APIClient` refuses before it leaves the device.
                    AccountGateEmptyState(
                        headline: "Sign in to see your watchlist",
                        subtitle: "Your tickers, portfolios and alerts are saved to your "
                            + "account, so they follow you across devices.",
                        mode: .signedOut(onSignIn: {
                            appState.requestSignIn(for: "see your watchlist and portfolio")
                        })
                    )
                } else if viewModel.filteredAssets.isEmpty && viewModel.isLoading {
                    // Loading is NOT "you own nothing". Before this branch existed, a user
                    // holding four tickers was told "No tickers yet — Add a ticker to start
                    // tracking prices" for the whole first load.
                    TrackedAssetsSkeleton()
                        // Every sibling in this LazyVStack self-pads (PortfolioHeaderBar,
                        // AssetsPlaceholderCard, PortfolioInsightsSection) and the real list
                        // insets via listRowInsets. Without this the placeholder cards were
                        // 32pt WIDER than the rows replacing them, so the list snapped inward
                        // on load — the exact jump this skeleton exists to prevent.
                        .padding(.horizontal, AppSpacing.lg)
                } else if viewModel.filteredAssets.isEmpty && !viewModel.hasAttemptedLoad {
                    // Never loaded yet (the hidden tab before its first activation, and the
                    // frame or two after a tap before the load starts): this says "loading",
                    // never "No tickers yet", and it does not animate in a hidden tab.
                    TrackedAssetsSkeleton(isAnimated: false)
                        .padding(.horizontal, AppSpacing.lg)
                } else if viewModel.filteredAssets.isEmpty {
                    // The feed's failure, or a failed /portfolios with no live list — never a
                    // silent "No tickers yet" over holdings that simply did not load.
                    AssetsPlaceholderCard(
                        errorMessage: viewModel.holdingsErrorMessage,
                        isLoading: viewModel.isLoading,
                        onRetry: { Task { await viewModel.refresh() } },
                        onAdd: { viewModel.addNewAsset() }
                    )
                } else if isActiveTab || !viewModel.isShowingSnapshot {
                    holdingsList
                } else {
                    // Hidden tab, snapshot rows: a static stand-in until the tab is shown.
                    TrackedAssetsSkeleton(isAnimated: false)
                        .padding(.horizontal, AppSpacing.lg)
                }

                // "Alerts & Upcoming Events" used to render HERE. It moved to the Alerts
                // tab (as "Upcoming & Events") so everything alert-shaped lives in one place.
                // It is still fed by `viewModel.filteredAlerts`, and its detail sheet still
                // hangs off `viewModel.selectedAlert` on this screen.

                // Portfolio Insights — computed locally from the active portfolio. Like the
                // rows, a snapshot's score is drawn only while this tab is on screen.
                if isActiveTab || !viewModel.isShowingSnapshot {
                    insightsSection
                }

                // Bottom spacing for tab bar
                Spacer()
                    .frame(height: 100)
            }
        }
        #if DEBUG
        .modifier(StoreShotInsightsScroll())
        #endif
        .refreshable {
            await viewModel.refresh()
        }
        // The tab bar switches tabs inside `withAnimation`, and a hidden tab draws a static
        // skeleton in place of snapshot rows: without this the activation swap is cross-faded
        // over 0.2 s, so the first frame after a tap shows the skeleton bleeding through the
        // rows. The tab's own fade (ContentView's opacity) is an ancestor and is unaffected.
        .transaction(value: isActiveTab) { $0.animation = nil }
        // Floating header popups (portfolio switcher + sort/manage). Anchored
        // to each trigger's bounds and drawn above the scroll content.
        .overlayPreferenceValue(PortfolioHeaderMenuAnchorKey.self) { anchors in
            GeometryReader { proxy in
                PortfolioHeaderMenuOverlay(
                    viewModel: viewModel,
                    activeMenu: $activeHeaderMenu,
                    anchors: anchors,
                    proxy: proxy
                )
            }
        }
        // The Portfolio Insights switch is per ACCOUNT: a sign-in, sign-out, account switch or
        // reconnect shows that account's stored value. Display only — the config sheet and the
        // Saturday summary's ON / OFF follow the user's own toggle (`insightsToggle`), never a
        // reload. `initial: true` for a tab first mounted after the account changed.
        .onChange(of: insightsAccountTrigger, initial: true) { _, _ in
            viewModel.reloadInsightsSetting()
        }
        .holdingRemovalQuestion($removal)
        .onPresentationReset { removal = nil }
    }

    /// What decides WHOSE Portfolio Insights switch this tab shows (`TrackingViewModel
    /// .insightsAccountId()`: the profile, else the reconnecting launch credential's account).
    /// Read from the environment's `AppState` so a change re-renders this view.
    private var insightsAccountTrigger: InsightsAccountTrigger {
        InsightsAccountTrigger(
            profileId: appState.user.profile?.id,
            launchCredentialSubject: appState.launchCredentialSubject,
            status: appState.auth.status
        )
    }

    /// The Insights switch's binding. Its setter is the ONE user path: it saves the value for
    /// this account, opens the config sheet over a known empty answer, and reports ON / OFF for
    /// the Saturday summary (owner 2026-12-13: "this will apply for the users who turn on the
    /// portfolio insights").
    private var insightsToggle: Binding<Bool> {
        Binding(
            get: { viewModel.isInsightsEnabled },
            set: { viewModel.setInsightsEnabled($0, byUser: true) }
        )
    }

    /// The Holdings rows — live, or the labelled snapshot's. Swipe-remove only on live rows.
    private var holdingsList: some View {
        AssetsListSection(
            assets: viewModel.filteredAssets,
            onAssetTapped: { asset in viewModel.viewAssetDetail(asset) },
            onRemoveAsset: { asset in
                // Held now: a switch to another portfolio can still settle, or fail, while the
                // question is open.
                let portfolio = viewModel.portfolioStore.activePortfolio
                let remove = { viewModel.removeAsset(asset, from: portfolio?.id) }
                removal = portfolio.flatMap { HoldingRemoval(of: [asset.ticker], from: $0, remove: remove) }
                if removal == nil { remove() }
            },
            removeLabel: { asset in
                viewModel.isHeldByAnotherGroup(asset.ticker, besides: viewModel.portfolioStore.activePortfolioId)
                    ? "Remove \(asset.ticker) from this portfolio"
                    : "Remove \(asset.ticker) from your watchlist"
            },
            asksBeforeRemoving: { asset in
                viewModel.portfolioStore.activePortfolio?.hasAmount(for: asset.ticker) == true
            },
            onRemoveFromAll: { asset in
                let remove = { viewModel.removeAssetFromAll(asset) }
                // On saved rows it only says that it cannot act yet: nothing to ask.
                guard viewModel.canEditHoldings else { return remove() }
                removal = HoldingRemoval(everywhere: asset.ticker, remove: remove)
            },
            changeDisplayMode: viewModel.changeDisplayMode,
            onToggleChangeDisplay: { viewModel.toggleChangeDisplayMode() },
            allowsRemoval: viewModel.canEditHoldings
        )
    }

    /// Portfolio Insights with its honest states: answered, loading, failed (Retry), or the
    /// account gate's neutral line — never "Set up" for an answer that is not known.
    private var insightsSection: some View {
        // Only over the LIVE group: the snapshot's rows are display-only.
        let loadQuality: (() -> Void)?
        if viewModel.canEditHoldings {
            loadQuality = { Task { await viewModel.loadPortfolioQuality() } }
        } else {
            loadQuality = nil
        }
        // The weekly summary is about the ACTIVE portfolio, and only over its LIVE rows (never a
        // snapshot's); the card keys itself on this id, so a switch remounts it.
        let digestPortfolioId: String? = viewModel.canEditHoldings
            ? viewModel.portfolioStore.activePortfolioId : nil
        return PortfolioInsightsSection(
            score: viewModel.displayedDiversificationScore,
            coverageNote: viewModel.portfolioInsightsCoverageNote,
            hint: viewModel.portfolioInsightsHint,
            enteredHoldingsCount: viewModel.enteredHoldingsCount,
            isResolving: viewModel.portfolioInsightsIsResolving,
            showsProgress: viewModel.portfolioInsightsShowsProgress,
            didFail: viewModel.portfolioInsightsDidFail,
            isGated: viewModel.portfolioInsightsIsGated,
            configureEnabled: viewModel.canEditPortfolio,
            isEnabled: insightsToggle,
            onConfigureTapped: { viewModel.openPortfolioConfigSheet() },
            onRetry: { viewModel.retryPortfolioInsights() },
            uncountedLine: viewModel.portfolioInsightsUncountedLine,
            quality: viewModel.displayedPortfolioQuality,
            qualityPhase: viewModel.activePortfolioQualityPhase,
            onLoadQuality: loadQuality,
            everyHoldingCounted: viewModel.portfolioInsightsEveryHoldingCounted,
            digestPortfolioId: digestPortfolioId,
            // Pull-to-refresh re-reads the summary too (a GET; a failed read comes back).
            digestRefreshToken: viewModel.refreshGeneration,
            // Only from the LIVE answer for the active group (never a snapshot or the estimate).
            askCayAIPortfolioId: viewModel.portfolioInsightsAskCayAIPortfolioId
        )
        #if DEBUG
        .id(StoreShotInsightsScroll.anchor)
        #endif
    }
}

// MARK: - Whales Tab Content
struct WhalesTabContent: View {
    @ObservedObject var viewModel: TrackingViewModel
    @Environment(\.appState) private var appState

    var body: some View {
        ScrollView(showsIndicators: false) {
            // A plain VStack, NOT LazyVStack - see HomeDashboardView.content for the full write-up.
            // The direct children here are a fixed, hand-written list, so laziness bought nothing,
            // while a lazy stack whose child RESIZES IN PLACE re-walks its predecessor chain and can
            // wedge the main thread at 100% inside LazySubviewPlacements -> _ViewList_Node.applyNodes.
            //
            // Every section is `if !isEmpty` on async whale data, plus an inline loader.
            VStack(spacing: AppSpacing.xl) {
                // 1. Followed Whale Profiles (horizontal scroll)
                if !viewModel.trackedWhales.isEmpty {
                    FollowedWhalesRow(
                        whales: viewModel.trackedWhales,
                        onWhaleTapped: { whale in viewModel.viewWhaleProfile(whale) },
                        onInactiveTapped: { whale in viewModel.viewInactiveWhale(whale) }
                    )
                    .padding(.top, AppSpacing.sm)
                }

                // Rows on screen that the last refresh failed to replace.
                if let notice = viewModel.whalesStaleNotice {
                    InlineRetryNotice(
                        message: notice,
                        retryTitle: "Retry",
                        onRetry: { viewModel.retryWhaleList() }
                    )
                    .padding(.horizontal, AppSpacing.lg)
                }

                // 2. Recent Trades Timeline
                if !viewModel.groupedWhaleTrades.isEmpty {
                    WhaleTradesTimelineSection(
                        groupedTrades: viewModel.groupedWhaleTrades,
                        hiddenCount: viewModel.hiddenRecentTradeCount,
                        onActivityTapped: { activity in viewModel.viewTradeGroupDetail(activity) },
                        onMoreTapped: { viewModel.viewMoreRecentTrades() }
                    )
                } else if let placeholder = viewModel.recentTradesPlaceholder {
                    RecentTradesPlaceholderSection(
                        placeholder: placeholder,
                        onRetry: { viewModel.retryWhaleList() }
                    )
                }

                // Whale data no longer blocks the Assets tab, so this sub-tab can be opened
                // before it lands. Every section above is `if !isEmpty`, so without this the
                // tab renders as a blank page — indistinguishable from "you follow nobody and
                // no whale has traded". Inline and non-blocking on purpose: the full-screen
                // LoadingOverlay that used to cover this is exactly what was removed.
                if viewModel.isLoadingWhales
                    && viewModel.trackedWhales.isEmpty
                    && viewModel.groupedWhaleTrades.isEmpty
                    && viewModel.allPopularWhales.isEmpty {
                    VStack(spacing: AppSpacing.md) {
                        ProgressView()
                            .tint(AppColors.primaryBlue)
                        Text("Loading investors\u{2026}")
                            .font(AppTypography.bodySmall)
                            .foregroundColor(AppColors.textSecondary)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, AppSpacing.xxl)
                }

                // The account gate, checked BEFORE the roster error and with `isReconnecting`
                // before `requiresSignIn` (auth.md §5). Only when there is genuinely nothing
                // to show, for the same reason the error state below is gated that way.
                if viewModel.allPopularWhales.isEmpty, viewModel.whalesIsReconnecting {
                    AccountGateEmptyState(
                        headline: "Reconnecting…",
                        subtitle: "Getting the investors you follow. This usually takes a moment.",
                        mode: .reconnecting
                    )
                } else if viewModel.allPopularWhales.isEmpty, viewModel.whalesRequiresSignIn {
                    AccountGateEmptyState(
                        headline: "Sign in to follow investors",
                        subtitle: "The investors you follow, and the trades they file, are "
                            + "tied to your account.",
                        mode: .signedOut(onSignIn: {
                            appState.requestSignIn(for: "follow investors")
                        })
                    )
                }

                // A roster load that failed outright. Rendered ABOVE Most Popular so it
                // is visible without scrolling, and only when there is genuinely nothing
                // to show — a stale-but-populated roster is better than an error banner
                // over real content.
                if let message = viewModel.whalesErrorMessage,
                   viewModel.allPopularWhales.isEmpty {
                    VStack(spacing: AppSpacing.md) {
                        Image(systemName: "exclamationmark.triangle")
                            .font(AppTypography.iconJumbo)
                            .foregroundColor(AppColors.alertOrange)

                        Text(message)
                            .font(AppTypography.body)
                            .foregroundColor(AppColors.textSecondary)
                            .multilineTextAlignment(.center)

                        Button {
                            viewModel.retryWhaleList()
                        } label: {
                            Text("Retry")
                                .font(AppTypography.bodySmallEmphasis)
                                .foregroundColor(AppColors.textOnAccent)
                                .padding(.horizontal, AppSpacing.lg)
                                .padding(.vertical, AppSpacing.sm)
                                .background(AppColors.primaryFill)
                                .cornerRadius(AppCornerRadius.pill)
                        }
                        .buttonStyle(.plain)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.horizontal, AppSpacing.lg)
                    .padding(.vertical, AppSpacing.xxl)
                }

                // 3. Most Popular Whales
                // Hidden while the roster is gated. `MostPopularWhalesSection` draws its
                // "Most Popular / See All" header unconditionally, so under the gate it rendered
                // as a bare header over nothing — and "See All" opened a list the unarmed
                // session could not load.
                if !(viewModel.whalesRequiresSignIn || viewModel.whalesIsReconnecting) {
                    MostPopularWhalesSection(
                        heroWhales: viewModel.heroWhales,
                        whales: viewModel.popularWhales,
                        onFollowToggle: { whale in viewModel.toggleFollowWhale(whale) },
                        onWhaleTapped: { whale in viewModel.viewWhaleProfile(whale) },
                        onMoreTapped: { viewModel.viewMorePopularWhales() }
                    )
                }

                // Bottom spacing
                Spacer()
                    .frame(height: 100)
            }
        }
        .onAppear {
            viewModel.retryWhaleListIfNeeded()
            viewModel.refreshWhalesIfDue()
        }
        .refreshable {
            await viewModel.refresh()
        }
        .navigationDestination(isPresented: $viewModel.showAllWhales) {
            AllWhalesView(viewModel: viewModel)
        }
        .navigationDestination(isPresented: $viewModel.showAllTrades) {
            AllRecentTradesView(viewModel: viewModel)
        }
        // A tapped LOCKED Follow pill. A PLAN gate, so the plan sheet — buying credits
        // would not free a tracking slot. `.environment(\.appState, appState)` is REQUIRED:
        // PaywallView reads the custom `\.appState` key, which a sheet does not inherit.
        .sheet(isPresented: $viewModel.showWhalePaywall) {
            PaywallView(context: .whaleFollowLimit)
                .environment(\.appState, appState)
        }
        // This view, not the tab root, presents the paywall; `AllWhalesView` presents the same
        // flag from its push and clears it there too.
        .onPresentationReset {
            viewModel.showWhalePaywall = false
        }
    }
}

// MARK: - Followed Whales Row (Horizontal Scroll)
struct FollowedWhalesRow: View {
    let whales: [TrendingWhale]
    var onWhaleTapped: ((TrendingWhale) -> Void)?
    /// Tapped a follow the current plan doesn't surface. The caller presents the paywall.
    var onInactiveTapped: ((TrendingWhale) -> Void)?

    /// Caption for a 72pt avatar cell.
    ///
    /// People go on last-name terms; an INSTITUTION's last word is noise. Taking
    /// `.components(separatedBy: " ").last` unconditionally rendered "Tiger Global
    /// Management" as "Management", "Gates Foundation Trust" as "Trust", and
    /// "AQR Capital Management" as "Management" too — two different funds with the
    /// same caption, sitting side by side in the followed row.
    ///
    /// Institutions keep their leading words (the distinctive part) and truncate with
    /// an ellipsis; the 1-line limit on the label does the visual trimming.
    static func shortName(for whale: TrendingWhale) -> String {
        let full = whale.name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !full.isEmpty else { return whale.name }
        switch whale.category {
        case .institutions:
            // "Tiger Global Management" → "Tiger Global"; a two-word name is left whole.
            let words = full.split(separator: " ")
            guard words.count > 2 else { return full }
            return words.prefix(2).joined(separator: " ")
        case .investors, .politicians:
            return full.split(separator: " ").last.map(String.init) ?? full
        }
    }

    static func statusCaption(for whale: TrendingWhale) -> String {
        if whale.isFollowingInactive { return "Upgrade" }
        let explainsZero = whale.recentTradeCount == 0 && whale.hasActivityNotice
        return explainsZero ? whale.activityChipLabel : whale.formattedTradeCount
    }

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: AppSpacing.lg) {
                ForEach(whales) { whale in
                    Button {
                        // A follow the plan doesn't cover leads to the offer, not the
                        // profile — tapping through to a whale whose trades the feed will
                        // not serve is the confusing half of this inconsistency.
                        if whale.isFollowingInactive {
                            onInactiveTapped?(whale)
                        } else {
                            onWhaleTapped?(whale)
                        }
                    } label: {
                        VStack(spacing: AppSpacing.sm) {
                            // Avatar. Follows are truncated on read, never deleted, so a
                            // Free account still HAS these rows — showing them at full
                            // strength while the feed below serves only the covered whale
                            // read as a bug. Dimmed + locked says "your plan, not a glitch".
                            ZStack(alignment: .bottomTrailing) {
                                WhaleAvatarView(
                                    name: whale.name,
                                    avatarURL: whale.avatarName.isEmpty ? nil : whale.avatarName,
                                    size: 64,
                                    category: whale.category
                                )
                                .opacity(whale.isFollowingInactive ? 0.45 : 1)

                                if whale.isFollowingInactive {
                                    Image(systemName: "lock.fill")
                                        .font(AppTypography.iconXS).fontWeight(.bold)
                                        // Text-role token — must clear 4.5:1 in both
                                        // appearances. A *Graphic one fails the launch audit.
                                        .foregroundColor(AppColors.primaryBlue)
                                        .padding(5)
                                        .background(Circle().fill(AppColors.cardBackground))
                                        .overlay(Circle().stroke(AppColors.cardEdge, lineWidth: 1))
                                }
                            }
                            .accessibilityLabel(
                                whale.isFollowingInactive
                                ? "\(whale.name), locked — upgrade to track"
                                : whale.name
                            )

                            // Name
                            Text(Self.shortName(for: whale))
                                .font(AppTypography.caption)
                                .foregroundColor(whale.isFollowingInactive
                                                 ? AppColors.textMuted : AppColors.textPrimary)
                                .lineLimit(1)

                            // Trade count — or why this one is dark. "0 trades" under a
                            // filer that stopped reporting reads as "did not trade".
                            Text(Self.statusCaption(for: whale))
                                .font(AppTypography.caption)
                                .foregroundColor(whale.isFollowingInactive
                                                 ? AppColors.primaryBlue : AppColors.textMuted)
                                .lineLimit(1)
                                .minimumScaleFactor(0.8)
                        }
                        .frame(width: 72)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, AppSpacing.lg)
        }
    }
}

// MARK: - Recent Trades Placeholder

/// The Recent Trades slot when there is no timeline to draw but investors ARE followed. The
/// section used to vanish, so a failed feed and a quiet quarter both looked like a missing part.
struct RecentTradesPlaceholderSection: View {
    let placeholder: RecentTradesPlaceholder
    var onRetry: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            Text("Recent Trades")
                .font(AppTypography.heading)
                .foregroundColor(AppColors.textPrimary)

            switch placeholder {
            case .failed(let message):
                InlineRetryNotice(message: message, retryTitle: "Retry", onRetry: onRetry)
            case .noneDisclosed:
                InlineRetryNotice(
                    message: "No trades from the investors you follow yet. "
                        + "New filings appear here once they are public.",
                    systemImage: "clock",
                    iconColor: AppColors.textMuted
                )
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, AppSpacing.lg)
    }
}

// MARK: - Whale Trades Timeline Section
struct WhaleTradesTimelineSection: View {
    let groupedTrades: [GroupedWhaleTrades]
    /// FILINGS withheld by the preview cap. `> 0` draws the "+N more filings" tail;
    /// 0 means this IS the whole feed and the timeline ends at its last card.
    var hiddenCount: Int = 0
    var onActivityTapped: ((WhaleTradeGroupActivity) -> Void)?
    var onMoreTapped: (() -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Section Header with "See All" button
            HStack {
                Text("Recent Trades")
                    .font(AppTypography.heading)
                    .foregroundColor(AppColors.textPrimary)

                Spacer()

                Button {
                    onMoreTapped?()
                } label: {
                    Text("See All")
                        .font(AppTypography.bodySmall)
                        .foregroundColor(AppColors.primaryBlue)
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, AppSpacing.lg)
            .padding(.bottom, AppSpacing.md)

            // Timeline
            VStack(spacing: 0) {
                ForEach(Array(groupedTrades.enumerated()), id: \.element.id) { groupIndex, group in
                    ForEach(Array(group.activities.enumerated()), id: \.element.id) { activityIndex, activity in
                        let isFirst = groupIndex == 0 && activityIndex == 0
                        let isFinalCard = groupIndex == groupedTrades.count - 1
                            && activityIndex == group.activities.count - 1

                        WhaleTradeTimelineRow(
                            activity: activity,
                            showDate: activityIndex == 0,
                            isFirst: isFirst,
                            // The rail is drawn PER ROW and suppressed on the last one,
                            // so the final card must keep its connector when a tail
                            // follows — otherwise the tail's dot floats detached.
                            isLast: isFinalCard && hiddenCount == 0,
                            onTapped: { onActivityTapped?(activity) }
                        )
                        .padding(.horizontal, AppSpacing.lg)
                    }
                }

                if hiddenCount > 0 {
                    moreTradesRow
                        .padding(.horizontal, AppSpacing.lg)
                }
            }
        }
    }

    /// Tail of a truncated timeline: an open dot continuing the rail, then a tappable
    /// "+N more filings" (each row is a filing, which can hold many trades). Tappable
    /// rather than a passive "…" so the affordance is also the shortcut — the user doesn't have to scroll back up to the header's See All.
    ///
    /// Mirrors `WhaleTradeTimelineRow`'s geometry (20pt rail column, `AppSpacing.md`
    /// gutter) so the dot lands on the same vertical line as the cards' dots above it.
    private var moreFilingsText: String {
        "\(hiddenCount) more filing\(hiddenCount == 1 ? "" : "s")"
    }

    private var moreTradesRow: some View {
        Button {
            onMoreTapped?()
        } label: {
            HStack(alignment: .top, spacing: AppSpacing.md) {
                // No connector: this row ends the rail.
                TimelineDot(isHollow: true)
                    .frame(width: 20, alignment: .top)

                HStack(spacing: AppSpacing.xs) {
                    Text("+\(moreFilingsText)")
                        .font(AppTypography.bodySmall)
                        .foregroundColor(AppColors.primaryBlue)

                    Image(systemName: "chevron.right")
                        .font(AppTypography.iconXS)
                        .foregroundColor(AppColors.primaryBlue)
                }
                // Nudge the label onto the dot's centre line — the dot is 8pt inside a
                // 20pt column, top-aligned like every row above.
                .offset(y: -2)

                Spacer(minLength: 0)
            }
            .padding(.bottom, AppSpacing.md)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(moreFilingsText)
        .accessibilityHint("Shows all recent trades")
    }
}

// MARK: - Whale Trade Timeline Row
struct WhaleTradeTimelineRow: View {
    let activity: WhaleTradeGroupActivity
    let showDate: Bool
    let isFirst: Bool
    let isLast: Bool
    var onTapped: (() -> Void)?

    var body: some View {
        HStack(alignment: .top, spacing: AppSpacing.md) {
            // Timeline Column
            ZStack(alignment: .top) {
                // Background connector line (full height)
                if !isLast {
                    VStack(spacing: 0) {
                        Spacer()
                            .frame(height: 4) // Half of dot size to start from center
                        Rectangle()
                            .fill(AppColors.textMuted.opacity(0.3))
                            .frame(width: 1)
                    }
                }

                // Dot on top
                VStack(spacing: 0) {
                    if !isFirst {
                        Spacer()
                            .frame(height: 0)
                    }
                    TimelineDot()
                    Spacer()
                }
            }
            .frame(width: 20)

            // Content Column
            VStack(alignment: .leading, spacing: AppSpacing.sm) {
                // Date label — only on the first row of each date bucket
                if showDate {
                    Text(activity.formattedDate)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                }

                // Trade Card
                WhaleTradeCard(activity: activity, onTapped: onTapped)
            }
            .padding(.bottom, AppSpacing.md)
        }
    }
}

// MARK: - Whale Trade Card
struct WhaleTradeCard: View {
    let activity: WhaleTradeGroupActivity
    var onTapped: (() -> Void)?

    var body: some View {
        Button {
            onTapped?()
        } label: {
            HStack(spacing: AppSpacing.md) {
                // Avatar — the one the same investor has in every other list of this tab.
                WhaleAvatarView(
                    name: activity.entityName,
                    avatarURL: activity.entityAvatarName.isEmpty ? nil : activity.entityAvatarName,
                    size: 48,
                    category: activity.category ?? .investors
                )
                .accessibilityHidden(true)

                // Info
                VStack(alignment: .leading, spacing: AppSpacing.xs) {
                    HStack {
                        // Name (with firm for person-fronted whales) and trade count
                        VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                            Text(activity.entityName)
                                .font(AppTypography.bodyEmphasis)
                                .foregroundColor(AppColors.textPrimary)

                            if let firm = activity.entityFirmName, !firm.isEmpty {
                                Text(firm)
                                    .font(AppTypography.caption)
                                    .foregroundColor(AppColors.textSecondary)
                                    .lineLimit(1)
                            }

                            Text(activity.formattedTradeCount)
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.textSecondary)
                        }

                        Spacer()

                        // Amount + Action badge
                        // For politicians, STOCK Act dollar midpoints are
                        // misleading — show only the action badge. Allocation
                        // arrows appear on the trade detail rows instead.
                        VStack(alignment: .trailing, spacing: AppSpacing.xxs) {
                            if activity.category != .politicians, !activity.isBalanced {
                                Text(activity.formattedAmount)
                                    .font(AppTypography.bodySmallEmphasis)
                                    .foregroundColor(activity.action.color)
                            }

                            Text(activity.isBalanced ? "BALANCED" : activity.action.rawValue)
                                .font(AppTypography.captionSmall).fontWeight(.bold)
                                .foregroundColor(activity.isBalanced
                                                 ? AppColors.textSecondary : activity.action.color)
                        }
                    }

                    // Summary (if available)
                    if let summary = activity.summary {
                        Text(summary)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textSecondary)
                            .lineLimit(2)
                    }
                }

                // Chevron
                Image(systemName: "chevron.right")
                    .font(AppTypography.iconSmall).fontWeight(.medium)
                    .foregroundColor(AppColors.textMuted)
            }
            .padding(AppSpacing.lg)
            .cardSurface(cornerRadius: AppCornerRadius.large)
        }
        .buttonStyle(.plain)
    }
}

// MARK: - Most Popular Whales Section
struct MostPopularWhalesSection: View {
    let heroWhales: [TrendingWhale]
    let whales: [TrendingWhale]
    var onFollowToggle: ((TrendingWhale) -> Void)?
    var onWhaleTapped: ((TrendingWhale) -> Void)?
    var onMoreTapped: (() -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Header with "See All" button
            HStack {
                Text("Most Popular")
                    .font(AppTypography.heading)
                    .foregroundColor(AppColors.textPrimary)

                Spacer()

                Button {
                    onMoreTapped?()
                } label: {
                    Text("See All")
                        .font(AppTypography.bodySmall)
                        .foregroundColor(AppColors.primaryBlue)
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, AppSpacing.lg)

            // Hero Carousel
            if !heroWhales.isEmpty {
                WhaleHeroCarousel(
                    whales: heroWhales,
                    onWhaleTapped: onWhaleTapped
                )
            }

            // List below hero
            VStack(spacing: AppSpacing.md) {
                ForEach(whales) { whale in
                    WhaleCard(
                        whale: whale,
                        onFollowToggle: { onFollowToggle?(whale) },
                        onTap: { onWhaleTapped?(whale) }
                    )
                }
            }
            .padding(.horizontal, AppSpacing.lg)
        }
    }
}

// MARK: - Whale Hero Carousel
struct WhaleHeroCarousel: View {
    let whales: [TrendingWhale]
    var onWhaleTapped: ((TrendingWhale) -> Void)?
    @State private var currentIndex: Int = 0

    var body: some View {
        VStack(spacing: AppSpacing.md) {
            TabView(selection: $currentIndex) {
                ForEach(Array(whales.enumerated()), id: \.element.id) { index, whale in
                    WhaleHeroCard(whale: whale) {
                        onWhaleTapped?(whale)
                    }
                    .tag(index)
                }
            }
            .tabViewStyle(.page(indexDisplayMode: .never))
            .frame(height: 200)

            // Page indicators
            HStack(spacing: AppSpacing.sm) {
                ForEach(0..<whales.count, id: \.self) { index in
                    Circle()
                        .fill(currentIndex == index ? AppColors.primaryBlue : AppColors.textMuted.opacity(0.4))
                        .frame(width: 7, height: 7)
                        .animation(.easeInOut(duration: 0.2), value: currentIndex)
                }
            }
        }
    }
}

// MARK: - Whale Hero Card
struct WhaleHeroCard: View {
    let whale: TrendingWhale
    var onTap: (() -> Void)?

    var body: some View {
        Button {
            onTap?()
        } label: {
            ZStack(alignment: .bottomLeading) {
                // Background gradient
                LinearGradient(
                    colors: [
                        AppColors.primaryBlue.opacity(0.6),
                        AppColors.cardBackground
                    ],
                    startPoint: .topTrailing,
                    endPoint: .bottomLeading
                )

                // Content
                HStack(spacing: AppSpacing.lg) {
                    // Left side - text info
                    VStack(alignment: .leading, spacing: AppSpacing.sm) {
                        Spacer()

                        Text(whale.name)
                            .font(AppTypography.titleCompact)
                            .foregroundColor(AppColors.textPrimary)

                        if !whale.title.isEmpty {
                            Text(whale.title)
                                .font(AppTypography.bodySmall)
                                .foregroundColor(AppColors.accentCyan)
                        }

                        if !whale.description.isEmpty {
                            Text(whale.description)
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.textSecondary)
                                .lineLimit(2)
                        }

                        HStack(spacing: AppSpacing.sm) {
                            Image(systemName: "person.2.fill")
                                .font(AppTypography.iconXS)
                                .foregroundColor(AppColors.textMuted)

                            Text(whale.formattedFollowers)
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.textMuted)

                            // Same chip as `WhaleCard`: the hero led the tab with a filer
                            // that had stopped reporting and said nothing about it.
                            if whale.hasActivityNotice {
                                TintedTagBadge(
                                    text: whale.activityChipLabel,
                                    color: whale.activityNoticeColor
                                )
                            }
                        }
                        .padding(.top, AppSpacing.xs)
                    }
                    .padding(AppSpacing.lg)

                    Spacer()

                    // Right side - avatar
                    VStack {
                        Spacer()
                        WhaleAvatarView(
                            name: whale.name,
                            avatarURL: whale.avatarName.isEmpty ? nil : whale.avatarName,
                            size: 80,
                            category: whale.category
                        )
                        .shadow(color: AppColors.shadowKey, radius: 8, x: 0, y: 4)
                        Spacer()
                    }
                    .padding(.trailing, AppSpacing.xl)
                }
            }
            .cornerRadius(AppCornerRadius.extraLarge)
            .padding(.horizontal, AppSpacing.lg)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

// MARK: - Whale Card
struct WhaleCard: View {
    let whale: TrendingWhale
    var onFollowToggle: (() -> Void)?
    var onTap: (() -> Void)?

    var body: some View {
        Button {
            onTap?()
        } label: {
            HStack(spacing: AppSpacing.md) {
                // Avatar
                WhaleAvatarView(
                    name: whale.name,
                    avatarURL: whale.avatarName.isEmpty ? nil : whale.avatarName,
                    size: 44,
                    category: whale.category
                )

                // Info — a person-fronted whale always shows their firm with
                // the name ("Ray Dalio / Bridgewater Associates").
                VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                    Text(whale.name)
                        .font(AppTypography.bodyEmphasis)
                        .foregroundColor(AppColors.textPrimary)

                    if let firm = whale.firmName, !firm.isEmpty {
                        Text(firm)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textSecondary)
                            .lineLimit(1)
                    }

                    // Follower count, plus an activity chip when the filer has stopped
                    // producing data. The roster previously carried NO date signal of any
                    // kind, so a fund that stopped filing in 2019 rendered identically to
                    // one that filed last week — and its "0 trades" read as a bug.
                    //
                    // `TintedTagBadge` rather than a bespoke pill: it is the generic
                    // capsule atom and already ships a muted variant. `textMuted` and
                    // `caution` are both TEXT-role tokens; a `*Graphic` one here would
                    // fail the launch contrast audit.
                    HStack(spacing: AppSpacing.xs) {
                        Text(whale.formattedFollowers)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textMuted)

                        if whale.hasActivityNotice {
                            TintedTagBadge(
                                // The short STATUS word, not the server's sentence. The
                                // sentence belongs on the profile, where there is room to
                                // read it; here it only ever truncated.
                                text: whale.activityChipLabel,
                                color: whale.activityNoticeColor
                            )
                        }
                    }
                }

                Spacer()

                // Follow Button — or a lock, when the plan doesn't allow tracking this
                // whale. The row itself stays fully browsable and tappable through to the
                // profile; only this control changes.
                //
                // A locked tap still calls `onFollowToggle`: `TrackingViewModel` owns the
                // decision and raises the paywall, so the three list layers between here
                // and the screen don't each need a second closure threaded through them.
                Button {
                    onFollowToggle?()
                } label: {
                    WhaleFollowPillLabel(whale: whale)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(
                    whale.isLocked
                        ? "Follow \(whale.name), locked"
                        : (whale.isFollowing ? "Following \(whale.name)" : "Follow \(whale.name)")
                )
                .accessibilityHint(whale.isLocked ? "Shows upgrade options" : "")
            }
            .padding(AppSpacing.lg)
            .cardSurface(cornerRadius: AppCornerRadius.large)
        }
        .buttonStyle(.plain)
    }
}

// MARK: - Follow Pill Label

/// The Follow / Following / 🔒 pill, shared by `WhaleCard` and `AllWhalesView` so the three
/// states cannot drift between the two lists that show them side by side.
///
/// Locked renders as a lock glyph + "Follow" on the muted surface rather than the saturated
/// primary fill: a locked control that still looks like the primary call to action invites
/// a tap that can only be refused.
struct WhaleFollowPillLabel: View {
    let whale: TrendingWhale

    var body: some View {
        HStack(spacing: AppSpacing.xs) {
            if whale.isLocked {
                // Text-role token — this glyph must clear 4.5:1 in both appearances.
                Image(systemName: "lock.fill")
                    .font(AppTypography.iconXS)
                    .fontWeight(.semibold)
                    .foregroundColor(AppColors.primaryBlue)
            }
            Text(whale.isFollowing ? "Following" : "Follow")
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(foreground)
        }
        .padding(.horizontal, AppSpacing.lg)
        .padding(.vertical, AppSpacing.sm)
        .background(background)
        .cornerRadius(AppCornerRadius.pill)
    }

    private var foreground: Color {
        if whale.isLocked { return AppColors.primaryBlue }
        return whale.isFollowing ? AppColors.textSecondary : AppColors.textOnAccent
    }

    private var background: Color {
        if whale.isLocked || whale.isFollowing { return AppColors.cardBackgroundLight }
        return AppColors.primaryFill
    }
}

// MARK: - Add Asset Sheet
struct AddAssetSheet: View {
    @State private var searchText = ""
    @State private var searchResults: [StockSearchResult] = []
    /// On from the first letter until its search has finished, so "No results" is only ever said
    /// by a finished one.
    @State private var isSearching = false
    @State private var searchFailure: String?
    @State private var isAdding = false
    @State private var addError: String?
    @State private var searchTask: Task<Void, Never>?

    var onAssetAdded: ((String) -> Void)?
    var onDismiss: (() -> Void)?

    private let stockRepository = StockRepository.shared

    var body: some View {
        NavigationView {
            ZStack {
                AppColors.background
                    .ignoresSafeArea()

                VStack(spacing: AppSpacing.lg) {
                    SearchBar(
                        text: $searchText,
                        placeholder: "Search ticker symbol..."
                    )
                    .padding(.horizontal, AppSpacing.lg)

                    if isAdding {
                        VStack(spacing: AppSpacing.md) {
                            ProgressView()
                            Text("Adding to watchlist...")
                                .font(AppTypography.bodySmall)
                                .foregroundColor(AppColors.textSecondary)
                        }
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                    } else if searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        // Nothing typed → the trending chips. A chip ADDS the ticker, through
                        // the same `addAsset` a result row uses, but is not recorded as a
                        // search pick (the list would feed itself).
                        ScrollView {
                            SearchTrendingChipsSection(
                                sections: SearchTrendingStore.shared.sections(for: .all),
                                onItemTapped: { item in addAsset(item.stockSearchResult) }
                            )
                        }
                        .scrollDismissesKeyboard(.interactively)
                        // Beats the trailing Spacer for the free height (it split it in half).
                        .layoutPriority(1)
                    } else if isSearching && searchResults.isEmpty {
                        ProgressView()
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                    } else if let searchFailure {
                        InlineRetryNotice(
                            message: searchFailure,
                            onRetry: { debounceSearch(searchText) }
                        )
                        .padding(.horizontal, AppSpacing.lg)
                    } else if searchResults.isEmpty {
                        VStack(spacing: AppSpacing.md) {
                            Image(systemName: "magnifyingglass")
                                .font(AppTypography.iconLarge)
                                .foregroundColor(AppColors.textMuted)

                            Text("No results found for \"\(searchText)\"")
                                .font(AppTypography.body)
                                .foregroundColor(AppColors.textSecondary)
                        }
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                    } else {
                        ScrollView {
                            LazyVStack(spacing: AppSpacing.sm) {
                                ForEach(searchResults) { result in
                                    Button {
                                        // A real search pick. Recorded HERE, never inside
                                        // `addAsset` — the chips call that too.
                                        SearchTrendingStore.shared.recordPick(
                                            symbol: result.ticker, type: result.type
                                        )
                                        addAsset(result)
                                    } label: {
                                        HStack(spacing: AppSpacing.md) {
                                            VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                                                Text(result.ticker)
                                                    .font(AppTypography.bodyEmphasis)
                                                    .foregroundColor(AppColors.textPrimary)

                                                Text(result.companyName)
                                                    .font(AppTypography.caption)
                                                    .foregroundColor(AppColors.textSecondary)
                                                    .lineLimit(1)
                                            }

                                            Spacer()

                                            if let exchange = result.exchange {
                                                Text(exchange)
                                                    .font(AppTypography.captionSmall)
                                                    .foregroundColor(AppColors.textMuted)
                                                    .padding(.horizontal, AppSpacing.sm)
                                                    .padding(.vertical, AppSpacing.xxs)
                                                    .background(AppColors.cardBackgroundLight)
                                                    .cornerRadius(AppCornerRadius.small)
                                            }

                                            Image(systemName: "plus.circle.fill")
                                                .font(AppTypography.iconLarge)
                                                .foregroundColor(AppColors.primaryBlue)
                                        }
                                        .padding(AppSpacing.md)
                                        .cardSurface(cornerRadius: AppCornerRadius.medium)
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                            .padding(.horizontal, AppSpacing.lg)
                        }
                    }

                    if let error = addError {
                        Text(error)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.bearish)
                            .padding(.horizontal, AppSpacing.lg)
                    }

                    Spacer()
                }
                .padding(.top, AppSpacing.lg)
            }
            .navigationTitle("Add Asset")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") {
                        onDismiss?()
                    }
                }
            }
        }
        .presentationDetents([.medium, .large])
        .onChange(of: searchText) { _, newValue in
            debounceSearch(newValue)
        }
        .task { await SearchTrendingStore.shared.prefetch() }
    }

    private func debounceSearch(_ query: String) {
        searchTask?.cancel()
        addError = nil
        searchFailure = nil

        guard !query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            searchResults = []
            isSearching = false
            return
        }
        isSearching = true

        searchTask = Task { @MainActor in
            try? await Task.sleep(nanoseconds: 300_000_000) // 300ms debounce
            guard !Task.isCancelled else { return }

            do {
                let found = try await stockRepository.searchStocks(query: query, limit: 10)
                // Overtaken by the next letter: its search owns the sheet now.
                guard !Task.isCancelled else { return }
                searchResults = found
                print("[AddAsset] ✅ Search returned \(searchResults.count) results for '\(query)'")
            } catch {
                guard !Task.isCancelled else { return }
                print("[AddAsset] ❌ Search failed: \(error)")
                searchResults = []
                searchFailure = AppError.from(error).message
            }
            isSearching = false
        }
    }

    private func addAsset(_ result: StockSearchResult) {
        isAdding = true
        addError = nil
        // The spelling the PORTFOLIO must carry — the pair for a coin. The other add
        // flow (`TrackingViewModel.addTickerFromSearch`) was fixed; this copy still sent
        // the bare `BTC`, which `PUT /tickers` resolved raw-first to the BTC ETF and
        // then deleted the just-mirrored `BTCUSD` row.
        let symbol = CryptoSymbol.storedSymbol(for: result)

        Task { @MainActor in
            do {
                try await APIClient.shared.request(
                    endpoint: .addToWatchlist(stockId: result.ticker, assetType: result.type)
                )
                print("[AddAsset] ✅ Added \(result.ticker) to watchlist")
                // For Home and Updates (this sheet's owner reloads Tracking via onAssetAdded).
                PortfolioStore.announceWatchlistChange(
                    ticker: symbol, assetType: result.type ?? "stock",
                    added: true, source: .tracking
                )
                // Watchlist add succeeded — also push the ticker into the
                // active portfolio so the user sees it immediately. A failure
                // here IS user-visible (the ticker is on the watchlist but not
                // in the portfolio they were looking at), so it is reported
                // rather than swallowed by a bare `try?`.
                do {
                    try await PortfolioStore.shared.addTicker(symbol)
                } catch {
                    AppActions.shared.reportMutationFailure(
                        error, action: "add \(symbol) to this portfolio"
                    )
                }
                onAssetAdded?(symbol)
                onDismiss?()
            } catch {
                // Most common failure: the ticker is already on the master
                // watchlist. Either way, push it into the active portfolio —
                // the user clearly wants it here. The store call is idempotent.
                do {
                    try await PortfolioStore.shared.addTicker(symbol)
                } catch {
                    AppActions.shared.reportMutationFailure(
                        error, action: "add \(symbol) to this portfolio"
                    )
                }
                // Don't assert "already in your watchlist" for every failure — that copy
                // actively misleads when the real cause was auth or connectivity. Use the
                // mapped message, and keep the reassuring line only for a genuine conflict.
                let mapped = AppError.from(error)
                if case .apiError(let code, _) = mapped, code == "ALREADY_EXISTS" {
                    addError = "\(result.ticker) is already in your watchlist."
                } else {
                    addError = "Couldn't add \(result.ticker). \(mapped.message)"
                }
                isAdding = false
            }
        }
    }
}

// MARK: - Portfolio Insights Config Sheet
//
// One-screen editor for the active portfolio's per-portfolio holdings.
// Lists every ticker in that portfolio with an editable shares-or-dollars
// input; values are scoped to this portfolio only (the same ticker in a
// different portfolio carries its own values). Saving fires a single bulk
// PUT to /api/v1/portfolios/{id}/holdings.
//
// Inlined here (rather than in Views/Sheets/) so it ships in the same file
// Xcode already knows about — avoids the FS-sync gotcha that bit AddHoldingSheet.

private enum HoldingInputMode: String, CaseIterable {
    case shares = "Shares"
    case dollars = "Dollars"
}

/// Locale-aware read/write for the two `.decimalPad` fields in the config sheet.
///
/// `Double(String)` accepts only "." as the decimal separator. The fields are
/// `.decimalPad`, which renders the LOCALE's separator — so on a German/French/
/// Spanish/Brazilian device the user types "12,5", the bare parse returned nil,
/// `(parsed ?? 0) > 0` was false, and the row went out as `{shares: null,
/// market_value: null}`: the documented CLEAR. `PUT /portfolios/{id}/holdings`
/// answered 200, the sheet dismissed with no error, and the 10 shares the user
/// was EDITING were gone. `PriceAlertsViewModel.parsedThreshold` fixed the same
/// defect for the alert threshold; this is its twin for holdings, and it has to
/// cover BOTH directions:
///
///   * PARSE strips the locale's grouping separator and normalises its decimal
///     separator to "." (byte-identical to the old behaviour in en_US).
///   * RENDER goes through the same separator. `String(12.5)` is always "12.5",
///     and on de_DE "." is the GROUPING separator — so a prefilled "12.5" the
///     user never touched would be re-parsed as 125, a 10x corruption the
///     un-fixed code did not have. Fix parsing without rendering and Save is
///     worse than before.
///
/// Only a whitespace-trimmed EMPTY field (or "0") means clear. A non-empty field
/// that does not parse to a finite positive number is `.invalid`, which blocks
/// Save — it must never turn into a clear.
private enum HoldingsNumberField {
    static var decimalSeparator: String { Locale.current.decimalSeparator ?? "." }
    static var groupingSeparator: String { Locale.current.groupingSeparator ?? "," }

    enum Parsed: Equatable {
        /// Nothing entered → the server clears the holding (documented behaviour).
        case empty
        /// A finite, positive amount.
        case value(Double)
        /// Non-empty but unparseable, negative, NaN or infinite → block Save.
        case invalid

        var valueOrNil: Double? {
            if case .value(let v) = self { return v }
            return nil
        }
    }

    static func parse(_ raw: String) -> Parsed {
        var cleaned = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if cleaned.isEmpty { return .empty }
        // People type what the field means — a leading "$" in the Dollars field.
        cleaned = cleaned.replacingOccurrences(of: "$", with: "")
        cleaned = cleaned.replacingOccurrences(of: groupingSeparator, with: "")
        if decimalSeparator != "." {
            cleaned = cleaned.replacingOccurrences(of: decimalSeparator, with: ".")
        }
        cleaned = cleaned.trimmingCharacters(in: .whitespacesAndNewlines)
        if cleaned.isEmpty { return .empty }
        guard let value = Double(cleaned), value.isFinite else { return .invalid }
        // "0" has always meant "no holding" here, like an empty field.
        if value == 0 { return .empty }
        return value > 0 ? .value(value) : .invalid
    }

    /// A number rendered by `String(Double)` / `String(Int)` ("12.5", "1e-05"),
    /// re-spelled with the locale's decimal separator so it round-trips through
    /// `parse` unchanged.
    static func localize(_ rendered: String) -> String {
        decimalSeparator == "."
            ? rendered
            : rendered.replacingOccurrences(of: ".", with: decimalSeparator)
    }

    /// Shown under a field that does not parse.
    static var invalidHint: String {
        "Enter a number like 12\(decimalSeparator)5, or leave it empty."
    }
}

private struct PortfolioConfigRow: Identifiable {
    let id: String      // ticker — stable, unique per row (rows only ever come from ONE portfolio)
    let ticker: String
    let companyName: String
    var inputMode: HoldingInputMode
    var sharesInput: String
    var dollarsInput: String
    /// Whether the row had shares or an amount when the sheet opened (orders the first fill).
    let hasInitialValue: Bool
    /// The dollar amount as the user typed it, when the row opened on one.
    private var storedAmount: Double? = nil
    /// What the Dollars field held when the sheet opened: that amount's value today when the
    /// server knows it, else the amount as typed.
    private var prefilledDollars = ""
    /// The server moves this row's amount with the price.
    private(set) var followsPrice = false
    /// The field `setInputMode` last filled by converting, and the text it put there.
    private var converted: (mode: HoldingInputMode, text: String)? = nil

    /// `valueToday`: what the stored dollar amount is worth now (`amountToday(for:in:)`).
    init(item: PortfolioItem, companyName: String, valueToday: Double? = nil) {
        self.id = item.ticker
        self.ticker = item.ticker
        self.companyName = companyName
        self.hasInitialValue = item.isHolding
        if let s = item.shares, s > 0 {
            self.inputMode = .shares
            self.sharesInput = Self.formatNumber(s)
            self.dollarsInput = ""
        } else if let v = item.marketValue, v > 0 {
            let shown: String = valueToday.map { Self.formatRounded($0, places: 2) } ?? Self.formatNumber(v)
            self.inputMode = .dollars
            self.sharesInput = ""
            self.dollarsInput = shown
            self.storedAmount = v
            self.prefilledDollars = shown
            self.followsPrice = valueToday != nil
        } else {
            self.inputMode = .shares
            self.sharesInput = ""
            self.dollarsInput = ""
        }
    }

    /// The stored amount while its field is exactly as the sheet filled it in.
    private var untouchedAmount: Double? {
        guard inputMode == .dollars, dollarsInput == prefilledDollars else { return nil }
        return storedAmount
    }

    /// The amount the user typed, while the field shows what it has become instead.
    var enteredAmountBehindTodaysValue: Double? {
        guard let amount = untouchedAmount, Self.formatNumber(amount) != prefilledDollars else { return nil }
        return amount
    }

    /// Render a number without a trailing ".0" so a clean integer round-trips
    /// as "100" instead of "100.0" in the text field.
    private static func formatNumber(_ value: Double) -> String {
        // `Int(Double)` TRAPS — it is not a failable conversion. It crashes on NaN, on
        // ±Infinity, and on anything outside Int64's range, and none of those are
        // hypothetical here: the Shares field is a `.decimalPad` with no magnitude limit,
        // so typing twenty digits (1e20) and switching to the Dollars segment ran
        // `String(Int(1e20))` and killed the app from inside the config sheet.
        //
        // 2^53 is the bound rather than Int64.max because past it a Double cannot even
        // represent consecutive integers, so `String(value)` is the more honest rendering
        // as well as the safe one.
        guard value.isFinite else { return "" }
        if value.truncatingRemainder(dividingBy: 1) == 0,
           value.magnitude < 9_007_199_254_740_992 {   // 2^53
            return String(Int(value))
        }
        // Through the LOCALE's decimal separator — see `HoldingsNumberField`. A
        // "12.5" prefill on a comma-decimal device would otherwise be read back
        // as 125 by the locale-aware parser (there "." is the grouping separator).
        return HoldingsNumberField.localize(String(value))
    }

    /// Round to a fixed decimal precision before formatting, so a shares→
    /// dollars→shares round-trip lands cleanly on the original integer
    /// instead of accumulating floating-point dust like 9.99999999.
    private static func formatRounded(_ value: Double, places: Int) -> String {
        let multiplier = pow(10.0, Double(places))
        let rounded = (value * multiplier).rounded() / multiplier
        return formatNumber(rounded)
    }

    /// Switch input mode and convert the entered value across, using the
    /// live ticker price. We only convert when the price is usable and the
    /// source field actually parses to a positive number; otherwise the
    /// destination field is left untouched and the user just sees a mode
    /// flip — never a silent zeroing. Switching back with nothing typed converts
    /// nothing: the other field still holds what it was converted from, and a second
    /// rounding would move it by cents, which reads as an amount typed just now.
    mutating func setInputMode(_ newMode: HoldingInputMode, price: Double?) {
        guard newMode != inputMode else { return }
        let source: String = inputMode == .shares ? sharesInput : dollarsInput
        let isUntouchedConversion: Bool = converted?.mode == inputMode && converted?.text == source
        if !isUntouchedConversion, let price, price > 0, price.isFinite {
            switch newMode {
            case .dollars:
                if case .value(let shares) = HoldingsNumberField.parse(sharesInput) {
                    dollarsInput = Self.formatRounded(shares * price, places: 2)
                    converted = (mode: .dollars, text: dollarsInput)
                }
            case .shares:
                if case .value(let dollars) = HoldingsNumberField.parse(dollarsInput) {
                    sharesInput = Self.formatRounded(dollars / price, places: 4)
                    converted = (mode: .shares, text: sharesInput)
                }
            }
        }
        inputMode = newMode
    }

    /// What the ACTIVE field currently says, read through the locale.
    var parsedActiveInput: HoldingsNumberField.Parsed {
        HoldingsNumberField.parse(inputMode == .shares ? sharesInput : dollarsInput)
    }

    /// False when the active field is non-empty but not a positive number. The
    /// sheet blocks Save on it — an unparseable field must never become a clear.
    var isValid: Bool { parsedActiveInput != .invalid }

    /// The dollar value the active field stands for right now, or nil when it is empty,
    /// unparseable, or shares with no usable price. Preview only — the score is the server's.
    func enteredValue(price: Double?) -> Double? {
        guard let value = parsedActiveInput.valueOrNil, value > 0, value.isFinite else { return nil }
        switch inputMode {
        case .dollars:
            return value
        case .shares:
            guard let price, price > 0, price.isFinite else { return nil }
            let dollars = value * price
            return dollars.isFinite ? dollars : nil
        }
    }

    /// Nothing typed in the active field.
    var isEmptyInput: Bool { parsedActiveInput.valueOrNil == nil && isValid }

    /// Build the wire payload for this row. A row with an EMPTY input becomes a
    /// clear (both fields nil) on the server. Only call when `isValid`.
    func toUpdateItem() -> HoldingUpdateItem {
        let value = parsedActiveInput.valueOrNil
        switch inputMode {
        case .shares:
            return HoldingUpdateItem(ticker: ticker, shares: value, marketValue: nil)
        case .dollars:
            // Untouched: the amount goes back as it was typed, never as today's value, so the
            // holding keeps following the price from the day it was entered.
            if let amount = untouchedAmount {
                return HoldingUpdateItem(ticker: ticker, shares: nil, marketValue: amount)
            }
            return HoldingUpdateItem(ticker: ticker, shares: nil, marketValue: value,
                                     enteredNow: value == nil ? nil : true)
        }
    }
}

struct PortfolioConfigSheet: View {
    @ObservedObject var viewModel: TrackingViewModel
    @Environment(\.dismiss) private var dismiss

    @State private var rows: [PortfolioConfigRow] = []
    @State private var isSubmitting: Bool = false
    @State private var saveError: String?
    /// The portfolio this sheet edits, captured when it OPENS. Rows are read from it and Save
    /// writes to it — never to "whatever is active at Save time". The active portfolio can
    /// move while the sheet is up (a refresh adopting a switch made on another device), and
    /// the old code then kept portfolio A's typed values (rows are keyed by ticker) and saved
    /// them into portfolio B. `nil` until `onAppear`.
    @State private var lockedPortfolioId: String?
    /// True once the locked portfolio has been read at least once (so "gone" is not
    /// confused with "not loaded yet").
    @State private var didLoadLockedPortfolio = false

    /// The locked portfolio as the store holds it now, or nil when it is gone.
    private var lockedPortfolio: Portfolio? {
        guard let lockedPortfolioId else { return nil }
        return viewModel.portfolioStore.portfolios.first { $0.id == lockedPortfolioId }
    }

    /// The locked portfolio was there and is not any more (deleted on another device).
    private var lockedPortfolioIsGone: Bool {
        didLoadLockedPortfolio && lockedPortfolioId != nil && lockedPortfolio == nil
    }

    var body: some View {
        NavigationView {
            ZStack {
                AppColors.background
                    .ignoresSafeArea()

                if lockedPortfolioIsGone {
                    goneState
                } else if rows.isEmpty {
                    emptyState
                } else {
                    ScrollView {
                        VStack(alignment: .leading, spacing: AppSpacing.md) {
                            Text(introText)
                                .font(AppTypography.caption)
                                .foregroundColor(AppColors.textSecondary)
                                .padding(.horizontal, AppSpacing.lg)

                            VStack(spacing: AppSpacing.sm) {
                                // first-wins — `.uppercased()` can collapse two rows onto one key.
                                let priceByTicker = Dictionary(
                                    viewModel.trackedAssets.map { ($0.ticker.uppercased(), $0.price) },
                                    uniquingKeysWith: { first, _ in first })
                                let enteredTotal = rows.reduce(0.0) { sum, row in
                                    sum + (row.enteredValue(price: priceByTicker[row.ticker.uppercased()]) ?? 0)
                                }
                                let unpriced = viewModel.unpricedTickers(forPortfolio: lockedPortfolioId)
                                ForEach($rows) { $row in
                                    PortfolioConfigRowView(
                                        row: $row,
                                        price: priceByTicker[$row.wrappedValue.ticker.uppercased()],
                                        enteredTotal: enteredTotal,
                                        serverCouldNotPrice: unpriced.contains($row.wrappedValue.ticker.uppercased())
                                    )
                                }
                            }
                            .padding(.horizontal, AppSpacing.lg)
                        }
                        .padding(.vertical, AppSpacing.lg)
                    }
                }

                if let error = saveError {
                    VStack {
                        Spacer()
                        Text(error)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textOnFill)
                            .padding(AppSpacing.md)
                            .background(AppColors.lossFill)
                            .cornerRadius(AppCornerRadius.medium)
                            .padding(.bottom, AppSpacing.xl)
                    }
                }
            }
            // The NAME of the portfolio being edited, so a user with several never has to guess
            // which one Save writes to.
            .navigationTitle(lockedPortfolio.map { "Holdings · \($0.name)" } ?? "Edit holdings")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") {
                        dismiss()
                    }
                    .disabled(isSubmitting)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(isSubmitting ? "Saving…" : "Save") {
                        save()
                    }
                    .fontWeight(.semibold)
                    // A row whose field does not parse must not be saveable: the
                    // payload it would produce is a CLEAR of the holding it is editing.
                    .disabled(isSubmitting || !allRowsValid || lockedPortfolioId == nil || lockedPortfolioIsGone)
                }
            }
        }
        .onAppear {
            // Lock once. `onAppear` can fire again (e.g. after a nested presentation); the
            // portfolio the sheet was opened for never changes under it.
            if lockedPortfolioId == nil {
                lockedPortfolioId = viewModel.portfolioStore.activePortfolioId
            }
            syncRows()
        }
        // Re-sync when the LOCKED portfolio's membership changes (a ticker added or removed
        // while the sheet was open, or the list finished loading). A change of the ACTIVE
        // portfolio does not retarget the sheet: it keeps editing the one it was opened for.
        .onChange(of: lockedPortfolio?.items.map(\.ticker) ?? []) { _, _ in
            syncRows()
        }
    }

    private var introText: String {
        let base = "Enter shares or dollar amount for each ticker in this portfolio. Leave empty to skip — it stays in the portfolio but won't count toward the score."
        // Only when the server says so: an older one keeps an amount exactly as typed.
        guard rows.contains(where: \.followsPrice) else { return base }
        return base + " Dollar amounts move with the market price."
    }

    /// The portfolio the sheet was opened for was deleted (on another device). Nothing here
    /// can be saved; say so instead of showing an empty list.
    private var goneState: some View {
        VStack(spacing: AppSpacing.md) {
            Image(systemName: "folder.badge.minus")
                .font(AppTypography.iconHero)
                .foregroundColor(AppColors.textMuted)
                .accessibilityHidden(true)

            Text("This portfolio is no longer available. Close this sheet and pick a portfolio again.")
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.center)
                .padding(.horizontal, AppSpacing.xl)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var emptyState: some View {
        VStack(spacing: AppSpacing.md) {
            Image(systemName: "list.bullet.rectangle")
                .font(AppTypography.iconHero)
                .foregroundColor(AppColors.textMuted)

            Text("Add tickers to this portfolio first")
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.center)
                .padding(.horizontal, AppSpacing.xl)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    /// Reconcile `rows` with the LOCKED portfolio's items (see `lockedPortfolioId`). Reads
    /// `PortfolioStore.portfolios` directly (it loads with the portfolio response) instead of
    /// `viewModel.filteredAssets` — the latter is async and previously caused the sheet to
    /// render blank when it opened before the trackedAssets fetch resolved. Joins with
    /// trackedAssets only for the company-name display label.
    ///
    /// Typed values survive a membership change of the SAME portfolio (rows are reused by
    /// ticker); they can never carry into another portfolio, because the rows only ever
    /// come from the locked one.
    private func syncRows() {
        guard let locked = lockedPortfolio else {
            rows = []
            return
        }
        didLoadLockedPortfolio = true
        // first-wins on both — see the note above; a duplicate key traps the sheet open.
        let companyByTicker = Dictionary(
            viewModel.trackedAssets.map { ($0.ticker.uppercased(), $0.companyName) },
            uniquingKeysWith: { first, _ in first })
        let existingByTicker = Dictionary(
            rows.map { ($0.ticker, $0) }, uniquingKeysWith: { first, _ in first })
        let fresh = locked.items.map { item in
            existingByTicker[item.ticker] ?? PortfolioConfigRow(
                item: item,
                companyName: companyByTicker[item.ticker.uppercased()] ?? item.ticker,
                valueToday: viewModel.amountToday(for: item, in: lockedPortfolioId)
            )
        }
        if rows.isEmpty {
            // First fill: the tickers that do not count yet come FIRST — nothing entered, or
            // shares the server could not price — so the rows that need input are the ones
            // in view. Stable within each group.
            let unpriced = viewModel.unpricedTickers(forPortfolio: lockedPortfolioId)
            let needsInput: (PortfolioConfigRow) -> Bool = {
                !$0.hasInitialValue || unpriced.contains($0.ticker.uppercased())
            }
            rows = fresh.filter(needsInput) + fresh.filter { !needsInput($0) }
        } else {
            // Later syncs keep the order the user is looking at; new tickers go last.
            let order = Dictionary(rows.enumerated().map { ($1.ticker, $0) },
                                   uniquingKeysWith: { first, _ in first })
            rows = fresh.sorted { (order[$0.ticker] ?? Int.max) < (order[$1.ticker] ?? Int.max) }
        }
    }

    private var allRowsValid: Bool { rows.allSatisfy(\.isValid) }

    private func save() {
        // Belt and braces with the disabled button: never ship a payload built from an
        // unparseable field, because the wire shape for "could not read it" and "clear
        // this holding" is the same `{shares: null, market_value: null}`.
        guard allRowsValid else {
            saveError = HoldingsNumberField.invalidHint
            return
        }
        guard let portfolioId = lockedPortfolioId, !lockedPortfolioIsGone else {
            saveError = "This portfolio is no longer available."
            return
        }
        isSubmitting = true
        saveError = nil
        let items = rows.map { $0.toUpdateItem() }
        Task { @MainActor in
            do {
                try await viewModel.savePortfolioHoldings(items, in: portfolioId)
                isSubmitting = false
                dismiss()
            } catch {
                // Typed, never a raw backend string, and never "pull down" — in a sheet that
                // gesture closes it and throws away what was typed. The global reporter logs
                // it, records it, and runs the session logic for an auth failure.
                saveError = "Couldn't save your holdings. \(AppError.from(error).message)"
                AppActions.shared.reportMutationFailure(error, action: "save your holdings")
                isSubmitting = false
            }
        }
    }
}

private struct PortfolioConfigRowView: View {
    @Binding var row: PortfolioConfigRow
    let price: Double?
    /// Sum of every row's `enteredValue` — the denominator of this row's "% of entered".
    var enteredTotal: Double = 0
    /// The last server answer for THIS portfolio said this ticker's shares had no price.
    var serverCouldNotPrice: Bool = false
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            // At accessibility text sizes the fixed-width picker beside the name truncated
            // both: stack them instead.
            let layout = dynamicTypeSize.isAccessibilitySize
                ? AnyLayout(VStackLayout(alignment: .leading, spacing: AppSpacing.sm))
                : AnyLayout(HStackLayout(spacing: AppSpacing.sm))
            layout {
                VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                    HStack(spacing: AppSpacing.xs) {
                        Text(row.ticker)
                            .font(AppTypography.bodyEmphasis)
                            .foregroundColor(AppColors.textPrimary)
                        statusBadge
                    }

                    Text(row.companyName)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textSecondary)
                        .lineLimit(1)
                }

                if !dynamicTypeSize.isAccessibilitySize { Spacer() }

                Picker("Input mode for \(row.ticker)", selection: inputModeBinding) {
                    ForEach(HoldingInputMode.allCases, id: \.self) { mode in
                        Text(mode.rawValue).tag(mode)
                    }
                }
                .pickerStyle(.segmented)
                .frame(maxWidth: dynamicTypeSize.isAccessibilitySize ? .infinity : 160)
            }

            if row.inputMode == .shares {
                TextField("Shares (e.g. 25)", text: $row.sharesInput)
                    .keyboardType(.decimalPad)
                    .textFieldStyle(.roundedBorder)
            } else {
                TextField("Dollars (e.g. 12500)", text: $row.dollarsInput)
                    .keyboardType(.decimalPad)
                    .textFieldStyle(.roundedBorder)
            }

            if !row.isValid {
                Text(HoldingsNumberField.invalidHint)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.loss)
            } else if let preview = previewText {
                Text(preview)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
            }
        }
        .padding(AppSpacing.md)
        .cardSurface(cornerRadius: AppCornerRadius.medium)
    }

    /// "Not counted" for an empty row; "No price" for a shares row the server could not
    /// price (an index or a commodity entered as shares) — the fix is a dollar amount.
    /// Opaque chip on the card (never a text token on a tint of itself); the hue is the ink.
    @ViewBuilder
    private var statusBadge: some View {
        if row.isEmptyInput {
            badge("Not counted", ink: AppColors.textSecondary)
        } else if serverCouldNotPrice && row.inputMode == .shares {
            badge("No price", ink: AppColors.caution)
        }
    }

    private func badge(_ text: String, ink: Color) -> some View {
        Text(text)
            .font(AppTypography.caption)
            .foregroundColor(ink)
            .padding(.horizontal, AppSpacing.xs)
            .padding(.vertical, AppSpacing.xxs)
            .background(Capsule().fill(AppColors.cardBackgroundLight))
            .accessibilityLabel(text == "No price"
                ? "No price for these shares. Enter a dollar amount instead."
                : "Not counted in the score yet.")
    }

    /// "≈ $12K · 31% of the total" — a live preview from the device's price; the score itself is
    /// computed by the server. Shares with no usable price say so. An amount the market has
    /// moved says what was typed: "Today's value · you entered $1,000 · 31% of the total".
    private var previewText: String? {
        if row.inputMode == .shares, row.parsedActiveInput.valueOrNil != nil,
           !(price.map { $0 > 0 && $0.isFinite } ?? false) || serverCouldNotPrice {
            return "No live price for \(row.ticker) — enter a dollar amount to count it."
        }
        guard let value = row.enteredValue(price: price) else { return nil }
        let lead: String
        if let entered = row.enteredAmountBehindTodaysValue {
            let typed: String = entered.formatted(.currency(code: "USD").precision(.fractionLength(0...2)))
            lead = "Today's value · you entered \(typed)"
        } else {
            lead = "≈ \(TrackingViewModel.formatDollars(value))"
        }
        guard enteredTotal > 0 else { return lead }
        let share = value / enteredTotal
        let pct: String
        if share >= 0.995 && share < 1 - 1e-9 { pct = ">99%" }
        else if share > 0 && share < 0.005 { pct = "<1%" }
        else { pct = "\(Int((share * 100).rounded()))%" }
        return "\(lead) · \(pct) of the total"
    }

    /// Routes the picker through `setInputMode` so the destination field
    /// gets the converted value at the moment the user toggles.
    private var inputModeBinding: Binding<HoldingInputMode> {
        Binding(
            get: { row.inputMode },
            set: { row.setInputMode($0, price: price) }
        )
    }
}

// MARK: - Preview
#Preview {
    TrackingContentView()
}
