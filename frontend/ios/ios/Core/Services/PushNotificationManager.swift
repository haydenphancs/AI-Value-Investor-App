//
//  PushNotificationManager.swift
//  ios
//
//  Coordinates APNs: requests notification permission, registers for remote
//  notifications, and hands the device token to the backend (POST /users/me/devices)
//  once the user is signed in. A token that arrives while signed-out is stashed and
//  flushed on the next sign-in (a push token is only useful bound to a real user).
//

import UIKit
import UserNotifications

extension Notification.Name {
    /// Posted when `hasRegisteredToken` or `isRegistering` may have changed, so an open
    /// Notifications screen can re-read them: the token lands well after the permission answer.
    static let caydexPushRegistrationChanged = Notification.Name("caydexPushRegistrationChanged")
}

@MainActor
final class PushNotificationManager {

    static let shared = PushNotificationManager()

    private let repository: AccountRepositoryProtocol
    private weak var appState: AppState?
    /// Token captured before sign-in. PERSISTED, not just in memory: a guest who
    /// grants permission during onboarding gets their token here, and an in-memory
    /// stash died with the process — so signing in a day later registered nothing.
    private var pendingToken: String? {
        get { UserDefaults.standard.string(forKey: Self.pendingTokenKey) }
        set {
            if let newValue {
                UserDefaults.standard.set(newValue, forKey: Self.pendingTokenKey)
            } else {
                UserDefaults.standard.removeObject(forKey: Self.pendingTokenKey)
            }
        }
    }
    private static let pendingTokenKey = "pending_apns_device_token"

    /// The token we last CONFIRMED with the backend. Persisted because sign-out has to name
    /// the token to detach it, and `pendingToken` is cleared the moment registration succeeds —
    /// so at sign-out time there was no record of what to unregister.
    private var registeredToken: String? {
        get { UserDefaults.standard.string(forKey: Self.registeredTokenKey) }
        set {
            if let newValue {
                UserDefaults.standard.set(newValue, forKey: Self.registeredTokenKey)
            } else {
                UserDefaults.standard.removeObject(forKey: Self.registeredTokenKey)
            }
            announceRegistrationChange()
        }
    }

    private static let registeredTokenKey = "registered_apns_device_token"

    /// True once a token has been CONFIRMED with the backend.
    ///
    /// Read by the Notifications screen so "iOS says authorized, but no device is registered"
    /// stops rendering as a healthy screen. That state is reachable — `didFailToRegister`
    /// records nothing — and it means every toggle on that screen is a control that cannot
    /// possibly work.
    var hasRegisteredToken: Bool { registeredToken != nil }

    /// True while a registration could still succeed: iOS was asked and has not answered yet,
    /// or the POST is on its way. "Not registered" is only a fact once this is false.
    var isRegistering: Bool {
        isAwaitingAPNsToken
            || registrationsInFlight.values.contains { $0.epoch == registrationEpoch }
    }

    /// Between asking iOS for a token and getting one. iOS may never answer (offline, no push
    /// entitlement), so it ends by itself after `apnsAnswerGrace`.
    private var isAwaitingAPNsToken = false
    private var apnsRequestCount = 0
    private static let apnsAnswerGrace: Duration = .seconds(6)

    /// Registration POSTs on their way, by request number.
    private var registrationsInFlight: [Int: (token: String, epoch: Int)] = [:]
    private var registrationCount = 0

    /// When the backend last confirmed `registeredToken`, in this process. Every foreground
    /// re-asserts the registration; a token confirmed this recently is not sent again.
    private var registrationConfirmedAt: ContinuousClock.Instant?
    private static let reassertInterval: Duration = .seconds(600)

    private var foregroundObserver: NSObjectProtocol?

    private func announceRegistrationChange() {
        NotificationCenter.default.post(name: .caydexPushRegistrationChanged, object: nil)
    }

    /// The ONE call to iOS for a token, so a request is always visible in `isRegistering`.
    private func requestAPNsToken() {
        apnsRequestCount &+= 1
        let request = apnsRequestCount
        isAwaitingAPNsToken = true
        UIApplication.shared.registerForRemoteNotifications()
        Task {
            try? await Task.sleep(for: Self.apnsAnswerGrace)
            guard request == apnsRequestCount, isAwaitingAPNsToken else { return }
            isAwaitingAPNsToken = false
            announceRegistrationChange()
        }
    }

    /// Re-assert the APNs registration when iOS already granted permission.
    ///
    /// Idempotent: iOS returns the cached token, so calling it on every foreground costs
    /// nothing. It has to run there, not just at launch, because **iOS only delivers a token
    /// in response to a registration call**. The recovery flow the permission banner is built
    /// to drive — denied → Open Settings → enable → come back — otherwise ends with the banner
    /// gone, every toggle live, and NO token sent to the backend until the user fully quits
    /// and relaunches. Nothing on screen said so.
    func registerIfAuthorized() async {
        let settings = await UNUserNotificationCenter.current().notificationSettings()
        guard settings.authorizationStatus == .authorized
                || settings.authorizationStatus == .provisional else { return }
        requestAPNsToken()
    }

    /// Optional + nil-coalesce, matching the codebase's repository-injection idiom (see
    /// `HomeDashboardViewModel.init` / `SearchViewModel.init`): `AccountRepository.shared` is
    /// MainActor-isolated, and a default-argument expression is evaluated at the CALL SITE,
    /// which the compiler checks as nonisolated. Resolving it inside this `@MainActor` init
    /// keeps the isolation honest. Injection for tests/previews is unchanged.
    private init(repository: AccountRepositoryProtocol? = nil) {
        self.repository = repository ?? AccountRepository.shared
    }

    func configure(appState: AppState) {
        self.appState = appState
        // UIKit does not call `AppDelegate.applicationDidBecomeActive` in a scene-based app
        // (this one generates a scene manifest), so the foreground re-assertion hangs on the
        // notification, which is posted either way. Both firing costs one request: see
        // `registerOrStash`.
        if foregroundObserver == nil {
            foregroundObserver = NotificationCenter.default.addObserver(
                forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main
            ) { [weak self] _ in
                Task { @MainActor [weak self] in await self?.registerIfAuthorized() }
            }
        }
        // Deliver a tap that arrived before this ran. See `pendingRoute`.
        if let parked = pendingRoute {
            pendingRoute = nil
            deliver(parked)
        }
    }

    /// A tap captured BEFORE `configure(appState:)` had run.
    ///
    /// This is the cold-launch path and it silently lost every tap. `configure` is called from
    /// `iosApp`'s `.task`, which runs after first render AND after an `await` on
    /// `ServerEnvironmentManager.resolve()` — while `userNotificationCenter(_:didReceive:)`
    /// fires as soon as the app is launched BY the tap. So `appState` was routinely still nil,
    /// `appState?.pendingPushRoute = route` wrote to nothing, and the app opened on Home with
    /// no error anywhere: the exact "tappable banner, tap does nothing" symptom that
    /// `NotificationRoute` was introduced to kill, just moved one layer up.
    ///
    /// In memory only, unlike `pendingToken`: a tap is meaningful for this launch, not a day
    /// later. If the process dies before AppState exists there is nothing worth restoring.
    private var pendingRoute: PushedNotification?

    /// Ask for notification permission; register for remote notifications on grant.
    /// Safe to call repeatedly — iOS only prompts once.
    ///
    /// Fire-and-forget. A caller that needs to redraw based on the ANSWER must use
    /// `requestAuthorizationResult()` instead — see the note there.
    func requestAuthorization() {
        Task { _ = await requestAuthorizationResult() }
    }

    /// The same request, AWAITING the user's actual answer.
    ///
    /// ⚠️ The fire-and-forget form cannot tell a caller what happened, and the two callers
    /// that need to know were guessing: they slept 500ms and re-read `authorizationStatus`.
    /// The system prompt is MODAL and a person takes seconds to read it, so that re-read
    /// almost always observed `.notDetermined` and the screen never updated. Measured on the
    /// simulator: tapping "Don't Allow" left the price-alert sheet showing no warning at all,
    /// which is the exact state the warning exists for.
    ///
    /// - Returns: whether permission was granted.
    @discardableResult
    func requestAuthorizationResult() async -> Bool {
        do {
            let granted = try await UNUserNotificationCenter.current()
                .requestAuthorization(options: [.alert, .badge, .sound])
            // The single most important number in the push funnel: iOS prompts ONCE,
            // so the grant rate is a one-shot measurement and a denial is permanent
            // until the user goes to Settings themselves. Without it there is no way
            // to tell "our copy is bad" from "nobody is being asked".
            //
            // The outcome is computed OUTSIDE the props literal on purpose: an inline
            // ternary puts `"granted" :` inside the dictionary, which the prop-key
            // source scan in `test_analytics_ingest.py` reads as a second key.
            let outcome = granted ? "granted" : "denied"
            Analytics.shared.track(.pushPermissionResult, ["reason": .string(outcome)])
            if granted {
                requestAPNsToken()
            }
            return granted
        } catch {
            #if DEBUG
            print("⚠️ [Push] authorization request failed: \(error.localizedDescription)")
            #endif
            Analytics.shared.track(.pushPermissionResult, ["reason": "error"])
            return false
        }
    }

    /// A notification was TAPPED. Hands it to AppState, where `ContentView` presents its
    /// DETAIL screen — the notification's own words first, the ticker only if the user then
    /// chooses it. Never the destination directly: see `PushedNotification`.
    func handleTap(_ pushed: PushedNotification) {
        // Park it if AppState is not wired yet — a cold launch FROM a tap gets here first.
        guard appState != nil else {
            pendingRoute = pushed
            return
        }
        deliver(pushed)
    }

    private func deliver(_ pushed: PushedNotification) {
        appState?.pendingPushNotification = pushed
    }

    /// The push kinds whose arrival means the user's credits just moved: a report finished
    /// (its precharge is now final) or failed (and its credits were refunded — the backend
    /// sends `research_failed` only after the refund). Mirrors `KIND_RESEARCH_COMPLETE` /
    /// `KIND_RESEARCH_FAILED` in `backend/app/services/notification_kinds.py`.
    private static let creditMovingKinds: Set<String> = ["research_complete", "research_failed"]

    /// Re-read the balance when a credit-moving push ARRIVES (foreground) or is TAPPED.
    /// On a cold launch from a tap `appState` is still nil here, and the `onAuthenticated`
    /// fan-out reads the balance anyway.
    func noteCreditMovingPush(_ info: [AnyHashable: Any]) {
        guard let kind = info["kind"] as? String,
              Self.creditMovingKinds.contains(kind),
              let appState,
              appState.auth.isAuthenticated else { return }
        Task { await appState.refreshCredits() }
    }

    /// Called by the AppDelegate with the raw APNs token.
    func didRegister(deviceToken: Data) {
        let token = deviceToken.map { String(format: "%02x", $0) }.joined()
        isAwaitingAPNsToken = false
        registerOrStash(token)
        announceRegistrationChange()
    }

    /// Detach this device from the account that is signing out.
    ///
    /// `device_tokens.token` is UNIQUE and the binding only ever moves when a NEW registration
    /// re-binds it — but a signed-out client has no session, so it never registers again. The
    /// row therefore kept pointing at the previous account and the sweeper kept delivering ITS
    /// watchlist alerts to this device: a phone showing the signed-out guest UI buzzing with
    /// someone else's tickers, which also discloses what they follow.
    ///
    /// Awaited by `AuthService.finishSignOut(_:)` with `sessionToken`, the credential of the
    /// session being ended: the call needs that session, and sign-out has already disarmed the
    /// client so the reloads its identity change sets off cannot go out as the ended account.
    /// Best-effort: a failure must never block sign-out.
    func unregisterCurrentDevice(authenticatedAs sessionToken: String) async {
        // Reading `pendingToken` is what makes this work at all on the deliberate sign-out path,
        // and it is not defensive padding — it fixes a deterministic ordering bug.
        //
        // `AppState.signOut()` DEFERS the backend logout into a `Task` and then runs the rest
        // of itself synchronously, reaching `discardDataForEndedSession()` →
        // `clearLocalRegistrationForEndedSession()`, which nils `registeredToken` and stashes
        // it in `pendingToken`. So by the time this runs, the guard it used to have had
        // already failed and `DELETE /users/me/devices` was NEVER SENT on a normal sign-out.
        // The server kept the token bound to the account, and a signed-out phone carried on
        // receiving that account's alerts.
        //
        // Reading the stash instead of racing the ordering means this is correct whichever
        // side wins. `pendingToken` is intentionally left in place: it is the device's APNs
        // token, still valid, and re-registration on the next sign-in wants it.
        //
        // The stash FIRST: when both are set it is the newer one (a rotated token).
        guard let token = pendingToken ?? registeredToken else { return }
        // A registration still on its way would re-bind the phone AFTER the DELETE.
        await waitForRegistrationsInFlight()
        do {
            var detached = false
            for _ in 0..<2 where !detached {
                detached = try await repository.unregisterDevice(token: token, authenticatedAs: sessionToken)
            }
            if !detached {
                Analytics.shared.track(.backgroundSyncFailed, [
                    "op": .string("push_deregister"),
                    "code": .string("not_detached"),
                ])
            }
            // Never clear `registeredToken` here: sign-out already did, so by now it can only
            // hold what a NEWER session confirmed. If that session is the same account, this
            // DELETE just removed its row — send it again.
            if registeredToken == token {
                registrationConfirmedAt = nil
                registerOrStash(token)
            }
        } catch {
            // Release-visible: a token that fails to detach stays bound to the account that
            // registered it, so a signed-out phone keeps receiving the PREVIOUS account's alerts.
            Analytics.shared.track(.backgroundSyncFailed, [
                "op": .string("push_deregister"),
                "code": .string(AppError.from(error).analyticsCode),
            ])
            #if DEBUG
            print("⚠️ [Push] device de-registration failed: \(AppError.from(error).message)")
            #endif
        }
    }

    /// Flush a token captured before sign-in (call after auth succeeds).
    func flushPendingToken() {
        if let token = pendingToken {
            registerOrStash(token)
        }
    }

    /// Release this device's binding LOCALLY, for the session-end paths that have no usable
    /// credential to de-register with.
    ///
    /// `unregisterCurrentDevice(authenticatedAs:)` needs a live session, so it can only run from a
    /// deliberate sign-out. The other two endings — a dead access token and a dead refresh token — cannot
    /// call the server at all, and they used to do nothing: `device_tokens` kept mapping this
    /// phone to the ended account, and because the only detach endpoint requires that account's
    /// session, nothing could ever undo it. The sweeper kept delivering the previous user's
    /// watchlist alerts to a phone now showing the guest UI, disclosing what they follow.
    ///
    /// Re-stashing the token as pending is what actually heals it: `flushPendingToken()` runs on
    /// the next successful auth, and `device_tokens.token` is UNIQUE, so re-registering MOVES
    /// the row to the new account rather than duplicating it.
    /// Bumped whenever a session ends. A registration POST issued under the previous
    /// session refuses to record its result, because cancellation cannot un-finish a
    /// request that already resolved.
    private var registrationEpoch = 0

    func clearLocalRegistrationForEndedSession() {
        // Bump FIRST: an in-flight POST must not be allowed to overwrite what this does.
        registrationEpoch &+= 1
        guard let token = registeredToken else { return }
        // A stash already there is newer (a rotated token), so it stays.
        pendingToken = pendingToken ?? token
        registeredToken = nil
    }

    // MARK: - Private

    /// Let the registration POSTs already sent finish, for at most 5 s: sign-out's other calls
    /// must not hang on a slow network.
    private func waitForRegistrationsInFlight() async {
        let sent = Set(registrationsInFlight.keys)
        for _ in 0..<50 where !sent.isDisjoint(with: registrationsInFlight.keys) {
            try? await Task.sleep(for: .milliseconds(100))
        }
    }

    private func registerOrStash(_ token: String) {
        guard appState?.auth.isAuthenticated == true else {
            pendingToken = token   // register once the user signs in
            return
        }
        let epoch = registrationEpoch
        // Already on its way for this session, or confirmed moments ago.
        guard !registrationsInFlight.values.contains(where: { $0.token == token && $0.epoch == epoch })
        else { return }
        if token == registeredToken, let confirmedAt = registrationConfirmedAt,
           confirmedAt.duration(to: .now) < Self.reassertInterval {
            if pendingToken == token { pendingToken = nil }
            return
        }
        let environment = Self.apnsEnvironment
        // Recorded BEFORE the POST: a sign-out while it is in flight needs a token to detach,
        // and the next sign-in needs one to flush.
        pendingToken = token
        registrationCount &+= 1
        let request = registrationCount
        registrationsInFlight[request] = (token: token, epoch: epoch)
        Task {
            defer {
                registrationsInFlight[request] = nil
                announceRegistrationChange()
            }
            do {
                let registered = try await repository.registerDevice(token: token, environment: environment)
                // The session may have ended while this was in flight. Recording it then
                // does two harmful things at once: it re-binds the phone to the ENDED
                // account, and — worse — `pendingToken = nil` wipes the stash the sign-out
                // left behind, so the NEXT account to sign in on this device never registers
                // and silently receives no push notifications at all, with nothing anywhere
                // to explain why.
                guard epoch == registrationEpoch else {
                    #if DEBUG
                    print("ℹ️ [Push] discarding a registration from an ended session")
                    #endif
                    return
                }
                // A 200 that says "not registered" is a failure: the stash stays, so
                // flushPendingToken() can retry.
                guard registered else {
                    Analytics.shared.track(.backgroundSyncFailed, [
                        "op": .string("push_register"),
                        "code": .string("not_registered"),
                    ])
                    return
                }
                // A token rotated while this was in flight is newer: leave it for its own POST.
                if pendingToken == token { pendingToken = nil }   // ONLY on confirmed success
                registrationConfirmedAt = .now
                registeredToken = token
            } catch {
                // `pendingToken` still holds the token, so flushPendingToken() can retry — a
                // transient offline/5xx must not permanently drop the device registration.
                // Not reported for a superseded session: the stash belongs to whoever is
                // signed in now.
                guard epoch == registrationEpoch else { return }
                // Release-visible: silently means no push notifications, ever, with nothing
                // anywhere to explain why.
                Analytics.shared.track(.backgroundSyncFailed, [
                    "op": .string("push_register"),
                    "code": .string(AppError.from(error).analyticsCode),
                ])
                #if DEBUG
                print("⚠️ [Push] device registration failed: \(AppError.from(error).message)")
                #endif
            }
        }
    }

    /// The APNs environment this build's entitlement registers in. `static` and `nonisolated`
    /// so the widget's push-token upload (`WidgetRefreshService`) shares this ONE `#if DEBUG`
    /// mapping with alert registration — both match the entitlement pairs (`aps-environment`
    /// development in Debug, production in Release), for the app and the widget extension alike.
    nonisolated static var apnsEnvironment: String {
        #if DEBUG
        return "sandbox"
        #else
        return "production"
        #endif
    }
}
