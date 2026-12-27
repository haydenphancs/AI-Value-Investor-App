//
//  SocialSignInService.swift
//  ios
//
//  Sign in with Apple (native) and Google (web redirect through Supabase).
//
//  Two different mechanisms on purpose:
//
//  * APPLE uses the native `ASAuthorizationAppleIDProvider`. It returns an OpenID identity
//    token that Supabase verifies against Apple's public keys, so nothing here is trusted on
//    the client's word. Native is also what Apple expects to see for its own button.
//
//  * GOOGLE uses `ASWebAuthenticationSession` against Supabase's OAuth endpoint. The
//    alternative — Google's own SDK — would give a native sheet but adds a third-party
//    dependency, an OAuth client-ID in the bundle, and its own privacy manifest to reconcile.
//    The web flow needs neither and reuses one code path for any future Supabase provider.
//
//  App Review 4.8: offering Google OBLIGES us to offer Sign in with Apple as well, which is
//  why they ship together.
//

import AuthenticationServices
import CryptoKit
import Foundation
import OSLog

/// Every case's on-screen copy is FIXED (SOC-06). The provider's own words — Supabase's
/// `error_description`, an SDK's `localizedDescription` — go to the log through
/// `SocialSignInService.logFailure`, never to the screen: they are raw developer strings
/// ("The operation couldn't be completed. (com.google.GIDSignIn error -1.)"), and a
/// configuration problem is not something the user can fix.
enum SocialSignInError: LocalizedError {
    case cancelled
    case missingIdentityToken
    case malformedCallback
    /// A missing build setting (Info.plist key, Supabase URL). `what` is for the log only.
    case notConfigured(String)
    /// The provider rejected the handshake and told us why. Carried rather than collapsed into
    /// `.malformedCallback`, because "provider disabled", "redirect URL not allow-listed" and
    /// "user declined consent" are three different problems with three different fixes — the
    /// reason is what the LOG needs to tell them apart.
    case provider(String)
    /// Apple's or Google's own SDK failed for a reason other than the user cancelling: Apple
    /// error 1000 (no Apple Account on the device, or a missing capability), a GIDSignIn
    /// keychain error, a web-session failure. Domain and code are what the log needs.
    case sdkFailure(provider: String, domain: String, code: Int)

    var errorDescription: String? {
        switch self {
        case .cancelled:
            return nil   // user tapped cancel; never surfaced as an error
        case .missingIdentityToken:
            return "Apple didn't return a sign-in token. Please try again."
        case .malformedCallback, .provider:
            return "That sign-in didn't complete. Please try again."
        case .notConfigured:
            return "This sign-in option isn't available right now. Please use another way to sign in."
        case .sdkFailure(let provider, _, _):
            // Worded so it blames nobody: Apple's 1000 also covers a capability missing from
            // the build, not only a device with no Apple Account.
            return provider == "apple"
                ? "Sign in with Apple didn't complete. Please try again, or use another way to sign in."
                : "Google sign-in didn't complete. Please try again, or use another way to sign in."
        }
    }
}

/// Result of a provider handshake, ready to hand to the backend.
enum SocialSignInResult: Sendable {
    /// A provider identity token (Apple, or native Google) → POST /auth/oauth.
    ///
    /// `nonce` is the RAW nonce; the provider was given its SHA-256 (Supabase hashes the raw
    /// value and compares). `authorizationCode` (Apple only, single-use, ~5 minutes) lets the
    /// backend keep a token it can revoke at account deletion (SOC-04). `appleUserID` (Apple's
    /// `credential.user`) keys the pending name and the credential-state check; it never leaves
    /// the device.
    case identityToken(
        provider: String, token: String, nonce: String?, displayName: String?,
        authorizationCode: String?, appleUserID: String?
    )
    /// A Supabase access token (web flow) → POST /auth/session-exchange
    case supabaseSession(accessToken: String)
}

@MainActor
final class SocialSignInService: NSObject {
    static let shared = SocialSignInService()

    /// Kept alive for the duration of a web session; ASWebAuthenticationSession is
    /// deallocated (and silently cancelled) if nothing holds it.
    private var webSession: ASWebAuthenticationSession?

    // MARK: - Apple

    /// Raw nonce for the in-flight Apple request. Apple receives its SHA-256 hash; Supabase
    /// needs the raw value to verify the pairing, which is what stops a captured token being
    /// replayed.
    private var currentAppleNonce: String?

    func makeAppleRequest() -> ASAuthorizationAppleIDRequest {
        let nonce = Self.randomNonceString()
        currentAppleNonce = nonce

        let request = ASAuthorizationAppleIDProvider().createRequest()
        request.requestedScopes = [.fullName, .email]
        request.nonce = Self.sha256(nonce)
        return request
    }

    /// Convert a completed Apple authorization into something the backend can verify.
    func handleAppleCompletion(
        _ result: Result<ASAuthorization, Error>
    ) throws -> SocialSignInResult {
        // Consume the nonce on EVERY outcome, not just success. It was cleared only on the
        // success path, so a cancelled or failed authorization left the previous attempt's
        // nonce sitting in `currentAppleNonce` — and `makeAppleRequest()` is called from
        // SwiftUI's `onRequest` builder, which is not guaranteed to run exactly once per
        // presentation. A one-time value that outlives its one time is not a nonce.
        defer { currentAppleNonce = nil }

        switch result {
        case .failure(let error):
            if let authError = error as? ASAuthorizationError, authError.code == .canceled {
                throw SocialSignInError.cancelled
            }
            // Not rethrown raw: it reached the screen as "Sign in failed" (or an SDK sentence)
            // with nothing in any log. Fixed copy on screen; domain and code to the log.
            let ns = error as NSError
            throw SocialSignInError.sdkFailure(provider: "apple", domain: ns.domain, code: ns.code)

        case .success(let authorization):
            guard
                let credential = authorization.credential as? ASAuthorizationAppleIDCredential,
                let tokenData = credential.identityToken,
                let identityToken = String(data: tokenData, encoding: .utf8)
            else {
                throw SocialSignInError.missingIdentityToken
            }

            // Apple returns the name ONLY on the first authorization for this app. If we
            // don't capture it here it is gone permanently, so pass it through for the
            // backend to persist (it never overwrites an existing name). `AppState` also keeps
            // it in the Keychain until an `/auth/oauth` succeeds (SOC-05, `AppleSignInStore`),
            // because a failed first attempt used to lose it for good.
            let displayName = [
                credential.fullName?.givenName,
                credential.fullName?.familyName,
            ]
                .compactMap { $0 }
                .joined(separator: " ")
                .trimmingCharacters(in: .whitespaces)

            let nonce = currentAppleNonce
            currentAppleNonce = nil

            // Single-use, ~5 minutes: the backend exchanges it inside the same `/auth/oauth`
            // request for a token it can revoke when the account is deleted (SOC-04). Optional —
            // a missing code only means this grant cannot be revoked later.
            let authorizationCode = credential.authorizationCode
                .flatMap { String(data: $0, encoding: .utf8) }
                .flatMap { $0.isEmpty ? nil : $0 }

            return .identityToken(
                provider: "apple",
                token: identityToken,
                nonce: nonce,
                displayName: displayName.isEmpty ? nil : displayName,
                authorizationCode: authorizationCode,
                appleUserID: credential.user.isEmpty ? nil : credential.user
            )
        }
    }

    // MARK: - Google (web redirect via Supabase)

    /// Present Google's consent screen and return the Supabase session it ends with.
    /// Google's client id for the **iOS** OAuth client, from `Info.plist` → `GIDClientID`.
    ///
    /// Empty or absent means the native SDK path is not configured yet, and we fall back to
    /// the web flow. That is what lets this file compile and ship before the Google Cloud
    /// client exists.
    static var googleClientID: String? {
        let raw = Bundle.main.object(forInfoDictionaryKey: "GIDClientID") as? String
        guard let raw, !raw.trimmingCharacters(in: .whitespaces).isEmpty,
              !raw.hasPrefix("REPLACE_ME") else { return nil }
        return raw
    }

    /// Native Google sign-in, falling back to the web flow when the SDK or the client id is
    /// absent.
    ///
    /// WHY THE NATIVE PATH EXISTS — the web flow dead-ends for passkey-only Google accounts.
    /// Routing through Supabase's `/auth/v1/authorize` makes the request on Google's **Web**
    /// OAuth client, and Google applies browser-grade risk checks to a Web client opened
    /// inside a mobile web view: it reaches its credential step, finds no usable credential
    /// (Google's passkeys live in Google Password Manager, which iOS cannot read unless
    /// Chrome is the AutoFill provider, so iCloud Keychain offers no `google.com` passkey),
    /// and the only WebAuthn transport left is hybrid — a QR code asking the user to scan
    /// with a second device. On the phone that is displaying it. iOS also cannot persistently
    /// link a hybrid device, so it is a fresh QR every single time.
    ///
    /// No query parameter fixes that; `prompt=select_account` and non-ephemeral sessions were
    /// both tried and only change which chooser appears, not whether Google demands a
    /// credential. The fix is the CLIENT TYPE: with an iOS client id the request is a native
    /// app flow, which does not escalate to hybrid-only.
    func signInWithGoogle() async throws -> SocialSignInResult {
        #if canImport(GoogleSignIn)
        if let clientID = Self.googleClientID {
            return try await signInWithGoogleNative(clientID: clientID)
        }
        #endif
        return try await signInWithGoogleWeb()
    }

    /// The original web flow. Retained as the fallback, and as the only path until the
    /// GoogleSignIn package and `GIDClientID` are both present.
    private func signInWithGoogleWeb() async throws -> SocialSignInResult {
        guard let supabaseURL = APIConfig.supabaseURL, !supabaseURL.isEmpty else {
            throw SocialSignInError.notConfigured("Supabase URL missing")
        }

        let callbackScheme = APIConfig.oauthCallbackScheme
        var components = URLComponents(string: "\(supabaseURL)/auth/v1/authorize")
        components?.queryItems = [
            URLQueryItem(name: "provider", value: "google"),
            URLQueryItem(name: "redirect_to", value: "\(callbackScheme)://auth-callback"),
            // Ask Google for the account chooser EXPLICITLY, instead of getting it as a
            // side effect of throwing away the session (see the ephemeral note below).
            URLQueryItem(name: "prompt", value: "select_account"),
        ]
        guard let authURL = components?.url else {
            throw SocialSignInError.notConfigured("could not build the authorize URL")
        }

        let callbackURL: URL = try await withCheckedThrowingContinuation { continuation in
            let session = ASWebAuthenticationSession(
                url: authURL,
                callbackURLScheme: callbackScheme
            ) { url, error in
                if let error {
                    let cancelled = (error as? ASWebAuthenticationSessionError)?.code
                        == .canceledLogin
                    let ns = error as NSError
                    continuation.resume(
                        throwing: cancelled
                            ? SocialSignInError.cancelled
                            : SocialSignInError.sdkFailure(provider: "google", domain: ns.domain, code: ns.code)
                    )
                    return
                }
                guard let url else {
                    continuation.resume(throwing: SocialSignInError.malformedCallback)
                    return
                }
                continuation.resume(returning: url)
            }
            session.presentationContextProvider = self
            // INTERIM — remove when the GoogleSignIn SDK lands (it uses this same class via
            // AppAuth, simply without opting into ephemeral).
            //
            // This was `true`, to stop the picker silently reusing whichever Google account
            // Safari was signed into. That goal is real, but ephemeral bought it by destroying
            // the cookie jar — so EVERY sign-in became a cold, fully unauthenticated one.
            // Google then always reached its credential step, and on an iPhone with no
            // `google.com` passkey in iCloud Keychain (Google's passkeys usually live in Google
            // Password Manager, which iOS can't read unless Chrome is the AutoFill provider)
            // the only WebAuthn transport left is hybrid — a QR code asking you to scan with a
            // second device you are not holding. iOS also can't persistently link a hybrid
            // device, so it is a fresh QR every single time.
            //
            // To be precise about cause: ephemeral does NOT hide passkeys — those live in a
            // system credential store, not "browsing data", and ASWebAuthenticationSession has
            // full WebAuthn support. What ephemeral does is guarantee the user always reaches
            // the screen that offers the QR. `prompt=select_account` above gets the account
            // chooser honestly, so we can keep the session and skip that whole escalation.
            session.prefersEphemeralWebBrowserSession = false
            self.webSession = session
            session.start()
        }

        webSession = nil
        return .supabaseSession(accessToken: try Self.accessToken(from: callbackURL))
    }

    /// Supabase returns tokens in the URL **fragment**, not the query string.
    private static func accessToken(from url: URL) throws -> String {
        let components = URLComponents(url: url, resolvingAgainstBaseURL: false)

        /// Split `a=1&b=2` into a dictionary, percent-decoding values.
        func pairs(_ raw: String?) -> [String: String] {
            guard let raw, !raw.isEmpty else { return [:] }
            var out: [String: String] = [:]
            for pair in raw.split(separator: "&") {
                let parts = pair.split(separator: "=", maxSplits: 1)
                guard parts.count == 2 else { continue }
                out[String(parts[0])] = String(parts[1])
                    .replacingOccurrences(of: "+", with: " ")
                    .removingPercentEncoding ?? String(parts[1])
            }
            return out
        }

        // Read BOTH halves of the URL. The implicit flow returns tokens in the fragment, but
        // OAuth errors can arrive in either — and a PKCE-flow project returns `?code=` in the
        // query with no fragment at all. Fragment-only parsing meant a fragment-less callback
        // was indistinguishable from a malformed one.
        let fragment = pairs(components?.fragment)
        let query = pairs(components?.query)

        // Surface the provider's own reason instead of discarding it. This branch used to be
        // unreachable: any failure fell through to `.malformedCallback` → "That sign-in didn't
        // complete. Please try again." So a disabled provider, a redirect URL that isn't
        // allow-listed, or the user declining consent all looked identical, and the one piece
        // of information that would have explained it was thrown away.
        if let description = fragment["error_description"] ?? query["error_description"] {
            throw SocialSignInError.provider(description)
        }
        if let code = fragment["error"] ?? query["error"] {
            throw SocialSignInError.provider(code)
        }

        guard let token = fragment["access_token"], !token.isEmpty else {
            throw SocialSignInError.malformedCallback
        }
        return token
    }

    // MARK: - Ending provider sessions (SOC-04)

    /// Sign GoogleSignIn out locally: when a session ends (`AuthService.finishSignOut`,
    /// `clearToken`), and wherever it may hold a Google user that is not the session account's
    /// (`AuthService.ensureNotSuperseded` / `undoIfSuperseded`, a refused
    /// `ConfirmIdentityViewModel` check).
    static func endGoogleSession() {
        #if canImport(GoogleSignIn)
        endGoogleSessionNative()
        #endif
    }

    /// Revoke the device's Google grant. Called once, after a successful account deletion,
    /// BEFORE the sign-out (`AppState.signOutAfterAccountDeletion`).
    static func disconnectGoogleGrant() {
        #if canImport(GoogleSignIn)
        disconnectGoogleGrantNative()
        #endif
    }

    /// The sign-in whose Google handshake GoogleSignIn holds: the attempt (`AuthService`'s
    /// credential generation) of the newest sign-in with Google's native handshake. It is
    /// recorded as that sign-in's first statement, in the main-actor turn of its generation bump,
    /// so no later sign-in begins in between. Never cleared: attempts only grow, so an old value
    /// owns nothing.
    private static var googleSessionAttempt: UInt64?

    /// Record that the sign-in `attempt` made GoogleSignIn's newest handshake
    /// (`AuthService.signInWithProvider`, Google only).
    static func noteGoogleSession(attempt: UInt64?) {
        googleSessionAttempt = attempt
    }

    /// Whether GoogleSignIn still holds the handshake of the sign-in `attempt`. An overtaken
    /// sign-in ends GoogleSignIn's session only then. A later Google sign-in replaced it
    /// otherwise, and ending it signed THAT sign-in's Google user out (its grant then could not be
    /// revoked at its account's deletion). Left alone for a sign-in that still owns it, a later
    /// email or Apple session kept the overtaken Google user, whose grant that session's account
    /// deletion revoked (review 2026-12-25 #4, A6). A sign-in that adopts a session ends it unless
    /// it owns it (`AuthService.ensureNotSuperseded`; review 2026-12-25 #6).
    static func ownsGoogleSession(_ attempt: UInt64?) -> Bool {
        guard let attempt else { return false }
        return googleSessionAttempt == attempt
    }

    // MARK: - Failure log

    private static let log = Logger(subsystem: "com.phan.caydex", category: "auth")

    /// Log a social sign-in failure the user saw (every outcome but a cancel), so it can be
    /// diagnosed from the log alone (SOC-06). Only the provider, an error domain / code or our
    /// own error code, and for `.provider` the reason Supabase gave — scrubbed of addresses and
    /// tokens and capped. NEVER the identity token, the nonce, the callback URL or its fragment
    /// (which carries `access_token`), or the user's email.
    static func logFailure(_ error: Error, provider: String) {
        if let social = error as? SocialSignInError {
            switch social {
            case .cancelled:
                return
            case .missingIdentityToken:
                log.error("social sign-in failed: provider=\(provider, privacy: .public) kind=missing_identity_token")
            case .malformedCallback:
                log.error("social sign-in failed: provider=\(provider, privacy: .public) kind=malformed_callback")
            case .notConfigured(let what):
                log.error("social sign-in failed: provider=\(provider, privacy: .public) kind=not_configured what=\(what, privacy: .public)")
            case .provider(let reason):
                let scrubbed = String(MonitoringConfig.redact(reason).prefix(200))
                log.error("social sign-in failed: provider=\(provider, privacy: .public) kind=provider_rejected reason=\(scrubbed, privacy: .public)")
            case .sdkFailure(let sdk, let domain, let code):
                log.error("social sign-in failed: provider=\(sdk, privacy: .public) kind=sdk domain=\(domain, privacy: .public) code=\(code, privacy: .public)")
            }
            return
        }
        if error is APIError {
            // Our backend refused (`/auth/oauth`, `/auth/session-exchange`); it logs the detail.
            let code = AppError.from(error).analyticsCode
            log.error("social sign-in failed: provider=\(provider, privacy: .public) kind=backend code=\(code, privacy: .public)")
            return
        }
        let ns = error as NSError
        log.error("social sign-in failed: provider=\(provider, privacy: .public) kind=other domain=\(ns.domain, privacy: .public) code=\(ns.code, privacy: .public)")
    }

    // MARK: - Nonce helpers

    /// Cryptographically random nonce. `SecRandomCopyBytes` rather than `Int.random` —
    /// this value is a replay defence, so it has to come from a CSPRNG.
    private static func randomNonceString(length: Int = 32) -> String {
        var bytes = [UInt8](repeating: 0, count: length)
        let status = SecRandomCopyBytes(kSecRandomDefault, length, &bytes)
        if status != errSecSuccess {
            // Fall back to UUIDs rather than a weak RNG. Still unpredictable enough to be a
            // usable nonce, and this branch should never be reached.
            return UUID().uuidString + UUID().uuidString
        }
        let charset = Array("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-._")
        return String(bytes.map { charset[Int($0) % charset.count] })
    }

    private static func sha256(_ input: String) -> String {
        SHA256.hash(data: Data(input.utf8))
            .map { String(format: "%02x", $0) }
            .joined()
    }
}

// MARK: - Native Google (GoogleSignIn SDK)

#if canImport(GoogleSignIn)
import GoogleSignIn

extension SocialSignInService {
    /// Present Google's native sign-in and return the resulting **ID token**.
    ///
    /// The result is `.identityToken`, the same case Sign in with Apple produces, so it lands
    /// on the existing `POST /auth/oauth` path in `AppState` — which already accepts
    /// `provider: "google"` and hands the token to Supabase's `sign_in_with_id_token`. No
    /// backend change, and the web flow's `/auth/session-exchange` round trip disappears.
    ///
    /// NONCE, exactly as for Apple (SOC-07, 2026-11-26): GoogleSignIn ≥ 7.1 takes a custom
    /// nonce, and puts what it is given into the ID token's `nonce` claim verbatim. So Google
    /// gets the SHA-256 HEX of a fresh raw nonce and the backend gets the RAW value, which GoTrue
    /// hashes and compares to the claim. Passing the raw value to Google would fail that
    /// comparison. Builds 1.0–1.03 sent none (the SDK then mints its own claim), so Supabase's
    /// project-wide **Skip nonce check** must stay ON until a minimum-version gate retires them
    /// (OWNER_TASKS); while it is ON, GoTrue ignores the nonce and nothing here can break.
    @MainActor
    fileprivate func signInWithGoogleNative(clientID: String) async throws -> SocialSignInResult {
        guard let presenter = Self.topViewController() else {
            throw SocialSignInError.notConfigured("no view controller to present from")
        }

        GIDSignIn.sharedInstance.configuration = GIDConfiguration(clientID: clientID)

        // One per attempt, never reused: generated here, its hash handed to Google, the raw
        // value returned with this result only.
        let rawNonce = Self.randomNonceString()

        let result: GIDSignInResult
        do {
            result = try await GIDSignIn.sharedInstance.signIn(
                withPresenting: presenter,
                hint: nil,
                additionalScopes: nil,
                nonce: Self.sha256(rawNonce)
            )
        } catch {
            // `.canceled` must surface as our own cancelled case, or the caller shows an
            // error toast for a user who simply tapped the X.
            if (error as NSError).code == GIDSignInError.canceled.rawValue {
                throw SocialSignInError.cancelled
            }
            let ns = error as NSError
            throw SocialSignInError.sdkFailure(provider: "google", domain: ns.domain, code: ns.code)
        }

        guard let idToken = result.user.idToken?.tokenString, !idToken.isEmpty else {
            throw SocialSignInError.missingIdentityToken
        }

        return .identityToken(
            provider: "google",
            token: idToken,
            nonce: rawNonce,
            displayName: result.user.profile?.name,
            authorizationCode: nil,
            appleUserID: nil
        )
    }

    /// Forget GoogleSignIn's own signed-in state (its Keychain entry) when a Caydex session ends
    /// (SOC-04). Local and synchronous; a no-op when nobody signed in with Google here. Our
    /// session never depended on it — `/auth/oauth` already turned the ID token into our own —
    /// but leaving it meant the SDK kept the ended account's Google tokens on the device.
    static func endGoogleSessionNative() {
        GIDSignIn.sharedInstance.signOut()
    }

    /// Revoke this device's Google grant to Caydex after the account was DELETED (SOC-04), the
    /// Google twin of the server-side Apple revoke. GIDSignIn reads the token to revoke (from
    /// `currentUser`, else its Keychain) SYNCHRONOUSLY inside this call and only then starts the
    /// request, so the sign-out that follows cannot pull it away. Best-effort: the outcome is
    /// logged; the deletion has already happened.
    static func disconnectGoogleGrantNative() {
        let log = Logger(subsystem: "com.phan.caydex", category: "auth")
        GIDSignIn.sharedInstance.disconnect { error in
            if let error {
                let ns = error as NSError
                log.warning("google disconnect after account deletion failed: domain=\(ns.domain, privacy: .public) code=\(ns.code, privacy: .public)")
            } else {
                log.info("google disconnect after account deletion: grant revoked (or none held)")
            }
        }
    }

    /// Topmost presented controller, so the sheet is not attached to something already
    /// covered (the sign-in screen is itself frequently presented modally).
    private static func topViewController() -> UIViewController? {
        let root = UIApplication.shared.connectedScenes
            .compactMap { ($0 as? UIWindowScene)?.keyWindow }
            .first?.rootViewController
        var top = root
        while let presented = top?.presentedViewController {
            top = presented
        }
        return top
    }
}
#endif

// MARK: - Presentation anchor

extension SocialSignInService: ASWebAuthenticationPresentationContextProviding {
    func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        UIApplication.shared.connectedScenes
            .compactMap { ($0 as? UIWindowScene)?.keyWindow }
            .first ?? ASPresentationAnchor()
    }
}
