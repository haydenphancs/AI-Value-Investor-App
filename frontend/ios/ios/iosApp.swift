//
//  iosApp.swift
//  ios
//
//  Created by Hai Phan on 12/30/25.
//
//  App Entry Point
//
//  This is where we:
//  1. Initialize global AppState
//  2. Configure services (API client, auth)
//  3. Inject state via Environment
//

import SwiftUI

@main
struct iosApp: App {

    // MARK: - Global State

    /// Single source of truth for app-wide state
    /// Injected into all views via .environment()
    @State private var appState = AppState()

    /// Tracks if services have been configured
    @State private var isConfigured = false

    /// APNs remote-notification callbacks (device token registration).
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate

    /// The persisted appearance choice (System / Dark / Light), read reactively.
    /// Drives a single root-level `.preferredColorScheme` so the correct scheme is
    /// applied from frame 0 (no cold-launch flash) and updates instantly when the
    /// user changes it. `AppearanceManager` still applies the window-level override
    /// (the robust path across sheets/covers); both read this same key, so they
    /// always agree. Defaults to Dark — the shipped look — until the user opts in.
    @AppStorage(AppearanceManager.storageKey) private var appearanceModeRaw = AppearanceMode.dark.rawValue

    /// Resolved SwiftUI color scheme for the root modifier (`nil` = follow System).
    /// Goes through `AppearanceManager.parse` rather than re-deriving the mode here:
    /// the two writers of the window style are only guaranteed to agree if they share
    /// one parse, and this used to be a second, independent copy of it.
    private var preferredColorScheme: ColorScheme? {
        AppearanceManager.parse(appearanceModeRaw).colorScheme
    }

    // MARK: - Initialization

    init() {
        // Give AsyncImage a real cache. BookLibraryView is a LazyVStack, so its cards
        // recycle and AsyncImage re-requests on every identity change — without this the
        // ten covers flash gradient->image on each scroll pass. The default shared cache
        // is far too small for image payloads. This is app-wide on purpose: it also helps
        // news thumbnails, whale avatars, company logos and the header.
        //
        // ⚠️ MUST BE FIRST. Replacing `URLCache.shared` only affects sessions created after
        // it — `URLSession.shared` captures the cache at first use and keeps it for the
        // process. Anything above this line that touches `URLSession.shared` (monitoring being
        // the obvious candidate) would permanently bind the tiny default cache and silently
        // undo this.
        configureImageCache()
        purgeLegacyAPICacheOnce()

        #if DEBUG
        // App Store screenshot captures only (`CAYDEX_STORE_SHOT=1`): labelled sample market
        // data. Registering a URLProtocol class does not touch `URLSession.shared`'s cache.
        StoreScreenshotMode.installIfEnabled()
        #endif

        // Start error monitoring early so startup crashes are still captured.
        // No-op until the Sentry package is added and a DSN is set (see
        // Core/Monitoring/MonitoringConfig.swift).
        startErrorMonitoring()

        // Configure appearance
        configureAppearance()

        #if DEBUG
        // Runs here, before any window exists, so the nav-bar flatten check reports
        // what `configureAppearance()` actually captured rather than what a later
        // trait resolution would mask.
        AppearanceProbe.selfTest()
        AppearanceProbe.dump("init")
        #endif

        // Observe StoreKit transactions from LAUNCH, not from when the paywall opens.
        // Apple delivers renewals, Ask-to-Buy approvals, and purchases that completed while
        // the app was closed through `Transaction.updates`. Starting the listener later
        // means those are never seen, and a renewal silently fails to apply.
        //
        // Also the redelivery path: a transaction whose backend verification failed is left
        // unfinished, and Apple re-offers it here on the next launch.
        Task { @MainActor in
            StoreKitService.shared.startObservingTransactions()
        }

        // Listening progress, for the whole run: narration plays on after its screen is closed.
        LearnListeningRecorder.shared.start()

        // Product analytics. `app_open` per cold launch is the denominator for every
        // activation and retention number — without it none of the others can be
        // read as a rate.
        Analytics.shared.track(.appOpen)
    }

    // MARK: - Body

    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(appState)
                .environment(\.appState, appState)
                .preferredColorScheme(preferredColorScheme)
                .onChange(of: scenePhase) { _, phase in
                    // Buffered events would otherwise be lost when iOS suspends us.
                    if phase == .background {
                        Analytics.shared.flushNow()
                        // The stock detail snapshot's waiting writes (each batches for ~1.5 s).
                        TickerDetailSnapshotStore.shared.flushPending()
                    }
                }
                // Home Screen widget taps: `caydex://ticker/<SYMBOL>` → that asset's detail;
                // `caydex://updates/market` → the Updates tab on its Market chip.
                //
                // PARK ONLY. Never navigate from here. On a cold launch this fires during the
                // splash, and signed out it fires behind the sign-in wall. `ContentView` opens
                // the parked link once `DeepLinkRouter.canPresent` allows it, which is the
                // sign-in gate (auth.md §1a).
                //
                // The OAuth callback shares the scheme (`caydex://auth-callback`), but
                // `ASWebAuthenticationSession` consumes it before it can reach this handler. If
                // one ever did arrive, `pendingLink(for:)` answers nil for any host but `ticker`
                // and `updates`, so this handler never touches it.
                .onOpenURL { url in
                    guard let link = DeepLinkRouter.pendingLink(for: url) else { return }
                    appState.pendingDeepLink = link
                }
                .task {
                    guard !isConfigured else { return }
                    isConfigured = true

                    // Resolve backend URL (local vs Railway) before APIClient initializes
                    await ServerEnvironmentManager.shared.resolve()

                    // Get services (APIClient.shared is safe to access in async context)
                    let apiClient = APIClient.shared
                    let authService = AuthService(apiClient: apiClient)

                    // Settings sync + push need the AppState ref before auth restore.
                    SettingsSyncManager.shared.configure(appState: appState)
                    PushNotificationManager.shared.configure(appState: appState)
                    // Same pattern, for the singleton services that need to ask "am I signed
                    // in?" and to surface a failed user action (WhaleService, PortfolioStore).
                    AppActions.shared.configure(appState: appState)

                    // Apply the persisted appearance choice (default .dark).
                    //
                    // The probe brackets this call on purpose. `.task` runs AFTER the
                    // first frame, so `task-pre` is SwiftUI's opinion (it has already
                    // applied the root `.preferredColorScheme`) and `task-post` is
                    // AppearanceManager's. Two writers touch the same property; if
                    // they ever disagree, this pair is what shows it.
                    #if DEBUG
                    AppearanceProbe.dump("task-pre")
                    #endif

                    AppearanceManager.applyStored()

                    // Raise the lock window if we launched locked. `AppLockManager.init` cannot
                    // do it — no scene exists yet at singleton-init time — and this is the first
                    // point where one is guaranteed. Idempotent, so the `didBecomeActive` call
                    // below can repeat it without a second window.
                    AppLockManager.shared.syncLockWindow()

                    #if DEBUG
                    AppearanceProbe.dump("task-post")
                    Task { await AppearanceProbe.runTransitionSelfTestIfRequested() }
                    // Measures whether `Font.system(size:)` — the construction all 40
                    // AppTypography tokens use — responds to Dynamic Type at all.
                    TypographyProbe.dumpDynamicTypeScaling()
                    #endif

                    #if DEBUG
                    // Assert every palette token clears its WCAG floor in BOTH
                    // appearances. Compiled out of release; ~1ms in debug.
                    ThemeContrastAudit.run()
                    // Same contract for the chart's indicator maths: the O(n) code must
                    // equal the naive textbook definitions, or the app stops here.
                    IndicatorSelfCheck.run()
                    #endif

                    // Enable 401 → refresh → retry BEFORE auth restore runs, so the
                    // interceptor is armed when restoreAuthState makes its first call.
                    // On an expired token the APIClient asks AuthService to refresh
                    // (rewriting the Keychain + the client's token) and retries once.
                    await apiClient.setTokenRefresher {
                        // Never fall back to the old (expired) token — that would launder a
                        // transient outage into a doomed retry.
                        //
                        // But "failed" is not one thing. Returning a bare nil for ANY error
                        // told APIClient the credential was DEAD, so a 429 from the shared
                        // per-IP refresh limiter (a campus or carrier NAT) signed the user out
                        // and cleared their Keychain with a valid refresh token in hand. Only a
                        // genuine auth failure may end the session; everything else keeps it.
                        //
                        // The session this refresh is for is the one stored as it starts. One that
                        // ends meanwhile (a sign-out) with nothing stored after is `.sessionGone`:
                        // no credential was judged, and its request ends as a cancellation. As
                        // `.credentialRejected` the original 401 showed "Session Expired" right
                        // after a voluntary sign-out, and as `.transientFailure` the cancellation a
                        // superseded `refreshToken()` throws showed "Couldn't Verify Account"
                        // (review 2026-12-25 #4, D7). A newer session stored is answered as before.
                        let epoch = await authService.sessionEpoch
                        do {
                            try await authService.refreshToken()
                            // Read off the main thread: `AuthService` is `@MainActor`, and a
                            // synchronous Keychain read there blocks the UI on securityd.
                            guard let token = await authService.loadStoredToken() else {
                                return await authService.sessionEpoch == epoch ? .credentialRejected : .sessionGone
                            }
                            return .refreshed(token)
                        } catch {
                            if await authService.sessionEpoch != epoch, await authService.loadStoredToken() == nil {
                                return .sessionGone
                            }
                            return AppError.from(error).isAuthError
                                ? .credentialRejected
                                : .transientFailure
                        }
                    }

                    // Let the network layer tell AppState when it could not authenticate, so a
                    // dead credential is cleared once, centrally — and so a request that went
                    // out tokenless while a stored token exists kicks off a session restore
                    // instead of just failing.
                    await apiClient.setAuthFailureHandler { [weak appState = appState] failure in
                        await appState?.handleAuthFailure(failure)
                    }

                    // Configure AppState with services. Token restoration runs inside
                    // restoreSession() (kicked off here) and relies on the interceptor.
                    appState.configure(
                        apiClient: apiClient,
                        authService: authService
                    )

                    // The cold-launch widget seed now lives INSIDE `configure()`'s restore
                    // task, immediately after the stored credential is armed.
                    //
                    // It used to be this line. Ordering it correctly is impossible from here:
                    // `configure()` cannot await, so it only SPAWNS the restore, and a call
                    // on the next line races the token rather than following it. Since
                    // `/widget/portfolio-mover` is `.guestAllowed`, losing that race did not
                    // fail — it silently answered for the per-install guest and wrote market
                    // movers into the user's "My Holdings" tile. See `AppState.configure`.
                }
                // Authoritative unread count, broadcast from wherever it was last
                // observed: an inbox load, a mark-read, or a badge arriving on a push.
                // Routed through NotificationCenter rather than written directly because
                // the inbox ViewModel is an ObservableObject with no AppState reference,
                // and reaching for a global inside it would break the "dependencies
                // arrive via init" rule.
                .onReceive(NotificationCenter.default.publisher(
                    for: .caydexNotificationUnreadChanged
                )) { note in
                    guard let count = note.userInfo?["count"] as? Int, count >= 0 else { return }
                    appState.unreadNotificationCount = count
                }
                .onReceive(NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)) { _ in
                    // Re-read the unread count on every foreground.
                    //
                    // ONE request, one row (`limit=1`), signed-in only — and deliberate, not the
                    // duplicate-fan-out pattern `test_ios_launch_cost_guards.py` exists to stop.
                    // Without it the badge is only as fresh as the last push tap or the last
                    // visit to the Alerts tab, and the Alerts tab clears it on sight. Returning
                    // to the app after a few hours is precisely when "you have something to
                    // check" needs to be true.
                    Task { await NotificationInboxViewModel.shared.refreshUnreadCount() }
                    // Re-read the credit balance if it is stale: the month may have rolled over
                    // (the monthly reset) or credits moved on another device while the app was
                    // in the background. Signed-in only, joins a read already in flight, skips a
                    // balance read under 60 s ago — and does nothing until the process's FIRST
                    // read was sent, which belongs to `onAuthenticated`, so a cold launch still
                    // sends exactly one `/users/me/credits` (all inside `refreshCreditsIfStale`).
                    Task { await appState.refreshCreditsIfStale() }

                    #if DEBUG
                    AppearanceProbe.dump("foreground")
                    #endif

                    // Windows created while we were backgrounded never received the
                    // override: `apply()` only touches windows that exist at call
                    // time. A scene reconnecting after suspension, a UIKit-created
                    // alert/overlay window, or a second scene would render in the OS
                    // style while the rest of the app honours the user's choice.
                    //
                    // This is NOT a fix for a live OS appearance flip — under
                    // `.unspecified` that propagates on its own through the trait
                    // system. It is cheap insurance: an O(scenes × windows) loop.
                    AppearanceManager.applyStored()

                    // Same gap, for the lock: a scene that reconnected while we were suspended
                    // has no lock window, and `didEnterBackground` already set `isLocked`. This
                    // is what puts the cover back up before the user sees the content.
                    AppLockManager.shared.syncLockWindow()

                    // Re-probe localhost vs Railway each time app comes to foreground.
                    // Handles: started/stopped localhost while app was backgrounded.
                    // Then ask that server whether this app version is still allowed (forced update).
                    // Here only, not in the launch `.task` too: this also fires on a cold launch.
                    Task {
                        await ServerEnvironmentManager.shared.resolve()
                        await APIClient.shared.checkMinimumVersion()
                    }
                    // Second healing trigger. Covers the common real-world case the network
                    // monitor misses: the app was suspended (so no path callback fired) and the
                    // user returns with working connectivity. No-ops unless a stored credential
                    // is actually going unused.
                    Task { await appState.restoreSessionIfNeeded(trigger: "foreground") }
                    // The Home Screen widget cannot fetch for itself — it is a separate
                    // process with no access to APIClient's token (see
                    // Shared/WidgetSnapshotStore.swift for why that is mandatory, not
                    // incidental). So the app refreshes its snapshot whenever it comes
                    // forward. Throttled to 60s and entirely best-effort; a failure
                    // never surfaces to the user.
                    WidgetRefreshService.shared.refresh()
                }
                .onReceive(NotificationCenter.default.publisher(for: UIApplication.didEnterBackgroundNotification)) { _ in
                    // Re-lock the app when it backgrounds (if App Lock is enabled).
                    AppLockManager.shared.lockIfEnabled()
                    // Leaving the app is when the Home Screen tile gets looked at, and the
                    // extension never fetches Holdings itself — so bring it up to date with
                    // the session being left (an edit's debounced refresh runs now rather than
                    // after suspension). Throttled, session-gated and held open by a
                    // background-task assertion inside the service.
                    WidgetRefreshService.shared.refreshOnBackground()
                }
        }
    }

    // MARK: - Appearance Configuration

    /// Raise `URLCache.shared` so `AsyncImage` actually caches.
    ///
    /// Every remote image in the app goes through the shared cache, whose default is
    /// sized for API JSON, not for artwork. The visible symptom was the book library:
    /// a `LazyVStack` recycles its cards, `AsyncImage` re-requests on identity change,
    /// and each scroll pass re-flashed gradient -> image.
    private func configureImageCache() {
        let memory = 32 * 1024 * 1024      // 32 MB
        let disk = 128 * 1024 * 1024       // 128 MB
        URLCache.shared = URLCache(memoryCapacity: memory, diskCapacity: disk)
    }

    /// Security audit IOS-SEC-1 (2026-12-21): builds before this one sent every API call through
    /// `URLSession.shared`, whose disk cache kept sign-in passwords (the stored request), refresh
    /// and access tokens, chat transcripts and holdings in Library/Caches/Cache.db. `APIClient`
    /// no longer caches; this purges what an older build left, once per install. The images in
    /// the same cache simply download again. Runs after `configureImageCache()`: the same store.
    private func purgeLegacyAPICacheOnce() {
        let key = "caydex.urlCache.legacyAPIPurge.v1"
        guard !UserDefaults.standard.bool(forKey: key) else { return }
        URLCache.shared.removeAllCachedResponses()
        UserDefaults.standard.set(true, forKey: key)
    }

    private func configureAppearance() {
        // Navigation bar appearance.
        // Bridged straight from the token: `AppColors.background` is a dynamic
        // UIColor underneath, so it keeps resolving per-trait through UIKit and
        // follows the window's appearance override (AppearanceManager).
        //
        // This used to re-declare F4F5F8/171B26 by hand here, which meant the
        // nav bar silently drifted from the page behind it whenever the token
        // changed. Read the token; never copy its hexes.
        let navAppearance = UINavigationBarAppearance()
        navAppearance.configureWithOpaqueBackground()
        navAppearance.backgroundColor = UIColor(AppColors.background)

        // Titles track the palette rather than UIColor.label, so nav copy and
        // screen copy are the same ink.
        let titleColor = UIColor(AppColors.textPrimary)
        navAppearance.titleTextAttributes = [.foregroundColor: titleColor]
        navAppearance.largeTitleTextAttributes = [.foregroundColor: titleColor]

        UINavigationBar.appearance().standardAppearance = navAppearance
        UINavigationBar.appearance().compactAppearance = navAppearance
        UINavigationBar.appearance().scrollEdgeAppearance = navAppearance

        // Tab bar. `UINavigationBarAppearance` was the ONLY UIKit proxy configured, and
        // the tab bar is the second-largest piece of persistent chrome in the app — it
        // took whatever a SwiftUI view happened to supply, with `UITabBarAppearance`
        // untouched. On iOS 15+ an unconfigured `scrollEdgeAppearance` is TRANSPARENT,
        // so content scrolling under the bar showed through it.
        //
        // Same discipline as above: read the tokens, never re-declare their hexes. They
        // are dynamic `UIColor`s underneath, so they keep resolving per-trait through
        // UIKit and follow the window override.
        let tabAppearance = UITabBarAppearance()
        tabAppearance.configureWithOpaqueBackground()
        tabAppearance.backgroundColor = UIColor(AppColors.tabBarBackground)

        for item in [tabAppearance.stackedLayoutAppearance,
                     tabAppearance.inlineLayoutAppearance,
                     tabAppearance.compactInlineLayoutAppearance] {
            item.normal.iconColor = UIColor(AppColors.textMuted)
            item.normal.titleTextAttributes = [.foregroundColor: UIColor(AppColors.textMuted)]
            item.selected.iconColor = UIColor(AppColors.primaryBlue)
            item.selected.titleTextAttributes = [.foregroundColor: UIColor(AppColors.primaryBlue)]
        }

        UITabBar.appearance().standardAppearance = tabAppearance
        UITabBar.appearance().scrollEdgeAppearance = tabAppearance
    }
}

// MARK: - Root View

/// Root view that handles auth state and navigation
struct RootView: View {
    @Environment(AppState.self) private var appState
    // No `AppLockManager` observation here any more: the lock is a `UIWindow` owned by the
    // manager, not a view in this tree. Observing it would re-render the root on every lock
    // transition for no reason. See the note where the overlay used to be.

    /// Read so the tree re-evaluates when the user's text size changes. NOT debug-only,
    /// unlike `colorScheme` below.
    ///
    /// `AppTypography`'s tokens are computed `static var`s that resolve through
    /// `UIFontMetrics` against the CURRENT content size category — so they produce the
    /// right size whenever a body runs, but nothing would make a body run. A view that
    /// only calls `.font(AppTypography.body)` declares no dependency on the type size, so
    /// SwiftUI has no reason to re-render it and the app would keep the sizes it launched
    /// with until something unrelated invalidated the view.
    ///
    /// Reading the value HERE puts that dependency at the root, so the whole tree
    /// re-evaluates once on a change. Deliberately not `.id(dynamicTypeSize)`, which would
    /// also work but would tear down and rebuild every view — dropping navigation state
    /// and scroll position because the user changed their text size.
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    #if DEBUG
    /// Read only to drive the DEBUG appearance probe below. Nothing observes trait
    /// changes otherwise (no `traitCollectionDidChange`, no `registerForTraitChanges`),
    /// so this is the only thing that can tell us whether a LIVE OS appearance flip
    /// reaches the app at all — the difference between an app bug and a harness that
    /// flipped the wrong simulator.
    ///
    /// Compiled out of release along with its `.onChange`: reading it here would
    /// otherwise add a colour-scheme dependency to the ROOT view, invalidating its
    /// body on every appearance flip for no shipping benefit.
    @Environment(\.colorScheme) private var colorScheme
    #endif
    /// One-time first-run disclaimer acknowledgement. See
    /// DisclaimerAcknowledgementView for why this exists.
    @AppStorage("has_acknowledged_disclaimers") private var hasAcknowledgedDisclaimers = false
    @AppStorage("has_completed_onboarding") private var hasCompletedOnboarding = false

    /// Destinations for the global error toast's action button.
    @State private var showPaywallFromError = false
    @State private var showSignInFromError = false

    /// Route the toast's action button to somewhere useful, then clear the error so the
    /// toast doesn't sit on top of the sheet it just opened.
    private func handleErrorAction(_ action: ErrorAction) {
        switch action {
        case .upgrade:
            appState.clearError()
            showPaywallFromError = true
        case .signIn:
            appState.clearError()
            showSignInFromError = true
        case .retry, .waitAndRetry, .waitForConnection, .goBack, .fixInput, .contactSupport:
            // No global destination: retry/back are owned by whichever screen raised the
            // error, and the rest are acknowledgements. Dismiss is the honest behaviour.
            appState.clearError()
        }
    }

    var body: some View {
        Group {
            // ONE branch renders RootContainerView, for all three signed-in/guest/restoring
            // states. This is a structural-identity requirement, not a style preference.
            //
            // SwiftUI gives each arm of a `switch` in a ViewBuilder its OWN identity
            // (`_ConditionalContent`). `.authenticated` used to be a separate arm from
            // `.unauthenticated, .restoring` even though both returned `RootContainerView()`,
            // so every auth transition swapped branches and SwiftUI tore the entire tree down
            // and rebuilt it. Signing in therefore reset the selected tab, every
            // NavigationStack's path, and every tab ViewModel's @StateObject — including the
            // ticker screen the user was reading when they were asked to sign in. It reads as
            // "the app threw me out and lost my place", and it fires on the single most
            // important conversion moment in the product.
            //
            // Same family as the `.loading`-destroys-the-sign-in-screen bug: the auth state
            // machine was right, the VIEW IDENTITY was wrong.
            //
            // Keep `.unknown`/`.loading` separate — that one SHOULD be a different view.
            if appState.auth.status == .unknown || appState.auth.status == .loading {
                // Launch / restore only. Never set from a rendered screen: doing so swaps the
                // root out mid-request and takes the presenting sheet with it.
                SplashView()
            } else if appState.auth.status == .unauthenticated {
                // 🔒 THE SIGN-IN WALL. This replaced "guest-first BY DESIGN: the app is fully
                // usable signed-out", which is the single largest behavioural reversal in the
                // app's history, so the reason is recorded here rather than in a commit message.
                //
                // FMP's signed Order Form grants End-User Display Rights — Exhibit A's
                // *Access-Restricted External Display* — permitting their data only "through
                // the Licensee's authenticated platform". Public External Display was priced
                // and DECLINED on 2026-09-04. Nearly every screen in this app is FMP data, so
                // a signed-out session has nothing it is licensed to render.
                //
                // `SignInView` is used directly rather than wrapped: it already carries
                // email/password, Sign in with Apple, Google, sign-up and forgot-password, it
                // has no cancel affordance to hide, and its `.onChange(of: isAuthenticated)`
                // dismiss is simply inert at the root.
                SignInView()
            } else {
                // `.authenticated` AND `.restoring` — one arm, deliberately.
                //
                // ⚠️ `.restoring` MUST NOT fall into the wall above. It means "we hold a
                // credential we could not yet validate", which happens on every cold launch on
                // a flaky network. Routing it to `SignInView` would show a login screen to a
                // user who IS signed in, and worse, invite them to sign in again while a
                // perfectly good session was still being restored.
                //
                // Keeping these two in the SAME arm is also what preserves view identity across
                // a reconnect: SwiftUI gives each ViewBuilder branch its own
                // `_ConditionalContent` identity, so splitting them would tear the tree down
                // and reset the selected tab and every ViewModel each time the session healed.
                RootContainerView()
            }
        }
        #if DEBUG
        .onChange(of: colorScheme) { _, scheme in
            AppearanceProbe.dump("colorScheme→\(scheme)")
        }
        #endif
        .overlay {
            // Global error toast
            if let error = appState.currentError {
                ErrorToastView(
                    error: error,
                    onDismiss: { appState.clearError() },
                    onAction: { handleErrorAction($0) }
                )
            }
        }
        // The toast's action button used to call onDismiss for EVERY action, so the
        // "Upgrade" button on an INSUFFICIENT_CREDITS error (402, action: "upgrade")
        // just closed the toast — the one moment a user is most ready to pay. Same for
        // "Sign In" on a 401. Both now actually go somewhere.
        // A 402 INSUFFICIENT_CREDITS lands here. It goes to Buy Credits rather than the
        // subscription paywall: the user was mid-action and wants to finish it, and a one-tap
        // top-up unblocks them in seconds where a $14.99/mo commitment is where they bounce.
        // BuyCreditsView carries a "See plans" button, so the subscription stays discoverable
        // without being forced.
        .sheet(isPresented: $showPaywallFromError) {
            BuyCreditsView()
                .environment(\.appState, appState)
        }
        .sheet(isPresented: $showSignInFromError) {
            SignInView()
                .environment(appState)
        }
        // The shared "this needs an account" prompt. Presented once, here, so any call site in
        // the app can raise it via `appState.requestSignIn(for:)` without owning presentation
        // state or a route to the navigation tree.
        .sheet(item: Binding(
            get: { appState.signInPrompt },
            set: { appState.signInPrompt = $0 }
        )) { prompt in
            SignInRequiredSheet(feature: prompt.feature)
                .environment(appState)
        }
        // A widget or push tap takes all three down, like every other presentation. Nothing here
        // is lost: closing Buy Credits or either sign-in sheet is the user's own "Not now", and a
        // purchase or sign-in already sent finishes on its own. It cannot open a door the wall
        // shuts either — the teardown runs only from `ContentView`, which exists only past the
        // sign-in wall, so a signed-out user's link still waits for `SignInView` (auth.md §1a).
        .onPresentationReset {
            showPaywallFromError = false
            showSignInFromError = false
            appState.signInPrompt = nil
        }
        .overlay {
            // Global toast messages
            if let toast = appState.toastMessage {
                ToastView(message: toast)
            }
        }
        .overlay {
            // First-run disclaimer acknowledgement. Above normal content but BELOW the
            // App Lock cover — a locked app must not leak content behind this sheet.
            // Not shown while auth state is still resolving (splash), so it doesn't
            // flash over the launch screen.
            if !hasAcknowledgedDisclaimers, appState.auth.status != .unknown,
               appState.auth.status != .loading {
                DisclaimerAcknowledgementView()
                    .transition(.opacity)
                    .zIndex(900)
            }
        }
        .overlay {
            // First-run onboarding, STRICTLY AFTER the disclaimer — legal first, then
            // product. Same z-band (below the App Lock cover) and the same guard
            // against showing over the splash while auth resolves.
            //
            // Its only job is capturing a few tickers: a populated watchlist is what
            // makes Updates, the personalized Home strip, and push relevant at all.
            // Skippable on every page.
            // ⚠️ `isAuthenticated` is load-bearing, not tidiness. Onboarding PUTs the investor
            // profile (`OnboardingViewModel.putProfile` → `updateMyInvestorProfile`), which is
            // `.signInRequired` now. Running it over the sign-in wall would mean `APIClient`
            // refuses the PUT before it leaves the device and every answer is dropped silently
            // — the user fills in five pages and nothing is saved. Gate order is therefore
            // disclaimer → SIGN-IN → onboarding.
            if hasAcknowledgedDisclaimers, !hasCompletedOnboarding,
               appState.auth.isAuthenticated,
               appState.auth.status != .unknown, appState.auth.status != .loading {
                OnboardingView()
                    .transition(.opacity)
                    .zIndex(890)
            }
        }
        // ⚠️ NO App Lock overlay here, deliberately.
        //
        // It used to be `.overlay { if appLock.isLocked { AppLockView().zIndex(1000) } }`, and
        // that could not work: a `.fullScreenCover` / `.sheet` is a separate presented
        // UIViewController drawn ABOVE this whole hierarchy, and `zIndex` only orders siblings
        // WITHIN a hierarchy. So the lock rendered behind every modal in the app — background
        // the app with Account or Cay AI chat open, return, and the content sat there readable.
        // The privacy control failed open in the ordinary case.
        //
        // `AppLockManager` now owns a `UIWindow` at `.alert + 1`. See the header of that file.
    }
}

// MARK: - Splash View

struct SplashView: View {
    var body: some View {
        ZStack {
            AppColors.background
                .ignoresSafeArea()

            VStack(spacing: 20) {
                CaydexLogoMark(size: 160)

                ProgressView()
                    .tint(AppColors.primaryBlue)
            }
        }
    }
}

// MARK: - Error Toast View

struct ErrorToastView: View {
    let error: AppError
    let onDismiss: () -> Void
    /// Invoked by the action button. Separate from `onDismiss` so an actionable error
    /// (Upgrade, Sign In) can route somewhere instead of silently closing.
    var onAction: ((ErrorAction) -> Void)? = nil

    var body: some View {
        VStack {
            Spacer()

            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .foregroundColor(AppColors.bearish)

                    Text(error.title)
                        .font(AppTypography.headingSmall)
                        .foregroundColor(AppColors.textPrimary)

                    Spacer()

                    Button(action: onDismiss) {
                        Image(systemName: "xmark")
                            .foregroundColor(AppColors.textSecondary)
                    }
                }

                Text(error.message)
                    .font(AppTypography.body)
                    .foregroundColor(AppColors.textSecondary)

                if error.suggestedAction != .fixInput {
                    Button {
                        if let onAction {
                            onAction(error.suggestedAction)
                        } else {
                            onDismiss()
                        }
                    } label: {
                        Text(error.suggestedAction.buttonTitle)
                            .font(AppTypography.bodyEmphasis)
                            .foregroundColor(AppColors.primaryBlue)
                    }
                }
            }
            .padding()
            .cardSurface(cornerRadius: AppCornerRadius.large, elevation: .raised)
            .padding(.horizontal)
            .padding(.bottom, 100) // Above tab bar
        }
        .transition(.move(edge: .bottom).combined(with: .opacity))
        .animation(.spring(), value: error.id)
    }
}

// MARK: - Toast View

struct ToastView: View {
    let message: ToastMessage

    var body: some View {
        VStack {
            Spacer()

            HStack {
                Image(systemName: iconName)
                    .foregroundColor(iconColor)

                Text(message.message)
                    .font(AppTypography.body)
                    .foregroundColor(AppColors.textPrimary)
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 12)
            .cardSurface(cornerRadius: AppCornerRadius.pill, elevation: .raised)
            .padding(.bottom, 100)
        }
        .transition(.move(edge: .bottom).combined(with: .opacity))
    }

    private var iconName: String {
        switch message.type {
        case .success: return "checkmark.circle.fill"
        case .error: return "exclamationmark.circle.fill"
        case .info: return "info.circle.fill"
        case .warning: return "exclamationmark.triangle.fill"
        }
    }

    private var iconColor: Color {
        switch message.type {
        case .success: return AppColors.bullish
        case .error: return AppColors.bearish
        case .info: return AppColors.primaryBlue
        case .warning: return AppColors.neutral
        }
    }
}
