//
//  AppActions.swift
//  ios
//
//  A narrow bridge from the app's singleton services to AppState.
//
//  Why this exists: several long-lived services (`WhaleService`, `PortfolioStore`, the Learn
//  stores) are singletons that predate dependency injection here, and they are exactly the
//  places where a failed user action used to disappear into a `print`. They need two things —
//  "am I signed in?" and "surface this failure" — and nothing else.
//
//  This is the same shape the codebase already uses for `SettingsSyncManager.configure(appState:)`
//  and `PushNotificationManager.configure(appState:)`: a weak reference, set once at the app
//  root. It is deliberately NOT a general-purpose global `AppState` accessor — Views and
//  ViewModels must keep using `@Environment(AppState.self)` / init injection, per
//  .claude/rules/ios-swiftui.md. Widening this surface would quietly reintroduce the singleton
//  state coupling those rules exist to prevent.
//
//  The ONE documented exception is the credit balance (see `// MARK: - Credits`): ordered,
//  identity-fenced entry points only, for the two ViewModels that move it without an AppState.
//

import Foundation

@MainActor
final class AppActions {

    static let shared = AppActions()

    /// Weak: `AppState` owns the app's lifetime, never this.
    private weak var appState: AppState?

    private init() {}

    func configure(appState: AppState) {
        self.appState = appState
    }

    // MARK: - Queries

    /// Whether a usable credential is armed right now.
    ///
    /// Note this is `.authenticated` specifically, NOT "has a stored token": during `.restoring`
    /// the client token is deliberately disarmed, so a write issued then would land on the guest
    /// partition rather than the user's account. Treating that window as signed-out is the
    /// honest answer.
    var isSignedIn: Bool { appState?.auth.isAuthenticated ?? false }

    /// A credential IS stored but is not armed yet — the `.restoring` window.
    ///
    /// `isSignedIn == false` answers two very different questions with one word: "this is a
    /// deliberate guest" and "this is your account, mid-reconnect". For ACTIONS that collapse
    /// is correct and deliberate (see above). For COPY it is not: telling someone who is signed
    /// in to sign in is the same defect `.claude/rules/auth.md` §5 documents, and the restore
    /// backoff runs `2s → 8s → 30s → 120s → 300s` indefinitely, so the window is not brief.
    ///
    /// Use this to choose what to SAY, never to decide whether a write may proceed.
    var isRestoringSession: Bool { appState?.hasUnusedStoredCredential ?? false }

    /// WHOSE session this is: the signed-in profile's id. Set before `.authenticated` is
    /// published, KEPT through the `.restoring` window (the same account is expected back),
    /// and nil once a session ends (`user = UserState()` on every sign-out path).
    ///
    /// For stamping long-running work with the account that started it, so the work can stop
    /// when the account changes and survive a reconnect of the same one
    /// (`ResearchViewModel.generationMonitors`). Never to decide whether a write may proceed —
    /// that is `isSignedIn`, which is false while restoring.
    var currentAccountId: String? { appState?.user.profile?.id }

    /// WHOSE stored credential is reconnecting: the launch read's account (the token's `sub`,
    /// `AppState.launchCredentialSubject`), and ONLY while `isRestoringSession` — nil otherwise.
    ///
    /// On a cold launch `currentAccountId` is nil until `/users/me` answers, and the restore
    /// backoff can keep it nil for minutes. A per-account choice made in that window (the
    /// Portfolio Insights switch, the Saturday summary's OFF) is recorded for this account
    /// rather than dropped. Ask `currentAccountId` FIRST. Never to decide whether a write may
    /// proceed (that is `isSignedIn`); it authenticates nothing (auth.md §8).
    var restoringAccountId: String? {
        guard isRestoringSession else { return nil }
        return appState?.launchCredentialSubject
    }

    /// The account whose credential this launch found (`AppState.launchCredentialSubject`), at
    /// any auth status, until that session ends or another sign-in replaces it. Only for
    /// deciding which account owned a device-wide setting from before per-account settings
    /// (`TrackingViewModel.isInsightsEnabledStored`). Authenticates nothing (auth.md §8).
    var launchAccountId: String? { appState?.launchCredentialSubject }

    /// The plan a plan-shaped answer is fetched under, for stamping it in the on-device ticker
    /// snapshot (`TickerDetailSnapshotStore`): the hydrated profile's tier, or nil while no
    /// profile is loaded — `user.tier` sits on its `.free` default until then, and a guess
    /// would stamp a paid answer "free" (or the reverse). nil = plan unknown: such a part is
    /// neither saved nor painted.
    var currentEntitlementStamp: String? {
        guard let state = appState, state.user.profile != nil else { return nil }
        return state.user.tier.rawValue
    }

    /// Whose push it is (`AppState.pushRecipient`), for the push paths that have no AppState: the
    /// notification's "Mark as Read" (`NotificationInboxViewModel`) and the foreground banner
    /// (`AppDelegate`). Before `configure` (a background launch for that action), a tagged push is
    /// `.unconfirmed`: nothing here can say whose it is yet.
    func pushRecipient(_ sentTo: String?) -> PushRecipientVerdict {
        guard let appState else {
            return PushRecipientVerdict.of(sentTo: sentTo, signedInAccount: nil)
        }
        return appState.pushRecipient(sentTo)
    }

    // MARK: - Actions

    /// Raise the shared "this needs an account" prompt.
    func requestSignIn(for feature: String?) {
        appState?.requestSignIn(for: feature)
    }

    /// Report a failed USER-INITIATED mutation.
    ///
    /// The single funnel replacing ~20 hand-rolled `print`-and-revert blocks. Routes an
    /// auth failure to the sign-in prompt and everything else to a toast, and always logs —
    /// so a failure is never invisible, in any build configuration.
    ///
    /// - Parameters:
    ///   - action: an infinitive phrase completing "Couldn't …", e.g. "follow this investor".
    ///   - signInFeature: phrase for the sign-in prompt when the failure turns out to be an auth
    ///     one; falls back to `action` when omitted.
    func reportMutationFailure(_ error: Error, action: String, signInFeature: String? = nil) {
        appState?.reportMutationFailure(error, action: action, signInFeature: signInFeature)
    }

    /// Route a failure to the GLOBAL error host — the root toast, whose action button follows
    /// `AppError.suggestedAction`. For a failure whose remedy is a purchase: `.upgrade`
    /// (`.insufficientCredits`, `.planUpgradeRequired`) opens Buy Credits there, where a
    /// screen-local "Error / OK" alert is a dead end for someone who just ran out of credits.
    func handleError(_ error: Error) {
        appState?.handleError(error)
    }

    // MARK: - Credits
    //
    // A deliberate widening of this bridge, and the only one: the credit balance is the one
    // piece of `AppState`-owned data two ViewModels without an `AppState` must move.
    // `ResearchViewModel` sends its own credits GET (its shape is pinned by tests) and
    // `TickerReportViewModel` loads from its `init`, before any view could inject one. Both go
    // through the ORDERED, identity-fenced entry points below — never a raw setter — so a
    // balance only lands when it is this identity's and newer than the one on screen (see
    // `AppState`'s "Credit balance" section).

    /// A send-order ticket, taken BEFORE a credits request goes out. nil while unconfigured.
    func beginCreditsRead() -> CreditsReadTicket? {
        appState?.beginCreditsRead()
    }

    /// Land a balance read under `ticket`. `.applied` when there is nothing to fence against
    /// (unconfigured — previews), so the caller keeps its own value.
    @discardableResult
    func adoptCredits(_ credits: CreditInfo, from ticket: CreditsReadTicket?) -> CreditsAdoption {
        guard let appState, let ticket else { return .applied }
        return appState.adoptCredits(credits, from: ticket)
    }

    /// Fire-and-forget re-read of the shared balance after something that moved credits.
    func refreshCredits() {
        guard let appState else { return }
        Task { await appState.refreshCredits() }
    }

    /// One coalesced re-read a few seconds from now — see `AppState.refreshCreditsAfterSettle`.
    func refreshCreditsAfterSettle() {
        appState?.refreshCreditsAfterSettle()
    }
}
