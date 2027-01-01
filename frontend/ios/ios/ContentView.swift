//
//  ContentView.swift
//  ios
//
//  Created by Hai Phan on 12/30/25.
//

import SwiftUI

struct ContentView: View {
    // Needed to observe a notification tap (`pendingPushNotification`) and present its detail.
    @Environment(AppState.self) private var appState
    @State private var selectedTab: HomeTab = ContentView.initialTab
    @State private var researchTickerSymbol: String? = nil
    /// Bumped (never reset) on EVERY "AI Deep Research" handoff. The Research tab observes it
    /// together with the ticker, so a handoff of the ticker it already holds still lands on the
    /// Research segment with that ticker shown — observing the ticker alone fired only on a change.
    @State private var researchHandoffSeq = 0
    /// Bumped (never reset) on every Market widget tap (`caydex://updates/market`). The Updates
    /// tab observes it and selects its Market chip — a repeat tap while it is already there is
    /// still a change, so the feed scrolls back to the Market Insight card.
    @State private var updatesMarketFocusSeq = 0
    /// Set on every card-backed Holdings widget tap (`caydex://updates/<SYMBOL>`, 2026-11-12). The
    /// Updates tab observes it and selects that ticker's chip, or hands it back through
    /// `onTickerFocusMissed` when the ticker is not one of the user's chips.
    @State private var updatesTickerFocus: UpdatesTickerFocus?

    /// The ONE general-purpose Cay AI conversation, owned here so it survives tab switches and
    /// the chat resumes wherever it is reopened from.
    ///
    /// It used to live in `LearnContentView`, which made "resume" a Wiser-only property: the
    /// header bar's chat door is in `GlobalHeaderView` now, embedded by four tab headers, and a
    /// per-header view model would have meant four unrelated threads. Contextual chats keep
    /// their own view models on purpose — the reading screens' "Ask the Agent" and the
    /// asset detail bars each seed a grounded conversation that must not clobber this one.
    @StateObject private var chatViewModel = ChatViewModel()

    /// A TAPPED PUSH whose detail screen is up.
    ///
    /// Owned by the SHELL, not a tab: the detail opens over whatever tab is showing (Home on a
    /// cold launch), and Done returns the user to exactly where they were. It used to be split
    /// between this view (pick the tab) and `HomeDashboardView` (present the ticker), a two-owner
    /// arrangement whose handlers had to partition the routes so neither cleared the value
    /// before the other read it. One owner has no such race.
    @State private var pushDetail: PushedNotification?
    /// The destination chosen on that detail, PARKED until the sheet has finished closing — a
    /// cover cannot present while its sheet is still up, so assigning the cover straight from
    /// the row tap races the dismissal and the tap does nothing (`AlertsTabContent`, same idiom).
    @State private var pendingPushDestination: AlertDestination?
    /// …then opened in `AlertDestinationCover`, whose own `NavigationStack` gives the ticker
    /// screen a working search and all seven of its sheets.
    @State private var openedPushDestination: AlertDestination?

    /// The two first-run gates `RootView` draws as OVERLAYS (same keys). A cover presents above
    /// every overlay, so a widget tap opened before they are done would put a ticker screen on
    /// top of the legal disclaimer, or skip onboarding. The parked link waits for both.
    @AppStorage("has_acknowledged_disclaimers") private var hasAcknowledgedDisclaimers = false
    @AppStorage("has_completed_onboarding") private var hasCompletedOnboarding = false

    /// When a parked widget tap may open. See `DeepLinkRouter.canPresent` for the auth half.
    private var isReadyForDeepLink: Bool {
        DeepLinkRouter.canPresent(status: appState.auth.status)
            && hasAcknowledgedDisclaimers && hasCompletedOnboarding
    }

    var body: some View {
        ZStack {
            AppColors.background
                .ignoresSafeArea()

            // Keep all tab views alive to avoid re-creating ViewModels on every tab switch.
            // Only the selected tab is visible; the others are hidden but retained in memory
            // so their @StateObject instances persist and don't re-trigger data loading.
            //
            // New Caydex Home dashboard — backend-connected via the live
            // `HomeRepository` (the ViewModel's default; `MockHomeRepository` is
            // previews-only). All four sections fetch `GET /home/dashboard`.
            // (The legacy `HomeViewWithBinding` that used to sit below has been deleted —
            // see the header of Views/Screens/HomeView.swift for why.)
            homeDashboard
            .opacity(selectedTab == .home ? 1 : 0)
            .allowsHitTesting(selectedTab == .home)
            .environment(\.isActiveTab, selectedTab == .home)

            UpdatesView(
                selectedTab: $selectedTab,
                marketFocusSeq: updatesMarketFocusSeq,
                tickerFocus: updatesTickerFocus,
                onTickerFocusMissed: { missed in
                    fallBackFromUpdates(missed)
                }
            )
                .opacity(selectedTab == .updates ? 1 : 0)
                .allowsHitTesting(selectedTab == .updates)
                .environment(\.isActiveTab, selectedTab == .updates)

            ResearchViewWithBinding(
                selectedTab: $selectedTab,  
                prefilledTicker: researchTickerSymbol,
                handoffSeq: researchHandoffSeq
            )
            .opacity(selectedTab == .research ? 1 : 0)
            .allowsHitTesting(selectedTab == .research)
            .environment(\.isActiveTab, selectedTab == .research)

            TrackingViewWithBinding(selectedTab: $selectedTab)
            .opacity(selectedTab == .tracking ? 1 : 0)
            .allowsHitTesting(selectedTab == .tracking)
            .environment(\.isActiveTab, selectedTab == .tracking)

            WiserViewWithBinding(selectedTab: $selectedTab)
                .opacity(selectedTab == .wiser ? 1 : 0)
                .allowsHitTesting(selectedTab == .wiser)
                .environment(\.isActiveTab, selectedTab == .wiser)
        }
        // The global chat cover. Presented here rather than per-tab so every header's sparkle
        // opens the SAME conversation. `Binding(get:set:)` onto the @Observable AppState is the
        // idiom `iosApp.swift` already uses for `signInPrompt`.
        .aiChatCover(
            isPresented: Binding(
                get: { appState.isAIChatPresented },
                set: { appState.isAIChatPresented = $0 }
            ),
            viewModel: chatViewModel
        )
        // auth.md §7 — clear UNCONDITIONALLY on a real identity change, and before anything that
        // could gate on the active tab. `chatViewModel` is a `@StateObject` on a view that stays
        // in the hierarchy through `.restoring` and through an account switch that never shows
        // the sign-in wall, so without this the next account to sign in on this device reads the
        // previous user's messages and history titles. The wall itself (`.unauthenticated`)
        // removes this view and its view model before this runs, so a chat turn still in flight
        // then finishes on an orphaned view model, unseen (its failure path skips a cancellation,
        // review 2026-12-25 #4, A5). `identityGeneration` bumps on a real
        // change and NOT on the first resolution of a process, so a cold launch never wipes the
        // thread. Dismiss first: leaving the cover up would show the new identity an empty chat
        // it never opened.
        .reloadOnIdentityChange { _ in
            appState.isAIChatPresented = false
            chatViewModel.resetForIdentityChange()
        }
        // The chat cover and a tapped push's detail (plus the destination cover it opens) are
        // the presentations the SHELL owns rather than a tab, so no tab root's
        // `.onPresentationReset` can reach them.
        .onPresentationReset {
            appState.isAIChatPresented = false
            // The parked choice FIRST: nil-ing `pushDetail` runs the sheet's `onDismiss`, which
            // would otherwise promote the parked destination into a cover mid-unwind.
            pendingPushDestination = nil
            pushDetail = nil
            openedPushDestination = nil
        }
        // A notification TAPPED outside the app → its DETAIL screen, never the ticker directly.
        //
        // `initial: true` is load-bearing: on a COLD launch from a tap, AppDelegate parks the
        // notification before this view has ever rendered, and a plain `.onChange` only fires on
        // a change AFTER first render — the exact scenario the tap handler exists for. Warm taps
        // would still work, so it would survive manual testing. DO NOT "clean it up".
        //
        // Consume-and-clear, so one tap opens one screen and a dismissed detail can't re-open.
        .onChange(of: appState.pendingPushNotification, initial: true) { _, pushed in
            guard let pushed, !appState.parkedPushAwaitsIdentity else { return }
            appState.pendingPushNotification = nil
            guard appState.canOpenParkedPush() else { return }
            presentTappedPush(pushed)
        }
        // The one the handler above left parked, once the session says who signed in.
        .onChange(of: appState.auth.status) { _, status in
            guard status == .authenticated,
                  let pushed = appState.pendingPushNotification else { return }
            appState.pendingPushNotification = nil
            guard appState.canOpenParkedPush() else { return }
            presentTappedPush(pushed)
        }
        .sheet(item: $pushDetail, onDismiss: {
            openedPushDestination = pendingPushDestination
            pendingPushDestination = nil
        }) { pushed in
            NavigationStack {
                PushNotificationDetailScreen(pushed: pushed) { destination in
                    pendingPushDestination = destination
                    pushDetail = nil
                }
            }
            .environment(appState)
        }
        .alertDestinationCover($openedPushDestination)
        // "AI Deep Research" on a stock detail screen, from ANY of its ~14 entry points.
        //
        // ONE OWNER PER PARKED INTENT (the push handler above is the same shape): ContentView is
        // this value's only observer and its only clearer, so nothing can clear it before it is
        // read. `initial: true` matches the push handler — a cold launch could park the intent
        // before this view exists.
        //
        // All three writes land in one update; the token is what makes a repeat of the same
        // ticker a change at all, so the Research tab's handoff observer always fires.
        .onChange(of: appState.pendingResearchTicker, initial: true) { _, ticker in
            guard let ticker, !ticker.isEmpty else { return }
            researchTickerSymbol = ticker
            researchHandoffSeq &+= 1
            selectedTab = .research
            appState.pendingResearchTicker = nil
        }
        // A price move's "Read the news", from an Alerts row or a tapped push's detail
        // (`AlertDestinationCover` parks it): the Updates tab on that ticker's chip, through the
        // widget's own `openUpdatesTicker` — the same teardown, the same focus, the same
        // fallbacks (a locked ticker → the Updates upgrade sheet; not a chip → its News tab).
        //
        // ONE OWNER, consume-and-clear, `initial: true`: the research handoff's rules above.
        //
        // The tab on screen NOW is where the tap came from: if the ticker turns out not to be a
        // chip, the fallback goes back there first (`fallBackFromUpdates`).
        .onChange(of: appState.pendingUpdatesFocus, initial: true) { _, parked in
            guard var focus = parked else { return }
            appState.pendingUpdatesFocus = nil
            focus.returnTab = selectedTab
            openUpdatesTicker(focus)
        }
        // A Home Screen widget tap, parked by `iosApp.onOpenURL`: `caydex://ticker/<SYMBOL>` →
        // that asset's detail screen, in the SAME destination cover a push uses (its own
        // `NavigationStack`, so the ticker screen's search and sheets work, and it dispatches all
        // five asset classes through `NotificationRouteContent`); `caydex://updates/market` →
        // the Updates tab on its Market chip; `caydex://updates/<SYMBOL>` → the Updates tab on
        // that ticker's chip, or its detail screen when it is not one of the user's chips.
        //
        // ONE OWNER, consume-and-clear, `initial: true`: the same three rules as the push
        // handler above, for the same reasons. A cold launch parks the link before this view
        // exists, and a signed-out tap parks it until the user is through the wall. Keyed on
        // readiness as well as the link, so a link held by a gate opens the moment the gate
        // lifts (sign-in, the disclaimer, onboarding) instead of waiting for another tap.
        .onChange(
            of: DeepLinkTrigger(link: appState.pendingDeepLink, ready: isReadyForDeepLink),
            initial: true
        ) { _, trigger in
            guard trigger.ready, let parked = trigger.link else { return }
            appState.pendingDeepLink = nil
            guard let link = DeepLinkRouter.freshLink(parked) else { return }
            presentDeepLink(link)
        }
        .onChange(of: selectedTab) { oldValue, newValue in
            // Which tabs actually get used. `HomeTab` is a fixed 5-case enum, so this
            // is a low-cardinality dimension, not free text.
            Analytics.shared.track(.screenView, ["tab": .string(newValue.rawValue)])

            // Clear the research ticker when leaving research tab. NOT the token: it only ever
            // increases, and a reset would itself be a change the Research tab reacts to.
            if oldValue == .research && newValue != .research {
                researchTickerSymbol = nil
            }
        }
        #if DEBUG
        .onAppear { StoreScreenshotMode.showLabelIfEnabled() }
        #endif
    }

    /// The tab the shell opens on. `.home`, except a DEBUG App Store screenshot run may pick
    /// another (`StoreScreenshotMode`, `CAYDEX_STORE_SHOT_TAB`).
    private static var initialTab: HomeTab {
        #if DEBUG
        return StoreScreenshotMode.startTab ?? .home
        #else
        return .home
        #endif
    }

    /// The Home tab. A DEBUG App Store screenshot run swaps in sample data through an
    /// in-memory snapshot store, so the device's saved dashboard is neither shown nor replaced.
    @ViewBuilder private var homeDashboard: some View {
        #if DEBUG
        if StoreScreenshotMode.isOn {
            HomeDashboardView(
                selectedTab: $selectedTab,
                repository: StoreShotHomeRepository(),
                snapshotStore: .inMemory()
            )
        } else {
            HomeDashboardView(selectedTab: $selectedTab)
        }
        #else
        HomeDashboardView(selectedTab: $selectedTab)
        #endif
    }

    /// Present a tapped push — its DETAIL, or for a report the REPORT itself, or for an earnings
    /// result its LIVE RESULTS — taking down whatever is on screen first.
    ///
    /// A report skips the detail by request (`AlertDestination.directDestination`, which the
    /// Alerts rows read too): it opens straight into the same destination cover the detail's
    /// "Read the full report" row would have used. An earnings result does the same with its
    /// "See live results" row (owner 2026-12-03, `AlertDestination.liveResultsDestination`). Opening it IS reading it, so it is marked read
    /// by the payload's `dedup_key`, as an Alerts row marks itself read on tap.
    ///
    /// A sheet or cover cannot present while another view's is up; SwiftUI QUEUES it instead
    /// ("only presenting a single sheet is supported"), so a push tapped while a ticker was open
    /// from a Home tile did nothing until the user closed that ticker by hand, and then the
    /// detail appeared out of nowhere. Measured on the simulator.
    ///
    /// So: the same teardown AI Deep Research uses (every tab root clears its own presentation
    /// state, this view included), then present once UIKit reports the stack clear. Assigning
    /// straight after `dismissAllPresentations()` would not work — this view's own
    /// `.onPresentationReset` runs on that bump and would nil it again.
    ///
    /// Nothing presented (the cold launch, the common case): present at once, no teardown.
    private func presentTappedPush(_ pushed: PushedNotification) {
        // The expanded player is drawn by every cover too, so it would land on top of what this
        // tap opens. Collapsed first, as in `openUpdatesMarket`; the narration keeps playing.
        if AudioManager.shared.showFullScreenPlayer {
            AudioManager.shared.collapsePlayer()
        }
        let direct = AlertDestination.directDestination(for: pushed.event)
            ?? AlertDestination.liveResultsDestination(for: pushed.event)
        if direct != nil {
            Task {
                let inbox = NotificationInboxViewModel.shared
                // An answer counted before read state moved is not written: the count is asked for
                // again (`markReadFromNotificationAction`).
                if await inbox.markReadFromNotificationAction(
                    dedupKey: pushed.dedupKey, sentTo: pushed.recipientTag
                ) {
                    await inbox.refreshUnreadCount()
                }
            }
        }
        let present = {
            if let direct {
                openedPushDestination = direct
            } else {
                pushDetail = pushed
            }
        }
        guard ModalPresentationProbe.isAnythingPresented else {
            present()
            return
        }
        appState.dismissAllPresentations()
        Task { @MainActor in
            _ = await ModalPresentationProbe.waitUntilNothingPresented()
            present()
        }
    }

    /// Open a widget tap's destination. Exhaustive, with no `default:`: a new destination must
    /// be decided here.
    private func presentDeepLink(_ link: PendingDeepLink) {
        switch link.destination {
        case .ticker(let symbol, let assetType):
            presentTickerLink(symbol: symbol, assetType: assetType)
        case .updatesMarket:
            openUpdatesMarket()
        case .updatesTicker(let symbol, let assetType):
            openUpdatesTicker(UpdatesTickerFocus(symbol: symbol, assetType: assetType))
        }
    }

    /// An Updates focus whose ticker is not one of the user's chips: its detail screen, on the
    /// focus's fallback tab (the News tab for an alert's "Read the news").
    ///
    /// An alert's focus first goes BACK to the tab the tap came from (`returnTab`), so the
    /// ticker screen's Done returns to Alerts — not to an Updates tab that had nothing for this
    /// ticker (owner, 2026-11-27). The tab switch and the cover land in one update; the cover
    /// is the shell's, so it presents over whichever tab is showing. A widget tap has no
    /// `returnTab` and stays on Updates, as before.
    ///
    /// Only while the user is still ON Updates — the tab this focus put them on. The chips can
    /// take seconds; a user who picked another tab meanwhile keeps it (`focusTicker`'s rule:
    /// nothing lands over what the user did since).
    private func fallBackFromUpdates(_ missed: UpdatesTickerFocus) {
        if let origin = missed.returnTab, selectedTab == .updates {
            selectedTab = origin
        }
        presentTickerLink(
            symbol: missed.symbol, assetType: missed.assetType, destination: missed.fallback
        )
    }

    /// Open a widget tap's asset, taking down whatever is on screen first.
    ///
    /// The teardown is `presentTappedPush`'s, for its reason: a cover cannot present while
    /// another is up, and SwiftUI QUEUES it rather than failing. A widget tap that lands while
    /// the user is three covers deep would otherwise appear only after they closed everything
    /// by hand. Assigning only after the wait matters too: this view's own
    /// `.onPresentationReset` nils `openedPushDestination` on the bump.
    ///
    /// `tab` is where on the screen: the default for a widget tap, the News tab when an alert's
    /// "Read the news" fell back here (`UpdatesTickerFocus.fallback`).
    private func presentTickerLink(
        symbol: String, assetType: MarketTickerType, destination tab: TickerDestination = .default
    ) {
        // The expanded player is drawn by every cover too, so it would land on top of what this
        // tap opens. Collapsed first, as in `openUpdatesMarket`; the narration keeps playing.
        if AudioManager.shared.showFullScreenPlayer {
            AudioManager.shared.collapsePlayer()
        }
        let destination = AlertDestination(
            label: "Open \(symbol)",
            systemImage: "chart.line.uptrend.xyaxis",
            target: .ticker(symbol: symbol, assetType: assetType, destination: tab)
        )
        guard ModalPresentationProbe.isAnythingPresented else {
            openedPushDestination = destination
            return
        }
        appState.dismissAllPresentations()
        Task { @MainActor in
            _ = await ModalPresentationProbe.waitUntilNothingPresented()
            openedPushDestination = destination
        }
    }

    /// A Market widget tap: the Updates tab on its Market chip, the Market Insight card first
    /// (owner, 2026-10-22).
    ///
    /// The same teardown as a ticker link: a tab switch UNDER an open cover (a ticker screen, the
    /// chat, a sheet) would land the user nowhere visible. The tab and the focus change together,
    /// after the stack is clear; neither is touched by this view's `.onPresentationReset`.
    ///
    /// The expanded audio player too. `RootContainerView` draws it as a layer of its own ZStack,
    /// not a presentation, so the probe never sees it and no reset reaches it — the tab would
    /// switch underneath it. Collapsing keeps the narration playing in the mini player. It is
    /// collapsed FIRST, before the teardown: a player expanded inside a cover is drawn twice
    /// (by the cover's `GlobalAudioOverlay` and by that root layer), so collapsing only after
    /// the wait let the root's copy show through the dismissed cover and slide away a second
    /// time. Collapsed here, both copies go down with the cover in one motion.
    private func openUpdatesMarket() {
        if AudioManager.shared.showFullScreenPlayer {
            AudioManager.shared.collapsePlayer()
        }
        let open = {
            selectedTab = .updates
            updatesMarketFocusSeq &+= 1
        }
        guard ModalPresentationProbe.isAnythingPresented else {
            open()
            return
        }
        appState.dismissAllPresentations()
        Task { @MainActor in
            _ = await ModalPresentationProbe.waitUntilNothingPresented()
            open()
        }
    }

    /// A card-backed Holdings widget tap (`caydex://updates/<SYMBOL>`, 2026-11-12) or a price
    /// move's "Read the news" (`appState.pendingUpdatesFocus`, 2026-11-27): the Updates tab on
    /// that ticker's chip, where its Insights card and the card's sources are.
    ///
    /// `openUpdatesMarket`'s teardown, for its reasons (the expanded player first, then the
    /// stack). The tab cannot know whether the ticker is a chip until its tabs load, so it decides:
    /// a ticker the plan locks opens the Updates upgrade sheet there, and one that is not a chip
    /// at all comes back through `onTickerFocusMissed` and opens its detail screen, the focus's
    /// fallback.
    private func openUpdatesTicker(_ focus: UpdatesTickerFocus) {
        if AudioManager.shared.showFullScreenPlayer {
            AudioManager.shared.collapsePlayer()
        }
        let open = {
            selectedTab = .updates
            updatesTickerFocus = focus
        }
        guard ModalPresentationProbe.isAnythingPresented else {
            open()
            return
        }
        appState.dismissAllPresentations()
        Task { @MainActor in
            _ = await ModalPresentationProbe.waitUntilNothingPresented()
            open()
        }
    }
}

/// What the widget-tap handler observes: the parked link AND whether it may open now. Both in
/// one value, so either changing re-runs the handler.
private struct DeepLinkTrigger: Equatable {
    let link: PendingDeepLink?
    let ready: Bool
}

/// What the Research tab's handoff observer watches: the ticker AND the handoff that delivered
/// it, in one value (the `DeepLinkTrigger` shape). A repeat of the same ticker still changes it,
/// and the handler reads the ticker from the NEW value, never from a view property.
private struct ResearchHandoff: Equatable {
    let ticker: String?
    let seq: Int
}

// MARK: - ResearchView with Binding Support
struct ResearchViewWithBinding: View {
    @Environment(AppState.self) private var appState
    /// Injected at ContentView.swift's tab ZStack. It was already being provided for this tab
    /// and simply never read here, which is why Home and Updates recovered from a raced load
    /// and Research did not.
    @Environment(\.isActiveTab) private var isActiveTab
    /// Whether the root's floating mini player is parked over the bottom of this tab.
    @Environment(\.miniPlayerVisible) private var miniPlayerVisible
    @StateObject private var viewModel: ResearchViewModel
    @Binding var selectedTab: HomeTab
    let prefilledTicker: String?
    /// See `ContentView.researchHandoffSeq`.
    let handoffSeq: Int
    // Carry the full AnalysisReport (not just ticker) so the detail view
    // receives backendId + persona and can short-circuit to the cached
    // ticker_report_data JSONB instead of regenerating.
    @State private var selectedReport: AnalysisReport?
    /// Bumped when a report that was read has just closed. See `ReviewPromptModifier`.
    @State private var reviewTrigger = 0
    @State private var selectedTrendingAnalysis: TrendingAnalysis?
    @State private var showProfile = false
    /// True once `researchTabDidActivate()` has run for the CURRENT visit to this tab; cleared
    /// only when the tab goes inactive. `.task` re-runs on every re-APPEARANCE, not just on an id
    /// change, so if closing a cover re-appears this view the activation task runs again with
    /// `isActiveTab` still true and would wipe the analyst the user just tapped.
    @State private var hasActivatedThisVisit = false

    init(selectedTab: Binding<HomeTab>, prefilledTicker: String? = nil, handoffSeq: Int = 0) {
        self._selectedTab = selectedTab
        self.prefilledTicker = prefilledTicker
        self.handoffSeq = handoffSeq
        self._viewModel = StateObject(wrappedValue: ResearchViewModel(prefilledTicker: prefilledTicker))
    }

    var body: some View {
        ZStack(alignment: .bottom) {
            AppColors.background
                .ignoresSafeArea()

            VStack(spacing: 0) {
                // Header (pinned outside scroll)
                ResearchHeader(
                    selectedTab: $viewModel.selectedTab,
                    onProfileTapped: handleProfileTapped
                )

                // Tab Content
                if viewModel.selectedTab == .research {
                    researchTabContent
                } else {
                    reportsTabContent
                }

                CustomTabBar(
                    selectedTab: $selectedTab,
                    unreadNotifications: appState.unreadNotificationCount
                )
            }
            // No full-screen LoadingOverlay here. Pull-to-refresh already shows the system
            // refresh control; a dark scrim plus a second spinner over the whole tab is what a
            // TestFlight tester reported as "the whole screen here is blink".
        }
        .reportSortMenu()
        // NO appear-time segment seed. This view is mounted once and never re-created, so an
        // appear hook here re-runs whenever SwiftUI re-appears it after a cover (report reader,
        // Profile, Trending, the shell's chat or push destination); a seed snapped Reports back to
        // Research. The segment starts at the ViewModel's default and the handoff below sets it.
        //
        // The `init` seed below covers a COLD LAUNCH only, and nothing else did.
        //
        // `prefilledTicker` reaches the ViewModel through
        // `StateObject(wrappedValue: ResearchViewModel(prefilledTicker:))`, and that autoclosure
        // is evaluated exactly ONCE — all five tabs are opacity-mounted in one ZStack and this
        // view is never re-created. So every later handoff ("open Research for NOC") switched the
        // tab and then presented an EMPTY search field, which is indistinguishable from the
        // button having done nothing. This is the half of the bug that survived even on the one
        // entry point that was wired up.
        //
        // Keyed on the ticker AND the handoff token: a repeat of the ticker this tab already holds
        // is not a ticker change. Deliberately no `initial: true`: a cold launch is covered by the
        // init seed and the shell's own initial run, and an initial run here could re-fire on a
        // re-appear, re-applying an old handoff over the user's later choices.
        .onChange(of: ResearchHandoff(ticker: prefilledTicker, seq: handoffSeq)) { _, handoff in
            guard let ticker = handoff.ticker, !ticker.isEmpty else { return }
            // Land on the Research segment: arriving from Reports (Generate switches there) would
            // otherwise hide the ticker the user just asked for.
            viewModel.selectedTab = .research
            // Through the ViewModel, NOT `viewModel.searchText = ticker`. The chip renders
            // `selectedTarget` and falls back to `searchText` only when it is nil, while
            // `generateAnalysis()` reads `searchText` — so writing one of them left the screen
            // showing a stale target while Generate charged 20 credits for this one.
            viewModel.applyPrefilledTicker(ticker)
        }
        // "Run Again" on a report (`TickerReportView`), opened from this tab's Reports list or
        // from a notification cover on another tab, and "Buy Again" below. ONE OWNER PER PARKED INTENT, as the shell's
        // handlers: this view is the value's only observer and its only clearer, so one tap runs
        // once. Read from AppState rather than handed in by the shell, because only this view
        // holds the ViewModel that can start and monitor the run.
        //
        // The tab switches at once, so Research is what the closing cover reveals. The run waits
        // for the presentation stack to clear (`ContentView.presentTappedPush`, same idiom): the
        // reset that closed the report also nils this view's `error`, and an alert cannot present
        // over a cover that is still animating away — a run that is refused (at the cap, short of
        // credits) must not lose its explanation to either. `generateAnalysis()` then moves the
        // segment to Reports, exactly as a Generate tap does.
        .onChange(of: appState.pendingResearchRerun, initial: true) { _, request in
            guard let request else { return }
            appState.pendingResearchRerun = nil
            selectedTab = .research
            Task { @MainActor in
                _ = await ModalPresentationProbe.waitUntilNothingPresented()
                viewModel.rerunAnalysis(request)
            }
        }
        // Live-poll the Reports list while anything is generating.
        //
        // This was wired ONLY in `Views/Screens/ResearchView.swift`, the preview-only
        // copy of this screen that was never presented (that file has since been deleted —
        // this view is the only Research screen) — so in the shipping app nothing
        // ever armed it. The generation stream refreshes the list at 25% boundaries,
        // which hid the gap while a stream was alive, but a report started in a
        // previous app run, or one whose stream ended on a network error, left its
        // card frozen at whatever percentage the last load returned until the user
        // pulled to refresh. `startReportsPolling` self-terminates once nothing is
        // `.processing`, so arming it on tab entry costs one Supabase query per 5s
        // only while work is genuinely in flight.
        .task(id: isActiveTab) {
            guard isActiveTab else { return }
            viewModel.startReportsPolling()
        }
        .onChange(of: viewModel.selectedTab) { _, tab in
            guard tab == .reports else { return }
            viewModel.startReportsPolling()
            // The poll never loads a list that failed (nothing in it is running), so coming back
            // from Research asks for one too, unless the held one is good and fresh. A running
            // deletion reads the list again itself.
            if !viewModel.isDeletingReports { Task { await viewModel.loadIfStale() } }
        }
        // The stop below fires if SwiftUI sends this view a disappear when a cover goes up, so the
        // matching appear must re-arm it, or a processing card stays frozen after the cover
        // closes. Gated on the tab: a hidden tab re-arms through the activation task above.
        // Cheap: startReportsPolling cancels any running poll first and exits once idle.
        .onAppear { if isActiveTab { viewModel.startReportsPolling() } }
        .onDisappear { viewModel.stopReportsPolling() }
        // Heals a load that raced session restore. The ViewModel's only unconditional load is
        // in `init`, and all five tabs mount eagerly in one ZStack — so it runs at launch, while
        // auth is still `.restoring`, and `requiresSignInForReports` latched `true` with nothing
        // to clear it. `loadIfStale` makes re-entry cheap; a signed-out/reconnecting pass is
        // never marked fresh, so arriving here after signing in always refetches.
        // Same `.task(id: isActiveTab)` idiom as HomeDashboardView and UpdatesView.
        .task(id: isActiveTab) {
            guard isActiveTab else { return }
            await viewModel.loadIfStale()
        }
        // Re-seed the analyst from Settings → "Default Analyst" on every entry to this tab.
        //
        // The notification observers in the ViewModel cover a change made while the app is
        // running; this covers the rest — a value hydrated from the server, and the promise the
        // setting's own subtitle makes ("Pre-selected for new research"). It also clears the
        // manual-override flag, which is what makes a one-off pick last for the visit it was
        // made in rather than for the whole app process. Latched per visit, see
        // `hasActivatedThisVisit`.
        .task(id: isActiveTab) {
            guard isActiveTab else {
                hasActivatedThisVisit = false
                return
            }
            guard !hasActivatedThisVisit else { return }
            hasActivatedThisVisit = true
            viewModel.researchTabDidActivate()
        }
        // The direct case, and the one that has no other cure: signing in or out from THIS
        // tab. `SignInRequiredSheet` dismisses itself on `.authenticated`, and
        // `onAuthenticated()`'s fan-out hydrates credits, settings and the Learn stores but
        // nothing research-related — so without this the tab behind the sheet keeps rendering
        // "Sign in to see your analyses" to a user who just signed in.
        .reloadOnIdentityChange { isActive in await viewModel.handleIdentityChange(isActiveTab: isActive) }
        // AppState is the single credits source; the ViewModel keeps a MIRROR because its
        // Generate / Retry gates read it. `adoptSharedCredits` only assigns — it never calls
        // back into AppState — so there is no loop, and `initial: true` syncs the mirror at
        // mount without a request.
        .onChange(of: appState.user.credits, initial: true) { _, info in
            viewModel.adoptSharedCredits(info)
        }
        // This tab is the DESTINATION of the research handoff, so it must be clear when the user
        // arrives — landing on Research behind a report cover is the same bug, one screen along.
        // The two alerts too: an alert is a presentation like any sheet, and a cover cannot open
        // over one. Closing the delete confirmation deletes nothing — it is the Cancel answer.
        .onPresentationReset {
            selectedReport = nil
            selectedTrendingAnalysis = nil
            showProfile = false
            viewModel.showCreditsSheet = false
            viewModel.showPersonasSheet = false
            viewModel.showTargetSearchSheet = false
            viewModel.showDeleteConfirm = false
            viewModel.error = nil
            viewModel.repeatPurchase = nil
        }
        .fullScreenCover(item: $selectedReport, onDismiss: {
            if ReviewPromptStore.shared.takeFreshMoment() { reviewTrigger += 1 }
        }) { report in
            NavigationStack {
                TickerReportView(report: report)
            }
            // A narration that fails here says so in a toast, which the root draws behind this cover.
            .errorPresentationHost()
            // The screen watches `\.appState` to load once a session is back, and that key
            // defaults to a throwaway AppState when a chain breaks, so it would wait forever.
            .environment(appState)
            .environment(\.appState, appState)
        }
        .reviewPrompt(after: reviewTrigger)
        .fullScreenCover(isPresented: $showProfile) {
            ProfileView()
                .environment(appState)
                .environment(\.appState, appState)
        }
        .fullScreenCover(item: $selectedTrendingAnalysis) { analysis in
            NavigationStack {
                TrendingAnalysisDetailView(analysis: analysis) { ticker in
                    // Same pairing rule as the deep-research handoff: writing `searchText`
                    // alone leaves a stale `selectedTarget` rendering in the chip while
                    // Generate charges this ticker.
                    viewModel.applyPrefilledTicker(ticker)
                }
            }
        }
        // "Add More Credits" now sells credits instead of opening the subscription paywall.
        // A user who ran out mid-task wants to finish it, not commit to a monthly plan;
        // BuyCreditsView carries a "See plans" button so the paywall stays one tap away.
        .sheet(isPresented: $viewModel.showCreditsSheet) {
            BuyCreditsView()
                .environment(\.appState, appState)
        }
        .sheet(isPresented: $viewModel.showPersonasSheet) {
            PersonasSheet(
                personas: viewModel.personas,
                selectedPersona: personaBinding
            )
        }
        .sheet(isPresented: $viewModel.showTargetSearchSheet) {
            TargetSearchSheet { result in
                viewModel.selectTarget(result)
            }
        }
        .alert("Delete \(viewModel.selectedReportCount) report\(viewModel.selectedReportCount == 1 ? "" : "s")?",
               isPresented: $viewModel.showDeleteConfirm) {
            Button("Delete", role: .destructive) {
                Task { await viewModel.deleteSelectedReports() }
            }
            Button("Cancel", role: .cancel) { }
        } message: {
            Text(viewModel.deleteConfirmMessage)
        }
        .alert("Error", isPresented: Binding(
            get: { viewModel.error != nil },
            set: { if !$0 { viewModel.error = nil } }
        )) {
            Button("OK") { viewModel.error = nil }
        } message: {
            Text(viewModel.error ?? "")
        }
        .alert("Buy the same report again?", isPresented: Binding(
            get: { viewModel.repeatPurchase != nil },
            set: { if !$0 { viewModel.repeatPurchase = nil } }
        ), presenting: viewModel.repeatPurchase) { question in
            if let report = question.report {
                Button("Open My Report") { handleReportTapped(report) }
            }
            // The way "Run Again" goes: Research comes forward (this may stand over another tab), and
            // a run that is refused can say so once this box has closed.
            Button("Buy Again · \(viewModel.analysisCost.credits) credits") {
                appState.pendingResearchRerun = question.request
            }
            Button("Cancel", role: .cancel) { }
        } message: { question in
            Text(question.message)
        }
    }

    // MARK: - Research Tab Content
    /// The balance to display: `AppState.user.credits`, the single source — the same number
    /// the Account card and Buy Credits render.
    ///
    /// It used to PREFER the ViewModel's own copy, which only its own reads updated: a chat
    /// turn, the report screen's paid door and the research precharge all moved the real
    /// balance while this card and the Generate badge kept the old one for up to five
    /// minutes. The ViewModel's reads still land here — written through to AppState, which
    /// refuses one that is older than the balance shown or that belongs to another identity,
    /// so a refused value never reaches the screen.
    private var effectiveCreditBalance: CreditBalance? {
        // `.map { … }`, not `.map(CreditBalance.from)`: an unapplied method reference
        // becomes a *nonisolated* function type, and `from` reads the @MainActor
        // `purchasedCredits`. A closure literal here inherits this view's isolation.
        appState.user.credits.map { CreditBalance.from($0) }
    }

    private var researchTabContent: some View {
        ScrollView(showsIndicators: false) {
            // A plain VStack, NOT LazyVStack - see HomeDashboardView.content for the full write-up.
            // The direct children here are a fixed, hand-written list, so laziness bought nothing,
            // while a lazy stack whose child RESIZES IN PLACE re-walks its predecessor chain and can
            // wedge the main thread at 100% inside LazySubviewPlacements -> _ViewList_Node.applyNodes.
            //
            // `if let balance = effectiveCreditBalance` inserts the credits card once it resolves.
            VStack(spacing: AppSpacing.xxl) {
                // Target Selection Section
                TargetSelectionSection(
                    selectedTarget: viewModel.selectedTarget,
                    fallbackTicker: viewModel.searchText,
                    onTapSearch: { viewModel.openTargetSearch() },
                    onClearTarget: { viewModel.clearTarget() }
                )
                .padding(.top, AppSpacing.md)

                // Persona Selection Section
                PersonaSelectionSection(
                    personas: viewModel.personas,
                    selectedPersona: personaBinding,
                    onViewAllTapped: handleViewAllPersonas
                )

                // Generate Analysis Section
                GenerateAnalysisSection(
                    cost: viewModel.analysisCost,
                    remainingCredits: effectiveCreditBalance?.credits,
                    isEnabled: viewModel.canStartNewGeneration,
                    // The cap is its own state, not "loading": the button is disabled
                    // under a notice that says why (E2). A cap reached from ANOTHER
                    // device is not counted here and surfaces as the server's 409 alert.
                    isAtCap: viewModel.isAtConcurrencyCap,
                    activeCount: viewModel.activeGenerationCount,
                    onGenerate: handleGenerateAnalysis,
                    onViewProgress: { viewModel.selectedTab = .reports }
                )

                // What You'll Get Section
                WhatYouGetSection(features: viewModel.features)

                // Credits Balance Card — only once a real balance is known.
                if let balance = effectiveCreditBalance {
                    CreditsBalanceCard(
                        balance: balance,
                        onAddCredits: handleAddCredits
                    )
                    .padding(.horizontal, AppSpacing.lg)
                }

                // Bottom padding for tab bar
                Spacer()
                    .frame(height: AppSpacing.xxxl)
            }
        }
        // Room for the floating mini player, so the credits card scrolls clear of it.
        .miniPlayerSafeArea()
        .refreshable {
            await viewModel.refresh()
        }
    }

    // MARK: - Reports Tab Content
    private var reportsTabContent: some View {
        ScrollView(showsIndicators: false) {
            // A plain VStack, NOT LazyVStack - see HomeDashboardView.content for the full write-up.
            // The direct children here are a fixed, hand-written list, so laziness bought nothing,
            // while a lazy stack whose child RESIZES IN PLACE re-walks its predecessor chain and can
            // wedge the main thread at 100% inside LazySubviewPlacements -> _ViewList_Node.applyNodes.
            //
            // `isSelectingReports` animates a 72pt spacer in and out.
            VStack(spacing: AppSpacing.xxl) {
                // Reports List Section
                ReportsListSection(
                    sections: viewModel.groupedReports,
                    phase: viewModel.reportsPhase,
                    olderPhase: viewModel.olderReportsPhase,
                    sortOption: $viewModel.reportSortOption,
                    searchText: $viewModel.reportSearchText,
                    isSearchActive: $viewModel.isReportSearchActive,
                    isSelecting: $viewModel.isSelectingReports,
                    selectedIds: viewModel.selectedReportIds,
                    personaTags: viewModel.personas,
                    selectedPersonaKeys: viewModel.selectedPersonaKeys,
                    onReportTapped: handleReportTapped,
                    onRetryTapped: handleRetryTapped,
                    onToggleSelect: handleToggleSelect,
                    onToggleSelectingMode: handleToggleSelectingMode,
                    onTogglePersonaTag: { viewModel.togglePersonaTag($0) },
                    // First-run CTA: send them to the tab that can actually make one.
                    onGenerateFirst: { viewModel.selectedTab = .research },
                    // Reports are account-scoped now, so "you have none" and "you're signed
                    // out" are different situations and get different copy + CTA.
                    requiresSignIn: viewModel.requiresSignInForReports,
                    onSignIn: { appState.requestSignIn(for: "see your analyses") },
                    isReconnecting: viewModel.isReconnectingReports,
                    onRetryLoad: { viewModel.retryReportsLoad() },
                    onRetryOlder: { viewModel.retryOlderReports() }
                )
                .padding(.top, AppSpacing.sm)

                // Community Insights — deferred. Backend feature pending; the
                // mock data + stub handlers are kept in the codebase for the
                // future read/write feed.

                // Bottom padding for tab bar
                Spacer()
                    .frame(height: AppSpacing.xxxl)

                // Extra inset while selecting so the last card scrolls clear
                // of the floating selection bar.
                if viewModel.isSelectingReports {
                    Spacer().frame(height: 72)
                }
            }
        }
        // Room for the floating mini player, on top of the selection spacer above.
        .miniPlayerSafeArea()
        .refreshable {
            await viewModel.refresh()
        }
        // Floating selection bar — pinned to the bottom of the reports list,
        // which sits just above the CustomTabBar.
        .overlay(alignment: .bottom) {
            if viewModel.isSelectingReports {
                ReportsSelectionBar(
                    selectedCount: viewModel.selectedReportCount,
                    isDeleting: viewModel.isDeletingReports,
                    canSelectAll: viewModel.canSelectAllReports,
                    areAllSelected: viewModel.areAllVisibleReportsSelected,
                    onToggleSelectAll: { viewModel.toggleSelectAllReports() },
                    onDelete: { viewModel.showDeleteConfirm = true }
                )
                // Above the root's mini player while audio plays. That capsule is parked over
                // exactly this strip and drawn on top of the tab, so it hid Delete entirely and
                // took its taps.
                .padding(.bottom, miniPlayerVisible ? GlobalMiniPlayer.footprint : 0)
                .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .animation(.easeInOut(duration: 0.22), value: viewModel.isSelectingReports)
    }

    // MARK: - Action Handlers

    /// The analyst binding handed to both picker surfaces.
    ///
    /// NOT `$viewModel.selectedPersona`. `PersonaSelectionSection` and `PersonasSheet` write
    /// through a plain `@Binding`, which would set the property directly and skip
    /// `selectPersona(_:)` — the only place that records the pick as deliberate. A default
    /// re-applied a moment later would then silently overwrite the user's tap. Routing the
    /// setter through the ViewModel keeps one writer; `selectedPersona` is `private(set)` so a
    /// future direct binding fails to compile rather than reintroducing this quietly.
    private var personaBinding: Binding<AnalysisPersona> {
        Binding(
            get: { viewModel.selectedPersona },
            set: { viewModel.selectPersona($0) }
        )
    }

    private func handleProfileTapped() {
        showProfile = true
    }

    private func handleViewAllPersonas() {
        viewModel.viewAllPersonas()
    }

    private func handleGenerateAnalysis() {
        viewModel.generateAnalysis()
    }

    private func handleAddCredits() {
        viewModel.addMoreCredits()
    }

    private func handleTrendingAnalysisTapped(_ analysis: TrendingAnalysis) {
        selectedTrendingAnalysis = analysis
    }

    private func handleReportTapped(_ report: AnalysisReport) {
        guard report.status == .ready else { return }
        // Pass the full report so the detail view receives backendId
        // (cached JSONB lookup) and persona (correct agent selection).
        selectedReport = report
    }

    private func handleRetryTapped(_ report: AnalysisReport) {
        viewModel.retryReport(report)
    }

    private func handleToggleSelect(_ report: AnalysisReport) {
        viewModel.toggleReportSelection(report)
    }

    private func handleToggleSelectingMode() {
        if viewModel.isSelectingReports {
            viewModel.exitSelectionMode()
        } else {
            viewModel.isSelectingReports = true
        }
    }
}

// MARK: - TrackingView with Binding Support
struct TrackingViewWithBinding: View {
    // The tab bar renders on every one of these wrappers, so the unread badge
    // must be readable from all of them — otherwise it appears and vanishes as
    // the user switches tabs.
    @Environment(AppState.self) private var appState
    @Binding var selectedTab: HomeTab

    var body: some View {
        ZStack(alignment: .bottom) {
            AppColors.background
                .ignoresSafeArea()

            VStack(spacing: 0) {
                TrackingContentViewWithBinding(selectedTab: $selectedTab)

                CustomTabBar(
                    selectedTab: $selectedTab,
                    unreadNotifications: appState.unreadNotificationCount
                )
            }
        }
    }
}

// MARK: - WiserView with Binding Support (Learn)
struct WiserViewWithBinding: View {
    // The tab bar renders on every one of these wrappers, so the unread badge
    // must be readable from all of them — otherwise it appears and vanishes as
    // the user switches tabs.
    @Environment(AppState.self) private var appState
    @Binding var selectedTab: HomeTab

    var body: some View {
        ZStack(alignment: .bottom) {
            AppColors.background
                .ignoresSafeArea()

            VStack(spacing: 0) {
                // The Wiser "Chat" tab now opens AIChatScreen as a full-screen cover that owns its
                // own audio compact/island via .globalAudioOverlay, so the Wiser screen no longer
                // needs an active-tab signal here.
                LearnContentView()

                CustomTabBar(
                    selectedTab: $selectedTab,
                    unreadNotifications: appState.unreadNotificationCount
                )
            }
        }
    }
}

// MARK: - Placeholder View for Other Tabs
struct TabPlaceholderView: View {
    // The tab bar renders on every one of these wrappers, so the unread badge
    // must be readable from all of them — otherwise it appears and vanishes as
    // the user switches tabs.
    @Environment(AppState.self) private var appState
    let title: String
    @Binding var selectedTab: HomeTab

    var body: some View {
        ZStack(alignment: .bottom) {
            AppColors.background
                .ignoresSafeArea()

            VStack {
                Spacer()

                VStack(spacing: AppSpacing.md) {
                    Image(systemName: "hammer.fill")
                        .font(AppTypography.iconHero)
                        .foregroundColor(AppColors.textMuted)

                    Text(title)
                        .font(AppTypography.title)
                        .foregroundColor(AppColors.textPrimary)

                    Text("Coming Soon")
                        .font(AppTypography.body)
                        .foregroundColor(AppColors.textSecondary)
                }

                Spacer()

                CustomTabBar(
                    selectedTab: $selectedTab,
                    unreadNotifications: appState.unreadNotificationCount
                )
            }
        }
    }
}

#Preview {
    ContentView()
        .environment(AppState())
        .environmentObject(AudioManager.shared)
}
