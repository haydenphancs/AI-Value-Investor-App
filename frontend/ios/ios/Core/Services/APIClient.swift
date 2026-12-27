//
//  APIClient.swift
//  ios
//
//  Network Layer - Connects to Python FastAPI Backend
//
//  Features:
//  - Type-safe endpoint definitions
//  - Automatic JSON encoding/decoding
//  - Auth token injection
//  - Retry with exponential backoff
//  - Request/response logging (debug mode)
//  - Dynamic server switching: localhost ↔ Railway with auto-failover
//

import Foundation
import OSLog
import Synchronization

// MARK: - API Client

/// Main networking client for the application.
/// Handles all HTTP communication with the FastAPI backend.
actor APIClient {

    // MARK: - Configuration

    private let session: URLSession
    private let decoder: JSONDecoder
    private let encoder: JSONEncoder

    /// The armed access token. Kept behind a `Mutex` rather than as plain actor state for the
    /// callers that disarm it SYNCHRONOUSLY (`disarmAuthToken()`, which names them), on the main
    /// actor, before or with an identity change: sign-out disarms before `AppState.signOut()`
    /// changes the identity. Through an actor hop, the reloads that change sets off could be built
    /// first and go out with the ended account's token.
    ///
    /// Touched only by the `authToken` accessors, the three synchronous main-actor helpers
    /// (`disarmAuthToken()`, `armAuthToken(_:)`, `isArmed`) and the one compare-and-clear in
    /// `handleUnrecoverableAuthFailure`, which must not clear a token armed since the request it
    /// judges was built; every other read and write inside the actor goes through `authToken`.
    nonisolated private let armedToken = Mutex<String?>(nil)

    private var authToken: String? {
        get { armedToken.withLock { $0 } }
        set { armedToken.withLock { $0 = newValue } }
    }

    /// Refreshes the auth token on a 401. Wired from the app root to
    /// `AuthService.refreshToken()`. Returns a `TokenRefreshOutcome`; see there for what each
    /// case makes the interceptor do.
    private var tokenRefresher: (@Sendable () async -> TokenRefreshOutcome)?

    /// Single-flight guard: a burst of concurrent 401s triggers ONE refresh, not a
    /// storm. Followers await the in-flight refresh instead of starting their own.
    private var refreshInFlight: Task<TokenRefreshOutcome, Never>?

    /// Enable debug logging. `private(set)`: it gates the body dumps below, so a caller
    /// flipping it on in a Release build would start printing bearer tokens and signed URLs.
    private(set) var isDebugLoggingEnabled: Bool = false

    // MARK: - Singleton

    nonisolated static let shared = APIClient()

    // MARK: - Dynamic Base URL

    /// Returns the current base URL from ServerEnvironmentManager.
    /// This is read on every request so server switches take effect immediately.
    private var currentBaseURL: URL {
        ServerEnvironmentManager.shared.resolvedBaseURL ?? APIConfig.baseURL
    }

    // MARK: - Initialization

    /// The session every API call goes through: NO URL cache (security audit IOS-SEC-1,
    /// 2026-12-21). On `URLSession.shared`, CFNetwork wrote each request (the sign-in password
    /// included) and its response (refresh and access tokens, chat transcripts, holdings) into
    /// Library/Caches/Cache.db, where they outlived sign-out and account deletion. The server sends
    /// `Cache-Control: no-store` on `/api/` too. `URLSession.shared` keeps its cache for images.
    /// `.default`, not `.ephemeral`: the same connection and cookie behaviour as before.
    nonisolated static func makeSession() -> URLSession {
        let config = URLSessionConfiguration.default
        config.urlCache = nil
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        #if DEBUG
        // App Store screenshot captures only: `URLProtocol.registerClass` reaches
        // `URLSession.shared` alone, so this session carries the fixture protocol itself.
        if StoreScreenshotMode.isOn {
            let fixtures: [AnyClass] = [StoreShotURLProtocol.self]
            config.protocolClasses = fixtures + (config.protocolClasses ?? [])
        }
        #endif
        return URLSession(configuration: config)
    }

    init(session: URLSession = APIClient.makeSession()) {
        self.session = session

        // Configure decoder
        // NOTE: Do NOT use .convertFromSnakeCase here — all DTOs define explicit
        // CodingKeys with snake_case raw values. Combining both causes a
        // double-conversion bug where JSON "company_name" → "companyName" but
        // the CodingKey expects "company_name", resulting in key-not-found errors.
        self.decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601

        // Configure encoder
        self.encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        encoder.dateEncodingStrategy = .iso8601

        #if DEBUG
        self.isDebugLoggingEnabled = true
        #endif
    }

    // MARK: - Auth Token

    func setAuthToken(_ token: String?) {
        self.authToken = token
    }

    /// Disarm the client and hand back the token it held — SYNCHRONOUSLY, callable from the main
    /// actor without a hop, and as one swap under the lock, so no request can be built with the
    /// token between the read and the clear.
    ///
    /// For sign-out (`AuthService.beginSignOut()`): it must stop every ordinary request from
    /// carrying the ended session's credential before `AppState.signOut()` changes the identity,
    /// yet still needs that credential for its own last two calls (see
    /// `requestAuthenticated(as:endpoint:)`). Also for undoing a sign-in adopted without its
    /// profile, or one overtaken during its profile read (`AuthService.discardAdoptedSession`),
    /// for entering the `.restoring` window (`AppState.enterRestoringWindow`), which disarms and
    /// moves the identity in one main-actor turn, for a restore's dead-refresh teardown
    /// (`AppState.performRestore`), and for a sign-in that starts while the session is not signed
    /// in, and its end (`AppState.disarmForSignIn`, `AppState.endSignInHold`). It only ever
    /// clears; arming is `setAuthToken`'s, and `armAuthToken(_:)`'s for the one restore that needs
    /// it synchronous.
    nonisolated func disarmAuthToken() -> String? {
        armedToken.withLock { token in
            let endedToken = token
            token = nil
            return endedToken
        }
    }

    /// Arm the client SYNCHRONOUSLY, callable from the main actor without a hop. Only for
    /// `AppState.performRestore`, so that its generation check and the arm happen in one
    /// main-actor turn. Through `setAuthToken` (an actor hop), a sign-in that began in between had
    /// already disarmed the client, and the restore's older token then landed on top of that
    /// (review 2026-12-24, item 5). Every other arm is `setAuthToken`'s.
    nonisolated func armAuthToken(_ token: String) {
        armedToken.withLock { $0 = token }
    }

    /// Whether the client holds a token right now, read synchronously without a hop. For
    /// `AppState.establishAuthenticatedSession`, which never publishes `.authenticated` over a
    /// client with no token.
    nonisolated var isArmed: Bool {
        armedToken.withLock { $0 != nil }
    }

    /// Install the token-refresh hook (called once from the app root after auth is
    /// configured). Enables the 401 → refresh → retry-once behavior below.
    func setTokenRefresher(_ refresher: @escaping @Sendable () async -> TokenRefreshOutcome) {
        self.tokenRefresher = refresher
    }

    /// Run the refresher at most once concurrently. Concurrent 401s share the same
    /// in-flight refresh; on success `authToken` is updated for all subsequent calls.
    private func refreshTokenSingleFlight() async -> TokenRefreshOutcome {
        if let inFlight = refreshInFlight {
            return await inFlight.value
        }
        guard let refresher = tokenRefresher else { return .credentialRejected }
        // The new token is applied INSIDE the task, not after `await task.value`.
        //
        // Both the leader and every follower await the same task, and when it finishes
        // their continuations are resumed in an unspecified order. With the assignment
        // in the leader's frame, a follower could resume FIRST, see `.refreshed`, and
        // immediately retry with `allowAuthRetry: false` — using the OLD `authToken`,
        // because the leader had not reached its assignment yet. That request 401s and
        // has no retry left, so it fails hard while every other request succeeds.
        //
        // Reachable on any burst of concurrent 401s, which is the normal shape here: a
        // detail screen fires ~11 requests in parallel, so an access token expiring
        // mid-session produces exactly that burst. Assigning inside the task body makes
        // the write happen-before any awaiter resumes. `Task {}` created in an
        // actor-isolated method inherits this actor, so the write stays serialised.
        let task = Task { () -> TokenRefreshOutcome in
            let outcome = await refresher()
            if case .refreshed(let newToken) = outcome { self.authToken = newToken }
            return outcome
        }
        refreshInFlight = task
        let outcome = await task.value
        refreshInFlight = nil
        return outcome
    }

    /// Called when a request failed for an auth reason the transports could not recover from.
    /// Wired to `AppState` at the app root; lets the client clear a dead credential, drop to
    /// signed-out, and kick off a session-restore attempt.
    private var authFailureHandler: (@Sendable (AuthFailure) async -> Void)?

    func setAuthFailureHandler(_ handler: @escaping @Sendable (AuthFailure) async -> Void) {
        self.authFailureHandler = handler
    }

    /// The current access token, for the one consumer that genuinely cannot go through
    /// `request` — historically the live-price socket, which passed it as a `?token=`
    /// query parameter. That socket is gone (2026-09-08; streaming is outside the FMP
    /// Order Form) and prices poll over REST, but the accessor stays the ONE token source.
    ///
    /// Exists so those call sites stop reading the Keychain directly. Four ViewModels did, and
    /// the Keychain copy is deliberately NOT the same value — `restoreAuthState` disarms the
    /// client token on a transient failure while leaving the Keychain entry intact, so a
    /// Keychain reader authenticates as the real account while the whole UI says "guest". They
    /// also never observed a mid-session refresh.
    func currentAuthToken() -> String? { authToken }

    /// Whether the client currently holds a credential at all.
    nonisolated static let authTokenClearedNotification = Notification.Name("caydexAuthTokenCleared")

    /// Decide what to do about an auth failure, once, in one place.
    ///
    /// Returns true when the caller should retry the request WITHOUT a credential. That is the
    /// self-heal for a dead session on a guest-capable surface: rather than showing an error for
    /// a screen that works fine signed-out, drop the dead token and render guest content.
    ///
    /// `carried` is the token the failed request went out with (`bearer(of:)`). A rejected
    /// refresh is about the session that was STORED when the refresh ran: the carried token's,
    /// or a rotation of it (`isSameSession`). A sign-in may have armed a newer session's token
    /// since: then this throws `CancellationError` and touches nothing (review 2026-12-24 #3, F2
    /// and F4; review 2026-12-25 #4, A1).
    private func handleUnrecoverableAuthFailure(
        _ error: APIError, endpoint: APIEndpoint, carried: String?
    ) async throws -> Bool {
        if error.isSignInRequired {
            // No credential was sent. If we nonetheless hold a stored one, the client is running
            // tokenless when it shouldn't be — that is the self-heal trigger, not a sign-out.
            await authFailureHandler?(.signInRequired)
            return false
        }

        // The refresh already ran and failed: the credential is genuinely dead. Cleared in ONE
        // swap, BEFORE the handler runs, and only while the client still carries that session:
        //  • cleared after the handler, as it was, it removed a token a sign-in had armed during
        //    the hop (F2), and it could land after the sign-in's hold had ended: `.authenticated`
        //    with no token, which nothing heals (R4-HOLD-1);
        //  • the session is the carried token, or one rotated from it since (the same `sid`). On
        //    the carried token alone, a rotation between the send and the refusal (another
        //    request's pre-flight, a widget-grant refresh) read as another session: a revoked
        //    session stayed signed in, and this request's action failed with no word (A1);
        //  • ANOTHER session's token on the client means the refusal is about a session that is
        //    gone, and ending "the session" for it ended the newer one. Nothing armed is this
        //    request's own session, already disarmed (a sibling 401 cleared it, `.restoring`):
        //    told, as before.
        let carriedStillArmed = armedToken.withLock { slot -> Bool in
            guard let current = slot else { return true }
            guard current == carried || Self.isSameSession(current, carried) else { return false }
            slot = nil
            return true
        }
        guard carriedStillArmed else {
            Self.accountLog.notice("a refused credential the client no longer carries — not ending the session for it")
            throw CancellationError()
        }
        await authFailureHandler?(.credentialRejected)

        return endpoint.authPolicy.isUsableWithoutCredential
    }

    // MARK: - Which account a send is for (review 2026-12-24 #3, F1)

    nonisolated private static let accountLog = Logger(subsystem: "com.phan.caydex", category: "auth")

    /// The account of the last token read (its `sub`), so a burst of requests on one token decodes
    /// it once. nil `account` = unreadable.
    private var accountMemo: (token: String, account: String?)?

    /// The account a token was signed for (its `sub`, lowercased: a casing difference between two
    /// issuers must never read as another account), nil when there is none or it is unreadable.
    private func account(of token: String?) -> String? {
        guard let token else { return nil }
        if let memo = accountMemo, memo.token == token { return memo.account }
        let account = WidgetJWT.subject(of: token)?.lowercased()
        accountMemo = (token, account)
        return account
    }

    /// Never send a request started for one account with ANOTHER account's token. A request waits
    /// (the pre-flight's refresh, a 401's refresh, a 5xx retry's pause) and the session can change
    /// meanwhile: a sign-out, then a different sign-in. The request then went out with whatever
    /// token was armed, so a write started for A (a report's precharge, a profile save) could land
    /// in B's account. A refresh answers for the session STORED when it ran, so after a sign-in its
    /// `.refreshed` is the new account's while the request was built for the old one. Refused as
    /// a CANCELLATION: the screen that sent it belongs to the ended session, and a cancellation
    /// means nobody is waiting (`handleError` and `reportMutationFailure` show nothing and sign
    /// nobody out; the chat stream drops the turn without reconciling, review 2026-12-25 #4, A5).
    /// A sink that acts on a failure must skip a cancellation the same way. Only a READABLE change
    /// refuses; no token, or one that cannot be read, is left to `buildRequest`'s gate and to the
    /// server, as before.
    private func ensureSameAccount(as startedFor: String?) throws {
        guard let startedFor, let now = account(of: authToken), now != startedFor else { return }
        Self.accountLog.notice("a request waited across an account change — not sending it with the new account's token")
        throw CancellationError()
    }

    /// The account a re-send is tied to: the one its first try went out for. Opaque, so only this
    /// file makes one; every other caller leaves the transports' `tiedTo` at nil.
    ///
    /// A re-send (after a refresh, after the dead path, after a 5xx pause) is a fresh call to its
    /// transport, and it used to read the armed token again at its opening. A request that
    /// started for A and found the slot empty there (a sign-out had cleared it) began again UNTIED,
    /// and went out with whatever a later sign-in armed during its pre-flight (review 2026-12-25 #4,
    /// B3). It still has two gaps, by design: a request that started with nothing armed has no
    /// account to keep, and `ensureSameAccount` and `buildRequest` read the slot separately, so a
    /// token armed between those two reads (no suspension between them) is not caught.
    nonisolated struct ResendTie: Sendable {
        fileprivate let account: String?
        fileprivate init(_ account: String?) { self.account = account }
    }

    /// Check a re-send against the account its first try went out for, and hand that tie on: the
    /// account of the token the first try CARRIED (read back from the request it built), else, for
    /// one that went out with no token, the account it started for. Throws as
    /// `ensureSameAccount` does.
    private func resendTie(for request: URLRequest, startedFor: String?) throws -> ResendTie {
        let tie = ResendTie(account(of: Self.bearer(of: request)) ?? startedFor)
        try ensureSameAccount(as: tie.account)
        return tie
    }

    /// The token a built request carries (nil: sent without one), read back from the request, so
    /// it is exactly what went out.
    nonisolated private static func bearer(of request: URLRequest) -> String? {
        guard let header = request.value(forHTTPHeaderField: "Authorization") else { return nil }
        let prefix = "Bearer "
        guard header.hasPrefix(prefix) else { return nil }
        return String(header.dropFirst(prefix.count))
    }

    /// Whether `token` belongs to the server session `carried` was sent in: the same 214 session
    /// family (`sid`, compared case-insensitively). A refresh rotation keeps it and every sign-in
    /// starts a new one, so a re-sign-in of the same account is ANOTHER session here. A token
    /// with no readable `sid` (an untracked session start) matches only itself. Reads claims,
    /// verifies nothing (review 2026-12-25 #4, A1).
    nonisolated private static func isSameSession(_ token: String, _ carried: String?) -> Bool {
        guard let carried, let session = sessionFamily(of: token) else { return false }
        return session == sessionFamily(of: carried)
    }

    /// The `sid` claim of a token, lowercased, or nil when it has none.
    nonisolated private static func sessionFamily(of token: String) -> String? {
        guard let sid = WidgetJWT.claims(of: token)?["sid"] as? String, !sid.isEmpty else { return nil }
        return sid.lowercased()
    }

    /// What a 401 becomes when the refresh it triggered could not be COMPLETED
    /// (`.transientFailure`: rate limited, 5xx, offline).
    ///
    /// NOT the original 401. That was AUTH_TOKEN_INVALID (→ `.tokenExpired`), AUTH_SESSION_EXPIRED
    /// (→ `.sessionEnded`) or a legacy bare 401 (→ `.unauthorized`), all `isAuthError`, and
    /// `AppState.handleError` answered each with `signOut()` — Keychain wiped — for a user whose
    /// refresh token was fine; a running report also ended as "Your session has expired". Only
    /// the refresh endpoint can say a session is over, and it did not answer.
    ///
    /// AUTH_UNAVAILABLE → `.authUnavailable`: retryable, not `isAuthError`, not
    /// `triggersTokenRefresh`, a transient poll miss, a terminal pre-flight refusal in chat (the
    /// 401 came from the auth dependency, so nothing was charged). The credential stays armed;
    /// the next request refreshes again, and a refresh ANSWERED with a rejection still ends the
    /// session via `handleUnrecoverableAuthFailure`.
    ///
    /// The message must be non-empty: `SignInView.friendlyError` renders an `.authError`'s
    /// message verbatim.
    nonisolated private static func transientRefreshError() -> APIError {
        .authError(
            code: "AUTH_UNAVAILABLE",
            message: "We couldn't verify your account just now. Please try again in a moment."
        )
    }

    // MARK: - Proactive token refresh (pre-flight)

    /// How close to its `exp` an armed access token may be before a request refreshes it FIRST.
    /// Above any send latency, and tiny against the 24 h access token
    /// (`ACCESS_TOKEN_EXPIRE_MINUTES`; a backend↔iOS test pins the ratio).
    nonisolated private static let proactiveRefreshSkew: TimeInterval = 60

    /// The last token the pre-flight JUDGED. Each token is judged once: a refresh that failed, or
    /// a device clock set ahead (a token minted seconds ago that already "looks" expired), costs
    /// at most one pre-flight refresh per token — never one per request.
    private var preflightExemptToken: String?

    /// `exp` of the last token whose claims were parsed, so a burst of requests on one token
    /// decodes its payload once. nil `exp` = unreadable.
    private var expiryMemo: (token: String, exp: Date?)?

    nonisolated private static let preflightLog = Logger(subsystem: "com.phan.caydex", category: "auth-preflight")

    /// Refresh the armed access token BEFORE sending when it is expired or within
    /// `proactiveRefreshSkew` of expiring — instead of sending it anyway, eating a 401 and a
    /// second round trip (TestFlight 1.0 (9): +1-1.3 s on a roaming cold launch more than 24 h
    /// after the last refresh).
    ///
    /// An OPTIMISATION ONLY, so it can never make anything worse:
    ///   • it rides the EXISTING single-flight, so every launch request shares one refresh with
    ///     each other and with the 401 interceptor;
    ///   • it never ends a session, clears a token or throws. Whatever the outcome, the request
    ///     goes out exactly as it would have, and the 401 interceptor stays the ONLY code that
    ///     interprets a failed refresh (auth.md §3/§5);
    ///   • `isAuthEndpoint` is skipped, so `/auth/refresh` cannot recurse into itself;
    ///   • an unreadable `exp` means "the server decides" (unlike `WidgetJWT`'s
    ///     unknown = expired), so a token it cannot parse never causes a refresh.
    ///
    /// `self.refreshTokenSingleFlight()` is the fifth call site of the single-flight, one of the
    /// two outside the four 401 interceptors — the other is `refreshForWidgetGrant()`
    /// (`test_ios_transient_refresh_keeps_session.py` T1/T1c count and pin them);
    /// `test_ios_home_instant_paint_guards.py` pins the full caller set.
    private func refreshArmedTokenIfExpired(for endpoint: APIEndpoint) async {
        guard !endpoint.isAuthEndpoint, tokenRefresher != nil else { return }
        if let inFlight = refreshInFlight {
            // A refresh is already running — another request's pre-flight or a 401. Wait for it
            // instead of sending the token it is replacing, then judge whatever token is armed
            // AFTER it, once (below). Returning here instead would send a token re-armed
            // meanwhile (session restore) unjudged.
            _ = await inFlight.value
        }
        guard let token = authToken, token != preflightExemptToken else { return }

        let claimedExpiry: Date?
        if let memo = expiryMemo, memo.token == token {
            claimedExpiry = memo.exp
        } else {
            claimedExpiry = WidgetJWT.expiry(of: token)
            expiryMemo = (token, claimedExpiry)
        }
        guard let exp = claimedExpiry else {
            preflightExemptToken = token
            Self.preflightLog.warning("auth-preflight: the armed access token has no readable exp — sending it as is, the server decides")
            return
        }
        let secondsLeft = exp.timeIntervalSinceNow
        guard secondsLeft <= Self.proactiveRefreshSkew else { return }

        // Judged BEFORE the await: a request arriving while this refresh runs joins it above,
        // and never starts a second one for the same token.
        preflightExemptToken = token
        let path = endpoint.path
        Self.preflightLog.info("auth-preflight: access token expires in \(secondsLeft, format: .fixed(precision: 0), privacy: .public)s — refreshing before \(path, privacy: .public)")
        let outcome = await self.refreshTokenSingleFlight()
        switch outcome {
        case .refreshed(let fresh):
            preflightExemptToken = fresh
        case .transientFailure, .credentialRejected, .sessionGone:
            // Nothing. The request goes out with the token it has; if that 401s, the interceptor
            // refreshes again and decides what the failure means.
            Self.preflightLog.info("auth-preflight: refresh before \(path, privacy: .public) did not complete — sending as is, the 401 path decides")
        }
    }

    /// A refresh the Holdings WIDGET asks for: the only way to mint its grant (migration 216) is
    /// inside a refresh-token rotation, and while the access token is still good no request
    /// would refresh for up to 60 minutes. `WidgetRefreshService` sets
    /// `WidgetHoldingsGrant.requestOnNextRefresh` first, so the refresh it runs carries the flag,
    /// and `AuthService.refreshToken()` hands the minted grant to the widget service itself.
    ///
    /// The SIXTH caller of the single-flight, and like the pre-flight it can never end a session:
    ///   • it rides the single-flight, so it shares one refresh with every 401 and pre-flight;
    ///   • it never throws, never clears or writes the credential, never reports an auth failure;
    ///     the outcome goes back UNTOUCHED, and the 401 interceptor stays the only code that turns
    ///     a failed refresh into a sign-out (auth.md §3/§5) — a rejected refresh token is seen
    ///     there on the next request that needs one;
    ///   • it does nothing on a DISARMED client (`.restoring`, mid sign-out): the refresher would
    ///     read the Keychain's token and re-arm the session behind `AppState`'s back. That answers
    ///     `.transientFailure` — it says nothing about the credential.
    /// Its only caller, `WidgetRefreshService`, uses the outcome to schedule retries inside the
    /// server's 120 s grace window (a lost answer must be replayed before it closes), never to
    /// end a session (`test_ios_widget_holdings_grant_app.py`).
    func refreshForWidgetGrant() async -> TokenRefreshOutcome {
        guard authToken != nil, tokenRefresher != nil else {
            Self.preflightLog.info("widget-grant refresh skipped — the client holds no credential")
            return .transientFailure
        }
        return await refreshTokenSingleFlight()
    }

    // MARK: - Request Methods

    /// Make a request and decode the response
    func request<T: Decodable>(
        endpoint: APIEndpoint,
        responseType: T.Type,
        retryCount: Int = 2,
        allowAuthRetry: Bool = true,
        tiedTo tie: ResendTie? = nil
    ) async throws -> T {
        let startedFor = tie?.account ?? account(of: authToken)
        await refreshArmedTokenIfExpired(for: endpoint)
        try ensureSameAccount(as: startedFor)
        let request = try buildRequest(for: endpoint)

        logRequest(request, endpoint: endpoint)

        do {
            let (data, response) = try await session.data(for: request)

            guard let httpResponse = response as? HTTPURLResponse else {
                throw APIError.unknown(message: "Invalid response type")
            }

            logResponse(httpResponse, data: data)

            try validateResponse(httpResponse, data: data)

            return try decoder.decode(T.self, from: data)

        } catch let error as APIError {
            // 401 → single-flight token refresh → retry ONCE. Skipped for the auth
            // endpoints themselves (a failed login must surface, not loop) and when
            // this call is already the post-refresh retry.
            //
            // The predicate is `triggersTokenRefresh`, NOT `if case .unauthorized`. A 401 now
            // decodes into `.authError(code:)`, so the old pattern match would have stopped
            // firing the moment that landed — killing token refresh app-wide, silently, with
            // every session dying at the 24-hour mark and no test to catch it.
            if error.triggersTokenRefresh,
               allowAuthRetry,
               tokenRefresher != nil,
               !endpoint.isAuthEndpoint {
                let outcome = await refreshTokenSingleFlight()
                if case .transientFailure = outcome {
                    // The refresh could not be COMPLETED — rate limited, 5xx, offline. That
                    // says nothing about the credential, so keep it. And never re-throw the
                    // original 401: it maps to an `isAuthError` case that `AppState.handleError`
                    // answers with a sign-out. See `transientRefreshError()`.
                    throw Self.transientRefreshError()
                }
                if case .refreshed = outcome {
                    let tie = try resendTie(for: request, startedFor: startedFor)
                    return try await self.request(
                        endpoint: endpoint, responseType: responseType,
                        retryCount: retryCount, allowAuthRetry: false, tiedTo: tie
                    )
                }
                if case .sessionGone = outcome {
                    // The session this request was sent for ended while the refresh ran (a
                    // sign-out), and nothing is stored: no credential was judged, and nobody waits
                    // for the answer. A cancellation shows nothing and ends nothing; the original
                    // 401 showed "Session Expired" right after a voluntary sign-out (review
                    // 2026-12-25 #4, D7).
                    throw CancellationError()
                }
                // Refresh failed: the credential is dead. On a guest-capable endpoint, retry
                // tokenless so the screen renders guest content instead of an error.
                if try await handleUnrecoverableAuthFailure(error, endpoint: endpoint, carried: Self.bearer(of: request)) {
                    // Tokenless only while nothing is armed: a sign-in can arm its token during
                    // the handler's hop, and this re-send must not go out with it (review #4, D2).
                    let tie = try resendTie(for: request, startedFor: startedFor)
                    return try await self.request(
                        endpoint: endpoint, responseType: responseType,
                        retryCount: retryCount, allowAuthRetry: false, tiedTo: tie
                    )
                }
            } else if error.isSignInRequired, allowAuthRetry {
                _ = try await handleUnrecoverableAuthFailure(error, endpoint: endpoint, carried: nil)
            }
            // Retry on server errors — GET ONLY.
            //
            // `endpoint.method.isSafeToRetryAfterServerError` is load-bearing: a 5xx does
            // not tell us whether the origin committed, so re-sending a write repeats its
            // side effects. This used to be unconditional, which meant a dropped response
            // on `POST /research/generate` re-precharged 20 credits per retry — up to 60
            // for one tap. See the doc comment on `HTTPMethod`. A BILLABLE GET
            // (`isBillableRead`: the report door precharges on a cache miss) is excluded
            // for the same reason.
            if retryCount > 0,
               case .serverError = error,
               endpoint.method.isSafeToRetryAfterServerError,
               !endpoint.isBillableRead {
                try await Task.sleep(nanoseconds: 1_000_000_000) // 1 second
                let tie = try resendTie(for: request, startedFor: startedFor)
                return try await self.request(endpoint: endpoint, responseType: responseType, retryCount: retryCount - 1, allowAuthRetry: allowAuthRetry, tiedTo: tie)
            }
            throw error
        } catch let error as DecodingError {
            throw APIError.decodingError(error)
        } catch {
            // Connection failed — try failover to the other server. NOT on a cancellation:
            // the caller went away, the server is fine, and `attemptFailover` would spend a
            // further 1s on a `health/live` probe before re-sending a request nobody wants.
            #if DEBUG
            if !Self.isCancellation(error),
               let failoverResult: T = try? await attemptFailover(endpoint: endpoint, originalError: error) {
                return failoverResult
            }
            #endif
            throw APIError.networkError(error)
        }
    }

    /// Make a request without expecting a response body
    func request(endpoint: APIEndpoint, allowAuthRetry: Bool = true, tiedTo tie: ResendTie? = nil) async throws {
        let startedFor = tie?.account ?? account(of: authToken)
        await refreshArmedTokenIfExpired(for: endpoint)
        try ensureSameAccount(as: startedFor)
        let request = try buildRequest(for: endpoint)

        logRequest(request, endpoint: endpoint)

        do {
            let (data, response) = try await session.data(for: request)

            guard let httpResponse = response as? HTTPURLResponse else {
                throw APIError.unknown(message: "Invalid response type")
            }

            logResponse(httpResponse, data: data)

            try validateResponse(httpResponse, data: data)

        } catch let apiError as APIError {
            // 401 → single-flight refresh → retry once (see request<T> for the full rationale,
            // including why this must ask `triggersTokenRefresh` rather than match
            // `.unauthorized`).
            if apiError.triggersTokenRefresh,
               allowAuthRetry,
               tokenRefresher != nil,
               !endpoint.isAuthEndpoint {
                let outcome = await refreshTokenSingleFlight()
                if case .transientFailure = outcome {
                    // The refresh could not be COMPLETED — rate limited, 5xx, offline. That
                    // says nothing about the credential, so keep it. And never re-throw the
                    // original 401: it maps to an `isAuthError` case that `AppState.handleError`
                    // answers with a sign-out. See `transientRefreshError()`.
                    throw Self.transientRefreshError()
                }
                if case .refreshed = outcome {
                    let tie = try resendTie(for: request, startedFor: startedFor)
                    return try await self.request(endpoint: endpoint, allowAuthRetry: false, tiedTo: tie)
                }
                if case .sessionGone = outcome {
                    // The session it was sent for ended during the refresh: see request<T>.
                    throw CancellationError()
                }
                if try await handleUnrecoverableAuthFailure(apiError, endpoint: endpoint, carried: Self.bearer(of: request)) {
                    let tie = try resendTie(for: request, startedFor: startedFor)
                    return try await self.request(endpoint: endpoint, allowAuthRetry: false, tiedTo: tie)
                }
            } else if apiError.isSignInRequired, allowAuthRetry {
                _ = try await handleUnrecoverableAuthFailure(apiError, endpoint: endpoint, carried: nil)
            }
            throw apiError
        } catch {
            // Connection failed — try failover. Not on a cancellation; see `request` above.
            #if DEBUG
            if !Self.isCancellation(error) {
                do {
                    try await attemptFailoverVoid(endpoint: endpoint, originalError: error)
                    return
                } catch {}
            }
            #endif
            throw APIError.networkError(error)
        }
    }

    /// Download raw bytes (e.g. a PDF) without JSON decoding. Reuses the same
    /// request building, validation, auth, and structured-error contract as
    /// `request` — on a non-2xx status `validateResponse` still decodes the
    /// backend's APIError body (e.g. REPORT_NOT_READY) into an `APIError`.
    func downloadData(endpoint: APIEndpoint, retryCount: Int = 1, allowAuthRetry: Bool = true, tiedTo tie: ResendTie? = nil) async throws -> Data {
        let startedFor = tie?.account ?? account(of: authToken)
        await refreshArmedTokenIfExpired(for: endpoint)
        try ensureSameAccount(as: startedFor)
        let request = try buildRequest(for: endpoint)
        logRequest(request, endpoint: endpoint)

        do {
            let (data, response) = try await session.data(for: request)

            guard let httpResponse = response as? HTTPURLResponse else {
                throw APIError.unknown(message: "Invalid response type")
            }

            if isDebugLoggingEnabled {
                let emoji = (200...299).contains(httpResponse.statusCode) ? "✅" : "❌"
                print("\(emoji) Response \(httpResponse.statusCode) (\(data.count) bytes) from \(httpResponse.url?.path ?? "")")
            }

            try validateResponse(httpResponse, data: data)
            return data

        } catch let error as APIError {
            // 401 → single-flight refresh → retry once (same as request<T>), so an
            // authed download (e.g. report PDF) survives an expired access token.
            if error.triggersTokenRefresh,
               allowAuthRetry,
               tokenRefresher != nil,
               !endpoint.isAuthEndpoint {
                let outcome = await refreshTokenSingleFlight()
                if case .transientFailure = outcome {
                    // The refresh could not be COMPLETED — rate limited, 5xx, offline. That
                    // says nothing about the credential, so keep it. And never re-throw the
                    // original 401: it maps to an `isAuthError` case that `AppState.handleError`
                    // answers with a sign-out. See `transientRefreshError()`.
                    throw Self.transientRefreshError()
                }
                if case .refreshed = outcome {
                    let tie = try resendTie(for: request, startedFor: startedFor)
                    return try await downloadData(endpoint: endpoint, retryCount: retryCount, allowAuthRetry: false, tiedTo: tie)
                }
                if case .sessionGone = outcome {
                    // The session it was sent for ended during the refresh: see request<T>.
                    throw CancellationError()
                }
                if try await handleUnrecoverableAuthFailure(error, endpoint: endpoint, carried: Self.bearer(of: request)) {
                    let tie = try resendTie(for: request, startedFor: startedFor)
                    return try await downloadData(endpoint: endpoint, retryCount: retryCount, allowAuthRetry: false, tiedTo: tie)
                }
            } else if error.isSignInRequired, allowAuthRetry {
                _ = try await handleUnrecoverableAuthFailure(error, endpoint: endpoint, carried: nil)
            }
            // GET only, and never a billable GET — same rule as `request<T>` above.
            if retryCount > 0,
               case .serverError = error,
               endpoint.method.isSafeToRetryAfterServerError,
               !endpoint.isBillableRead {
                try await Task.sleep(nanoseconds: 1_000_000_000) // 1 second
                let tie = try resendTie(for: request, startedFor: startedFor)
                return try await downloadData(endpoint: endpoint, retryCount: retryCount - 1, allowAuthRetry: allowAuthRetry, tiedTo: tie)
            }
            throw error
        } catch {
            throw APIError.networkError(error)
        }
    }

    /// `request<T>` that ALSO hands back the exact response bytes it decoded.
    ///
    /// For the callers that keep a response verbatim — the on-device snapshots: Home's
    /// (`HomeDashboardSnapshotStore`, the dashboard body) and the Updates and Tracking ones
    /// (`AccountSnapshotStore`: the Market feed body; the tracking assets and portfolios
    /// bodies). They store the raw body, not a re-encoded model — `HomeDashboardData` holds
    /// `Color`s and is not Codable, and several DTOs have hand-written tolerant decoders — and
    /// re-mapping the bytes through the same decode-safe DTOs (`decodeBody`) is what lets a
    /// newer build read an older file, or reject it cleanly.
    ///
    /// Built on `downloadData`, so it shares that transport's `buildRequest` gate (an unarmed
    /// call on a `.signInRequired` route is refused before any I/O, typed), the 401 →
    /// single-flight refresh → retry-once interceptor, the GET-only 5xx retry and the
    /// structured-error contract. DEBUG builds also get `request<T>`'s localhost/Railway
    /// failover on a connection failure (`downloadData` has none of its own).
    func requestReturningBody<T: Decodable>(
        endpoint: APIEndpoint,
        responseType: T.Type,
        retryCount: Int = 2
    ) async throws -> (value: T, body: Data) {
        let body: Data
        do {
            body = try await downloadData(endpoint: endpoint, retryCount: retryCount)
        } catch {
            // Connection failed — the same DEBUG failover as `request<T>`, so Home is not the
            // one screen that shows a network error while localhost is down. `downloadData`
            // wraps the transport failure as `.networkError`; never on a cancellation, and
            // only a GET (the helper's own guard). Release rethrows exactly as before.
            #if DEBUG
            if let apiError = error as? APIError,
               case .networkError(let underlying) = apiError,
               !Self.isCancellation(underlying),
               let failoverResult: (value: T, body: Data) = try? await attemptFailoverReturningBody(
                   endpoint: endpoint, responseType: responseType, originalError: underlying
               ) {
                return failoverResult
            }
            #endif
            throw error
        }
        let value = try decodeBody(responseType, from: body)
        return (value, body)
    }

    /// Decode bytes with THIS client's decoder — the configuration and isolation every live
    /// response is decoded with. Any failure surfaces as `APIError.decodingError`, exactly as a
    /// malformed live body does in `request<T>`.
    func decodeBody<T: Decodable>(_ type: T.Type, from data: Data) throws -> T {
        do {
            return try decoder.decode(T.self, from: data)
        } catch {
            throw APIError.decodingError(error)
        }
    }

    // MARK: - Explicit-credential requests (sign-out)

    /// Send `endpoint` authenticated by `token` — a credential the CALLER holds, never the armed
    /// one — and decode the response. The client is not armed with it, before or after.
    ///
    /// Exists for sign-out's last two calls (detach the APNs token, `POST /auth/logout`). Sign-out
    /// disarms the client first (`disarmAuthToken()`), so the reloads its identity change sets off
    /// go out tokenless instead of as the ended account; these two still have to present that
    /// account's credential, and re-arming the shared client to send them would reopen the window.
    ///
    /// One attempt, nothing else: no pre-flight refresh, no 401 → refresh → retry, no 5xx retry, no
    /// failover. Each of those acts on the SHARED session — a refresh rewrites the Keychain and
    /// re-arms the client, `handleUnrecoverableAuthFailure` clears the armed session's token and
    /// reports it dead, ending the session — for a credential that is no longer the session's. A
    /// failure is the caller's to log.
    func requestAuthenticated<T: Decodable>(
        as token: String,
        endpoint: APIEndpoint,
        responseType: T.Type
    ) async throws -> T {
        let data = try await sendAuthenticated(as: token, endpoint: endpoint)
        return try decodeBody(responseType, from: data)
    }

    /// `requestAuthenticated(as:endpoint:responseType:)` for a call whose response body is unused.
    func requestAuthenticated(as token: String, endpoint: APIEndpoint) async throws {
        _ = try await sendAuthenticated(as: token, endpoint: endpoint)
    }

    private func sendAuthenticated(as token: String, endpoint: APIEndpoint) async throws -> Data {
        let request = try buildRequest(for: endpoint, credential: .explicit(token))
        logRequest(request, endpoint: endpoint)
        do {
            let (data, response) = try await session.data(for: request)
            guard let httpResponse = response as? HTTPURLResponse else {
                throw APIError.unknown(message: "Invalid response type")
            }
            logResponse(httpResponse, data: data)
            try validateResponse(httpResponse, data: data)
            return data
        } catch let error as APIError {
            throw error
        } catch {
            throw APIError.networkError(error)
        }
    }

    // MARK: - Server-Sent Events (SSE) streaming

    /// Stream an SSE endpoint (e.g. chat `/messages/stream`) as an async sequence
    /// of `SSEEvent`. `nonisolated` so the returned stream is built synchronously;
    /// the actor hop (auth/headers/session) happens inside `openStream`, and SSE
    /// line-parsing runs off the actor. Throws on a non-2xx status or transport
    /// error — the caller (ChatViewModel) falls back to the non-streaming endpoint.
    ///
    /// ⚠️ Framed from the RAW BYTES by `SSEFrameParser`, never `bytes.lines`: that sequence
    /// drops empty lines, the only frame terminator, so no frame reached the app until the
    /// connection closed (see SSEFrameParser.swift).
    nonisolated func stream(endpoint: APIEndpoint) -> AsyncThrowingStream<SSEEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let bytes = try await self.openStream(endpoint: endpoint)
                    // Bounded (security audit IOS-SEC-5): a line or frame past the parser's cap
                    // throws `SSEParserError`, which ends this stream as a transport failure.
                    var parser = SSEFrameParser()
                    for try await byte in bytes {
                        if let frame = try parser.feed(byte) {
                            continuation.yield(frame)   // the moment its blank line arrives
                        }
                    }
                    if let frame = try parser.finish() {     // a frame without a trailing blank line
                        continuation.yield(frame)
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    /// Actor-isolated: build the authed request (Accept: text/event-stream) and
    /// open the byte stream, validating the status line before returning.
    /// Open the stream, and on an auth failure do exactly what the other three transports do:
    /// single-flight refresh, then reopen once.
    ///
    /// This path had NO refresh at all, so chat streaming hard-failed on an expired token while
    /// every other request in the app silently recovered — the same session working everywhere
    /// except the one screen the user was typing into.
    private func openStream(endpoint: APIEndpoint, allowAuthRetry: Bool = true) async throws -> URLSession.AsyncBytes {
        let startedFor = account(of: authToken)
        await refreshArmedTokenIfExpired(for: endpoint)
        try ensureSameAccount(as: startedFor)
        // The token each open went out with, set by `openStreamOnce` from the request it built.
        var carried: String?
        do {
            return try await openStreamOnce(endpoint: endpoint, carried: &carried)
        } catch let error as APIError {
            if error.triggersTokenRefresh,
               allowAuthRetry,
               tokenRefresher != nil,
               !endpoint.isAuthEndpoint {
                let outcome = await refreshTokenSingleFlight()
                if case .transientFailure = outcome {
                    // The refresh could not be COMPLETED — rate limited, 5xx, offline. That
                    // says nothing about the credential, so keep it. And never re-throw the
                    // original 401: it maps to an `isAuthError` case that `AppState.handleError`
                    // answers with a sign-out. See `transientRefreshError()`.
                    throw Self.transientRefreshError()
                }
                if case .refreshed = outcome {
                    try ensureSameAccount(as: account(of: carried))
                    return try await openStreamOnce(endpoint: endpoint, carried: &carried)
                }
                if case .sessionGone = outcome {
                    // The session it was sent for ended during the refresh: see request<T>.
                    throw CancellationError()
                }
                if try await handleUnrecoverableAuthFailure(error, endpoint: endpoint, carried: carried) {
                    try ensureSameAccount(as: account(of: carried))
                    return try await openStreamOnce(endpoint: endpoint, carried: &carried)
                }
            } else if error.isSignInRequired, allowAuthRetry {
                _ = try await handleUnrecoverableAuthFailure(error, endpoint: endpoint, carried: nil)
            }
            throw error
        }
    }

    private func openStreamOnce(endpoint: APIEndpoint, carried: inout String?) async throws -> URLSession.AsyncBytes {
        var request = try buildRequest(for: endpoint)
        request.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        carried = Self.bearer(of: request)

        logRequest(request, endpoint: endpoint)
        let (bytes, response) = try await session.bytes(for: request)

        guard let http = response as? HTTPURLResponse else {
            throw APIError.unknown(message: "Invalid response type")
        }
        Self.noteMinimumVersion(http)
        guard (200...299).contains(http.statusCode) else {
            if isDebugLoggingEnabled {
                print("❌ SSE stream \(http.statusCode) from \(http.url?.path ?? "")")
            }
            switch http.statusCode {
            case 401:
                if let errorResponse = try? decoder.decode(
                    APIErrorResponse.self, from: await Self.drainErrorBody(bytes)
                ) {
                    throw APIError.authError(
                        code: errorResponse.errorCode,
                        message: errorResponse.userMessage
                    )
                }
                throw APIError.unauthorized
            case 400, 402, 403, 409, 422, 500...599:
                // The pre-flight refusals: CHAT_MESSAGE_TOO_LONG (400), INSUFFICIENT_CREDITS
                // (402), AUTH_FORBIDDEN (403) and SYSTEM_BUSY (409). These reached the
                // `default:` arm before and became
                // a bare `serverError`, which is why running out of credits mid-chat showed
                // "something went wrong" instead of an Upgrade button — the streamed path is
                // the one users are actually on. They are business outcomes with a machine
                // -readable code, exactly like the non-streaming path decodes at the bottom
                // of `request(_:)`, so decode them the same way.
                //
                // 422 and 5xx joined them: the hard-cap 422 (INVALID_INPUT, "exceeds the
                // 8000-character hard limit") and a 5xx with a typed body (GEMINI_*) are
                // contract-shaped too, and dropping the body cost a history GET and a
                // second POST before the non-streaming door finally surfaced the same copy.
                if let errorResponse = try? decoder.decode(
                    APIErrorResponse.self, from: await Self.drainErrorBody(bytes)
                ) {
                    throw APIError.businessError(
                        code: errorResponse.errorCode,
                        message: errorResponse.userMessage
                    )
                }
                throw APIError.serverError(statusCode: http.statusCode)
            case 404: throw APIError.notFound
            case 429:
                let retryAfter = http.value(forHTTPHeaderField: "Retry-After").flatMap { Int($0) } ?? 60
                throw APIError.rateLimited(retryAfter: retryAfter)
            default: throw APIError.serverError(statusCode: http.statusCode)
            }
        }
        // The chat door answers a 2xx only as `text/event-stream`. Anything else came from
        // something between it and the app (a TLS-inspecting proxy, a misconfigured edge): read
        // as SSE it holds no frame, yet the whole body would be read before the turn gave up.
        // Refused at once as a TRANSPORT failure, so the caller reconciles from history and
        // never re-sends: the POST may still have reached the server (security audit IOS-SEC-5).
        guard http.mimeType?.lowercased() == "text/event-stream" else {
            if isDebugLoggingEnabled {
                print("❌ SSE stream \(http.statusCode) as \(http.mimeType ?? "no content type") from \(http.url?.path ?? "")")
            }
            throw APIError.networkError(URLError(.badServerResponse))
        }
        return bytes
    }

    /// Read a bounded prefix of an SSE error body.
    ///
    /// `URLSession.bytes(for:)` hands back an `AsyncBytes` sequence and never a `Data`, so
    /// the structured `APIErrorResponse` an error status carries can only be recovered by
    /// draining it by hand. Capped at 8 KiB so a misbehaving endpoint streaming an endless
    /// error body cannot grow this unbounded.
    ///
    /// Swallows a mid-drain read failure and returns what it has: the caller is already on
    /// an error path and has a status-based fallback, so throwing here would replace a
    /// specific business error with a transport one.
    private static func drainErrorBody(_ bytes: URLSession.AsyncBytes) async -> Data {
        var raw = Data()
        do {
            for try await byte in bytes {
                raw.append(byte)
                if raw.count >= 8192 { break }
            }
        } catch {
            // Partial body — `try?` on the decode below handles it.
        }
        return raw
    }

    // MARK: - Minimum app version

    /// Raise the "Update Caydex" screen when a response says this version is too old. Only ever
    /// raises: an ordinary response without the header may come from a cache, so it proves nothing.
    private static func noteMinimumVersion(_ response: HTTPURLResponse) {
        guard AppUpdateGate.isUpdateRequired(
            minimum: response.value(forHTTPHeaderField: AppUpdateGate.minimumVersionHeader),
            current: Bundle.main.appVersion
        ) else { return }
        Task { @MainActor in AppUpdateGate.shared.require() }
    }

    /// Ask the server whether this version is still allowed, on launch and each foreground.
    ///
    /// `/health/live`: no credential, no database, not an `/api/v1` route, so it answers for a
    /// signed-out user too. A 200 without the header also takes the screen down again. Any failure
    /// leaves things as they are; the app must never be blocked by an unreachable server.
    func checkMinimumVersion() async {
        var request = URLRequest(url: currentBaseURL.appendingPathComponent("health/live"),
                                 cachePolicy: .reloadIgnoringLocalAndRemoteCacheData,
                                 timeoutInterval: 10)
        request.setValue(Bundle.main.appVersion, forHTTPHeaderField: "X-App-Version")
        do {
            let (_, response) = try await session.data(for: request)
            guard let http = response as? HTTPURLResponse, http.statusCode == 200 else { return }
            let required = AppUpdateGate.isUpdateRequired(
                minimum: http.value(forHTTPHeaderField: AppUpdateGate.minimumVersionHeader),
                current: Bundle.main.appVersion
            )
            await MainActor.run {
                if required {
                    AppUpdateGate.shared.require()
                } else {
                    AppUpdateGate.shared.clear()
                }
            }
        } catch {
            Logger(subsystem: "com.phan.caydex", category: "AppUpdateGate")
                .info("Version check skipped: \(String(describing: type(of: error)), privacy: .public)")
        }
    }

    // MARK: - Failover

    /// A cancelled task, in either of the two shapes it arrives in. Deliberately NOT
    /// `error is CancellationError`: `URLSession.data(for:)` reports cancellation as
    /// `URLError.cancelled` (-999), not as `CancellationError`.
    private static func isCancellation(_ error: Error) -> Bool {
        if error is CancellationError { return true }
        return (error as? URLError)?.code == .cancelled
    }

    #if DEBUG
    /// When a connection error occurs (localhost died), switch to the other server and retry once.
    private func attemptFailover<T: Decodable>(
        endpoint: APIEndpoint,
        originalError: Error
    ) async throws -> T {
        // A failover is a RE-SEND, so it is bound by the SAME money rule as the 5xx retry
        // path above: only GET. `POST /research/generate` precharges 20 credits, inserts a
        // row and spawns a worker before it returns, so re-issuing one whose response was
        // merely lost bills the user twice for one tap. This guard was missing entirely —
        // `attemptFailover` rebuilt and re-sent whatever it was handed, which made the
        // careful GET-only rule on the retry path bypassable through the DEBUG failover.
        // A BILLABLE GET (`isBillableRead`) is a re-send that can charge again, too.
        guard endpoint.method.isSafeToRetryAfterServerError, !endpoint.isBillableRead else { throw originalError }

        let env = ServerEnvironmentManager.shared

        // Don't failover if manual override is set
        guard !env.isManualOverride else { throw originalError }

        let failoverURL: URL
        if env.isLocal {
            // Localhost failed → try Railway
            failoverURL = env.railwayURL
            print("⚡ [APIClient] Localhost unreachable — failing over to Railway")
        } else {
            // Railway failed → try localhost (maybe user just started it)
            guard await env.isLocalhostAvailable() else { throw originalError }
            failoverURL = env.localURL
            print("⚡ [APIClient] Railway unreachable — failing over to localhost")
        }

        // Build request against the failover URL
        let request = try buildRequest(for: endpoint, baseURL: failoverURL)
        let (data, response) = try await session.data(for: request)

        guard let httpResponse = response as? HTTPURLResponse else {
            throw APIError.unknown(message: "Invalid response type")
        }

        logResponse(httpResponse, data: data)
        try validateResponse(httpResponse, data: data)

        let result = try decoder.decode(T.self, from: data)

        // Failover succeeded — update the resolved URL so future requests use it directly
        await env.resolve()
        return result
    }

    /// Void version of failover for requests without response body.
    private func attemptFailoverVoid(
        endpoint: APIEndpoint,
        originalError: Error
    ) async throws {
        // A failover is a RE-SEND, so it is bound by the SAME money rule as the 5xx retry
        // path above: only GET. `POST /research/generate` precharges 20 credits, inserts a
        // row and spawns a worker before it returns, so re-issuing one whose response was
        // merely lost bills the user twice for one tap. This guard was missing entirely —
        // `attemptFailover` rebuilt and re-sent whatever it was handed, which made the
        // careful GET-only rule on the retry path bypassable through the DEBUG failover.
        // A BILLABLE GET (`isBillableRead`) is a re-send that can charge again, too.
        guard endpoint.method.isSafeToRetryAfterServerError, !endpoint.isBillableRead else { throw originalError }

        let env = ServerEnvironmentManager.shared
        guard !env.isManualOverride else { throw originalError }

        let failoverURL: URL
        if env.isLocal {
            failoverURL = env.railwayURL
            print("⚡ [APIClient] Localhost unreachable — failing over to Railway")
        } else {
            guard await env.isLocalhostAvailable() else { throw originalError }
            failoverURL = env.localURL
            print("⚡ [APIClient] Railway unreachable — failing over to localhost")
        }

        let request = try buildRequest(for: endpoint, baseURL: failoverURL)
        let (data, response) = try await session.data(for: request)

        guard let httpResponse = response as? HTTPURLResponse else {
            throw APIError.unknown(message: "Invalid response type")
        }

        logResponse(httpResponse, data: data)
        try validateResponse(httpResponse, data: data)

        await env.resolve()
    }

    /// `attemptFailover` for `requestReturningBody`: the same probe, GET-only guard and
    /// resolve-on-success, but it hands back the response bytes alongside the decoded value.
    private func attemptFailoverReturningBody<T: Decodable>(
        endpoint: APIEndpoint,
        responseType: T.Type,
        originalError: Error
    ) async throws -> (value: T, body: Data) {
        // GET only — the same money rule as `attemptFailover` (a failover is a RE-SEND).
        guard endpoint.method.isSafeToRetryAfterServerError else { throw originalError }
        guard !endpoint.isBillableRead else { throw originalError }

        let env = ServerEnvironmentManager.shared
        guard !env.isManualOverride else { throw originalError }

        let failoverURL: URL
        if env.isLocal {
            failoverURL = env.railwayURL
            print("⚡ [APIClient] Localhost unreachable — failing over to Railway")
        } else {
            guard await env.isLocalhostAvailable() else { throw originalError }
            failoverURL = env.localURL
            print("⚡ [APIClient] Railway unreachable — failing over to localhost")
        }

        let request = try buildRequest(for: endpoint, baseURL: failoverURL)
        let (data, response) = try await session.data(for: request)

        guard let httpResponse = response as? HTTPURLResponse else {
            throw APIError.unknown(message: "Invalid response type")
        }

        logResponse(httpResponse, data: data)
        try validateResponse(httpResponse, data: data)

        let value = try decodeBody(responseType, from: data)

        // Failover succeeded — update the resolved URL so future requests use it directly.
        await env.resolve()
        return (value, data)
    }
    #endif

    // MARK: - Request Building

    /// Which credential a built request carries.
    private enum RequestCredential {
        /// The token the client is armed with (`authToken`) — every ordinary request.
        case armed
        /// A token the caller holds, for this one request; it is never armed. Sign-out only —
        /// see `requestAuthenticated(as:endpoint:)`.
        case explicit(String)
    }

    private func buildRequest(for endpoint: APIEndpoint, baseURL: URL? = nil, credential: RequestCredential = .armed) throws -> URLRequest {
        let base = baseURL ?? currentBaseURL
        var components = URLComponents(url: base, resolvingAgainstBaseURL: true)!
        components.path = endpoint.path

        // Add query parameters
        if let queryParams = endpoint.queryParameters, !queryParams.isEmpty {
            components.queryItems = queryParams.map { URLQueryItem(name: $0.key, value: $0.value) }
            // `URLComponents` percent-encodes a query value with `urlQueryAllowed`, which
            // KEEPS a literal `+` — and the backend's query parser (Starlette, form rules)
            // decodes `+` as a SPACE. That mismatch broke the notification inbox's page 2 on
            // every TestFlight build: the keyset cursor `…T14:17:21.462+00:00|<id>` reached
            // the server as `…T14:17:21.462 00:00|<id>`, Postgres refused the timestamp, and
            // the tab showed "Couldn't load more notifications" — everything older than the
            // first page was unreachable. A typed `+` in a search query was silently a space
            // for the same reason. Spaces are already `%20` at this point, so every `+` still
            // in the encoded query is a literal one and must go out as `%2B`.
            components.percentEncodedQuery = components.percentEncodedQuery?
                .replacingOccurrences(of: "+", with: "%2B")
        }

        guard let url = components.url else {
            throw APIError.unknown(message: "Invalid URL")
        }

        var request = URLRequest(url: url)
        request.httpMethod = endpoint.method.rawValue
        request.timeoutInterval = endpoint.timeout

        // Headers
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.setValue("iOS", forHTTPHeaderField: "X-Platform")
        request.setValue(Bundle.main.appVersion, forHTTPHeaderField: "X-App-Version")

        // The AI-consent text this install ACCEPTED (2026-10-09). The server opens web search in
        // any chat, and the automatic search, only for a consent that disclosed them (3+). The
        // app version cannot carry that: "1.01" parses the same before and after the copy
        // changed. Omitted while no consent is held, so a missing header never reads as a grant.
        // A nonisolated UserDefaults read — this actor never touches the @MainActor store.
        if let consentVersion = AIConsentStore.acceptedVersionForRequests() {
            request.setValue(String(consentVersion), forHTTPHeaderField: "X-AI-Consent-Version")
        }

        // Pre-flight auth gate.
        //
        // `authPolicy` existed for a long time (as `requiresAuth`) and was consulted by exactly
        // one debug `print`. So a tokenless call to a sign-in-only route went out anyway, came
        // back refused, and — at a call site that only logged — vanished. That is the reported
        // bug in one line: tapping Follow while signed out spent a round trip to be told 403 and
        // then silently reverted the button.
        //
        // Refusing here instead means the UI can offer sign-in immediately, and it cannot be
        // bypassed: `buildRequest` is the single funnel behind `request<T>`, `request`,
        // `downloadData`, `openStream` AND sign-out's `requestAuthenticated`.
        //
        // `.guestAllowed` and `.public` are deliberately untouched — the backend resolves a
        // signed-out caller to a per-install guest for those, and gating them on a token would
        // delete working features for every guest.
        let bearer: String?
        switch credential {
        case .armed:
            bearer = authToken
        case .explicit(let token):
            // An empty string is no credential (auth.md §8): refused below, never sent.
            bearer = token.isEmpty ? nil : token
        }
        if endpoint.authPolicy == .signInRequired, bearer == nil {
            throw APIError.authRequired
        }

        // Auth token — always send when available (supports optional-auth endpoints)
        if let token = bearer {
            request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }

        // Per-install identity. Until real login ships, every install otherwise
        // authenticates as one shared guest on the backend — which made the Learn
        // stores union one user's completed lessons and bookmarks into every
        // other user's app. The backend hashes this into a UUID5 and prefers a
        // valid Bearer token when one exists, so it is inert once auth lands.
        request.setValue(GuestIdentity.current, forHTTPHeaderField: "X-Guest-Id")

        // The per-email lockout exemption, on the three credential routes that are limited
        // per address. Sent only when this install has a proof for exactly that address —
        // see `DeviceProofStore`; a missing proof simply leaves the ordinary limits in place.
        if let email = endpoint.deviceProofEmail, let proof = DeviceProofStore.proof(for: email) {
            request.setValue(proof, forHTTPHeaderField: "X-Device-Token")
        }

        // Account deletion's re-authentication proof (SEC-11): a five-minute, single-purpose token
        // from `POST /auth/reauthenticate`. Only `.deleteAccount(reauthToken:)` carries one.
        if let proof = endpoint.reauthProof, !proof.isEmpty {
            request.setValue(proof, forHTTPHeaderField: "X-Caydex-Reauth")
        }

        // Body
        if let body = endpoint.body {
            request.httpBody = try encoder.encode(body)
        }

        return request
    }

    // MARK: - Response Validation

    private func validateResponse(_ response: HTTPURLResponse, data: Data) throws {
        Self.noteMinimumVersion(response)
        switch response.statusCode {
        case 200...299:
            return // Success

        case 401:
            // The body used to be thrown away here, which is why an auth failure could never say
            // anything more specific than "Session Expired" — the client had no way to tell "you
            // were never signed in" from "your token died" from "your password changed
            // elsewhere". The backend now sends a structured `{error_code, ...}` on every 401
            // (`auth_error` in app/api/error_response.py), so decode it.
            if let errorResponse = try? decoder.decode(APIErrorResponse.self, from: data) {
                throw APIError.authError(
                    code: errorResponse.errorCode,
                    message: errorResponse.userMessage
                )
            }
            // Legacy / non-contract 401 (an older backend, or a proxy's own response).
            throw APIError.unauthorized

        case 403:
            // 403 no longer means "no credential" — that is a 401 now. What remains is genuine
            // authorization failure, which `mapAPIError` gives a typed case rather than letting
            // it look like a session problem: AUTH_FORBIDDEN → `.forbidden`, and
            // EMAIL_NOT_CONFIRMED → `.emailNotConfirmed`. (This comment used to claim BOTH went
            // to `.forbidden`; EMAIL_NOT_CONFIRMED had no branch at all and fell through to the
            // generic `.apiError`, so it rendered as "Error" with a retry button.)
            if let errorResponse = try? decoder.decode(APIErrorResponse.self, from: data) {
                throw APIError.businessError(
                    code: errorResponse.errorCode,
                    message: errorResponse.userMessage
                )
            }
            throw APIError.forbidden

        case 404:
            // Phase 3: backend may return structured REPORT_NOT_FOUND /
            // TICKER_NOT_FOUND. Fall back to .notFound when the body
            // is a plain {"detail": "..."} (legacy endpoints).
            if let errorResponse = try? decoder.decode(APIErrorResponse.self, from: data) {
                throw APIError.businessError(
                    code: errorResponse.errorCode,
                    message: errorResponse.userMessage
                )
            }
            throw APIError.notFound

        case 422:
            // Validation error
            if let errorResponse = try? decoder.decode(APIErrorResponse.self, from: data) {
                throw APIError.businessError(
                    code: errorResponse.errorCode,
                    message: errorResponse.userMessage
                )
            }
            throw APIError.unknown(message: "Validation failed")

        case 429:
            let retryAfter = response.value(forHTTPHeaderField: "Retry-After")
                .flatMap { Int($0) } ?? 60
            throw APIError.rateLimited(retryAfter: retryAfter)

        case 500...599:
            // Phase 3: report-pipeline endpoints emit
            // {error_code, user_message, details, …} on 5xx so the UI can
            // route to a specific message (FMP_RATE_LIMITED,
            // GEMINI_QUOTA_EXCEEDED, DATA_INCOMPLETE, etc.) instead of
            // a generic "Server error". Fall back to .serverError when
            // the body is plain text or empty (legacy responses).
            if let errorResponse = try? decoder.decode(APIErrorResponse.self, from: data) {
                throw APIError.businessError(
                    code: errorResponse.errorCode,
                    message: errorResponse.userMessage
                )
            }
            throw APIError.serverError(statusCode: response.statusCode)

        default:
            // 400 / 409 land here. Phase 3 backend may include a
            // structured body on these too (REPORT_NOT_READY, etc.).
            if let errorResponse = try? decoder.decode(APIErrorResponse.self, from: data) {
                throw APIError.businessError(
                    code: errorResponse.errorCode,
                    message: errorResponse.userMessage
                )
            }
            // FALL BACK TO FastAPI's `{"detail": "..."}` BEFORE giving up.
            //
            // ~100 backend raise sites pass a plain string detail rather than the structured
            // `APIErrorResponse` shape (`main.py`'s HTTPException handler passes a dict
            // through verbatim and renders anything else as `{"detail": ...}`), and this arm
            // used to discard that message entirely and surface the literal text
            // "HTTP 400" to the user. The live path is the account-recovery flow:
            // `auth.py` raises `HTTPException(400, "That code is invalid or has expired.
            // Request a new one.")`, and `ForgotPasswordView` displayed **HTTP 400**.
            // `.unknown` already renders its message verbatim (AppError.swift:148); the bug
            // was only ever that we passed "HTTP 400" instead of the message the backend
            // actually wrote for the user.
            throw APIError.unknown(
                message: Self.detailMessage(from: data) ?? "HTTP \(response.statusCode)"
            )
        }
    }

    // MARK: - Logging

    /// Extract FastAPI's plain `{"detail": "..."}` message.
    ///
    /// The backend has TWO error shapes and both are deliberate: the structured
    /// `{error_code, user_message, ...}` contract, and — at roughly a hundred raise sites —
    /// a bare string detail that `main.py`'s handler renders as `{"detail": "..."}`. Only the
    /// first was ever decoded, so every one of those hundred sites reached the user as the
    /// literal text "HTTP 400".
    ///
    /// Returns nil when `detail` is absent or is NOT a string — FastAPI's own 422 validation
    /// errors put an ARRAY there, and showing a user a serialised array of field errors is
    /// worse than the generic fallback.
    static func detailMessage(from data: Data) -> String? {
        guard
            let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
            let detail = object["detail"] as? String
        else { return nil }
        let trimmed = detail.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    /// Keys whose VALUE must never be printed, even in a debug build. Matched on the whole key,
    /// case-insensitively; any key ENDING in `_token` is redacted as well (`redact` below).
    ///
    /// These are not hypothetical. A launch log routinely contained a Supabase Storage signed
    /// URL complete with its `token=` query parameter (`/learn/books/audio`, `/learn/money-moves`)
    /// and the account's email address (`/users/me`); a sign-in would have printed the
    /// password in clear, since `SignInRequest` is `httpBody` like any other. Console output
    /// gets pasted into bug reports and chat windows.
    ///
    /// `code` / `otp`: the emailed one-time codes (confirm-email, reset, set-password). `nonce`:
    /// Apple's raw sign-in nonce. The `_token` suffix covers `device_token` (the lockout
    /// exemption) and `supabase_access_token` (exchangeable for a full session), which an
    /// exact-key list missed (SEC-9, IOS-AUTH-11, SOC-11). Masking a harmless market `code`
    /// field in a debug log is the accepted cost.
    private static let redactedKeys: Set<String> = [
        "password", "current_password", "new_password",
        "token", "access_token", "refresh_token", "id_token", "identity_token",
        "code", "otp", "nonce",
        // Sign in with Apple's single-use code (SOC-04): a whole-key match, like "code".
        "authorization_code",
        "authorization", "api_key", "secret",
        "email", "audio_url", "avatar_url", "url",
        // Not a secret, but a ~120 KB base64 blob in the console buries every other logged
        // request — and the avatar upload is the only route that carries one.
        "image_base64",
    ]

    /// `"key": "value"` with a plain key of at most 64 characters. The value is a JSON string
    /// body: any character but a quote or a backslash, OR a backslash and the character it
    /// escapes. A plain `[^"]*` stopped at the first ESCAPED quote, so the password
    /// `Abc"Secret9!` (JSONEncoder writes `Abc\"Secret9!`) logged as `"***"Secret9!"` — the tail
    /// of the secret in clear (IOS-CONF-3). Linear: the two branches can never start on the same
    /// character, and the possessive `*+` gives nothing back once the run ends. nil only if the
    /// literal failed to compile, which `redact` treats as "print nothing".
    private static let jsonStringPair = try? NSRegularExpression(
        pattern: "\"([A-Za-z0-9_]{1,64})\"\\s*:\\s*\"(?:[^\"\\\\]|\\\\.)*+\""
    )

    /// Replace the value of any sensitive key with `***`, and defang a signed URL wherever it
    /// appears. Deliberately a regex over the raw string rather than a JSON re-encode: the body
    /// may not be JSON, and a logger must never be able to throw or mutate what it reports.
    ///
    /// One pass over the string: every `"key": "value"` pair is visited once, left to right, and
    /// the key decides (`redactedKeys`, or a `_token` suffix). A per-key pattern could not express "ends in
    /// `_token`" — its leading quote anchor is exactly why `"device_token"` never matched
    /// `"token"`.
    private static func redact(_ raw: String) -> String {
        guard let jsonStringPair else { return "<redaction unavailable>" }
        let source = raw as NSString
        var out = ""
        var cursor = 0
        for match in jsonStringPair.matches(in: raw, range: NSRange(location: 0, length: source.length)) {
            let key = source.substring(with: match.range(at: 1))
            let lowered = key.lowercased()
            guard redactedKeys.contains(lowered) || lowered.hasSuffix("_token") else { continue }
            out += source.substring(with: NSRange(location: cursor, length: match.range.location - cursor))
            out += "\"\(key)\":\"***\""
            cursor = match.range.location + match.range.length
        }
        out += source.substring(from: cursor)
        // Query-string credentials (`?token=…`, `&signature=…`) survive the JSON pass above
        // when they are embedded inside a URL value that itself was not a redacted key.
        out = out.replacingOccurrences(
            of: "([?&](?:token|signature|sig|key|apikey|code)=)[^&\"\\s]+",
            with: "$1***",
            options: [.regularExpression, .caseInsensitive]
        )
        return out
    }

    private func logRequest(_ request: URLRequest, endpoint: APIEndpoint) {
        guard isDebugLoggingEnabled else { return }

        #if DEBUG
        print("🌐 [\(endpoint.method.rawValue)] \(Self.redact(request.url?.absoluteString ?? "nil"))")
        if endpoint.requiresAuth {
            let hasToken = request.value(forHTTPHeaderField: "Authorization") != nil
            print("   🔑 Auth: \(hasToken ? "Bearer token attached" : "⚠️ NO TOKEN (endpoint requires auth)")")
        }
        if let body = request.httpBody,
           let bodyString = String(data: body, encoding: .utf8) {
            print("   📦 Body: \(Self.redact(bodyString).prefix(500))")
        }
        #endif
    }

    private func logResponse(_ response: HTTPURLResponse, data: Data) {
        guard isDebugLoggingEnabled else { return }

        let emoji = (200...299).contains(response.statusCode) ? "✅" : "❌"
        print("\(emoji) Response \(response.statusCode) from \(response.url?.path ?? "")")

        // Body dumps are `#if DEBUG` in addition to the runtime flag. Two independent gates,
        // because the flag is a stored property on a shared actor: compiling the dump out
        // means no build can print a token even if the flag is somehow set.
        #if DEBUG
        if let bodyString = String(data: data, encoding: .utf8) {
            print("   📄 Body: \(Self.redact(bodyString).prefix(1000))")
        }
        #endif

        if !(200...299).contains(response.statusCode) {
            print("   ⚠️ HTTP error \(response.statusCode) — check backend logs for details")
        }
    }
}

// MARK: - Auth Failure

/// Why a request could not be authenticated, after `APIClient` exhausted its own recovery.
///
/// Two cases, because the correct response to each is opposite and conflating them is what made
/// auth feel unreliable: one means "restore the session you have", the other means "the session
/// you have is gone".
enum AuthFailure: Sendable, Equatable {
    /// The request went out with no credential (or was refused before being made) on a route
    /// that needs one. If a stored credential exists, the client is running tokenless and should
    /// try to restore — it must NOT sign anybody out.
    case signInRequired

    /// A credential was presented, rejected, and the refresh failed. This one is terminal:
    /// clear it.
    case credentialRejected
}

/// What happened when the client tried to refresh the access token.
///
/// Not two states. This was `String?`, where `nil` meant "dead" — so a refresh that
/// merely could not be COMPLETED cleared the Keychain, wiped watchlist and research state, and
/// discarded device-global Learn data, for a user whose refresh token was perfectly valid.
///
/// The concrete case: the per-IP `refresh:ip:` limiter (60/min) is shared by everyone behind one
/// NAT — a campus, an office, a carrier CGNAT pool. Trip it and every user behind that address
/// whose 24-hour access token happens to expire is signed out. `.claude/rules/auth.md` §3 allows
/// exactly three codes to destroy a credential, and a rate limit is not one of them; §5 says a
/// transient failure must keep the token. `AppState.performRestore` already got this right, so
/// the outcome depended purely on which path noticed the 401 first.
enum TokenRefreshOutcome: Sendable {
    /// A new access token. Retry the original request with it.
    case refreshed(String)
    /// Could not complete, for a reason that says nothing about the credential — rate limited,
    /// 5xx, offline. KEEP the token and surface AUTH_UNAVAILABLE
    /// (`APIClient.transientRefreshError`), never the original 401 — that one maps to a sign-out.
    case transientFailure
    /// The refresh token itself was rejected. The session is genuinely over.
    case credentialRejected
    /// The session the refresh was for ended while it ran (a sign-out landed), and nothing is
    /// stored now. No verdict on any credential: the 401 interceptors end their request as a
    /// cancellation, since nobody waits for it, and nothing else acts on it (review 2026-12-25
    /// #4, D7). Only the refresher (`iosApp`) answers it.
    case sessionGone
}

// `SSEEvent` (one parsed frame) and its parser live in SSEFrameParser.swift.

// MARK: - API Error Response (Backend Format)

/// Matches the backend's APIError schema
struct APIErrorResponse: Sendable {
    let errorCode: String
    let message: String
    let userMessage: String
    let action: String?
    let details: [String: AnyCodable]?

    enum CodingKeys: String, CodingKey {
        case errorCode = "error_code"
        case message
        case userMessage = "user_message"
        case action
        case details
    }
}

// Explicitly nonisolated Decodable conformance
extension APIErrorResponse: Decodable {
    nonisolated init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.errorCode = try container.decode(String.self, forKey: .errorCode)
        self.message = try container.decode(String.self, forKey: .message)
        self.userMessage = try container.decode(String.self, forKey: .userMessage)
        self.action = try container.decodeIfPresent(String.self, forKey: .action)
        self.details = try container.decodeIfPresent([String: AnyCodable].self, forKey: .details)
    }
}

/// Type-erased Codable for flexible JSON
/// @unchecked Sendable because it only stores immutable value types (String, Int, Double, Bool)
struct AnyCodable: Decodable, @unchecked Sendable {
    let value: Any

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if let string = try? container.decode(String.self) {
            value = string
        } else if let int = try? container.decode(Int.self) {
            value = int
        } else if let double = try? container.decode(Double.self) {
            value = double
        } else if let bool = try? container.decode(Bool.self) {
            value = bool
        } else {
            value = ""
        }
    }
}

// MARK: - Bundle Extension
//
// `Bundle.appVersion` moved to `Core/Utilities/AppInfo.swift`, which is now the single home
// for build and device facts. It is still used here for the `X-App-Version` header; it just
// lives next to `buildNumber` and the device model instead of being split across two files.
