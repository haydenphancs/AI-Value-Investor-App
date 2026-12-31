//
//  AppState.swift
//  ios
//
//  Global Application State - Single Source of Truth
//
//  Architecture Decision:
//  Using @Observable (iOS 17+) for global state instead of:
//  - EnvironmentObject: Requires @Published boilerplate
//  - Singleton: Hard to test, implicit dependencies
//  - Full DI Container: Overkill for solo developer
//
//  Benefits:
//  - Simple, no boilerplate
//  - Automatic UI updates
//  - Easy to pass via Environment
//  - Works with existing @StateObject ViewModels
//

import SwiftUI
import Combine
import UserNotifications
import AuthenticationServices
import OSLog

// MARK: - Global App State

/// Central state container for data that needs to be shared across the app.
/// Injected via `.environment()` at the app root.
///
/// Usage in Views:
/// ```swift
/// struct MyView: View {
///     @Environment(AppState.self) private var appState
///     var body: some View {
///         Text("Credits: \(appState.user.credits)")
///     }
/// }
/// ```
///
/// Usage in ViewModels:
/// ```swift
/// @MainActor
/// class MyViewModel: ObservableObject {
///     private let appState: AppState
///     init(appState: AppState) {
///         self.appState = appState
///     }
/// }
/// ```
@Observable
@MainActor
final class AppState {

    // MARK: - Sub-States

    /// Authentication state
    var auth = AuthState()

    /// Current user state (profile, credits, tier)
    var user = UserState()

    /// Watchlist and tracked stocks
    var watchlist = WatchlistState()

    /// Research reports state
    var research = ResearchState()

    // MARK: - Global UI State

    /// Network connectivity status
    var isOnline: Bool = true

    /// Global loading indicator
    var isLoading: Bool = false

    /// Global error to display
    var currentError: AppError?

    /// Toast message to display
    var toastMessage: ToastMessage?

    /// Pending "this needs an account" prompt, presented once at the app root.
    ///
    /// Held on AppState rather than per-screen so that ANY call site — a ViewModel, a
    /// singleton service, a deeply nested row — can ask for sign-in without owning
    /// presentation state or a path back to the navigation tree.
    var signInPrompt: SignInPrompt?

    /// Whether the global Cay AI chat cover is up, presented once by `ContentView`.
    ///
    /// Here for the same reason as `signInPrompt` above: the chat door now lives in
    /// `GlobalHeaderView`, which four different tab headers embed, and none of them owns the
    /// presentation state or a path to the tab shell that does. A flag on AppState lets any of
    /// them ask without threading a binding through four header organisms.
    var isAIChatPresented: Bool = false

    /// A notification the user TAPPED from outside the app, consumed by `ContentView`, which
    /// presents its DETAIL screen.
    ///
    /// This used to be `pendingPushRoute: NotificationRoute` — a destination — and a tap
    /// opened the ticker or report screen directly, so the alert's own words were gone the
    /// moment it was tapped. It now carries the notification itself; the destinations are
    /// offered on the detail screen, the same one Tracking → Alerts opens for its rows.
    /// Two kinds skip the detail, from either door: a finished report opens the report, and an
    /// earnings result opens its live results (`AlertDestination.liveResultsDestination`).
    ///
    /// Device-global with no user id, so it is cleared in `discardDataForEndedSession()`.
    var pendingPushNotification: PushedNotification? {
        didSet {
            guard pendingPushNotification != nil else { return }
            pushParkedAt = Date()
            pushParkedAtWall = auth.status == .unauthenticated
            pushParkedFor = pendingPushNotification?.recipientTag
        }
    }

    /// When, and whether at the sign-in wall, the push above was tapped.
    @ObservationIgnored private var pushParkedAt = Date.distantPast
    @ObservationIgnored private var pushParkedAtWall = false
    /// The account the push above was SENT to (`PushRecipientTag`; nil from a server that predates
    /// the tag). Read after the push is consumed (`canOpenParkedPush` runs after the clear), so it
    /// is written only here, from the push itself.
    @ObservationIgnored private var pushParkedFor: String?
    /// Whose session ended last in this process. In memory only. Sticky on purpose: an UNTAGGED push
    /// parked at the sign-in wall stays that account's (`canOpenParkedPush`; a tagged push names its
    /// own account, `pushParkedFor`). Never a sign-in this process
    /// adopted without its profile: that one never registered this phone for pushes (a best guess
    /// across a relaunch: `stampOrLaunchOwner`).
    @ObservationIgnored private var endedSessionUserId: String?
    /// Whose session is ending RIGHT NOW: set by every session end's `lastAuthenticatedUserId = nil`
    /// (nil when nobody can be named) and consumed by the discard that follows it. The Learn keep
    /// reads this, never the sticky id above: that one named an account whose session ended
    /// EARLIER, and its next sign-in uploaded another person's lessons (review 2026-12-22).
    @ObservationIgnored private var endingSessionOwner: String?
    /// The account of a sign-in this process adopted whose profile read then failed
    /// (`settleSessionWithoutProfile` → `.restoring`). No fan-out ran, so no stamp names it, and no
    /// launch read did either: `deviceStoresOwner`'s last answer, so what that account finishes
    /// before its profile loads is kept for it (review 2026-12-22). The FIRST such sign-in since the
    /// stores were emptied holds it, since the stores hold its work; the session-end funnel clears it.
    @ObservationIgnored private var adoptedSessionOwner: String?
    /// True only while `signOutAfterAccountDeletion` runs its `signOut()`: the session ending there
    /// belongs to a DELETED account, whose Learn progress is never kept (`discardDataForEndedSession`).
    /// Main actor and synchronous, so nothing else runs while it is set.
    @ObservationIgnored private var endingDeletedAccount = false

    /// The account signed in here was just deleted: the sign-in page says so, where it used to say
    /// "Welcome back". Until somebody signs in, or another session ends. In memory only: saved, it
    /// would greet whoever opens this phone next.
    private(set) var showsAccountDeleted = false

    /// Whose push this is, judged against the account signed in NOW (`PushRecipientVerdict`,
    /// auth.md §7). Only an `.authenticated` profile names that account: a sign-in never resets
    /// the profile (only a session end does), so in `.restoring` it can still be an earlier
    /// session's while another account's credential heals. A tagged push is `.unconfirmed` there.
    func pushRecipient(_ sentTo: String?) -> PushRecipientVerdict {
        let account = auth.status == .authenticated ? user.profile?.id : nil
        return PushRecipientVerdict.of(sentTo: sentTo, signedInAccount: account)
    }

    /// Whose push it is cannot be told yet, so it stays parked until the session settles.
    /// A TAGGED push waits for a confirmed account wherever it was tapped (a cold launch from the
    /// tap included: it opens once `.authenticated`). An untagged one (a server from before the
    /// tag) keeps the old guess: tapped at the sign-in wall, the new session's profile unread.
    var parkedPushAwaitsIdentity: Bool {
        if pushParkedFor != nil { return pushRecipient(pushParkedFor) == .unconfirmed }
        return pushParkedAtWall && endedSessionUserId != nil && user.profile == nil
    }

    /// Whether the parked push may still open.
    ///
    /// A tagged push opens only inside the account it was sent to: this phone's device row can
    /// outlive its account's session (a detach needs a live credential, and some session ends send
    /// none), so an alert can arrive for an account that no longer owns the phone. An untagged one
    /// keeps the best guess below:
    /// one tapped at the sign-in wall waits for whoever signs in next, hours later it is a
    /// surprise, and for a DIFFERENT account it is the previous user's alert. Aged from the TAP,
    /// never the delivery: an hours-old alert tapped just now must open.
    func canOpenParkedPush(now: Date = Date()) -> Bool {
        guard now.timeIntervalSince(pushParkedAt) <= PendingDeepLink.maxAge else {
            print("ℹ️ [AppState] parked push dropped: tapped too long ago")
            return false
        }
        switch pushRecipient(pushParkedFor) {
        case .signedInAccount:
            return true
        case .anotherAccount:
            print("ℹ️ [AppState] parked push dropped: it was sent to another account")
            return false
        case .unconfirmed:
            print("ℹ️ [AppState] parked push dropped: whose push it is was not known")
            return false
        case .untagged:
            break
        }
        guard pushParkedAtWall, let ended = endedSessionUserId else { return true }
        guard user.profile?.id == ended else {
            print("ℹ️ [AppState] parked push dropped: tapped before a different account signed in")
            return false
        }
        return true
    }

    /// Ticker the Research tab should open pre-filled, consumed by `ContentView`.
    ///
    /// The "AI Deep Research" button lives on a detail screen that is pushed, covered or
    /// presented from ~14 different places, none of which can reach the Research tab's
    /// `ResearchViewModel` — it is a `@StateObject` private to `ResearchViewWithBinding`.
    /// This used to travel as an injected `onNavigateToResearch` closure, which exactly ONE
    /// call site supplied; everywhere else the button silently fell back to opening a chat.
    /// Parking the intent here is the same shape as `pendingPushNotification` above and works from
    /// every entry point without threading an argument through the whole view tree.
    ///
    /// Carries the ticker only — it PRE-FILLS the target and never starts a generation, so a
    /// tap can't spend 20 credits the user didn't choose to spend.
    ///
    /// Device-global with no user id, so it is cleared in `discardDataForEndedSession()`.
    var pendingResearchTicker: String?

    /// "Run Again" on a report (`TickerReportView`) and the "yes" to a `RepeatPurchase`, consumed by
    /// `ResearchViewWithBinding`, which runs it through the same `generateAnalysis()` the Generate
    /// button does and lands on Reports.
    ///
    /// Same reason to be parked here as `pendingResearchTicker`: the report screen is presented
    /// from the Reports list and from notification covers on other tabs, none of which can reach
    /// the Research tab's `ResearchViewModel`. Unlike that one, this SPENDS — the run it starts
    /// is charged like any Generate — so it carries the account that tapped.
    ///
    /// Device-global, so it is cleared in `discardDataForEndedSession()`: one left behind must
    /// never run for the next account.
    var pendingResearchRerun: ResearchRerunRequest?

    /// A price move's "Read the news" (`AlertDestination.Target.updates`), parked by
    /// `AlertDestinationCover` and consumed by `ContentView`, which switches to the Updates tab on
    /// that ticker's chip — the widget's `openUpdatesTicker` path (owner, 2026-11-27).
    ///
    /// Parked for `pendingResearchTicker`'s reason: the alert detail sheets live on other tabs
    /// (Alerts) and in the shell (a tapped push), and none of them can reach the tab selection.
    /// Consume-and-clear, one owner.
    ///
    /// Device-global, so it is cleared in `discardDataForEndedSession()`: one left behind must
    /// never move the next account onto the ended account's ticker.
    var pendingUpdatesFocus: UpdatesTickerFocus?

    /// A Home Screen widget tap (`caydex://ticker/<SYMBOL>` or `caydex://updates/market`),
    /// parked by `iosApp`'s `.onOpenURL` and consumed by `ContentView`, which opens that
    /// asset's detail screen or the Updates tab's Market chip.
    ///
    /// Parked because the URL usually arrives before anything could show it. A cold launch
    /// delivers it during the splash, and a signed-out tap delivers it behind the sign-in wall
    /// (`ContentView` does not exist there). Parking is what turns a signed-out tap into "sign
    /// in, then land on what you tapped". See `DeepLinkRouter`.
    ///
    /// ⚠️ Deliberately NOT cleared in `discardDataForEndedSession()`, unlike the two intents
    /// above. A parked tap is the CURRENT holder's request, not the ended account's data. The
    /// commonest way to reach that funnel with one parked is a widget tap that cold-launches
    /// on an expired session, which goes restore → dead credential → wall. Clearing it there
    /// would drop the tap in exactly the flow parking exists for. `PendingDeepLink.maxAge`
    /// bounds how long it may wait instead.
    var pendingDeepLink: PendingDeepLink?

    /// Bumped when a screen needs everything presented ABOVE the tab bar taken down.
    ///
    /// `pendingResearchTicker` gets the user to the right tab; this is what lets them SEE it.
    /// `dismiss()` closes exactly one presentation level, and the detail screens are routinely
    /// two covers deep (Home has no root `NavigationStack`, so every Home destination is modal:
    /// theme → ticker, signals → ticker, search → ticker). Dismissing one level switched the tab
    /// behind a cover that was still on screen, which reads as the button doing nothing.
    ///
    /// A MONOTONIC TOKEN, deliberately — not a `Bool`, and not `pendingResearchTicker` itself.
    /// Every other intent here is consumed-and-cleared by exactly one owner; an observer that
    /// piggybacked on such a value would race that clear (the "ONE OWNER PER ROUTE KIND" hazard
    /// documented in `ContentView`). A value that only ever increases has no clear to race, so
    /// any number of observers can react to the same bump.
    ///
    /// Observers are the five tab ROOTS, via `.onPresentationReset` — clearing a root's own
    /// presentation state unwinds every cover nested beneath it in one go, so a screen presented
    /// three deep needs no code of its own. Views a root reaches WITHOUT one of those covers (its
    /// header, a kept push, `RootView`'s sheets) observe it too; see `PresentationReset`.
    ///
    /// ⚠️ **Deliberately NOT reset in `discardDataForEndedSession()`**, unlike every `pending*`
    /// field above. Those are parked INSTRUCTIONS that fire later, so one left behind executes
    /// against the next account. A bump here is consumed synchronously by every mounted observer
    /// in the same runloop — there is no residue to inherit, so a reset buys nothing. It also
    /// costs something: `= 0` would be the only DECREMENT in the system, and a decrement is a
    /// change, so it would be the one thing capable of tearing down a presentation at sign-out —
    /// including the Account cover the user is signing out from. `PresentationReset` guards
    /// `newValue > oldValue` as insurance in case someone re-adds one.
    private(set) var presentationResetToken: Int = 0

    /// Take down everything presented above the tab bar. See `presentationResetToken`.
    func dismissAllPresentations() {
        presentationResetToken &+= 1
    }

    /// Unread notification count, for the tab-bar badge.
    ///
    /// Device-global (no user id), so it MUST be reset in `discardDataForEndedSession()`
    /// — otherwise the next account to sign in on this phone inherits the previous
    /// user's badge. Same bug class as the four Learn stores and `WhaleService`.
    var unreadNotificationCount: Int = 0

    /// Broadcast an authoritative unread count from wherever it was last observed, and
    /// write it to the APP-ICON badge.
    ///
    /// Posted as a Notification rather than written directly because the inbox ViewModel
    /// is not `@Observable` and has no AppState reference; `iosApp` observes this and
    /// updates the badge. Keeps the ViewModel free of a global lookup (ios-swiftui.md:
    /// dependencies arrive via `init`, never a singleton reach-through).
    ///
    /// ⚠️ THE ONE WRITER OF THE ICON BADGE. `setBadgeCount` used to live in
    /// `AppDelegate.syncBadge` and nowhere else, which meant it ran only when a push
    /// ARRIVED. Reading the inbox took the other path — this method — which drove the
    /// tab-bar badge alone. So three pushes lit up a "3" on the app icon that survived
    /// opening the app, reading every one of them and marking them read on the server:
    /// only the next push could change the number. Both paths already call this, so
    /// putting the write here makes the icon agree with the inbox by construction.
    static func notificationUnreadDidChange(_ count: Int) {
        NotificationCenter.default.post(
            name: .caydexNotificationUnreadChanged,
            object: nil,
            userInfo: ["count": count]
        )
        // `count == 0` is the meaningful case — it CLEARS the badge — so no falsiness
        // guard here. Negative would be rejected by iOS with an error.
        UNUserNotificationCenter.current().setBadgeCount(max(0, count)) { error in
            guard let error else { return }
            #if DEBUG
            print("⚠️ [Push] setBadgeCount failed: \(error.localizedDescription)")
            #endif
        }
    }

    // MARK: - Services (Injected)

    private(set) var apiClient: APIClient!
    private(set) var authService: AuthService!

    // MARK: - Initialization

    init() {
        // Services will be set up in configure()
    }

    /// Adopt a newly granted entitlement without waiting for a relaunch.
    ///
    /// Re-reads BOTH the profile (for `tier`) and the credit balance. `refreshCredits()` alone
    /// is not enough: `user.tier` is only ever assigned in `applyProfile`, so after a purchase
    /// the credits would update while the tier badge, paywall highlighting, and
    /// `canGenerateResearch` all still said Free.
    func refreshEntitlement() async {
        let identity = identityGeneration
        do {
            let profile = try await apiClient.request(
                endpoint: .getCurrentUser, responseType: UserProfile.self
            )
            guard isStillSignedIn(as: identity) else { return }
            applyProfile(profile)
        } catch {
            guard isStillSignedIn(as: identity) else { return }
            // Release-visible. A stale tier after a purchase is a paid-for entitlement the user
            // cannot see, and a DEBUG-only print made that undiagnosable in production.
            Analytics.shared.track(.backgroundSyncFailed, [
                "op": .string("entitlement_refresh"),
                "code": .string(AppError.from(error).analyticsCode),
            ])
            #if DEBUG
            print("⚠️ [AppState] entitlement profile refresh failed: \(AppError.from(error).message)")
            #endif
        }
        await refreshCredits()
    }

    /// Whether the session a request was sent for is still the one on this device. A sign-out
    /// does not cancel a request already on the wire, and a late answer re-applied the ended
    /// account's email and plan, and bound the cleared on-device snapshots to it again.
    private func isStillSignedIn(as identity: Int) -> Bool {
        identity == identityGeneration && auth.status != .unauthenticated
    }

    /// Configure services - called from App entry point
    func configure(apiClient: APIClient, authService: AuthService) {
        self.apiClient = apiClient
        self.authService = authService
        // A sign-in that a newer one or a sign-out overtook adopts nothing (`AuthService`), and this
        // is how it knows: the generation each sign-in and `signOut` move when they begin.
        authService.signInGeneration = { [weak self] in self?.credentialGeneration ?? 0 }

        // Adopt a purchase as soon as the backend records it. StoreKitService posts this from
        // the single funnel that covers interactive purchases AND Transaction.updates replays;
        // it holds no AppState reference, and injecting one would mean editing iosApp.swift.
        NotificationCenter.default.addObserver(
            forName: .caydexEntitlementChanged, object: nil, queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in await self?.refreshEntitlement() }
        }

        // Sign in with Apple can be revoked from outside the app at any time (SOC-04): re-check
        // on every foreground, and the moment iOS says a credential was revoked. Both are cheap
        // no-ops unless the current session came in with Apple. (The cold launch is covered by
        // `establishAuthenticatedSession`: this observer is not registered yet when the launch's
        // own didBecomeActive arrives.)
        NotificationCenter.default.addObserver(
            forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in await self?.checkAppleCredentialState(trigger: "foreground") }
            // A Terms acceptance a sign-in could not send (offline, 503) is retried here, and
            // only for the account it belongs to (`TermsAcceptanceRecorder`, migration 218).
            Task { @MainActor [weak self] in
                await TermsAcceptanceRecorder.shared.flush(for: self?.user.profile?.id)
            }
            // The Saturday summary's record: a warm app reaches no sign-in or heal, so a kept
            // OFF (or a lost ON) would otherwise wait for the next one — days, while the server
            // keeps writing paid summaries. Self-gating: signed in only; ON throttled.
            Task { @MainActor in PortfolioDigestScheduleSync.shared.sessionReady() }
        }
        NotificationCenter.default.addObserver(
            forName: ASAuthorizationAppleIDProvider.credentialRevokedNotification, object: nil, queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in await self?.checkAppleCredentialState(trigger: "revoked-notification") }
        }

        // Announce connectivity so a session can heal the moment the network comes back.
        NetworkMonitor.shared.start()
        NotificationCenter.default.addObserver(
            forName: NetworkMonitor.didRestoreNotification, object: nil, queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.isOnline = true
                await self?.restoreSessionIfNeeded(trigger: "network-restored")
                // Back online: a report that failed offline goes now, not at the next sign-in.
                // After the restore, so a healed session counts; a repeat of the heal's own
                // resend is skipped once that one landed.
                PortfolioDigestScheduleSync.shared.sessionReady()
            }
        }

        // Restore auth state from keychain.
        //
        // ⚠️ THE TOKEN IS ARMED BEFORE ANYTHING ELSE IN THIS TASK, and that ordering is
        // load-bearing for correctness, not just for speed.
        //
        // `configure()` cannot await — it is called from the root `.task` — so it can only
        // SPAWN the restore. Meanwhile `ContentView` opacity-mounts all five tabs at once,
        // so their ViewModels and `.task` triggers fire immediately, and `restoreSession`
        // did not arm the credential until after it had already set `.restoring` and
        // suspended on the network. Every request issued in that window went out with NO
        // bearer — and most of them are `.guestAllowed`, which the backend ANSWERS by
        // resolving the caller to their per-install guest partition rather than refusing.
        //
        // So a signed-in user's launch fetched a stranger's empty data: an empty watchlist,
        // no portfolios, and — because `/widget/portfolio-mover` degrades an empty holdings
        // list to the market payload — market movers written into the "My Holdings" widget
        // slot. The identity-change reload then replaced it all a second later, which is
        // both the visible flash AND most of the duplicate traffic in a launch log.
        //
        // Arming first makes those same first requests authentic. A token that turns out to
        // be expired is not a new problem: it 401s and `APIClient`'s single-flight refresh
        // interceptor handles it, which is the designed path. `enterRestoringWindow` still
        // DISARMS deliberately on a transient failure — that divergence is intact.
        Task {
            // ONE Keychain read for the whole launch, made OFF the main thread.
            //
            // This Task runs on the MAIN actor, and a Keychain read is a synchronous
            // `SecItemCopyMatching`, a round trip to securityd. The launch used to make one five
            // times before Home's first frame (the arm, the widget gate, the snapshot owner,
            // Home's prime and the restore), so a stalled securityd froze the splash for as long
            // as the stall lasted, the way a stalled `stat()` on this path did (Sentry
            // CAYDEX-APPLE-IOS-S, 7 s). Awaited here, the splash stays live while it runs, and
            // every launch consumer below takes THIS value. `performRestore` reads again, off
            // main as well, on purpose (see there).
            //
            // FIRST, before that read: a fresh install drops the session tokens an EARLIER
            // install left behind (they outlive the app), so a deleted-and-reinstalled app never
            // silently signs the previous account back in (SEC-8). An update keeps its session;
            // `purgeSessionLeftByAnEarlierInstall` says how it tells the two apart. Before the
            // widget publish below on purpose — that publish is the trace it looks for.
            await authService.purgeSessionLeftByAnEarlierInstall()
            let launchGeneration = credentialGeneration
            let launchToken = await authService.loadStoredToken()
            await primeStoredCredential(launchToken, readUnder: launchGeneration)

            // Seed the widget on COLD LAUNCH, from HERE rather than from `iosApp`.
            //
            // `didBecomeActive` covers returning to the foreground but races the first frame
            // on a cold start (verified: a launch-only run produced 20+ requests and ZERO
            // widget fetches), so a freshly installed widget sat on its placeholder until the
            // user backgrounded and returned. It therefore has to fire at launch — and AFTER
            // the token is armed, which `iosApp` cannot sequence because `configure()` cannot
            // await. Both widget routes are `.signInRequired`, so a call made before the arm is
            // refused by `APIClient` before it leaves the device: a wasted run, not a result.
            //
            // One line later here, that is simply sequenced. `onAuthenticated` still forces a
            // refresh once the identity fully settles, which now also survives landing
            // mid-flight (see `WidgetRefreshService.forcedRefreshPending`).
            //
            // `markCredentialReady()` also releases the gate that suppresses any EARLIER
            // refresh. `UIApplication.didBecomeActiveNotification` is delivered before the
            // root `.task` reaches `configure()`, so `iosApp`'s foreground trigger fires
            // first on every cold launch.
            // Tell the widget extension which backend to call. It cannot use APIConfig
            // (app-target only, and in DEBUG it depends on a localhost probe that lives
            // in this process), so the app publishes the resolved URL into the App
            // Group. Written on every launch, not just when it changes, because writing
            // the production URL is what CLEARS a stale localhost override left behind
            // by a debug run — which would otherwise strand the widget on a dead port.
            //
            // Both App Group calls run OFF the main thread: an App Group read or write is a
            // cfprefsd round trip, and a stalled cfprefsd must not freeze the splash any more
            // than securityd may. Awaited, so they still finish before the seed below.
            let widgetBaseURL = ServerEnvironmentManager.shared.resolvedBaseURL ?? APIConfig.baseURL
            await Task.detached(priority: .userInitiated) {
                WidgetAPIConfig.publishBaseURL(widgetBaseURL)
                // Move a pre-v2 App Group snapshot into the per-mode keys BEFORE the seed writes:
                // the seed lands in the v2 slots, and an unowned v1 holdings snapshot must not
                // survive to be shown under whoever signs in next.
                WidgetSnapshotStore.migrateLegacyIfNeeded()
            }.value
            // The widget's SESSION gate opens here only for a stored credential: a signed-out
            // launch has no session to refresh for. Opened BEFORE the credential gate and the
            // seed, or the seed would be dropped. A dead credential closes it again (the
            // dead-refresh discard); a sign-in opens it in `onAuthenticated`.
            if launchToken != nil {
                WidgetRefreshService.shared.openSession()
            }
            WidgetRefreshService.shared.markCredentialReady()
            WidgetRefreshService.shared.refresh(identity: identityGeneration)

            // Bind the Updates and Tracking snapshots to the stored account — bind only, no read
            // and no await, so Home's first frame pays nothing for them. Each tab reads its file
            // lazily at mount (`prepare`), after Home has painted. Bound HERE, before the restore,
            // because `applyProfile`'s `bindOwner` (nil → this account) would otherwise delete
            // the file before anything read it. No credential → both files are deleted.
            // ⚠️ Spelled through `storedCredentialSubject(of:)`, never the inline closure form
            // Home's prime uses below: Home's guard mutates the FIRST copy of that expression.
            let accountSnapshotOwner = storedCredentialSubject(of: launchToken)
            UpdatesFeedSnapshotStore.shared.bindLaunchOwner(ownerUserId: accountSnapshotOwner)
            TrackingSnapshotStore.shared.bindLaunchOwner(ownerUserId: accountSnapshotOwner)
            // The stock detail screen's per-ticker snapshots, on the same rule.
            TickerDetailSnapshotStore.shared.bindLaunchOwner(ownerUserId: accountSnapshotOwner)
            // And WHOSE per-account choices a `.restoring` window records (the Portfolio
            // Insights switch, the Saturday summary's OFF) before `/users/me` answers — read
            // through `AppActions.restoringAccountId`. Only for the credential this launch read:
            // a sign-in that landed during the read owns the session (as `primeStoredCredential`).
            if launchGeneration == credentialGeneration {
                launchCredentialRead = accountSnapshotOwner.map { (subject: $0, generation: launchGeneration) }
            }

            // Load the stored account's last Home dashboard BEFORE the restore runs.
            //
            // ⚠️ ORDER. `performRestore` publishes `.restoring`, and that publish is what mounts
            // the tab tree — `HomeDashboardViewModel` seeds itself from the store in its init.
            // Primed any later, the first frame is the skeleton and the snapshot is wasted.
            // After the widget seed so those requests leave first. The owner is the stored
            // token's `sub` claim, read and never trusted for anything else (auth.md §8); no
            // credential means the file is deleted.
            await HomeDashboardSnapshotStore.shared.prime(
                ownerUserId: launchToken.flatMap { WidgetJWT.subject(of: $0) },
                apiClient: apiClient
            )

            await restoreSession(trigger: "launch")
        }
    }

    /// Arm `APIClient` with the stored credential, if there is one, before any request goes out.
    /// `token` is the launch's one off-main Keychain read.
    ///
    /// Deliberately does NOT touch `auth.status`: this says nothing about whether the session
    /// is valid, only that we hold something worth sending. `restoreSession` immediately
    /// follows and owns the validation — and owns clearing it if the credential is dead.
    ///
    /// `generation` is `credentialGeneration` from before the read. The read suspended, and a
    /// sign-in that landed meanwhile installed a NEWER credential: arming this one over it
    /// would strip that session's token off the client (auth.md §8).
    private func primeStoredCredential(_ token: String?, readUnder generation: UInt64) async {
        guard let token, generation == credentialGeneration else { return }
        await apiClient.setAuthToken(token)
    }

    /// The stored access token's `sub` claim — WHOSE snapshots this device may show — or nil.
    /// Takes the launch read's token and reads no Keychain itself. Read, never trusted for
    /// anything else (auth.md §8); it authenticates nothing.
    private func storedCredentialSubject(of token: String?) -> String? {
        guard let token else { return nil }
        return WidgetJWT.subject(of: token)
    }

    // MARK: - Session Healing

    /// Guards against concurrent restores. A foreground, a network-restore and a failed request
    /// can all fire within the same second; without this they would race three `/users/me`
    /// calls and three `onAuthenticated()` fan-outs.
    private var restoreTask: Task<Void, Never>?

    /// Backoff attempt counter, reset on any success or explicit sign-out.
    private var restoreAttempt: Int = 0

    /// Pending backoff retry, cancelled whenever a stronger trigger (foreground, network) fires.
    private var restoreBackoffTask: Task<Void, Never>?

    /// True when a credential is sitting in the Keychain but we are not signed in — i.e. the
    /// app is running tokenless when it shouldn't be. This is the condition the whole
    /// self-healing mechanism exists to resolve.
    ///
    /// `hasStoredToken` is `AuthService`'s in-memory mirror, never a Keychain read, so the heal
    /// triggers (foreground, network back, backoff, a refused request) and the view bodies that
    /// read this cost the main thread nothing. It used to be a synchronous `SecItemCopyMatching`.
    var hasUnusedStoredCredential: Bool {
        guard let authService else { return false }
        return authService.hasStoredToken && auth.status != .authenticated
    }

    /// Re-attempt a restore, but only when there is actually something to restore.
    ///
    /// Every trigger routes through here so the "is this worth doing" test lives in one place:
    /// a deliberate guest (no stored token) is never disturbed, and an already-authenticated
    /// session is never re-fetched.
    func restoreSessionIfNeeded(trigger: String) async {
        guard hasUnusedStoredCredential else { return }
        await restoreSession(trigger: trigger)
    }

    /// Single-flight session restore. Concurrent callers await the in-flight attempt rather than
    /// starting their own — the same shape as `APIClient.refreshInFlight`. `AppState` is
    /// `@MainActor`, so this check-and-set cannot interleave.
    func restoreSession(trigger: String) async {
        if let inFlight = restoreTask {
            // While a sign-in runs, the restore in flight began before it and is superseded by it:
            // it settles nothing, so this trigger would be lost. Recorded instead; `endSignInHold`
            // runs it once no sign-in is left (review 2026-12-24, items 3 and 5).
            if !signInsInFlight.isEmpty {
                restoreHeldForSignIn = true
                Self.signInHoldLog.notice("restore trigger \(trigger, privacy: .public) found a restore running during a sign-in (it settles nothing) — held for when the sign-in returns")
            }
            await inFlight.value
            return
        }
        let task = Task { @MainActor in
            await self.performRestore(trigger: trigger)
            // Cleared by the restore itself, before anything awaiting it resumes. Cleared after
            // `await task.value` instead, a trigger arriving in between joined a restore that had
            // already finished, and nothing ran for it.
            self.restoreTask = nil
        }
        restoreTask = task
        await task.value
    }

    /// Schedule the next bounded backoff attempt after a TRANSIENT failure.
    ///
    /// Bounded and capped: 2s, 8s, 30s, 120s, then every 300s. The point is that a token-holding
    /// user is never stranded for a whole app run — which is exactly what happened before,
    /// because restore ran once at launch and nothing ever tried again.
    private func scheduleRestoreBackoff() {
        restoreBackoffTask?.cancel()
        let delays: [UInt64] = [2, 8, 30, 120, 300]
        let seconds = delays[min(restoreAttempt, delays.count - 1)]
        restoreAttempt += 1

        restoreBackoffTask = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: seconds * 1_000_000_000)
            guard !Task.isCancelled else { return }
            // It has fired, so no retry is pending any more. `endSignInHold` reads this to decide
            // whether a session needs one; left set, a fired retry looked pending (item 7).
            self?.restoreBackoffTask = nil
            // Never joins the restore in flight (`restoreFresh`): one that began before a sign-in
            // exits at its generation guard and schedules nothing, so a retry that joined it left
            // `.restoring` with no retry until a foreground or network trigger (review 2026-12-25
            // #4, B4). One that fails for a temporary reason schedules its own retry, and then this
            // one starts nothing (`unlessRetryScheduled`, review #6).
            guard let self, self.hasUnusedStoredCredential else { return }
            await self.restoreFresh(trigger: "backoff", unlessRetryScheduled: true)
        }
    }

    private func cancelRestoreBackoff() {
        restoreBackoffTask?.cancel()
        restoreBackoffTask = nil
        restoreAttempt = 0
    }

    /// React to an auth failure the network layer could not recover from.
    ///
    /// Wired to `APIClient.setAuthFailureHandler` at the app root. The two cases are opposite on
    /// purpose — see `AuthFailure`.
    func handleAuthFailure(_ failure: AuthFailure) async {
        switch failure {
        case .signInRequired:
            // A request went out tokenless on a route that needs an account. If we DO hold a
            // credential, the client is running without it — heal rather than prompt.
            await restoreSessionIfNeeded(trigger: "auth-required-response")

        case .credentialRejected:
            // While a sign-in runs, the credential that failed may be the PREVIOUS one, and the
            // Keychain may already hold the new one: ending "the session" here deleted the new
            // account's tokens, and the sign-in then published `.authenticated` with none (review
            // 2026-12-24, item 6). The sign-in settles the session itself. Once none is left,
            // `endSignInHold` re-checks whatever is stored when the session is not signed in, or
            // is signed in but the client no longer carries a token (the client cleared the
            // refused one before calling here, review #3). A signed-in session that still carries
            // a token drops this: the refusal was for a credential it no longer uses.
            guard signInsInFlight.isEmpty else {
                restoreHeldForSignIn = true
                Self.signInHoldLog.notice("a refused credential during a sign-in — not ending the session; a restore re-checks it once the sign-in returns")
                return
            }
            // Presented, rejected, refresh failed. The session is genuinely over.
            guard auth.status == .authenticated || authService?.hasStoredToken == true else { return }
            endSessionForDeadCredential()
        }
    }

    /// Tear down a session whose credential is definitively dead.
    ///
    /// Mirrors `signOut()` minus the backend call (there is no usable credential to log out
    /// with). Learn data is discarded for the same reason `restoreAuthState` discards it on a
    /// dead refresh token: the stores are device-global, so leaving them would merge the ended
    /// session's progress into whoever signs in next.
    private func endSessionForDeadCredential() {
        authService?.clearToken()
        invalidateIdentity(nil)
        user = UserState()
        // `signOut()` clears these two and this path did not, so a dead credential left the
        // ended account's tickers and reports rendered under the guest UI.
        watchlist = WatchlistState()
        research = ResearchState()
        auth.status = .unauthenticated
        cancelRestoreBackoff()
        // MUST be cleared alongside the discard below. `onAuthenticated` skips its fan-out when
        // the resolved user matches this, so leaving the previous id here would let the SAME
        // user sign back in and skip the re-hydrate — landing them in an app whose Learn stores
        // we just wiped, with nothing to refill them until the next cold launch.
        lastAuthenticatedUserId = nil
        discardDataForEndedSession()
        currentError = .sessionEnded(message: "")
    }

    // MARK: - Auth Actions

    /// Guest-first auth restore. Runs on launch:
    ///  - No stored token  → stay a guest (`.unauthenticated`); the app is fully
    ///    usable and requests fall back to the backend's GUEST_USER_ID.
    ///  - Stored token      → arm the API client, fetch `/users/me`, and go
    ///    `.authenticated`. On a 401 (expired), try ONE refresh then retry.
    ///  - Any hard failure  → drop to guest (never a login wall).
    private func performRestore(trigger: String) async {
        // While ANY sign-in runs, no restore starts (`signInsInFlight`). It is this method's first
        // statement, checked before the capture below with nothing in between: a restore started
        // now would take a running sign-in's generation as its own and pass every guard in this
        // method. Every sign-in counts, not only the newest one, and a sign-out does not end the
        // hold (review 2026-12-24, item 1).
        guard signInsInFlight.isEmpty else {
            restoreHeldForSignIn = true
            Self.signInHoldLog.notice("restore (\(trigger, privacy: .public)) held — a sign-in is running and settles the session itself")
            return
        }
        // Captured BEFORE the first await. A sign-in that BEGINS while this is suspended, or a
        // sign-out, bumps it; every exit below then leaves the session alone. That covers a
        // sign-in that has not stored its credential yet, or never will: the sign-in, not this
        // restore, decides what the session is now.
        let generation = credentialGeneration
        // Read OFF the main thread (`loadStoredToken`): at launch this runs while the splash is
        // up, and a stalled securityd must not freeze it. A fresh read, not the launch Task's
        // value, on purpose: the restore validates what is stored NOW, and a refresh can rotate
        // the access token in between (`refreshToken()` saves without bumping
        // `credentialGeneration`), so arming the launch copy here could put a superseded token
        // back on the client.
        let storedToken = await authService.loadStoredToken()
        // The read suspended. A sign-in or sign-out that landed meanwhile owns the session now,
        // and both exits below act on it (arm, `.restoring`, `.unauthenticated`).
        guard generation == credentialGeneration else {
            print("ℹ️ [AppState] restore superseded during the Keychain read — the newer credential owns the session")
            return
        }
        guard let token = storedToken else {
            // No session here, yet widget state can be: the session token is Keychain
            // `...ThisDeviceOnly` and never migrates, while the App Group (widget token and
            // snapshots) is ordinary backed-up data that a restore to a new phone brings along.
            // No session "ended" on this device, so nothing else would ever clear it, and the
            // extension would keep refreshing FMP data onto a signed-out phone for up to 90
            // days (auth.md §8a). Guarded (`hasAnyState` covers the token as well as the
            // snapshots), so an ordinary signed-out launch does not churn.
            //
            // The check reads the App Group OFF the main thread: it runs on every signed-out
            // launch, and its first read is a cfprefsd round trip. The clear itself stays here
            // (once per device): it is the sign-out teardown, gate and epoch included.
            let orphanedWidgetState = await Task.detached(priority: .userInitiated) {
                WidgetSnapshotStore.hasAnyState
            }.value
            guard generation == credentialGeneration else {
                print("ℹ️ [AppState] restore superseded during the widget-state read — the newer credential owns the session")
                return
            }
            if orphanedWidgetState {
                WidgetRefreshService.shared.clearOrphanedState()
            }
            resolveIdentity(nil)
            auth.status = .unauthenticated   // guest — app still shown
            cancelRestoreBackoff()
            return
        }

        // Mark the honest state while we work: a credential exists, we just haven't validated it
        // yet. Previously this window was labelled `.unauthenticated`, indistinguishable from a
        // deliberate guest, so the UI offered "Sign In" to someone who was already signed in.
        if auth.status != .authenticated {
            auth.status = .restoring
        }

        // Synchronous, so it lands in the turn of the generation check above. Through an actor hop,
        // a sign-in that began in between disarmed the client first, and this restore's older token
        // then landed on top of it, carried by every request the sign-in's wait let through (item 5).
        apiClient.armAuthToken(token)

        // Own the refresh decision here (allowAuthRetry:false bypasses the APIClient
        // interceptor) so a TRANSIENT failure is never mistaken for a dead session.
        do {
            let profile = try await fetchCurrentUserNoRetry()
            // Re-check AFTER the await. The failure paths below already do this (see
            // `enterRestoringWindow`); the SUCCESS path did not, which is the whole bug —
            // a sign-out (or a sign-in as somebody else) that landed during the fetch was
            // silently undone by these two lines.
            guard generation == credentialGeneration else {
                print("ℹ️ [AppState] restore superseded mid-flight — discarding the fetched profile")
                return
            }
            applyProfile(profile)
            await establishAuthenticatedSession(userId: profile.id)
            return
        } catch {
            // A non-auth error (offline / 5xx) → preserve the STORED token, run as guest.
            guard AppError.from(error).isAuthError else {
                // Disarm the CLIENT token to match what we are about to show.
                //
                // The Keychain copy is deliberately kept (this is transient — the next launch
                // must be able to restore), but leaving the token armed on APIClient made the
                // app's wire identity disagree with its UI: `auth.status` says guest and every
                // screen renders the signed-out affordances, while every request still carries
                // the Bearer token and the backend answers as the real account. The user sees
                // "Sign In" and a guest profile, yet their watchlist writes land on the real
                // account and report generation debits their real credits — and the guest
                // per-install partition they appear to be in is not the one being written.
                // `.restoring`, not `.unauthenticated`: the credential is still good as far as
                // we know, we just could not reach the server. Labelling this as signed-out is
                // what made a single flaky launch cost the user their whole session — the UI
                // said "Sign In" and nothing ever tried again.
                enterRestoringWindow(generation: generation)
                return
            }
            // Access token rejected → fall through to an explicit refresh.
        }

        // A sign-in or sign-out that landed during the profile read owns the session now. A refresh
        // from here would spend THIS credential's refresh token and save and arm the rotated pair
        // while the sign-in runs (review 2026-12-24, item 5).
        guard generation == credentialGeneration else {
            Self.signInHoldLog.notice("restore superseded before its refresh — the newer credential owns the session")
            return
        }
        do {
            try await authService.refreshToken()
        } catch {
            // Clear ONLY on a genuine auth failure (refresh token itself dead). A
            // transient refresh outage (offline / 5xx) preserves the token so the
            // next launch can restore.
            if AppError.from(error).isAuthError {
                // Re-check BEFORE tearing anything down, like every other exit of this method.
                // This 401 is about the credential THIS restore captured. If a sign-in landed
                // while the refresh was in flight, the Keychain, the client token and every
                // store below now belong to that NEW session, and ending it here signed the
                // user straight back out and wiped their device-global state. A sign-out that
                // landed instead has already done this teardown itself.
                //
                // One check, and nothing after it suspends: the disarm is the synchronous one, so
                // from here to `.unauthenticated` is one main-actor turn. Through the actor hop it
                // had (`await apiClient.setAuthToken(nil)`), a fan-out suspended in
                // `onAuthenticated` could resume before the identity moved, pass its fence and run
                // its hydrates and the widget's settle for the session ending here (review
                // 2026-12-24, item H; the same window `enterRestoringWindow` closed).
                guard generation == credentialGeneration else {
                    print("ℹ️ [AppState] restore superseded mid-refresh — not ending the newer session")
                    return
                }
                authService.clearToken()
                _ = apiClient.disarmAuthToken()
                user = UserState()
                // The session is definitively over (the refresh token itself is dead), so this is
                // a sign-out in everything but name — drop the Learn data with it, exactly as
                // `signOut()` does. Without this, an expired session left the previous account's
                // completions and bookmarks on the device for the NEXT person to sign in, and
                // their `pushUnsynced` would write them into that account.
                //
                // Deliberately NOT done on the two transient branches above/below: those keep the
                // token because the same user is expected back, and wiping there would throw away
                // local progress that has not synced yet (an offline learner's work).
                //
                // Cleared with the discard, exactly as `endSessionForDeadCredential` does: left
                // set, the SAME user signing back in hits `onAuthenticated`'s early return and
                // skips the full fan-out — no re-hydrate of the stores this discard just wiped,
                // and no rebuild of the widget whose snapshots it just cleared.
                lastAuthenticatedUserId = nil
                discardDataForEndedSession()
                invalidateIdentity(nil)
                auth.status = .unauthenticated
                cancelRestoreBackoff()
                // Said only for a session that looked signed in a moment ago (`deadCredentialNoticeOwed`):
                // a launch that finds an expired credential goes to the sign-in wall as before.
                if deadCredentialNoticeOwed == generation {
                    currentError = .sessionEnded(message: "")
                }
                deadCredentialNoticeOwed = nil
                return
            }
            // Transient refresh outage: token preserved, keep trying.
            enterRestoringWindow(generation: generation)
            return
        }

        // Refresh succeeded → retry the profile once.
        do {
            let profile = try await fetchCurrentUserNoRetry()
            // Same race as the first fetch: a sign-out during the refresh or this read must not
            // be undone by adopting the ex-user's profile.
            guard generation == credentialGeneration else {
                print("ℹ️ [AppState] restore superseded mid-flight — discarding the fetched profile")
                return
            }
            applyProfile(profile)
            await establishAuthenticatedSession(userId: profile.id)
        } catch {
            // Refreshed OK but the profile read still failed → transient; preserve the STORED
            // token so a later attempt can restore, but disarm the client one so the wire
            // identity matches the guest-equivalent UI we are about to present (same reasoning
            // as above), and keep retrying.
            enterRestoringWindow(generation: generation)
        }
    }

    /// Enter the `.restoring` window: disarm the CLIENT token, show the guest-equivalent UI
    /// honestly, and keep retrying. The Keychain copy is deliberately kept — this is transient.
    ///
    /// The flag is the point. `X-Guest-Id` goes out on EVERY request unconditionally
    /// (`APIClient.buildRequest`), so with the token disarmed every `.guestAllowed` route
    /// resolves through `guest_user_id_for` and writes to this install's GUEST partition. Once
    /// the session heals for the SAME user, `onAuthenticated` used to early-return before ever
    /// reaching the claim — so the tickers, portfolio edits, chats and Learn progress the user
    /// created while the app said "Reconnecting" silently vanished.
    ///
    /// Funnelled into one method so a future `.restoring` branch cannot forget to record it.
    /// Synchronous, so the compiler keeps it to one main-actor turn (below), and so the
    /// synchronous `endSignInHold` can settle through it.
    private func enterRestoringWindow(generation: UInt64) {
        guard generation == credentialGeneration else {
            // A sign-in began, or a sign-out ran, while this restore was in flight, and it owns the
            // session now, whether it has stored its credential yet, settles its own `.restoring`
            // window or fails and leaves the old one (`endSignInHold` then gives that a retry).
            // Disarming here stripped a token a sign-in had just armed, under a UI that says
            // authenticated, and nothing ever put it back.
            return
        }
        // All of it in this one turn of the main actor, the check above included: the disarm is
        // the synchronous one (`disarmAuthToken`). Through an actor hop, a fan-out suspended in
        // `onAuthenticated` could resume between the check and the identity bump, pass its fence
        // and have its calls refused before they were sent (no token), owing nothing (review
        // 2026-12-24).
        _ = apiClient.disarmAuthToken()
        noteCredentialDisarmed()
        didWriteAsGuestWhileRestoring = true
        auth.status = .restoring
        scheduleRestoreBackoff()
    }

    /// Fetch `/users/me` WITHOUT the APIClient 401-refresh interceptor, so
    /// `restoreAuthState` can distinguish a transient failure from a dead session.
    private func fetchCurrentUserNoRetry() async throws -> UserProfile {
        try await apiClient.request(
            endpoint: .getCurrentUser,
            responseType: UserProfile.self,
            allowAuthRetry: false
        )
    }

    /// Re-read `/users/me` and adopt it. Best-effort — a failure leaves the current profile in
    /// place rather than surfacing anything, because every caller is doing this to keep a
    /// derived affordance honest, not to satisfy a user request.
    ///
    /// Added for set-password: `UserProfile.hasPassword` drives whether General Settings offers
    /// "Set a Password" or "Change Password", so it must be re-read the moment that flips or
    /// the row keeps offering a flow the server now refuses.
    func refreshProfile() async {
        let identity = identityGeneration
        do {
            let profile = try await fetchCurrentUserNoRetry()
            guard isStillSignedIn(as: identity) else { return }
            applyProfile(profile)
        } catch {
            #if DEBUG
            print("ℹ️ [AppState] profile refresh failed: \(AppError.from(error).message)")
            #endif
        }
    }

    /// Store the fetched profile AND map its tier string into the `UserTier` enum.
    /// This is the ONLY place `user.tier` is assigned — it drives the tier badge,
    /// paywall highlighting, and `canGenerateResearch`.
    func applyProfile(_ profile: UserProfile) {
        user.profile = profile
        // Somebody is signed in here again.
        showsAccountDeleted = false

        let previousTier = user.tier
        let incomingTier = UserTier(rawValue: profile.tier) ?? .free
        user.tier = incomingTier
        // A launch settling into the tier the user already had is not an unlock. See
        // `entitlementGeneration`.
        if hasHydratedProfileOnce, previousTier != incomingTier {
            entitlementGeneration &+= 1
            // The detail repository's plan-shaped entries (holders, the full overview), for
            // EVERY ticker — not only a screen open right now, whose `.onChange` re-fetches its
            // own. Cached under the old plan they kept a paid-for Congress list locked for up
            // to a day after an upgrade, and a lapsed plan's Congress rows unlocked.
            StockRepository.shared.dropPlanShapedEntries()
        }
        hasHydratedProfileOnce = true

        // We now know whose credential we have been sending. On a cold launch this is a
        // discovery and bumps nothing; on a sign-in or an account switch it bumps and every
        // tab drops what it loaded for the previous identity.
        resolveIdentity(profile.id)
        // And whose dashboard the on-device Home snapshot may hold. Before the caller publishes
        // `.authenticated`, so the Home reload that status triggers can only reseed THIS
        // account's snapshot. A different account drops the old one; the same one is a no-op.
        HomeDashboardSnapshotStore.shared.bindOwner(profile.id)
        // The Updates and Tracking snapshots follow the same rule, at the same moment.
        UpdatesFeedSnapshotStore.shared.bindOwner(profile.id)
        TrackingSnapshotStore.shared.bindOwner(profile.id)
        TickerDetailSnapshotStore.shared.bindOwner(profile.id)
        // Push the tier to the audio engines. They are services, not views, so they cannot
        // read `@Environment(AppState.self)` — and the gate has to live at the engines
        // because Journey narrates from `.onAppear` with no button to guard. One assignment
        // point in, one push out.
        LearnAudioEntitlement.shared.update(tier: user.tier)
        // Book narration URLs are signed and fetched, not compiled in, so warm them here —
        // this is the first moment we know the plan. A locked account clears instead, so a
        // downgrade cannot leave a still-valid signed URL usable on the device.
        if user.tier == .pro || user.tier == .premium {
            BookAudioURLStore.shared.prefetch()
        } else {
            BookAudioURLStore.shared.reset()
        }
    }

    /// Post-authentication side effects: claim guest data, refresh credits, pull synced settings.
    /// Called from every path that transitions to `.authenticated`.
    /// Publish a confirmed identity and run its fan-out, in the one order that is safe.
    ///
    /// ⚠️ THE GUEST CLAIM COMPLETES BEFORE `.authenticated` IS PUBLISHED. That ordering is
    /// the entire reason this method exists, and it was wrong at all five call sites.
    ///
    /// `onAuthenticated` documents that the claim must run "FIRST — before any read of the
    /// user's data", but it lived INSIDE `onAuthenticated`, which is called one line AFTER
    /// `auth.status = .authenticated`. Publishing that status synchronously fires
    /// `ReloadOnIdentityChange` on every eagerly-mounted tab, and each of those launches an
    /// unstructured `Task` that reads the account partition — concurrently with the still
    /// in-flight `POST /users/me/claim-guest-data`. So the reads could and did land first,
    /// and the tickers being claimed were absent from the list the user was looking at until
    /// something else happened to refetch. The comment described a happens-before that
    /// nothing enforced.
    ///
    /// Callers pass a profile they have ALREADY applied, because `applyProfile` writes
    /// `user.tier`, which is itself observed.
    private func establishAuthenticatedSession(userId: String) async {
        // The identity this session settles, captured BEFORE the first await and AFTER the
        // caller's `applyProfile` → `resolveIdentity` (so a real sign-in's own bump, and a heal
        // from `.restoring`'s re-bump, are already in it). Anything that moves it while the
        // awaits below and in `onAuthenticated` are suspended — a sign-out, a dead credential,
        // a newer sign-in — means the widget must not be handed to this session: see
        // `settleWidgetSession`.
        let identity = identityGeneration
        await claimGuestDataForIncomingIdentity(userId: userId)
        // Sign Out is offered while `.restoring`, and the claim is a network call. A sign-out that
        // landed during it has cleared the credential and the profile; publishing `.authenticated`
        // over that put the user past the sign-in wall with no token, and nothing healed it
        // (the restore refuses to run once the status says authenticated).
        // `identityGeneration`, NOT `credentialGeneration`: a sign-in attempt that merely failed
        // bumps the latter, and bailing on it would strand a good session in `.restoring`.
        guard identity == identityGeneration else {
            WidgetRefreshService.shared.noteSettleRefused()
            print("[AppState] session ended while its guest claim was in flight — not publishing .authenticated")
            return
        }
        // The backstop, in the same turn as the fence above and the publish below: never
        // `.authenticated` over a client with no token. Nothing heals that state (every trigger
        // goes through `restoreSessionIfNeeded`, which skips a signed-in session), and each way
        // the review found to reach it (overlapping sign-ins, a sign-out or a refused older
        // credential during one) went through here (review 2026-12-24, items 1, 2 and 6).
        guard apiClient.isArmed else {
            // Not `WidgetRefreshService.noteSettleRefused()`: that line says the identity moved,
            // and here it did not; the line below says what happened.
            if authService.hasStoredToken {
                // A stored credential the client is not carrying: let a restore check it.
                Self.signInHoldLog.warning("session settled with no token on the client — not publishing .authenticated; re-checking the stored credential")
                deadCredentialNoticeOwed = credentialGeneration
                enterRestoringWindow(generation: credentialGeneration)
            } else {
                // Nothing stored either: this session is over, so end it the way a dead one ends.
                Self.signInHoldLog.error("session settled with no token on the client and none stored — not publishing .authenticated; ending it")
                endSessionForDeadCredential()
            }
            return
        }
        deadCredentialNoticeOwed = nil
        auth.status = .authenticated
        cancelRestoreBackoff()
        await onAuthenticated(userId: userId, identity: identity)
        // The cold-launch Apple credential check (SOC-04): the foreground observer is not yet
        // registered when the launch's own didBecomeActive arrives. Unstructured, so a slow
        // Apple answer never delays anything above; a no-op for a session not made with Apple.
        Task { [weak self] in await self?.checkAppleCredentialState(trigger: "session-established") }
        // Same gap for a queued Terms acceptance (an offline sign-in, then a relaunch that
        // stays in the foreground): send it now. A no-op unless one is queued for THIS account.
        Task { await TermsAcceptanceRecorder.shared.flush(for: userId) }
    }

    // MARK: - Sign in with Apple credential state (SOC-04)

    private static let appleCredentialLog = Logger(subsystem: "com.phan.caydex", category: "auth")

    /// One check at a time: a foreground and the revocation notification can arrive together.
    private var appleCredentialCheckInFlight = false

    /// End a session whose Apple ID no longer authorises Caydex.
    ///
    /// A user can stop using Sign in with Apple for Caydex at any time (Settings → Apple Account →
    /// Sign in with Apple → Stop Using). Our session is our own token pair, so nothing on the
    /// server notices: before this, the session simply went on working. Apple's guidance is to
    /// ask `getCredentialState(forUserID:)` on launch and foreground and sign out on `.revoked`.
    ///
    /// Only a session that came in WITH Apple has an Apple ID to ask about — the account link
    /// `AuthService` records at sign-in, honoured only for the account signed in now. Only
    /// `.revoked` signs out: `.notFound` and `.transferred` are logged and the session is kept —
    /// signing someone out on an answer we cannot explain is the worse failure. A sign-out goes
    /// through `signOut()`, never a bare Keychain clear (auth.md §8: disarm first).
    func checkAppleCredentialState(trigger: String) async {
        guard auth.status == .authenticated, let accountId = user.profile?.id, !accountId.isEmpty,
              !appleCredentialCheckInFlight else { return }
        appleCredentialCheckInFlight = true
        defer { appleCredentialCheckInFlight = false }
        let generation = credentialGeneration

        // A Keychain read: off the main actor.
        let appleUserID = await Task.detached(priority: .utility) {
            AppleSignInStore.appleUserID(linkedTo: accountId)
        }.value
        guard let appleUserID else { return }

        let state: ASAuthorizationAppleIDProvider.CredentialState
        do {
            state = try await ASAuthorizationAppleIDProvider().credentialState(forUserID: appleUserID)
        } catch {
            let ns = error as NSError
            Self.appleCredentialLog.warning("apple credential check (\(trigger, privacy: .public)) failed: domain=\(ns.domain, privacy: .public) code=\(ns.code, privacy: .public) — session kept")
            return
        }

        // A sign-out, a sign-in or an account switch while Apple answered owns the session now.
        guard generation == credentialGeneration, auth.status == .authenticated,
              user.profile?.id == accountId else { return }

        switch state {
        case .authorized:
            return
        case .revoked:
            Self.appleCredentialLog.notice("apple credential check (\(trigger, privacy: .public)): Sign in with Apple was revoked for this app — signing out")
            signOut()
            currentError = .sessionEnded(
                message: "Sign in with Apple was turned off for Caydex, so you've been signed out. Sign in again to keep going."
            )
        case .notFound:
            Self.appleCredentialLog.notice("apple credential check (\(trigger, privacy: .public)): Apple reports no credential for this Apple ID — session kept")
        case .transferred:
            Self.appleCredentialLog.notice("apple credential check (\(trigger, privacy: .public)): credential transferred — session kept")
        @unknown default:
            Self.appleCredentialLog.notice("apple credential check (\(trigger, privacy: .public)): unknown state \(state.rawValue, privacy: .public) — session kept")
        }
    }

    /// The one piece of the fan-out that cannot wait until after the status is published.
    ///
    /// Deliberately mirrors `onAuthenticated`'s transition test rather than inventing a
    /// second rule: "does this identity need a claim" is the same question in both places,
    /// and answering it differently is how the two would drift.
    private func claimGuestDataForIncomingIdentity(userId: String) async {
        // Same account as last time — the claim is genuinely redundant UNLESS we spent time
        // in `.restoring`, where requests went out tokenless and anything the user created
        // landed in this install's guest partition.
        if userId == lastAuthenticatedUserId, !didWriteAsGuestWhileRestoring {
            return
        }
        didWriteAsGuestWhileRestoring = false
        await claimGuestDataIfNeeded()
    }

    /// - Parameter identity: the `identityGeneration` `establishAuthenticatedSession` captured
    ///   before its first await. Handed to `settleWidgetSession`, never re-read here: a re-read
    ///   after the awaits below would launder a sign-out that landed during them.
    private func onAuthenticated(userId: String? = nil, identity: Int) async {
        // Fire the fan-out only on a real identity TRANSITION.
        //
        // Restore is now re-runnable (launch, foreground, network-restore, backoff, a failed
        // request), so without this guard a user who bounced between Wi-Fi and cellular would
        // re-POST the guest claim, re-hydrate settings and re-hydrate all four Learn stores on
        // every reconnect. `claimGuestDataIfNeeded` guards concurrency but not repetition.
        //
        // Keyed on the user id, not a bool, so an account SWITCH still runs the fan-out.
        if let userId, userId == lastAuthenticatedUserId {
            // Same account, so the rest of the fan-out is redundant: unless the last one was cut
            // at its identity fence and is still owed (`fanOutOwedTo`, paid below).
            //
            // The `.restoring`-window guest claim that used to sit here has moved UP into
            // `claimGuestDataForIncomingIdentity`, which runs before `.authenticated` is
            // published — see `establishAuthenticatedSession`. It is still conditional on
            // `didWriteAsGuestWhileRestoring` exactly as it was; only its timing changed.
            //
            // `SettingsSyncManager.push()` correctly DEFERS a change made
            // during `.restoring` into its pending-key set, and this early return is the only
            // reason nothing ever drained it: `hydrate()` sits at the bottom of this method,
            // past the `return`. A user who flipped a toggle on a flaky connection kept that
            // change local-only until they happened to open a settings screen again.
            //
            // Safe here precisely because it is NOT the fan-out: `resumeSyncIfNeeded` is
            // self-gating on "is anything actually pending", so a healthy reconnect with
            // nothing outstanding performs ZERO network calls — which is the property this
            // guard exists to protect. It deliberately does not touch the guest claim, which
            // stays conditional above: idempotence is not enough there, because a re-POSTed
            // claim is a real indexed write and the log stops being truthful.
            SettingsSyncManager.shared.resumeSyncIfNeeded(trigger: "session-healed")
            // The Saturday summary's record: a kept OFF for this account, or a throttled ON
            // heal. Self-gating, like the two calls around it.
            PortfolioDigestScheduleSync.shared.sessionReady()
            // Same argument, same shape: a device token stranded by a transient 5xx or an
            // offline moment is re-stashed by `registerOrStash`, and `flushPendingToken()`
            // sits at the BOTTOM of this method, past this return. Restore re-runs on launch,
            // foreground, network-restore and backoff — every one of those hits this early
            // return, so the retry only ever happened on a cold launch. `SettingsSyncManager`
            // has a durable ladder for exactly this; the push token had none.
            //
            // Self-gating: a no-op when there is no pending token, so a healthy reconnect
            // still performs zero network calls.
            PushNotificationManager.shared.flushPendingToken()
            // A purchase whose verify was refused before it was sent, for want of a session (the
            // `.restoring` window): Apple delivers it again only at the next launch, and this
            // branch runs no drain of its own. Self-gating (review 2026-12-24, item C).
            StoreKitService.shared.payOwedDrain()
            // A read of a tapped push that the `.restoring` window refused. Self-gating too. A
            // read whose answer was counted before read state moved asks for the count again.
            Task {
                let inbox = NotificationInboxViewModel.shared
                if await inbox.retryHeldReads() { await inbox.refreshUnreadCount() }
            }
            // This account's last fan-out stopped at its identity fence while the account stayed
            // signed in (`noteCutFanOut`), so the work below that fence never ran. Once, here.
            if fanOutOwedTo == userId {
                fanOutOwedTo = nil
                Self.fanOutLog.notice("a fan-out cut at its identity fence is finished now, at the heal")
                finishCutFanOut(userId: userId)
            }
            // The widget too, and for a reason of its own: its session gate must be open for
            // every signed-in user, and this branch is the only one a heal from `.restoring`
            // reaches. Cheap when nothing moved — the force is suppressed against a run that
            // already answered under this identity.
            settleWidgetSession(userId: userId, identity: identity)
            return
        }
        // Who owns the device-global stores when this process has authenticated nobody yet
        // (`deviceStoresOwner`: the stamp, else the launch credential's account, else a sign-in
        // adopted without its profile). Without an
        // owner the test below had no previous id, so another account signing in inherited them:
        // hydrate unioned the previous owner's book cores, lessons and pending bookmarks into the
        // new account and `pushUnsynced()` wrote them there (2026-12-21). No owner known (a fresh
        // phone): today's union, which is right when it is the same person.
        if lastAuthenticatedUserId == nil, let userId, let owner = deviceStoresOwner,
           owner.lowercased() != userId.lowercased() {
            lastAuthenticatedUserId = owner
        }
        // A different account on the same device: drop the previous session's device-global
        // stores before hydrating, or `hydrate()` unions the old user's rows into the new one's
        // view and `pushUnsynced()` writes them into the new account.
        if let userId, let previous = lastAuthenticatedUserId, previous != userId {
            discardDataForEndedSession()
            // ⚠️ ORDER, the same trap as the widget gate below: the discard unbinds the Home
            // snapshot store that `applyProfile` bound to THIS account a moment ago. Left
            // unbound, every save is refused for the rest of the process. Synchronous, before
            // any await, so a Home load started after this captures the post-rebind epoch.
            HomeDashboardSnapshotStore.shared.bindOwner(userId)
            // Same trap for the Updates and Tracking snapshots: re-bound here, synchronously.
            UpdatesFeedSnapshotStore.shared.bindOwner(userId)
            TrackingSnapshotStore.shared.bindOwner(userId)
            TickerDetailSnapshotStore.shared.bindOwner(userId)
            // And again for narration: `applyProfile` unlocked it for THIS account before the
            // discard locked it, so a paying account arrived to a lock on every Listen button.
            LearnAudioEntitlement.shared.update(tier: user.tier)
            if user.tier == .pro || user.tier == .premium {
                BookAudioURLStore.shared.prefetch()
            }
        }
        lastAuthenticatedUserId = userId
        if let userId { UserDefaults.standard.set(userId, forKey: Self.deviceStoresOwnerKey) }
        // This fan-out runs in full from here, so nothing is owed any more; the serial tells a
        // fan-out its fence cut short whether it is still the newest one (`noteCutFanOut`).
        fanOutOwedTo = nil
        fanOutsStarted &+= 1
        let fanOut = fanOutsStarted

        // The guest claim that belongs FIRST — before any read of the user's data — has
        // already run, in `claimGuestDataForIncomingIdentity`, before `.authenticated` was
        // published. Migration 108 partitions guest watchlists per install, so a user who
        // added tickers during onboarding and then signed up owns nothing until those rows
        // are moved; claiming after a watchlist read shows them an empty list they have to
        // pull-to-refresh away. Doing it from HERE could not deliver that guarantee, because
        // publishing the status one line earlier had already started those reads.
        //
        // Apply any credit-pack purchase that Apple delivered while there was no account to
        // attach it to. `POST /billing/verify` is `.signInRequired`, so a transaction arriving
        // during a signed-out session is refused by `APIClient` before it goes out and stays
        // unfinished until something re-submits it — and `restorePurchases()` cannot, because
        // `Transaction.currentEntitlements` excludes consumables. Without this, the credits
        // land only on the NEXT cold launch. Runs before `refreshCredits` so the balance the
        // user sees already includes them; idempotent server-side, so a no-op is one cheap
        // call.
        await StoreKitService.shared.drainUnfinishedTransactions()
        await refreshCredits()
        // The two awaits above can take seconds. If the session ended during them, everything below
        // would run for an account that is gone: its settings and Learn rows pulled into (or pushed
        // from) stores that were just cleared for the next one. Not every move of the identity ends
        // the session, though: `noteCutFanOut` keeps what is skipped here for this account.
        guard identity == identityGeneration else {
            WidgetRefreshService.shared.noteSettleRefused()
            noteCutFanOut(userId: userId, fanOut: fanOut)
            return
        }
        SettingsSyncManager.shared.hydrate()
        PushNotificationManager.shared.flushPendingToken()
        if let userId { EndedLearnProgress.restore(for: userId) }   // before hydrateLearnStores
        PortfolioDigestScheduleSync.shared.sessionReady()
        hydrateLearnStores()

        // The unread badge, for an identity that now exists.
        //
        // This hook was deliberately NOT used for `PriceAlertStore` — it fetches 40 rows for a
        // screen the user may never open, and `lastAuthenticatedUserId` is an in-memory guard, so
        // the fan-out runs on every cold launch of a signed-in user. That property is exactly what
        // this call wants: one row, every launch, which is the only way the badge is right before
        // the user has opened anything. Fire-and-forget — a badge must never delay sign-in.
        Task { await NotificationInboxViewModel.shared.refreshUnreadCount() }

        // Rebuild the Home Screen widget for the identity that just settled.
        //
        // This is the RELIABLE trigger. The cold-launch call in `iosApp` races
        // `restoreSession`, and `didBecomeActive` only fires on re-entry — so without
        // this, a user who signed in (or switched accounts) kept a tile built for the
        // previous identity for the whole app session. The account-switch branch above has
        // already cleared the snapshots, which otherwise leaves that widget blank until the
        // next foreground. Last, and after that discard, on purpose: see the helper.
        settleWidgetSession(userId: userId, identity: identity)
    }

    /// `onAuthenticated`'s fence stopped a fan-out: its identity moved during the StoreKit and
    /// credits awaits. A session end clears `lastAuthenticatedUserId`, and a newer fan-out moves the
    /// serial; either way nothing is owed (the next sign-in, or that fan-out, does it all). What is
    /// left is a disarm that kept the account (`enterRestoringWindow`). Every heal from there takes
    /// `onAuthenticated`'s same-account branch, which never did the work below the fence, so it
    /// waited for the next launch (2026-12-24). It is owed to this account and runs once: here when
    /// the session has already healed, else at the heal. The first cause found was a restore of a
    /// sign-in's own credential failing for a transient reason while that sign-in's fan-out ran.
    /// A running sign-in now holds every restore back (`signInsInFlight`), so no path is known to
    /// reach this any more. "Closed" was claimed once before and was wrong (review 2026-12-24), so
    /// this stays as a backstop for a path nobody has found.
    private func noteCutFanOut(userId: String?, fanOut: Int) {
        guard let userId, userId == lastAuthenticatedUserId, fanOut == fanOutsStarted else {
            // Said too: nothing else records that a fan-out was cut (review 2026-12-24, item I).
            Self.fanOutLog.notice("fan-out cut at its identity fence; nothing owed: the session ended, or a newer fan-out runs")
            return
        }
        if auth.status == .authenticated, user.profile?.id == userId {
            Self.fanOutLog.notice("fan-out cut at its identity fence; the session has healed already, so it is finished now")
            finishCutFanOut(userId: userId)
        } else {
            Self.fanOutLog.notice("fan-out cut at its identity fence; owed to this account until the session heals")
            fanOutOwedTo = userId
        }
    }

    /// The owed fan-out's lines: nothing else records that one was cut, owed or paid. `.notice`,
    /// which the system keeps.
    private static let fanOutLog = Logger(subsystem: "com.phan.caydex", category: "auth")

    /// The sign-in hold's lines (`performRestore`'s hold and its pre-refresh guard, a join in
    /// `restoreSession`, `handleAuthFailure`'s hold, `handleError`'s session-ended gate,
    /// `disarmForSignIn`, `ensureSignInIsCurrent`, `endSignInHold`, the backstop in
    /// `establishAuthenticatedSession`, the fired backoff's skip in `restoreFresh`): a held
    /// restore, how each hold ended, and what the session was left with. Before, these went to `print`, which the unified log does not keep (review
    /// 2026-12-24, item 10; the join's line and this list: review #3).
    private static let signInHoldLog = Logger(subsystem: "com.phan.caydex", category: "auth")

    /// What a cut fan-out skipped, or ran while its calls were refused, that the same-account
    /// branch does not do itself. The unfinished-purchase drain and the credits read sit above the
    /// fence, but the disarm that cut it landed during them, so their calls may have been refused
    /// before they were sent (no token: `APIClient.buildRequest` refuses a `.signInRequired` call).
    /// Both are safe to repeat (a recorded transaction answers "replay"), the drain first so the
    /// balance read counts what it applied, as in the fan-out. Then the Learn progress kept at the
    /// last session end (restored before the Learn stores hydrate, as in the fan-out), the Learn
    /// stores, and the unread badge. The settings hydrate (`resumeSyncIfNeeded` hydrates a process
    /// that never did), the push token, the Saturday summary, the drain a refused purchase owes
    /// (`payOwedDrain`) and the widget are that branch's own calls, so they are not repeated here.
    private func finishCutFanOut(userId: String) {
        Task { [weak self] in
            await StoreKitService.shared.drainUnfinishedTransactions()
            await self?.refreshCredits()
        }
        EndedLearnProgress.restore(for: userId)
        hydrateLearnStores()
        let inbox = NotificationInboxViewModel.shared
        Task { await inbox.refreshUnreadCount() }
    }

    /// Hand the Home Screen widget to the identity that just settled. Called from BOTH branches
    /// of `onAuthenticated`.
    ///
    /// ⚠️ ORDER. The account-switch discard calls `WidgetRefreshService.clearForEndedSession()`,
    /// which CLOSES the widget's session gate. Opening it anywhere before that discard is undone
    /// by it, and the forced refresh below is then dropped — the new account's tile stays blank
    /// for the whole session.
    ///
    /// ⚠️ AND ONLY FOR A SESSION THAT STILL EXISTS. `identity` is what
    /// `establishAuthenticatedSession` captured before the guest-claim, StoreKit-drain and
    /// credits awaits. A sign-out tapped during them runs synchronously: it closes the widget
    /// gate, wipes the App Group and clears the widget token — and sign-out used to keep the
    /// bearer ARMED through two more awaited calls. Reopening the gate here unconditionally then
    /// forced a run under that bearer: the ex-user's holdings went back onto a signed-out Home
    /// Screen and a fresh 90-day widget token was minted for a device with no session (auth.md
    /// §7, §8a), and the gate stayed open for the rest of the process. `AuthService.beginSignOut()`
    /// now disarms synchronously; this fence stays, because a refresh already in flight can
    /// re-arm the ended token until sign-out's backstop clears it. Every session
    /// end bumps `identityGeneration` (`invalidateIdentity`, `noteCredentialDisarmed`), as does
    /// a newer sign-in as someone else (`resolveIdentity`), whose own settle then takes over.
    private func settleWidgetSession(userId: String?, identity: Int) {
        guard identity == identityGeneration else {
            WidgetRefreshService.shared.noteSettleRefused()
            return
        }
        // A holdings snapshot stamped for someone else — or for no one (unowned, or written
        // before owners existed) — is not this user's. The account-switch discard covers a
        // switch it can SEE; this covers the one it cannot: `lastAuthenticatedUserId` lives in
        // memory, so signing in as B from a cold-launch `.restoring` window (A's credential
        // still unvalidated) skipped that discard and left A's holdings on B's Home Screen.
        // Only a snapshot that EXISTS can be foreign: an empty slot has nothing to clear, and
        // `clearPortfolio()` reloads every timeline even then.
        var ownerMismatch = false
        if let userId, WidgetSnapshotStore.read()?.portfolio != nil {
            ownerMismatch = WidgetSnapshotStore.portfolioOwner()?.lowercased() != userId.lowercased()
        }
        if ownerMismatch {
            WidgetSnapshotStore.clearPortfolio()
        }
        WidgetRefreshService.shared.openSession()
        // `force` skips the 60s throttle: an identity change is exactly the case where
        // the throttle is wrong, because the previous fetch answered for someone else.
        // `identity:` is what keeps this from being two wasted requests on every launch:
        // the seed refresh in `configure()` already ran under this same armed credential, so
        // the force is only honoured when the identity actually moved (a real sign-in).
        // After a cleared slot it carries NO identity: the slot was just emptied, so a run
        // that already completed under this identity must not suppress the refill.
        WidgetRefreshService.shared.refresh(
            force: true, identity: ownerMismatch ? nil : identity
        )
    }

    /// Pull the user's Learn progress down at the auth transition.
    ///
    /// `BookProgressStore.hydrate()` was reachable from exactly ONE place — the Book Library
    /// screen's `.task`. Anything that shows book progress WITHOUT going through the Library
    /// first therefore rendered the empty UserDefaults set: on a fresh install, or a new device,
    /// the Learn tab's "continue reading" row showed nothing and a part-finished book offered to
    /// start at core 1, silently discarding progress the server already had. The four stores are
    /// all device-global and all hydrate the same way, so they belong here — the single funnel
    /// every path to `.authenticated` passes through, and the mirror of
    /// `discardDataForEndedSession()` on the way out.
    ///
    /// Fire-and-forget and individually isolated: each store swallows its own errors, and a
    /// Learn sync must never delay or fail sign-in.
    private func hydrateLearnStores() {
        Task {
            await BookProgressStore.shared.hydrate()
            await BookmarkStore.shared.hydrate()
            await JourneyProgressStore.shared.hydrate()
            await MoneyMovesProgressStore.shared.hydrate()
        }
    }

    /// Re-entrancy guard for `claimGuestDataIfNeeded`. `restoreAuthState()` on launch can race an
    /// explicit `signIn()`, and two concurrent claims both read the guest rows before either
    /// writes — harmless to the data (the second UPDATE just re-stamps rows already moved) but it
    /// double-counts, which makes the log lie about what happened. `AppState` is `@MainActor`, so
    /// this check-and-set cannot interleave.
    private var isClaimingGuestData = false

    /// UserDefaults: the account the device-global stores (Learn progress and bookmarks, settings,
    /// search history, …) belong to. Written when a sign-in's fan-out STARTS, right after any
    /// account-switch discard (so the stores hold nothing yet or that account's own), removed by
    /// the one session-end funnel (`discardDataForEndedSession`), read only through
    /// `deviceStoresOwner`. It is what lets a phone set up from another account's backup (the
    /// stores come along, the session token does not) tell whose they are.
    static let deviceStoresOwnerKey = "session.deviceStoresOwner"

    /// Whose data the device-global stores hold when this process has authenticated nobody yet:
    /// the STAMP (`deviceStoresOwnerKey`); else, when there is no stamp (an install from before it,
    /// or a stored credential whose fan-out has not run since the last session end), the account
    /// of the credential this launch read (a cold launch held in `.restoring`); else the account of
    /// a sign-in this process adopted without its profile (`adoptedSessionOwner`). Not the credential first: the
    /// Keychain can hold an account whose fan-out never ran (signed in, then a failed profile read
    /// and a killed app) while the stores still hold the stamped one's. ONE answer for a sign-in
    /// (`onAuthenticated`) and a session end (`lastAuthenticatedUserId`): a session end used the
    /// credential first, so the progress it kept went to an account that never owned it, and that
    /// account's next sign-in uploaded it (review 2026-12-22). `launchCredentialRead`, never its
    /// accessor: a sign-in bumps `credentialGeneration`, so the accessor answers nil exactly when
    /// a sign-in asks.
    private var deviceStoresOwner: String? {
        if let recorded = stampOrLaunchOwner { return recorded }
        guard let adopted = adoptedSessionOwner, !adopted.isEmpty else { return nil }
        return adopted
    }

    /// `deviceStoresOwner` without its last answer: the stamp, else the account of the credential
    /// this launch read. It also names the parked push's owner (`endedSessionUserId`), which never
    /// comes from `adoptedSessionOwner`: a sign-in adopted without its profile ran no fan-out, so it
    /// never registered this phone for pushes (`registerOrStash` needs `.authenticated`), and an
    /// alert that still arrives belongs to an account before it. When the owner did come from it, a
    /// profile-less sign-in that signed out named itself the owner of the previous account's alerts,
    /// and its next sign-in opened one of them (review 2026-12-22). Still a best guess, and only
    /// within one process: after a relaunch that sign-in's stored credential IS the launch subject,
    /// and with no owner known an UNTAGGED push tapped at the wall still opens for whoever signs in
    /// next. A tagged push needs no guess: it names its account (`pushRecipient`, auth.md §7).
    private var stampOrLaunchOwner: String? {
        if let stamp = UserDefaults.standard.string(forKey: Self.deviceStoresOwnerKey), !stamp.isEmpty {
            return stamp
        }
        guard let subject = launchCredentialRead?.subject, !subject.isEmpty else { return nil }
        return subject
    }

    /// The account whose post-auth fan-out has run, so a repeated restore doesn't repeat it. Set
    /// when the fan-out STARTS: one cut at its identity fence leaves it set while work is still
    /// owed (`fanOutOwedTo`), which the same-account branch pays. Cleared on sign-out and on a dead
    /// credential.
    private var lastAuthenticatedUserId: String? {
        didSet {
            // Every session end nils this, so here is the one place that sees them all. A process
            // that authenticated nobody ends the session of whoever owns the device stores, the
            // same answer a sign-in uses (`deviceStoresOwner`). The stamp is still there: every
            // session end nils this BEFORE the discard that removes it.
            guard lastAuthenticatedUserId == nil else { return }
            let ended = oldValue ?? deviceStoresOwner
            endingSessionOwner = ended
            // The parked push's owner: never a sign-in this process adopted without its profile,
            // which never registered this phone for pushes (`stampOrLaunchOwner`).
            if let pushOwner = oldValue ?? stampOrLaunchOwner { endedSessionUserId = pushOwner }
        }
    }

    /// The account whose fan-out stopped at its identity fence while it stayed signed in, so the
    /// same-account branch still owes it the work below that fence (`noteCutFanOut`). Never read
    /// for any other account. Every full fan-out clears it, and the first sign-in after a session
    /// end is always a full one. Kept apart from `lastAuthenticatedUserId`, whose nil means a
    /// session END.
    private var fanOutOwedTo: String?
    /// Bumped by every full fan-out, so a fan-out its fence stopped can tell a newer one started.
    private var fanOutsStarted = 0

    /// True once we have operated tokenless while still holding a credential — see
    /// `enterRestoringWindow()`. Consumed by the next successful `onAuthenticated`.
    private var didWriteAsGuestWhileRestoring = false

    /// Bumped when a sign-in BEGINS (`signIn`, `signUp`, `confirmEmail`, `completeSocialSignIn`),
    /// before its network round trip and whether or not it ever stores a credential, and by
    /// `signOut`. Nothing else moves it: `AuthService.refreshToken()` stores a rotated pair without
    /// a bump, and a dead credential's teardown does not bump it either.
    ///
    /// `restoreSession` is single-flight only against ITSELF: an interactive `signIn` runs
    /// outside `restoreTask`, so a backoff retry can be suspended mid-flight while the user
    /// signs in on the very flaky network that scheduled it. Without this, the restore resumes,
    /// finds its own profile read failed, and calls `setAuthToken(nil)` — stripping the good
    /// token the sign-in just installed. The UI then says `.authenticated` with no token on the
    /// wire, and NOTHING recovers it: every healing trigger routes through
    /// `restoreSessionIfNeeded`, whose guard is `auth.status != .authenticated`. Terminal for
    /// the app run, with every `.guestAllowed` write silently going to the guest partition.
    /// A restore that starts AFTER the bump, while that sign-in is still running, would take the
    /// new value as its own, so it does not start at all (`signInsInFlight`). `AuthService` reads
    /// it too: a sign-in that a newer bump overtook adopts nothing (`AuthService.signInGeneration`).
    private var credentialGeneration: UInt64 = 0

    /// The `credentialGeneration` of every sign-in still running, from its bump until it returns.
    /// While the set is non-empty, no restore starts (`performRestore`). A set rather than the one
    /// newest value: with one slot, a newer sign-in returning first, or a `signOut` moving the
    /// generation, ended the hold while an older sign-in still ran (review 2026-12-24, item 1).
    /// Each sign-in inserts its own value and removes it (`endSignInHold`); nothing else writes it.
    ///
    /// The bump fences off a restore that was ALREADY running. One that starts after it, while the
    /// sign-in waits on the network (a foreground, the network coming back, a refused request),
    /// took the sign-in's own value, so none of its guards could tell the two apart. It read the
    /// token the sign-in had just stored, and its transient failure disarmed the client. The
    /// sign-in then published `.authenticated` over a client with no token, and nothing healed that
    /// for the rest of the app run.
    ///
    /// How a sign-in leaves the session: `.authenticated`, or its own `.restoring` window with a
    /// retry (`settleSessionWithoutProfile`), or signed out after a refused credential. One that
    /// fails before it stores anything, one that ends in `.needsEmailConfirmation`, and one a newer
    /// sign-in or a sign-out overtook leave the status as it was. `endSignInHold` then gives a
    /// stored credential its retry.
    private var signInsInFlight: Set<UInt64> = []

    /// A restore that `signInsInFlight` held back: a trigger that found a sign-in running
    /// (`performRestore`, `restoreSession`), a credential refused during one (`handleAuthFailure`)
    /// or an auth error held during one (`handleError`). Once no sign-in is left, the restore runs
    /// if the session still needs one (`endSignInHold`).
    private var restoreHeldForSignIn = false

    /// An auth error `handleError` held while a sign-in ran: no sign-out and no toast, since it
    /// may be about the session the sign-in replaces, and the sign-in settles the session itself.
    /// A session still signed in, with a token, once none is left is re-checked
    /// (`endSignInHold`): the client clears a token only for a refused refresh, so an error the
    /// server answered for an account it no longer has (AUTH_ACCOUNT_NOT_FOUND) left the token
    /// armed and every request refused, with nothing to re-check it (review 2026-12-25 #4, A3).
    private var authErrorHeldForSignIn = false

    /// Owed when a session that looked signed in was sent to re-check its stored credential
    /// instead of being ended on the spot (`endSignInHold`'s no-token branch, the publish
    /// backstop): the `credentialGeneration` it was owed in. If the re-check finds the credential
    /// dead, the teardown says so, as `endSessionForDeadCredential` would have; it put the user
    /// on the sign-in wall with no word (review 2026-12-25 #4, A4). A sign-in or a sign-out moves
    /// the generation and voids it; publishing `.authenticated` clears it.
    private var deadCredentialNoticeOwed: UInt64?

    /// The `sub` of the credential this launch's one Keychain read found (the same value the
    /// launch binds the account snapshots to), or nil. Read, never trusted (auth.md §8): it
    /// authenticates nothing and is no Keychain read. It names WHOSE per-account choice a
    /// `.restoring` window records before the profile loads — exposed only while restoring,
    /// through `AppActions.restoringAccountId`. Cleared when a session ends, and void once any
    /// sign-in installs another credential (`credentialGeneration` moved — 2026-12-14 check: a
    /// sign-in as B during A's cold-launch `.restoring` window must not record B's choices as A's).
    var launchCredentialSubject: String? {
        guard let read = launchCredentialRead, read.generation == credentialGeneration else { return nil }
        return read.subject
    }
    /// The launch read's `sub` and the `credentialGeneration` it was read under.
    private var launchCredentialRead: (subject: String, generation: UInt64)?

    // MARK: - Identity generation (what a loaded screen belongs to)

    /// Bumped when the identity behind the wire CHANGES — sign-in, sign-out, account switch,
    /// or the deliberate disarm during a transient restore. Surfaces stamp what they loaded
    /// under and skip a reload when it still matches.
    ///
    /// The subtle half is what does NOT bump it: **discovering** whose credential we already
    /// hold. A cold launch primes the stored token before any tab mounts, so the mount-time
    /// load is already answered for the right user; the `.authenticated` that lands a moment
    /// later is a STATUS change, not an identity change. Reloading for it fetched
    /// `/home/dashboard` four times per launch and re-ran the whole Tracking fan-out for tabs
    /// nobody was looking at.
    ///
    /// Distinct from `credentialGeneration` above, which is a restore-invalidation counter with
    /// a different lifetime — do not merge them.
    private(set) var identityGeneration: Int = 0

    /// `"u:<id>"` / `"guest"`, or nil for "we have not been told yet".
    private var resolvedIdentityKey: String?

    /// Record who the wire currently answers as. See `identityGeneration`.
    private func resolveIdentity(_ userId: String?) {
        let key = userId.map { "u:\($0)" } ?? "guest"
        defer { resolvedIdentityKey = key }
        // FIRST resolution of the process is a discovery, not a change — see above.
        guard let previous = resolvedIdentityKey, previous != key else { return }
        identityGeneration &+= 1
    }

    /// The identity behind the wire ENDED or was replaced — always a change, even when it is
    /// the first thing this process resolves.
    ///
    /// The distinction from `resolveIdentity` matters at exactly one moment, and getting it
    /// wrong strands a screen: a cold launch that primes a DEAD credential sends the
    /// mount-time loads with that token and has them rejected, then concludes "guest". Treated
    /// as a discovery, nothing would reload and the active tab would hold its 401 error until
    /// the user happened to switch tabs. It is a change: what we sent was not who we are.
    private func invalidateIdentity(_ userId: String?) {
        resolvedIdentityKey = userId.map { "u:\($0)" } ?? "guest"
        identityGeneration &+= 1
    }

    /// The client token was deliberately stripped while a stored credential is still held
    /// (`enterRestoringWindow`). Requests now answer as the per-install guest, so anything
    /// loaded from here belongs to a different identity than what came before — even though
    /// `auth.status` never reaches `.unauthenticated` and no observer fires. Without this bump
    /// a 60s auto-refresh tick during a flaky-network restore could load guest data and stamp
    /// it as the user's, and the heal would then decline to replace it.
    private func noteCredentialDisarmed() {
        guard resolvedIdentityKey != "guest" else { return }
        resolvedIdentityKey = "guest"
        identityGeneration &+= 1
    }

    /// Bumped ONLY by a tier change that happens after the profile has hydrated once.
    ///
    /// `user.tier` is declared `= .free` and `applyProfile` writes the real value during
    /// restore, so the first write is HYDRATION, not an upgrade — and an observer watching
    /// `user.tier` directly fired on every cold launch of every paying account. Views that
    /// unlock content on a purchase must observe THIS.
    private(set) var entitlementGeneration: Int = 0

    /// Distinguishes the hydration write from a real change. Checked inside `applyProfile`
    /// rather than from a view, because `onChange` delivery is deferred to the next update
    /// pass — by which time a view-side "was this the first write?" flag already reads true.
    private var hasHydratedProfileOnce = false

    /// Move this install's guest watchlist + portfolios + Learn progress onto the account that
    /// just signed in (Learn covers completions AND book bookmarks — one unified table).
    ///
    /// Deliberately NOT latched in `UserDefaults`: the endpoint is idempotent by construction
    /// (the rows are gone the second time, and it refuses the shared legacy bucket outright), and
    /// a persisted latch would permanently skip the claim for anyone who signed in on a build
    /// that shipped before this call existed — the exact users who need it. One cheap indexed
    /// POST per auth transition is the right trade.
    ///
    /// Never throws and never blocks sign-in: the user is already authenticated by the time this
    /// runs, so a failure here must not turn a successful sign-in into a visible error.
    private func claimGuestDataIfNeeded() async {
        guard !isClaimingGuestData else { return }
        isClaimingGuestData = true
        defer { isClaimingGuestData = false }

        do {
            // `AccountRepository.shared` rather than an injected dependency: adding one would mean
            // changing `configure(apiClient:authService:)`, whose only caller is iosApp.swift.
            // Matches how the two lines below reach SettingsSyncManager / PushNotificationManager.
            let result = try await AccountRepository.shared.claimGuestData()
            // No refresh signal is published on purpose: `TrackingViewModel.loadData()` has no
            // "already loaded" short-circuit, so the Tracking tab re-reads whenever it reappears
            // after the sign-in sheet dismisses. A revision counter here would be state nothing
            // observes.
            // ⚠️ A PARTIAL FAILURE ARRIVES AS HTTP 200, NOT AS A THROW.
            //
            // The backend deliberately never raises mid-claim: it catches, logs, and answers
            // 200 with `{"claimed": {all zeros}, "error": "<ExcType>"}`
            // (users.py:376-385, pinned by
            // tests/test_guest_data_claim.py::test_a_failure_PART_WAY_THROUGH_still_returns_rather_than_raises).
            // That is the right server behaviour — a half-migrated claim must not look like a
            // transport error — but on this side it lands in the SUCCESS branch.
            //
            // Inspecting it only inside `#if DEBUG` meant a release build treated the
            // designed failure signal as a success: no toast, no analytics, no log. The user
            // finishes sign-up, lands on an empty watchlist, and nothing anywhere records
            // that their data is still sitting in the guest partition. That is exactly the
            // shape `.claude/rules/auth.md` rule 6 bans ("banned on these paths: a bare
            // `try?`, a `catch` that only prints, and `#if DEBUG`-only reporting").
            //
            // Route it through the same two lines the `catch` below uses, so both failure
            // modes are reported identically.
            if let error = result.error {
                Analytics.shared.track(.backgroundSyncFailed, [
                    "op": .string("claim_guest_data"),
                    "code": .string("PARTIAL_\(error)"),
                ])
                showToast(
                    "We couldn't move your saved tickers to your new account. Pull to refresh, or sign in again.",
                    type: .warning
                )
            }

            #if DEBUG
            if let skipped = result.skipped {
                print("ℹ️ [AppState] guest claim skipped: \(skipped)")
            } else if let error = result.error {
                print("⚠️ [AppState] guest claim partial failure: \(error)")
            } else {
                print("✅ [AppState] guest claim: \(result.claimed.watchlistItems) watchlist, \(result.claimed.portfolios) portfolio(s)")
            }
            #endif
        } catch {
            // The most consequential of the silent ones: this is what moves a guest's watchlist,
            // portfolios and Learn progress onto the account they just created. Failing quietly
            // means the user finishes onboarding, signs up, and lands on an EMPTY watchlist with
            // no idea their work is still sitting in the guest partition. Surfaced, not just
            // logged — it is recoverable (the claim is idempotent, so a later sign-in retries).
            let appError = AppError.from(error)
            Analytics.shared.track(.backgroundSyncFailed, [
                "op": .string("claim_guest_data"),
                "code": .string(appError.analyticsCode),
            ])
            showToast(
                "We couldn't move your saved tickers to your new account. Pull to refresh, or sign in again.",
                type: .warning
            )
            #if DEBUG
            print("⚠️ [AppState] claimGuestData failed: \(appError.message)")
            #endif
        }
    }

    // MARK: - Credit balance (one copy, ordered reads)
    //
    // `user.credits` is the ONLY balance the app displays: the Account card, Buy Credits and
    // the Research tab's card and badge all render it (Learn renders no balance at all).
    // `ResearchViewModel` keeps a MIRROR (`creditBalance`, fed back through
    // `ResearchViewWithBinding`'s `.onChange(of: appState.user.credits)`), because its
    // Generate gates read it and its own credits GET is pinned by tests — but that GET lands
    // here first, through `adoptCredits(_:from:)`.
    //
    // Exactly two methods write a balance into `user.credits`: `performCreditsRefresh()` and
    // `adoptCredits(_:from:)`. Both are fenced three ways:
    //  • IDENTITY — `identityGeneration` captured when the request is SENT. A read in flight
    //    across a sign-out or an account switch never writes the ended session's balance back
    //    (auth.md §7); a purchase decision would be made against it.
    //  • SESSION — a read SENT, or answered, while `auth.status` is `.unauthenticated` never
    //    lands. The identity fence cannot see a read sent AFTER a sign-out, under the NEW
    //    generation. Sign-out used to keep the ended account's token armed through its
    //    unregister and `/auth/logout` round trips, so a reload the sign-out itself triggered
    //    read THAT account's balance — and the next account to sign in on the device would be
    //    shown it. `AuthService.beginSignOut()` now disarms synchronously, before the generation
    //    moves; this fence stays for a refresh in flight that re-arms the ended token until
    //    sign-out's backstop clears it. `.restoring` is not refused: its token is disarmed, so
    //    the client refuses those reads itself.
    //  • SEND ORDER — every read takes a number from `creditsReadSeq` before it goes out, and
    //    only an answer newer than the last one applied may land. Without it a slow read sent
    //    BEFORE a chat turn's charge could overwrite the fresher read sent after it, and the
    //    badge would show the pre-charge balance until the next refresh.
    //
    // Callers of `refreshCredits()`: the `onAuthenticated` fan-out, `refreshEntitlement`,
    // Buy Credits on open, Profile, chat after a turn that moved credits, the report screen's
    // paid door (Path B), the Reports list noticing a row whose credits moved, the research
    // pushes, and the delayed settle re-read. `ResearchViewModel.loadCredits()` does NOT go
    // through here: it sends its own GET and hands the answer to `adoptCredits`.

    /// The read that `refreshCredits()` is running, if any. Concurrent callers JOIN it.
    ///
    /// Three independent paths call it on a signed-in launch — the `onAuthenticated`
    /// fan-out, `refreshEntitlement()` via the `.caydexEntitlementChanged` observer that
    /// `drainUnfinishedTransactions()` can post, and Buy Credits — and they used to collide on
    /// `GET /users/me/credits`.
    private var creditsTask: Task<AppError?, Never>?
    /// Bumped by EVERY `refreshCredits()` call, joiners included. The running task compares
    /// it before and after each GET: a call that arrived while a GET was in flight may have
    /// been made right AFTER a charge that GET predates, so the task runs once more for it
    /// rather than handing it an answer older than its own call.
    private var creditsDemand = 0
    /// The number handed to the most recently SENT read (`performCreditsRefresh` and every
    /// `beginCreditsRead()` ticket share it), and the number of the newest one applied.
    private var creditsReadSeq = 0
    private var creditsAppliedSeq = 0
    /// When a balance was last applied, and for whom — `refreshCreditsIfStale`'s clock.
    private var creditsFreshness: CreditsFreshness?
    /// The one pending delayed re-read (`refreshCreditsAfterSettle`); calls coalesce on it.
    private var settleCreditsTask: Task<Void, Never>?
    /// Set by a call that arrived while that re-read was pending: its own money event is owed a
    /// full delay too, so the task runs one more round after its first read.
    private var settleCreditsRearmed = false
    /// The first settle read plus at most one re-armed round. A call that lands during that
    /// round is served by its read (less than a full delay after it), and a warning says so.
    private static let maxSettleRounds = 2
    /// A run of re-reads ends here even if callers keep arriving; the last joiners then get an
    /// answer up to one GET older than their call, and a warning says so.
    private static let maxCreditsRefreshRounds = 3

    /// Take a send-order number for a credits read issued OUTSIDE this class
    /// (`ResearchViewModel.loadCredits()`, via `AppActions`). Call it BEFORE the request goes
    /// out, then hand the answer and this ticket to `adoptCredits(_:from:)`.
    func beginCreditsRead() -> CreditsReadTicket {
        creditsReadSeq &+= 1
        return CreditsReadTicket(
            seq: creditsReadSeq,
            identity: identityGeneration,
            sentSignedOut: auth.status == .unauthenticated
        )
    }

    /// Land a balance read elsewhere — only if it is still this identity's, its session had not
    /// ended, and it is newer than what is shown. A dropped answer reports `.superseded` with
    /// the balance that won, so the caller can mirror THAT instead of keeping the value it was
    /// refused for.
    func adoptCredits(_ credits: CreditInfo, from ticket: CreditsReadTicket) -> CreditsAdoption {
        guard ticket.identity == identityGeneration else {
            #if DEBUG
            print("ℹ️ [AppState] credits answer from a previous identity dropped")
            #endif
            return .superseded(current: user.credits)
        }
        // See the SESSION fence above: sent with an ended session's still-armed token.
        guard !ticket.sentSignedOut, auth.status != .unauthenticated else {
            #if DEBUG
            print("ℹ️ [AppState] credits answer for an ended session dropped")
            #endif
            return .superseded(current: user.credits)
        }
        guard ticket.seq > creditsAppliedSeq else {
            #if DEBUG
            print("ℹ️ [AppState] credits answer #\(ticket.seq) dropped — #\(creditsAppliedSeq) is newer")
            #endif
            return .superseded(current: user.credits)
        }
        user.credits = credits
        creditsAppliedSeq = ticket.seq
        creditsFreshness = CreditsFreshness(identity: ticket.identity, at: Date())
        return .applied
    }

    /// Re-read the balance into `user.credits`, joining a read already in flight and running
    /// once more when a call arrived during it (see `creditsDemand`).
    ///
    /// Returns nil on success and on every outcome that is nobody's failure — a superseded
    /// answer, one for a different identity or an ended session, a refusal for want of an
    /// armed token, a cancellation — and the error otherwise, so a screen that asked (Profile) can surface
    /// it. Everyone else ignores the result: a background balance read must never raise UI.
    @discardableResult
    func refreshCredits() async -> AppError? {
        creditsDemand &+= 1
        if let running = creditsTask, !running.isCancelled {
            return await running.value
        }
        let task = Task { [weak self] () -> AppError? in
            guard let self else { return nil }
            var failure: AppError?
            for round in 1...Self.maxCreditsRefreshRounds {
                let covered = self.creditsDemand
                failure = await self.performCreditsRefresh()
                if covered == self.creditsDemand { break }
                if round == Self.maxCreditsRefreshRounds {
                    print("⚠️ [AppState] credits refresh still in demand after \(round) reads — stopping; the next trigger re-reads")
                }
            }
            // Cleared HERE, as the task's own last act, rather than after `await
            // task.value` below. Between a task finishing and its awaiting caller
            // being resumed, a THIRD caller can run and observe a completed-but-still
            // -registered task: it would "join" something already done and return
            // instantly without ever loading. That is a silently skipped refresh —
            // and for `handleIdentityChange` it would mean adopting a load that
            // completed under the PREVIOUS identity.
            self.creditsTask = nil
            return failure
        }
        creditsTask = task
        return await task.value
    }

    private func performCreditsRefresh() async -> AppError? {
        // Captured BEFORE the request — see the IDENTITY and SESSION fences above.
        let identity = identityGeneration
        let sentSignedOut = auth.status == .unauthenticated
        creditsReadSeq &+= 1
        let seq = creditsReadSeq
        do {
            let credits = try await apiClient.request(
                endpoint: .getUserCredits,
                responseType: CreditInfo.self
            )
            guard identity == identityGeneration else { return nil }
            guard !sentSignedOut, auth.status != .unauthenticated else { return nil }
            guard seq > creditsAppliedSeq else { return nil }
            user.credits = credits
            creditsAppliedSeq = seq
            creditsFreshness = CreditsFreshness(identity: identity, at: Date())
            return nil
        } catch {
            let appError = AppError.from(error)
            // Nobody is waiting for a cancelled read, and a read refused because no token is
            // armed (signed out, or the `.restoring` window) is the session's state, not a
            // sync failure: no analytics, no error — the last-known balance stays.
            if appError.isCancellation { return nil }
            if case .signInRequired = appError {
                #if DEBUG
                print("ℹ️ [AppState] credits refresh refused — no token armed")
                #endif
                return nil
            }
            Analytics.shared.track(.backgroundSyncFailed, [
                "op": .string("credits_refresh"),
                "code": .string(appError.analyticsCode),
            ])
            #if DEBUG
            print("⚠️ [AppState] refreshCredits failed: \(appError.message)")
            #endif
            // A failure that belongs to an identity that has since ended is not this
            // session's to show.
            return identity == identityGeneration ? appError : nil
        }
    }

    /// Foreground re-read: the month may have rolled over, or credits moved on another device,
    /// while the app was in the background.
    ///
    /// Deliberately weaker than `refreshCredits()`, so a cold launch still sends exactly one
    /// `GET /users/me/credits`: it does nothing before the process's first read was sent (the
    /// `onAuthenticated` fan-out owns that one), skips a balance applied for this identity less
    /// than `maxAge` ago, and JOINS a read in flight without adding demand to it.
    func refreshCreditsIfStale(maxAge: TimeInterval = 60) async {
        guard auth.isAuthenticated else { return }
        guard creditsReadSeq > 0 else { return }
        if let fresh = creditsFreshness, fresh.identity == identityGeneration,
           Date().timeIntervalSince(fresh.at) < maxAge {
            return
        }
        if let running = creditsTask, !running.isCancelled {
            _ = await running.value
            return
        }
        await refreshCredits()
    }

    /// One re-read a few seconds from now, for a money event whose refund (or charge) lands a
    /// round trip AFTER the change the app just saw: a report row reading `failed` before its
    /// refund RPC committed, or a chat turn the app stopped listening to that the server may
    /// still persist and charge — or refund.
    ///
    /// Calls made while one is pending coalesce into it AND re-arm it: the first read still goes
    /// out on the first call's timer, then the task waits one more full `delay` and reads again.
    /// Without the re-arm a later event inherited whatever was left of the earlier one's wait —
    /// a report flipping to `failed` 3.9 s into a chat turn's timer was re-read 0.1 s later,
    /// before its refund RPC had committed, and the badge kept the charge until something else
    /// re-read it.
    func refreshCreditsAfterSettle(delay: Duration = .seconds(4)) {
        guard settleCreditsTask == nil else {
            settleCreditsRearmed = true
            return
        }
        settleCreditsTask = Task { [weak self] in
            for round in 1...AppState.maxSettleRounds {
                try? await Task.sleep(for: delay)
                guard let self else { return }
                let rearmed = self.settleCreditsRearmed
                self.settleCreditsRearmed = false
                let again = rearmed && round < AppState.maxSettleRounds
                if rearmed && !again {
                    print("⚠️ [AppState] settle re-read re-armed after \(round) rounds — reading now; the next trigger re-reads")
                }
                // The slot stays held only while another round is owed, so a call during that
                // round re-arms this task instead of starting a second timer.
                if !again { self.settleCreditsTask = nil }
                // Signed out (or reconnecting) since: the next session reads its own balance.
                guard self.auth.isAuthenticated else {
                    self.settleCreditsTask = nil
                    return
                }
                await self.refreshCredits()
                if !again { return }
            }
        }
    }

    /// Sign out. Ends the session locally FIRST, synchronously — Keychain cleared, client disarmed
    /// (`AuthService.beginSignOut()`) — then resets local state for a snappy UI. The device detach
    /// and `/auth/logout` run in the background with the ended token passed explicitly
    /// (`AuthService.finishSignOut(_:)`).
    func signOut() {
        // BEFORE anything below changes the identity: every screen reloads on that change, and a
        // reload built while the client still held the token went out as the ENDED account.
        if let authService {
            let handoff = authService.beginSignOut()
            Task { await authService.finishSignOut(handoff) }
        }
        // Invalidate any restore already in flight.
        //
        // ⚠️ This counter is bumped by signIn / signUp / completeSocialSignIn but WAS NOT
        // bumped here, so `performRestore` — which captures it before `await
        // fetchCurrentUserNoRetry()` — could not see a sign-out. ProfileView deliberately
        // offers Sign Out during `.restoring`, so the window is not theoretical: the
        // profile fetch would return after the sign-out had cleared everything, take the
        // success path, and drive the app back to `.authenticated` carrying the EX-USER's
        // profile with no token on the wire. Nothing recovers that — every healing trigger
        // is gated on `auth.status != .authenticated`.
        credentialGeneration &+= 1
        invalidateIdentity(nil)
        auth.status = .unauthenticated
        user = UserState()
        watchlist = WatchlistState()
        research = ResearchState()
        // Stop healing: there is deliberately nothing to restore now, and a pending backoff
        // would otherwise fire mid-sign-out and try to resurrect the session.
        cancelRestoreBackoff()
        lastAuthenticatedUserId = nil

        // One funnel. The settings clear used to be a second call here, which is precisely why
        // the other two session-end paths missed it.
        discardDataForEndedSession()
    }

    /// The account was DELETED server-side (`DELETE /users/me` answered): revoke this device's
    /// Google grant, then sign out (SOC-04). The server revokes the Apple grant itself, before it
    /// deletes the account; Google's grant lives in GoogleSignIn on the device, so the device
    /// revokes it. Disconnect FIRST: it reads the token to revoke synchronously, and the sign-out
    /// that follows signs GoogleSignIn out (`AuthService.finishSignOut`). Both callers — Settings
    /// and the Profile view model — go through here. It ends the session of whoever is signed in
    /// NOW, so ask `hasMovedOn(from:)` first.
    func signOutAfterAccountDeletion() {
        // Whose account this was, read BEFORE `signOut()` clears it. Only THAT entry goes; another
        // account's offline completions on this phone are not the deleted account's to erase
        // (an unconditional drop did that, 2026-12-21). `endedSessionUserId` comes last: a session
        // can end while the DELETE is out (an Apple revoke can land first), and then it is the only
        // name left for the account.
        let deletedUserId = lastAuthenticatedUserId ?? user.profile?.id ?? endedSessionUserId
        // The deleted account's progress is never kept, not even for a moment: at the cap of four
        // accounts, keeping it evicted the oldest OTHER account's entry before the drop could run.
        endingDeletedAccount = true
        SocialSignInService.disconnectGoogleGrant()
        signOut()
        endingDeletedAccount = false
        EndedLearnProgress.drop(for: deletedUserId)   // an entry an earlier end of this session kept
        // After the sign-out, whose session-end funnel clears it.
        showsAccountDeleted = true
    }

    /// Whether this phone has moved on from `accountId`: another account is signed in, is signing in,
    /// or was the last one to sign out. For the answer to a deletion, which can take a minute. The
    /// person may have left that account since, and `signOutAfterAccountDeletion()` signs out WHOEVER
    /// is here, drops THEIR kept lessons and tells THEM their account is deleted (2026-12-28).
    func hasMovedOn(from accountId: String?) -> Bool {
        guard let accountId else { return false }
        // A sign-out now would end a sign-in that has not finished. Not asked while
        // `.authenticated`: this account's own sign-in is still counted during its fan-out.
        if auth.status != .authenticated, !signInsInFlight.isEmpty { return true }
        let owner: String?
        switch auth.status {
        case .authenticated:
            owner = user.profile?.id
        case .unauthenticated:
            owner = endedSessionUserId ?? accountId
        case .unknown, .loading, .restoring:
            // The profile can still be an earlier session's here (see `pushRecipient`).
            owner = adoptedSessionOwner ?? user.profile?.id
        }
        // A session nobody can name is not known to be this account's.
        guard let here = owner else { return true }
        return here.caseInsensitiveCompare(accountId) != .orderedSame
    }

    /// "Sign out of all devices" (migration 214): the server ends EVERY session of the account —
    /// this one included — then this device signs out locally exactly like `signOut()`.
    ///
    /// Throws (and changes nothing locally) when the server could not do it, so the caller can say
    /// so: a sign-out-everywhere that silently only signed out here would leave the user believing
    /// a thief was evicted. On success the local half runs in the same main-actor turn as the
    /// `noteSessionsEndedByServer()` mark, so `finishSignOut` skips the detach and the logout —
    /// both would 401 against the token the server just evicted, and the server already detached
    /// every device.
    func signOutEverywhere() async throws {
        guard let authService else { throw APIError.authRequired }
        try await authService.signOutAllDevices()
        authService.noteSessionsEndedByServer()
        signOut()
    }

    /// Drop this device's Learn progress + bookmarks because the session that owned them ended.
    ///
    /// Learn state is DEVICE-GLOBAL — the four stores' UserDefaults keys carry no user id — so
    /// leaving it in place handed the next account to sign in on this device the previous user's
    /// data: each store's `hydrate()` unions the stale local set into the new account's view, and
    /// `pushUnsynced()` then POSTs those items INTO that account, durable and visible on all of
    /// its other devices.
    ///
    /// Costs a signed-in user nothing: their rows are on the server, so signing back in
    /// re-hydrates everything. Lessons and cores that never reached the server are kept for that
    /// one account (`EndedLearnProgress`).
    private func discardDataForEndedSession() {
        // Bump FIRST: a hydrate issued seconds ago is still in flight and would otherwise land
        // after these resets and refill the stores with the ended session's rows.
        LearnIdentityEpoch.bump()
        // Whose session this was. On an account switch the id is still set; every other path
        // cleared it a moment ago, which is what named `endingSessionOwner` (nobody named → kept for
        // nobody, never for an account whose session ended earlier). Never for a DELETED account
        // (`signOutAfterAccountDeletion`).
        if !endingDeletedAccount {
            EndedLearnProgress.keep(for: lastAuthenticatedUserId ?? endingSessionOwner)
        }
        endingSessionOwner = nil
        BookProgressStore.shared.reset()
        JourneyProgressStore.shared.reset()
        MoneyMovesProgressStore.shared.reset()
        BookmarkStore.shared.reset()
        // The saved Money Move topic is the same device-global bug class: one slug under a
        // defaults key with no user id in it. Left behind, the next account sees the previous
        // user's saved topic AND `pushUnsynced` writes it into their own rows.
        MoneyMoveBookmarkStore.shared.reset()
        // Followed whales belong here for exactly the same reason the four Learn stores do:
        // `WhaleService.followedWhaleIds` persists to a device-global UserDefaults key with no
        // user id in it, and nothing cleared it on sign-out. So account B, signing in on A's
        // phone, saw A's followed investors — and any list the server hadn't yet reconciled
        // stayed wrong. Same bug class, same fix, one funnel.
        WhaleService.shared.reset()
        // The rating prompt's count of finished lessons and read reports. When this phone was last
        // asked stays: iOS's limit belongs to the phone, not to the account.
        ReviewPromptStore.shared.clearForEndedSession()
        // Not the same bug class as the stores above — the starter-question payload is
        // impersonal by contract, so nothing here leaks between accounts. It is cleared for
        // FRESHNESS: the store refetches only when its ET day-key is stale, so a session
        // change that carries a warm store into a new account would otherwise keep serving
        // whatever was fetched before the switch.
        ChatStartersStore.shared.clearForEndedSession()
        // Search history is the same bug class one more time: tickers the user opened and
        // questions they asked Cay AI, on a device-global UserDefaults key with no user id in
        // it. Left behind, the next account to sign in on this phone reads the previous user's
        // searches — and re-taps them straight into their own session.
        SearchHistoryStore.shared.reset()
        // The search-pick de-dup set is the same kind of thing: the ended user's own picks on a
        // device-global key. Left behind, the next account's first week of picks would be
        // silently skipped — and a pick still in flight must not land in their state.
        SearchTrendingStore.shared.clearForEndedSession()
        // Narration entitlement is device-global state in the same sense: the ended session's
        // tier must not carry into the next account, and any Learn audio still playing is
        // now unentitled. `.free` is the safe direction — it locks, never unlocks.
        LearnAudioEntitlement.shared.lockForEndedSession()
        // Same argument, one layer down: a signed book URL minted for the ended session is
        // still valid for hours, and this store is keyed by nothing but curriculum order.
        BookAudioURLStore.shared.reset()
        // And the BYTES those two guards protect. `LearnAudioCache` mirrors Pro/Max-gated
        // narration into Library/Caches (up to 400 MB); locking the entitlement and dropping
        // the signed URLs left every downloaded clip on disk for the next account on this
        // phone — playable through any path that reads the cache before it asks the gate.
        LearnAudioCache.shared.purgeAll()
        // Where each book and article was left: listening data with no user id in it. After the
        // lock above, whose stop writes the playing narration's place down one last time.
        AudioManager.shared.clearResumePointsForEndedSession()
        // The widget snapshot is the same bug class with the widest blast radius: it lives in
        // a device-global App Group container, and unlike everything else here it is visible
        // on the HOME SCREEN — the previous account's holdings and their biggest mover,
        // readable without unlocking into the app at all.
        WidgetRefreshService.shared.clearForEndedSession()
        // The detail-screen repository is a process-lifetime singleton whose keys carry a
        // ticker and no user id (`holders_TER`), and since 2026-09-17 one of its payloads is
        // TIER-SHAPED: `/holders` withholds the Congress segment for a Free caller and stamps
        // `congress_locked`. A 24 h entry cached under a Pro session would therefore serve
        // that account's unlocked Congress rows to the Free account that signs in next on
        // this phone (and the reverse hands a paying user the locked stub). Same bug class as
        // the stores above, same funnel. `entitlementGeneration` covers an in-session tier
        // change; this covers the session boundary.
        StockRepository.shared.clearForEndedSession()
        // The on-device Home snapshot: the ended account's watchlist, group name and prices in
        // Library/Caches, painted on the next cold launch. Unbinds and deletes; the store's
        // epoch fence also refuses a dashboard load that was still in flight.
        HomeDashboardSnapshotStore.shared.clearForEndedSession()
        // The Updates and Tracking snapshots: the ended account's news feed, and its holdings
        // with shares and values, in Library/Caches. Same rule as Home's: unbind and delete.
        UpdatesFeedSnapshotStore.shared.clearForEndedSession()
        TrackingSnapshotStore.shared.clearForEndedSession()
        // The last diversification scale the server answered with (UserDefaults, device-wide):
        // it chooses which kept score may paint before the live one, so it ends with the session.
        TrackingScoringScale.clearForEndedSession()
        // The last "Personalized Explanations" answer (UserDefaults, device-wide): the next
        // account must not open Settings on this one's consent.
        PersonalizationConsentStore.shared.clearForEndedSession()
        // The stock detail snapshots: per ticker, the ended account's last overview,
        // Financials, plan-shaped Holders and Analysis. Same rule: unbind and delete.
        TickerDetailSnapshotStore.shared.clearForEndedSession()
        // The URL cache (Library/Caches/Cache.db): builds before 2026-12-21 sent every API call
        // through `URLSession.shared`, whose disk cache kept sign-in passwords (the stored
        // request), tokens, chat transcripts and holdings (security audit IOS-SEC-1/2).
        // `APIClient` no longer caches; this drops whatever an older build left, and the ended
        // session's images with it.
        URLCache.shared.removeAllCachedResponses()
        // The detailed-analysis PDFs downloaded this session (tmp/report-pdfs): paid AI analysis
        // and, on Pro/Max, Congress names. Synchronous, best-effort, logs a failure.
        ReportPDFViewModel.removeCachedReportPDFs()
        // Sign in with Apple's pending name and account link (SOC-04/05) are device-global too —
        // Keychain items with no Caydex user in their key. Left behind, a person's name and Apple
        // user id would stay on this phone after their session ended (auth.md §7).
        // Synchronous (two deletes, like `clearToken`'s), so a sign-in that follows can never be
        // overtaken by this clear and lose what it just wrote.
        // ⚠️ Not on an account SWITCH (the id is still set, see the top): the incoming sign-in has
        // already recorded ITS Apple link and queued ITS Terms acceptance. Both are keyed by
        // account and ignore a foreign owner's, and clearing them here dropped them: Apple's
        // revocation check went dark for that session, and an acceptance not yet sent was lost
        // (2026-12-21). The outgoing account's pending Apple name still goes.
        if lastAuthenticatedUserId == nil {
            AppleSignInStore.clearForEndedSession()
            // A Terms acceptance still queued for the ended session must never be sent under the
            // next account's token. Synchronous, like the clear above.
            TermsAcceptanceRecorder.shared.clearForEndedSession()
        } else {
            AppleSignInStore.clearPendingName()
        }
        // Whose these stores were: they are about to be empty, so nobody's.
        UserDefaults.standard.removeObject(forKey: Self.deviceStoresOwnerKey)

        // Everything below used to sit OUTSIDE this funnel, called only from `signOut()`. That
        // covered exactly one of the three ways a session ends — the other two (a dead access
        // token, a dead refresh token) left all of it behind. Those are not edge cases: an
        // expired or revoked session is the ordinary way a session dies.
        //
        // Synced preferences: 13 notify_* toggles plus persona, appearance, playback speed and
        // haptics, all on device-global keys. `hydrate()` only overwrites keys the server
        // actually returns, so the next account inherits the gaps — and its first `push()`
        // writes the previous user's preferences up as its own, across all of their devices.
        SettingsSyncManager.shared.clearLocalForEndedSession()
        // APNs: without this the phone keeps receiving the ended account's watchlist alerts,
        // and the only server-side detach requires the session that just died.
        PushNotificationManager.shared.clearLocalRegistrationForEndedSession()
        // The inbox badge and any parked tap are device-global with no user id, so they
        // survive a session end unless cleared here — handing the next account to sign in
        // on this phone the previous user's unread count, and possibly opening a screen
        // they never asked for. Same reasoning as the Learn stores above.
        unreadNotificationCount = 0
        // The APP-ICON badge as well, which the assignment above does NOT reach: it is owned
        // by iOS, survives the process, and is visible without launching the app at all. Left
        // alone, the next account to sign in on this phone opens to a home screen still
        // showing the PREVIOUS user's unread count — a number they cannot clear by reading
        // anything, because the rows behind it belong to an account that is gone. Routed
        // through the one writer so the icon and the tab agree here as everywhere else.
        // (auth.md §7: a store keyed without a user id must be reset when a session ends.)
        AppState.notificationUnreadDidChange(0)
        // The ended account's banners too: one left in Notification Center would open its alert
        // inside the next account's session.
        UNUserNotificationCenter.current().removeAllDeliveredNotifications()
        // And the object that PRODUCES that count. It is a singleton now (so the badge can be
        // refreshed away from the Alerts tab), which means it no longer dies with the view —
        // `AlertsTabContent`'s own `.reloadOnIdentityChange` reset is no longer sufficient on
        // its own, and the ended session's notification rows would otherwise sit in memory for
        // the next account to open the tab and read.
        NotificationInboxViewModel.shared.reset()
        pendingPushNotification = nil
        pendingResearchTicker = nil
        pendingResearchRerun = nil
        pendingUpdatesFocus = nil
        // The note about a deleted account is that account's, never the next session's.
        showsAccountDeleted = false
        // `presentationResetToken` is deliberately NOT reset here — see its declaration.
        PortfolioStore.shared.reset()
        // Same reason: the price alerts in this store are the signed-out user's own
        // data, and the detail-header bell renders straight off it.
        PriceAlertStore.shared.reset()
        // The Activity chip selection. Not the caller's DATA, but the same bug class: a
        // UserDefaults key with no user id in it, so the next account to sign in on this
        // phone would open Alerts onto a list already narrowed by someone else's filter.
        UserDefaults.standard.removeObject(forKey: ActivityFilter.storageKey)
        // The Reports persona filter and the Updates News filter: the same bug class — FILTERS
        // on device-global keys. Their ViewModels outlive the session and re-read these stores
        // in `handleIdentityChange`, which drops the in-memory copies too. The two sorts, the
        // news-tone window and the All Whales sort are display preferences and stay.
        UserDefaults.standard.removeObject(forKey: ResearchViewModel.personaFilterKey)
        UserDefaults.standard.removeObject(forKey: NewsFilterOptions.storageKey)
        // Consent is per person and must never be inherited — see the note on the method.
        AIConsentStore.shared.resetForEndedSession()
        // The launch credential named whose `.restoring` window this was; a session that ended
        // has none. (The per-account Insights switches and kept summary OFFs stay: they are
        // those accounts' own, resumed when they sign back in.) Nor does a sign-in adopted
        // without its profile: the stores it named the owner of were just emptied.
        launchCredentialRead = nil
        adoptedSessionOwner = nil

        // Abandon this install's GUEST partition, and forget that we ever wrote to it.
        //
        // A signed-in user's writes land there during a `.restoring` window (the client token
        // is disarmed while X-Guest-Id keeps going out). That is recoverable when the session
        // heals — `onAuthenticated` claims the rows. It is NOT recoverable when the session
        // ENDS: the device keeps pointing at the same bucket, so it reads the previous user's
        // tickers straight back, and the next person to sign up on this phone has those rows
        // CLAIMED onto their account by POST /users/me/claim-guest-data — which cannot tell an
        // ex-user's bucket from a legitimate pre-signup one.
        didWriteAsGuestWhileRestoring = false
        GuestIdentity.rotateForEndedSession()
    }

    /// End the hold a sign-in put on restores when that sign-in returns (its `defer`). Restores
    /// stay held while any other sign-in still runs. When the last one returns, the session is
    /// left in a state that heals by itself:
    ///  • `.authenticated` with a token on the client: a sign-in settled it, and a held restore
    ///    is dropped (not needed). An auth error `handleError` held during the sign-in has the
    ///    session re-checked once (`recheckSessionAfterHeldAuthError`, review 2026-12-25 #4, A3).
    ///  • `.authenticated` with NO token on the client: a credential refused during the sign-in
    ///    took it (the refused request's token was cleared, and its restore held). A stored
    ///    credential is re-checked (`.restoring` and a retry), and if it is dead the teardown says
    ///    the session ended (`deadCredentialNoticeOwed`, A4); with nothing stored the session
    ///    ends (review 2026-12-24 #3, R4-HOLD-1).
    ///  • otherwise the sign-in leaves no token on the client (it disarms it here). A refresh
    ///    already in flight can re-arm it afterwards, carried under a UI that says not signed in
    ///    until the pending retry heals (review #3, R4-HOLD-4). A stored credential then gets ONE
    ///    pending retry: the one its own `.restoring` window scheduled, the restore this hold kept
    ///    back (run now), or a fresh backoff. Each sign-in cancels the pending backoff when it
    ///    begins, and a sign-in that stored nothing left the session with no retry at all (review
    ///    2026-12-24, item 4).
    ///  • with nothing stored, a `.restoring` session is resolved to signed out by a restore
    ///    (`performRestore`'s no-token branch): an overtaken sign-in may have undone the
    ///    credential it had stored over the earlier one.
    private func endSignInHold(_ generation: UInt64) {
        guard signInsInFlight.remove(generation) != nil else { return }
        guard signInsInFlight.isEmpty else {
            Self.signInHoldLog.notice("a sign-in returned; restores stay held for the \(self.signInsInFlight.count, privacy: .public) still running")
            return
        }
        let held = restoreHeldForSignIn
        restoreHeldForSignIn = false
        let heldAuthError = authErrorHeldForSignIn
        authErrorHeldForSignIn = false
        guard auth.status != .authenticated else {
            // Signed in, yet the client may carry no token: a credential refused while the sign-in
            // ran is cleared from the client before its handler is told (`APIClient`'s
            // `handleUnrecoverableAuthFailure`), and the handler held it. Returning then left
            // `.authenticated` with no token and dead tokens stored, which nothing heals: every
            // trigger skips a signed-in session (review 2026-12-24 #3, R4-HOLD-1). Settled the way
            // the publish backstop settles it.
            guard apiClient.isArmed else {
                if authService.hasStoredToken {
                    Self.signInHoldLog.warning("sign-in hold ended: signed in with no token on the client — re-checking the stored credential")
                    deadCredentialNoticeOwed = credentialGeneration
                    enterRestoringWindow(generation: credentialGeneration)
                } else {
                    Self.signInHoldLog.error("sign-in hold ended: signed in with no token on the client and none stored — ending the session")
                    endSessionForDeadCredential()
                }
                return
            }
            if heldAuthError {
                Self.signInHoldLog.notice("sign-in hold ended: signed in, with an auth error held during the sign-in — re-checking the session")
                Task { await self.recheckSessionAfterHeldAuthError() }
                return
            }
            Self.signInHoldLog.notice("sign-in hold ended: the session is signed in (a restore was held: \(held, privacy: .public))")
            return
        }
        if apiClient.disarmAuthToken() != nil {
            noteCredentialDisarmed()
            // As `enterRestoringWindow` records it: requests go out tokenless until the heal.
            didWriteAsGuestWhileRestoring = true
            Self.signInHoldLog.notice("sign-in hold ended with a token on the client and the session not signed in — disarmed")
        }
        if authService.hasStoredToken {
            if restoreBackoffTask != nil {
                Self.signInHoldLog.notice("sign-in hold ended: a stored credential, its retry already scheduled")
            } else if held {
                Self.signInHoldLog.notice("sign-in hold ended: running the restore it held back")
                Task { await self.restoreFresh(trigger: "held-for-sign-in") }
            } else {
                Self.signInHoldLog.notice("sign-in hold ended: a stored credential with no retry pending — scheduling one")
                scheduleRestoreBackoff()
            }
        } else if auth.status == .restoring {
            Self.signInHoldLog.notice("sign-in hold ended: .restoring with nothing stored — resolving it")
            Task { await self.restoreFresh(trigger: "sign-in-left-nothing") }
        } else {
            Self.signInHoldLog.notice("sign-in hold ended: nothing stored, nothing to restore")
        }
    }

    /// A restore that never joins the one in flight. A restore still running here MAY have begun
    /// before a sign-in that has since returned, and then it settles nothing: joined, this trigger
    /// was dropped too (review 2026-12-24, item 3). One a trigger started after the sign-in
    /// returned is valid; waiting for it and running one more is harmless (review #3, R4-HOLD-4),
    /// except for the fired backoff (`unlessRetryScheduled`). It cleared its own handle before
    /// coming here, so a handle set again after the wait means the restore it waited on failed for
    /// a temporary reason and scheduled its own retry: one more restore now only stepped the
    /// backoff twice (review 2026-12-25 #6). The other callers keep running one: `endSignInHold`
    /// may call with a retry already pending that will find nothing stored and do nothing.
    private func restoreFresh(trigger: String, unlessRetryScheduled: Bool = false) async {
        if let inFlight = restoreTask {
            await inFlight.value
        }
        guard auth.status != .authenticated else { return }
        if unlessRetryScheduled, restoreBackoffTask != nil {
            Self.signInHoldLog.info("backoff: the restore it waited on scheduled its own retry — starting nothing now")
            return
        }
        await restoreSession(trigger: trigger)
    }

    /// Re-check a signed-in session once after `handleError` held an auth error during a sign-in
    /// (`endSignInHold`). Through the client's own 401 path, never `fetchCurrentUserNoRetry`: an
    /// access token that merely expired is refreshed, and a refused refresh ends the session there
    /// (`handleAuthFailure`). An auth error that still comes back here was not a refresh's (an
    /// account the server no longer has): it is handled as it would have been with no sign-in
    /// running (`handleError`: a sign-out, which takes the token off the client first, and its
    /// message), unless the session moved meanwhile (a sign-in or a sign-out moves
    /// `credentialGeneration`, an account change `identityGeneration`). Never
    /// `endSessionForDeadCredential` here: it leaves the client's token armed, which only the
    /// refused-refresh path has already cleared. Anything else (offline, 5xx, a refresh that could
    /// not complete) leaves the session as it is (review 2026-12-25 #4, A3).
    private func recheckSessionAfterHeldAuthError() async {
        let generation = credentialGeneration
        let identity = identityGeneration
        do {
            _ = try await authService.fetchCurrentUser()
        } catch {
            guard AppError.from(error).isAuthError, generation == credentialGeneration,
                  identity == identityGeneration, auth.status == .authenticated,
                  signInsInFlight.isEmpty else { return }
            Self.signInHoldLog.notice("the held auth error is confirmed: the session is refused — handling it now")
            handleError(error)
        }
    }

    /// At a sign-in's start, while the session is not signed in: no token stays on the client
    /// while it runs. A restore that armed the earlier credential before the bump would keep it on
    /// every request the sign-in's wait lets through, and that restore is superseded and will not
    /// disarm it (review 2026-12-24, item 5). The Keychain copy is kept; `endSignInHold` gives it
    /// its retry if the sign-in stores nothing.
    private func disarmForSignIn() {
        guard auth.status != .authenticated, apiClient.disarmAuthToken() != nil else { return }
        noteCredentialDisarmed()
        // As `enterRestoringWindow` records it: what goes out while this runs goes out tokenless,
        // so a heal of the same account claims the guest partition too.
        didWriteAsGuestWhileRestoring = true
        Self.signInHoldLog.notice("sign-in began while a restore held the client armed — disarmed until the sign-in settles")
    }

    /// Whether a sign-in starting now replaces a session: one signed in, or one whose stored
    /// credential is still being re-checked (`.restoring`). The sign-in's tokens overwrite that
    /// session's in the Keychain. Read as each sign-in's first step, before any await, for
    /// `settleSessionWithoutProfile` (review 2026-12-25 #4, B2).
    private var signInReplacesASession: Bool {
        auth.status == .authenticated || auth.status == .restoring
    }

    /// After a sign-in's `AuthService` call returns its profile: if a newer sign-in or a sign-out
    /// began meanwhile, that one owns the session, and this one publishes nothing. Without it, a
    /// late answer published its account over the newer one's tokens (review 2026-12-24, item 1).
    /// `AuthService` already adopts nothing for an overtaken sign-in and undoes one overtaken during
    /// its profile read; this is the backstop, at the step where the profile would be published.
    private func ensureSignInIsCurrent(_ generation: UInt64) throws {
        guard generation == credentialGeneration else {
            Self.signInHoldLog.notice("a sign-in returned after a newer sign-in or a sign-out began — not publishing its profile")
            throw CancellationError()
        }
    }

    /// Sign in. Throws on failure so the SignInView can render the error inline.
    func signIn(email: String, password: String) async throws {
        // A newer credential is about to be installed: invalidate any restore suspended
        // mid-flight, and stop a scheduled backoff firing into the middle of this.
        credentialGeneration &+= 1
        let generation = credentialGeneration
        let replacesSession = signInReplacesASession
        // Hold back any restore that starts while this runs, too: it would take this generation as
        // its own (`signInsInFlight`). Every exit ends the hold, a thrown one included.
        signInsInFlight.insert(generation)
        defer { endSignInHold(generation) }
        cancelRestoreBackoff()
        disarmForSignIn()
        // NO `auth.status = .loading` here. `iosApp.swift` renders `SplashView()` for
        // `.loading`, so setting it swapped the ROOT view out mid-request — tearing down the
        // Account sheet, the SignInView presented on top of it, and the `errorMessage` the
        // catch below is about to set. Every failed sign-in therefore dumped the user back on
        // Home with no explanation, no matter how good the backend's error was. Found by
        // driving the Simulator; no test could see it.
        //
        // Nothing is lost: `SignInView` owns `isSubmitting`, which drives the in-button
        // spinner and disables the form. `.loading` is for app-launch/restore, not for a
        // request made from a screen that is already on top of a rendered app.
        do {
            // Bind the profile so the id can be passed on. Calling `onAuthenticated()` with no
            // id here left `lastAuthenticatedUserId` nil after every interactive sign-in, which
            // disarmed BOTH guards inside it: the account-switch discard never ran, and the
            // next restore re-ran the whole fan-out. See `onAuthenticated` for the leak.
            let profile = try await authService.signIn(email: email, password: password)
            try ensureSignInIsCurrent(generation)
            applyProfile(profile)
            await establishAuthenticatedSession(userId: profile.id)
        } catch let adopted as SignedInProfileUnavailable {
            // The password was accepted and the tokens stored; only the profile read failed.
            await settleSessionWithoutProfile(adopted, generation: generation, replacesSession: replacesSession)
            throw adopted.underlying
        } catch {
            // Status untouched: the caller was already `.unauthenticated` or `.restoring`, and
            // forcing `.unauthenticated` here would discard a `.restoring` credential that is
            // still perfectly good.
            throw error
        }
    }

    /// Sign up. Throws on failure so the SignInView can render the error inline.
    ///
    /// Returns the outcome because email confirmation is REQUIRED: the normal result is
    /// `.needsEmailConfirmation`, where the account exists but there is no session yet, so
    /// auth status must stay `.unauthenticated`. Treating that as a successful sign-in would
    /// drop the user into an app with no working token.
    @discardableResult
    func signUp(
        email: String, password: String, displayName: String
    ) async throws -> SignUpOutcome {
        // A newer credential is about to be installed: invalidate any restore suspended
        // mid-flight, and stop a scheduled backoff firing into the middle of this.
        credentialGeneration &+= 1
        let generation = credentialGeneration
        let replacesSession = signInReplacesASession
        // No restore starts until this returns (`signInsInFlight`, see `signIn`).
        signInsInFlight.insert(generation)
        defer { endSignInHold(generation) }
        cancelRestoreBackoff()
        disarmForSignIn()
        // NO `auth.status = .loading` here. `iosApp.swift` renders `SplashView()` for
        // `.loading`, so setting it swapped the ROOT view out mid-request — tearing down the
        // Account sheet, the SignInView presented on top of it, and the `errorMessage` the
        // catch below is about to set. Every failed sign-in therefore dumped the user back on
        // Home with no explanation, no matter how good the backend's error was. Found by
        // driving the Simulator; no test could see it.
        //
        // Nothing is lost: `SignInView` owns `isSubmitting`, which drives the in-button
        // spinner and disables the form. `.loading` is for app-launch/restore, not for a
        // request made from a screen that is already on top of a rendered app.
        do {
            let outcome = try await authService.signUp(
                email: email, password: password, displayName: displayName
            )
            switch outcome {
            case .needsEmailConfirmation:
                break   // no session yet; leave the status exactly as it was
            case .signedIn(let profile):
                try ensureSignInIsCurrent(generation)
                applyProfile(profile)
                await establishAuthenticatedSession(userId: profile.id)
            }
            return outcome
        } catch let adopted as SignedInProfileUnavailable {
            // Confirmation disabled project-side, the session issued, the profile read failed.
            await settleSessionWithoutProfile(adopted, generation: generation, replacesSession: replacesSession)
            throw adopted.underlying
        } catch {
            throw error   // status untouched — see signIn
        }
    }

    /// Confirm a new account's address with its emailed code and sign in with the password the
    /// user just typed. Mirrors `signIn` step for step — it IS a sign-in: a newer credential is
    /// about to be installed, so the restore machinery is fenced off first, and the profile is
    /// adopted exactly as a password sign-in adopts it.
    ///
    /// Returns `.confirmedPendingConnection` rather than throwing when the server confirmed the
    /// address and issued a session but the profile read then failed on the network: the
    /// session is kept (`.restoring`, healed by the backoff), and the code is spent, so the
    /// screen must say "confirmed" instead of inviting a retry that would fail as AUTH_CODE_INVALID.
    func confirmEmail(
        email: String, code: String, password: String
    ) async throws -> EmailConfirmationOutcome {
        credentialGeneration &+= 1
        let generation = credentialGeneration
        let replacesSession = signInReplacesASession
        // No restore starts until this returns (`signInsInFlight`, see `signIn`).
        signInsInFlight.insert(generation)
        defer { endSignInHold(generation) }
        cancelRestoreBackoff()
        disarmForSignIn()
        do {
            let profile = try await authService.confirmEmail(email: email, code: code, password: password)
            try ensureSignInIsCurrent(generation)
            applyProfile(profile)
            await establishAuthenticatedSession(userId: profile.id)
            return .signedIn
        } catch let adopted as SignedInProfileUnavailable {
            if await settleSessionWithoutProfile(adopted, generation: generation, replacesSession: replacesSession) {
                return .confirmedPendingConnection
            }
            throw adopted.underlying
        } catch {
            throw error   // status untouched — see signIn
        }
    }

    /// Re-send the signup confirmation email.
    func resendConfirmation(email: String) async throws {
        try await authService.resendConfirmation(email: email)
    }

    /// Settle a sign-in whose credential the server ACCEPTED — tokens in the Keychain, client
    /// armed — but whose `/users/me` read then failed (IOS-AUTH-09, SOC-03).
    ///
    /// Left alone, that state was half signed in: every request carried the new Bearer while
    /// the UI said signed out, and the next foreground or network-restored trigger signed the
    /// user in without a word. So:
    ///   • a TRANSIENT failure (offline, 5xx) enters the same `.restoring` window a launch uses
    ///     — Keychain kept, client disarmed, a restore scheduled — and returns true. The user
    ///     typed a correct password; a network blip must not cost them it.
    ///   • an AUTH failure (the server refused the token it had just minted) undoes the
    ///     adoption and leaves the user signed out — there is nothing left to restore. A sign-in
    ///     that began over a session (`replacesSession`: signed in, or `.restoring`) had already
    ///     overwritten that session's tokens, so that session is over too. It is ended in full,
    ///     as a dead credential ends one (`endSessionForDeadCredential`, auth.md §7). The bare
    ///     status change left its identity, its account's screens, the widget token and the
    ///     device-global stores behind, and said nothing (review 2026-12-25 #4, B2).
    ///
    /// Guarded by the generation captured when the sign-in began: a sign-out or another sign-in
    /// that landed during the profile read owns the session now, and this must not touch it.
    /// (`enterRestoringWindow` re-checks it, and `discardAdoptedSession` checks the epoch too.)
    /// Such a sign-in's own adoption is not left stored and armed (review 2026-12-24, item 1):
    /// `AuthService.undoIfSuperseded` undoes it and throws `CancellationError` instead of this
    /// failure, in the same main-actor turn as this guard, so the guard below is the backstop.
    @discardableResult
    private func settleSessionWithoutProfile(
        _ failure: SignedInProfileUnavailable, generation: UInt64, replacesSession: Bool
    ) async -> Bool {
        guard generation == credentialGeneration else { return false }
        if AppError.from(failure.underlying).isAuthError {
            if authService.discardAdoptedSession(epoch: failure.epoch) {
                if replacesSession {
                    endSessionForDeadCredential()
                } else {
                    auth.status = .unauthenticated
                }
            }
            return false
        }
        // No fan-out ran, and none will until a restore reads the profile: name the account whose
        // session this now is, so what its user finishes meanwhile is kept for it at a session end
        // (`deviceStoresOwner`). Named before the window opens, in the same main-actor turn
        // (`enterRestoringWindow` does not suspend), so any session end comes after it and clears
        // the name with the rest.
        if adoptedSessionOwner == nil, let account = failure.accountId, !account.isEmpty {
            adoptedSessionOwner = account
        }
        enterRestoringWindow(generation: generation)
        return true
    }

    /// Complete a social sign-in from a provider handshake.
    ///
    /// Both provider paths converge here. Not subject to the email-confirmation gate: Apple
    /// and Google supply an already-verified address.
    func completeSocialSignIn(_ result: SocialSignInResult) async throws {
        // A newer credential is about to be installed: invalidate any restore suspended
        // mid-flight, and stop a scheduled backoff firing into the middle of this.
        credentialGeneration &+= 1
        let generation = credentialGeneration
        let replacesSession = signInReplacesASession
        // No restore starts until this returns (`signInsInFlight`, see `signIn`).
        signInsInFlight.insert(generation)
        defer { endSignInHold(generation) }
        cancelRestoreBackoff()
        disarmForSignIn()
        // NO `auth.status = .loading` here. `iosApp.swift` renders `SplashView()` for
        // `.loading`, so setting it swapped the ROOT view out mid-request — tearing down the
        // Account sheet, the SignInView presented on top of it, and the `errorMessage` the
        // catch below is about to set. Every failed sign-in therefore dumped the user back on
        // Home with no explanation, no matter how good the backend's error was. Found by
        // driving the Simulator; no test could see it.
        //
        // Nothing is lost: `SignInView` owns `isSubmitting`, which drives the in-button
        // spinner and disables the form. `.loading` is for app-launch/restore, not for a
        // request made from a screen that is already on top of a rendered app.
        do {
            let profile: UserProfile
            switch result {
            case let .identityToken(provider, token, nonce, displayName, authorizationCode, appleUserID):
                profile = try await authService.signInWithProvider(
                    provider: provider, idToken: token, nonce: nonce, displayName: displayName,
                    authorizationCode: authorizationCode, appleUserID: appleUserID
                )
            case let .supabaseSession(accessToken):
                profile = try await authService.exchangeSupabaseSession(accessToken: accessToken)
            }
            try ensureSignInIsCurrent(generation)
            applyProfile(profile)
            await establishAuthenticatedSession(userId: profile.id)
        } catch let adopted as SignedInProfileUnavailable {
            // The provider and our backend both accepted; only the profile read failed.
            await settleSessionWithoutProfile(adopted, generation: generation, replacesSession: replacesSession)
            throw adopted.underlying
        } catch {
            // Failed BEFORE any token was stored. This used to force `.unauthenticated` on
            // every failure, which also discarded a `.restoring` user's still-good credential
            // (the Keychain kept it, the UI forgot it). Like `signIn`: only a caller holding no
            // credential at all is signed out here — which is what it already was.
            //
            // Not for a sign-in a newer one or a sign-out overtook (`CancellationError`): that one
            // decides the status. Moving it to `.unauthenticated` here swapped the root view and
            // took the newer sign-in's sheet with it.
            if generation == credentialGeneration {
                if !authService.hasStoredToken {
                    auth.status = .unauthenticated
                }
            }
            throw error
        }
    }

    // MARK: - Error Handling

    func handleError(_ error: Error) {
        let appError = AppError.from(error)

        // Nobody is waiting for this result any more (tab switch, view teardown, a
        // superseding request). Not a failure — and never a banner. See `AppError.cancelled`.
        guard !appError.isCancellation else { return }

        // Handle auth errors globally.
        //
        // This used to `signOut()` on ANY `.unauthorized`, which is far too blunt now that a
        // tokenless request produces a real auth error: a guest who never signed in would be
        // "signed out", wiping the device-global Learn stores and the synced settings with it.
        // Sign-out is reserved for a credential we KNOW is dead; a missing one asks for
        // sign-in, and a stored-but-unvalidated one heals.
        //
        // Not while a sign-in runs, for any auth error: the refusal may be about the PREVIOUS
        // session's stale request, and a sign-out there overtook the running sign-in (a spent
        // email code with it), then blamed "another sign-in" for it. The client hands a refusal it
        // does not carry over as a cancellation, but one decided before the sign-in armed
        // anything still arrives here. No sign-out and no toast: the sign-in settles the session,
        // a restore re-checks a session left unsigned, and a signed-in one is re-checked once
        // (`endSignInHold`). `reportMutationFailure` still says the user's action did not land
        // (review 2026-12-24 #3, F4; review 2026-12-25 #4, A3).
        if appError.isAuthError, !signInsInFlight.isEmpty {
            authErrorHeldForSignIn = true
            restoreHeldForSignIn = true
            Self.signInHoldLog.notice("an auth error during a sign-in — not signing out; the session is re-checked when the sign-in returns")
            return
        }
        switch appError {
        case .sessionEnded:
            // Not with no session to end (review 2026-12-24 #3, F4).
            guard auth.status == .authenticated || authService?.hasStoredToken == true else { return }
            signOut()
            currentError = appError
            return
        case .unauthorized, .tokenExpired:
            if hasUnusedStoredCredential {
                Task { await restoreSessionIfNeeded(trigger: "handleError") }
            } else if auth.status == .authenticated {
                signOut()
            }
            currentError = appError
            return
        case .signInRequired:
            // Never a sign-out: there was no session to end.
            // Nor a sign-in prompt while a stored credential waits to be restored (`.restoring`):
            // the rule `requestSignIn` keeps. A chat question refused there asked a user the app had
            // just told "You're still signed in" to sign in again, and signing in with ANOTHER
            // account is how one account's device data met the next (2026-12-21).
            if hasUnusedStoredCredential {
                Task { await restoreSessionIfNeeded(trigger: "handleError") }
                showToast("Reconnecting your account…", type: .info)
                return
            }
            // The refusal's own restore already healed the session: there is nothing to sign in to,
            // and the caller says to try again.
            if auth.status == .authenticated { return }
            currentError = appError
            return
        default:
            break
        }

        currentError = appError
    }

    /// Ask for sign-in, app-wide, with copy specific to what the user was trying to do.
    ///
    /// Routes through `currentError` so it reuses machinery that already exists and works:
    /// the global overlay renders `ErrorToastView`, whose action button is driven by
    /// `suggestedAction` — `.signInRequired` returns `.signIn`, which `RootView` already maps to
    /// presenting `SignInView`. That path was fully built and fed from exactly one line in the
    /// entire app.
    ///
    /// Report a failed USER-INITIATED mutation, visibly.
    ///
    /// This is the single pattern that replaces ~20 hand-rolled `print`-and-revert blocks —
    /// whale follow, the five star toggles, portfolio edits, onboarding watchlist writes. Each
    /// of those reverted the optimistic UI correctly and then said nothing, so from the user's
    /// side the app simply undid what they just did.
    ///
    /// Routing, by kind of failure:
    ///  * needs an account  → the sign-in prompt (actionable)
    ///  * session died      → handled by `handleError`, which heals or ends the session
    ///  * anything else     → a toast naming what failed
    ///
    /// Always logs, in every build configuration.
    ///
    /// - Parameters:
    ///   - action: infinitive phrase completing "Couldn't …", e.g. "follow this investor".
    ///   - signInFeature: phrase for the sign-in prompt if this turns out to be an auth failure.
    func reportMutationFailure(_ error: Error, action: String, signInFeature: String? = nil) {
        let appError = AppError.from(error)
        // Nothing failed and nobody is waiting; its message is empty by design.
        if appError.isCancellation { return }

        // Unconditional, not `#if DEBUG`. A release build that says nothing is how this class of
        // bug survived: the revert looked like a UI glitch and there was no trace anywhere.
        Analytics.shared.track(.mutationFailed, [
            "action": .string(action),
            "code": .string(appError.analyticsCode),
        ])

        switch appError {
        case .signInRequired:
            requestSignIn(for: signInFeature ?? action)
        case .unauthorized, .tokenExpired, .sessionEnded:
            // Let the session logic decide between healing and ending, then still tell the user
            // their action didn't land. While a sign-in runs `handleError` holds the error and
            // shows nothing, so the toast is this one's (auth.md §6; review 2026-12-25 #4, A3).
            if !signInsInFlight.isEmpty {
                showToast("Couldn't \(action). Please try again.", type: .error)
            }
            handleError(error)
        default:
            showToast("Couldn't \(action). \(appError.message)", type: .error)
        }
    }

    /// - Parameter feature: a verb phrase completing "Sign in to …", e.g. "follow investors".
    func requestSignIn(for feature: String?) {
        // A stored credential going unused is not a "please sign in" situation — it is a
        // restore that hasn't happened yet. Prompting there would ask an already-signed-in user
        // to sign in again, which is precisely the confusion this work exists to remove.
        if hasUnusedStoredCredential {
            Task { await restoreSessionIfNeeded(trigger: "sign-in-requested") }
            showToast("Reconnecting your account…", type: .info)
            return
        }
        signInPrompt = SignInPrompt(feature: feature)
    }

    /// Raise the global Cay AI chat, from the header bar of any tab.
    ///
    /// Deliberately NOT gated on sign-in: chat is `.guestAllowed` (a per-install identity, see
    /// auth.md §1a), so demanding an account here would delete a working feature for guests.
    /// The credit precharge on send is where a real account requirement, if any, belongs.
    func requestAIChat() {
        isAIChatPresented = true
    }

    func clearError() {
        currentError = nil
    }

    func showToast(_ message: String, type: ToastType = .info) {
        toastMessage = ToastMessage(message: message, type: type)

        // Auto-dismiss after 3 seconds
        Task {
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            if toastMessage?.message == message {
                toastMessage = nil
            }
        }
    }
}

// MARK: - Auth State

@Observable
final class AuthState {
    var status: AuthStatus = .unknown
    var accessToken: String?

    var isAuthenticated: Bool {
        status == .authenticated
    }

    var isLoading: Bool {
        status == .loading
    }
}

/// A pending request to sign in, raised by whatever the user was trying to do.
/// `Identifiable` so it can drive a `.sheet(item:)` — a new prompt replaces an older one rather
/// than being dropped by a stale boolean.
struct SignInPrompt: Identifiable, Equatable {
    let id = UUID()
    /// Verb phrase completing "Sign in to …", e.g. "follow investors".
    let feature: String?
}

enum AuthStatus: Equatable {
    case unknown
    case loading
    case authenticated

    /// Deliberate guest: no stored credential. The app is fully usable; "Sign In" is the honest
    /// affordance.
    case unauthenticated

    /// A credential IS stored but hasn't been validated yet, and a restore is being retried.
    ///
    /// This state had no representation before, and its absence was a real bug: the two
    /// transient-failure branches of restore labelled themselves `.unauthenticated`, so a
    /// signed-in user who launched on a flaky network was shown the same UI as someone who had
    /// never made an account — offered "Sign In" while holding a perfectly good token, for the
    /// rest of the app run. On the wire this behaves exactly like a guest (the client token is
    /// deliberately disarmed to keep the wire identity honest); the difference is that the UI
    /// says "Reconnecting" and something is actively trying again.
    case restoring
}

// MARK: - User State

@Observable
final class UserState {
    var profile: UserProfile?
    var credits: CreditInfo?
    var tier: UserTier = .free

    var displayName: String {
        profile?.displayName ?? "Guest"
    }

    var remainingCredits: Int {
        credits?.remaining ?? 0
    }

    var canGenerateResearch: Bool {
        remainingCredits > 0
    }
}

struct UserProfile: nonisolated Codable, Identifiable, Sendable {
    let id: String
    let email: String
    let displayName: String?
    let avatarUrl: String?
    let tier: String
    let createdAt: String

    /// Whether this account has a password at all — `nil` means UNKNOWN, not `false`.
    ///
    /// An Apple/Google account is provisioned by Supabase without one, so the Change Password
    /// screen was asking those users for a current password that has never existed and the
    /// server answered "Your current password is incorrect." Nothing on this side could tell:
    /// the provider string is a transient argument on the outbound sign-in body and was never
    /// persisted anywhere.
    ///
    /// ⚠️ Treat `nil` exactly like `true` — keep the classic Change Password affordance. `nil`
    /// means an older backend, or a probe that failed, and inventing "Set a Password" from an
    /// absent answer would strand a password-having user in a flow that rejects them.
    let hasPassword: Bool?

    /// e.g. `["apple"]`, `["google"]`, `["email", "google"]`. Display only — it names the
    /// sign-in method in copy. Never derive "has a password" from this.
    let authProviders: [String]?

    enum CodingKeys: String, CodingKey {
        case id, email, tier
        case displayName = "display_name"
        case avatarUrl = "avatar_url"
        case createdAt = "created_at"
        case hasPassword = "has_password"
        case authProviders = "auth_providers"
    }

    /// How to name the sign-in method in user-facing copy, e.g. "Apple". `nil` when we have no
    /// provider to name, so callers can fall back to generic wording rather than printing a raw
    /// identifier like "google" at the user.
    var primaryProviderLabel: String? {
        let known = ["apple": "Apple", "google": "Google"]
        return (authProviders ?? []).compactMap { known[$0.lowercased()] }.first
    }
}

/// Credit balance across BOTH pools.
///
/// `total` / `used` / `remaining` are the COMBINED position — the backend aggregates the
/// monthly (granted) pool and the purchased (consumable IAP) pool before sending them, so
/// every existing reader of `remaining` keeps working and a user holding purchased credits is
/// not shown 0 with a disabled Generate button.
///
/// ⚠️ `resetsAt` describes the GRANTED pool ONLY. App Store Guideline 3.1.1 forbids purchased
/// credits expiring, so anything that renders a reset date next to `remaining` must qualify it
/// with `purchasedRemaining` — otherwise the app is telling the user their paid credits
/// expire.
///
/// `Equatable` so `ResearchViewWithBinding` can mirror it with `.onChange(of:)`.
struct CreditInfo: nonisolated Codable, Equatable, Sendable {
    let total: Int
    let used: Int
    let remaining: Int
    let resetsAt: String?
    /// Optional because the app and the backend deploy independently — a build carrying this
    /// type can hit a Railway instance that predates the two-pool split.
    let grantedRemaining: Int?
    let purchasedRemaining: Int?
    /// The GRANTED pool's own totals. A `used / total` fraction is only meaningful within one
    /// pool — `total`/`used` above are lifetime-inclusive of every pack ever bought, so a
    /// monthly quota bar drawn from them never fills and cannot be read as "40 of your 50 this
    /// month".
    let grantedTotal: Int?
    let grantedUsed: Int?

    /// Credits that will survive the next monthly reset. 0 (not nil) when the backend has not
    /// told us, so callers can render honestly without special-casing.
    var purchasedCredits: Int { purchasedRemaining ?? 0 }
    /// Whether any part of this balance actually expires at `resetsAt`.
    var hasExpiringCredits: Bool { (grantedRemaining ?? remaining) > 0 }

    /// The MONTHLY quota only — what `resetsAt` actually describes. Falls back to the combined
    /// figures when talking to a backend that predates the split, which is exactly right there:
    /// before credit packs existed the combined balance WAS the monthly one.
    var monthlyTotal: Int { grantedTotal ?? total }
    var monthlyUsed: Int { grantedUsed ?? used }
    var monthlyRemaining: Int { grantedRemaining ?? remaining }

    /// Fraction of the MONTHLY allowance consumed, clamped to 0...1.
    ///
    /// Computed from the granted pool alone. Drawn from the combined `used / total` it is
    /// nonsense: buy a 1,200-credit pack on the Free tier and the bar reads 0/1250 forever,
    /// implying a monthly quota 25x the real one.
    var monthlyUsageFraction: Double {
        guard monthlyTotal > 0 else { return 0 }
        return min(max(Double(monthlyUsed) / Double(monthlyTotal), 0), 1)
    }

    enum CodingKeys: String, CodingKey {
        case total, used, remaining
        case resetsAt = "resets_at"
        case grantedRemaining = "granted_remaining"
        case purchasedRemaining = "purchased_remaining"
        case grantedTotal = "granted_total"
        case grantedUsed = "granted_used"
    }
}

/// The send-order number and identity a credits read was issued under — see
/// `AppState.beginCreditsRead()` / `adoptCredits(_:from:)`.
struct CreditsReadTicket: Sendable {
    let seq: Int
    let identity: Int
    /// `auth.status` was `.unauthenticated` when the read was sent: whatever token it carried is
    /// nobody's balance now. (`AuthService.beginSignOut()` disarms before the status moves, but a
    /// refresh in flight can re-arm the ended token until sign-out's backstop clears it.)
    let sentSignedOut: Bool
}

/// When `user.credits` was last applied, and for which `identityGeneration`.
struct CreditsFreshness {
    let identity: Int
    let at: Date
}

/// What `AppState.adoptCredits(_:from:)` did with an answer.
enum CreditsAdoption {
    case applied
    /// Dropped: an older read, one asked for by a previous identity, or one sent or answered
    /// after the session ended. `current` is the balance that stands, for the caller to mirror.
    case superseded(current: CreditInfo?)
}

enum UserTier: String, Codable, Sendable {
    case free
    case pro
    case premium
}

// MARK: - Watchlist State

@Observable
final class WatchlistState {
    var stocks: [WatchlistStock] = []
    var isLoading: Bool = false

    func contains(_ ticker: String) -> Bool {
        stocks.contains { $0.ticker.uppercased() == ticker.uppercased() }
    }

    func toggle(_ stock: WatchlistStock) {
        if let index = stocks.firstIndex(where: { $0.ticker == stock.ticker }) {
            stocks.remove(at: index)
        } else {
            stocks.insert(stock, at: 0)
        }
    }
}

struct WatchlistStock: Codable, Identifiable, Equatable, Sendable {
    var id: String { ticker }
    let ticker: String
    let companyName: String
    let logoUrl: String?
    var price: Double?
    var changePercent: Double?

    enum CodingKeys: String, CodingKey {
        case ticker
        case companyName = "company_name"
        case logoUrl = "logo_url"
        case price
        case changePercent = "change_percent"
    }
}

// MARK: - Research State

@Observable
final class ResearchState {
    var reports: [ResearchReportSummary] = []
    var generatingReports: Set<String> = [] // Report IDs currently generating
    // NOTE: there is deliberately no `selectedPersona` here. One used to exist, defaulted to
    // "buffett" — not even a valid persona key — and was never read or written by anything.
    // The Research tab's selection lives on `ResearchViewModel`, which is the only thing that
    // can honour the user's "Default Analyst" setting; a second copy here would be a
    // ready-made way to render the wrong analyst.

    func isGenerating(_ reportId: String) -> Bool {
        generatingReports.contains(reportId)
    }

    var hasActiveGeneration: Bool {
        !generatingReports.isEmpty
    }
}

struct ResearchReportSummary: Codable, Identifiable, Sendable {
    let id: String
    let stockId: String
    let ticker: String
    let companyName: String
    let investorPersona: String
    let status: String
    let title: String?
    let executiveSummary: String?
    let createdAt: String
    let completedAt: String?

    enum CodingKeys: String, CodingKey {
        case id
        case stockId = "stock_id"
        case ticker
        case companyName = "company_name"
        case investorPersona = "investor_persona"
        case status, title
        case executiveSummary = "executive_summary"
        case createdAt = "created_at"
        case completedAt = "completed_at"
    }

    var isCompleted: Bool { status == "completed" }
    var isFailed: Bool { status == "failed" }
    var isPending: Bool { status == "pending" || status == "processing" }
}

// MARK: - Toast Message

struct ToastMessage: Equatable, Sendable {
    let message: String
    let type: ToastType
}

enum ToastType: Sendable {
    case success
    case error
    case info
    case warning
}

// MARK: - Environment Key

extension AppState {
    /// What `\.appState` reads when no ancestor injected it: an empty, signed-out state that
    /// nothing ever updates. One shared instance, because a class default built in the `@Entry`
    /// line is a new object on every read, and SwiftUI reads it every time it applies
    /// `.environment(\.appState, _)`. That is also why it cannot log: a correctly injected
    /// launch reads it too.
    fileprivate static let notInjectedFallback = AppState()
}

extension EnvironmentValues {
    @Entry var appState: AppState = AppState.notInjectedFallback
}
