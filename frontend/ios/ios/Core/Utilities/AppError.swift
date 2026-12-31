//
//  AppError.swift
//  ios
//
//  Unified Error Handling
//
//  Maps backend error codes and network errors to user-friendly messages.
//  Provides suggested actions for recovery.
//

import Foundation

// MARK: - App Error

/// Unified error type for the application.
/// Maps various error sources to user-actionable messages.
enum AppError: Error, Identifiable, Equatable, Sendable {
    // Network errors
    case noConnection
    case timeout
    case serverError(statusCode: Int)

    /// The caller went away — a tab switch, a view teardown, or a superseding request — so
    /// the task was cancelled before the response arrived. NOT a failure, and never shown.
    ///
    /// It needs its own case because `catch is CancellationError` does NOT catch it:
    /// `APIClient` wraps an unrecognised transport error into `APIError.networkError`, so
    /// cancellation arrives as a nested `URLError.cancelled` (-999). Without this it fell
    /// through `from(_:)`'s `default:` to `.unknown(message: urlError.localizedDescription)`,
    /// whose message is the bare word "cancelled" — so switching tabs mid-load could raise
    /// "Something Went Wrong / cancelled" with a Retry button, for nothing having gone wrong.
    case cancelled

    // Auth errors
    case unauthorized
    case tokenExpired
    case forbidden

    /// Not signed in, on something that needs an account. `feature` is the human phrase for what
    /// they were trying to do ("follow investors"), so the prompt reads as an invitation rather
    /// than an error. NOT a session failure — see `isAuthError`.
    case signInRequired(feature: String?)

    /// The session is definitively over (password changed elsewhere, or the account is gone).
    /// Carries the backend's copy so the user learns WHY rather than a generic "expired".
    case sessionEnded(message: String)

    /// Identity could not be verified right now (503 AUTH_UNAVAILABLE). Retryable, and
    /// explicitly not a reason to sign anybody out.
    case authUnavailable(message: String)

    /// The account exists and the password was right — the email address was never confirmed
    /// (403 EMAIL_NOT_CONFIRMED).
    ///
    /// Its own case because none of the existing ones fit. `.forbidden` discards the message
    /// and says "You don't have permission", which misdescribes it; `.validationFailed` titles
    /// it "Invalid Input" and points at a form field that isn't wrong; and the generic
    /// `.apiError` it used to fall into offers a retry button, when re-submitting the same
    /// credentials will fail identically until the user opens the email.
    ///
    /// NOT an auth error (`isAuthError` stays false): there is no session to refresh or clear,
    /// and treating it as one would sign out a user who never got signed in.
    case emailNotConfirmed(message: String)

    /// The emailed code WORKED — the address is confirmed and the code is spent — but signing
    /// the user in afterwards failed (AUTH_CONFIRMED_SIGN_IN_FAILED: 503 for an outage, 400 when
    /// the typed password could not be set). Only `/auth/confirm-email` sends it.
    ///
    /// Its own case because the client must do something none of the others say: STOP asking
    /// for the code and sign in. `.authUnavailable` is retryable, and a retry sends a dead code
    /// (AUTH_CODE_INVALID, then a "new code" that never comes, because the address is already
    /// confirmed — IOS-CONF-1). `.sessionEnded` / `.unauthorized` are `isAuthError`, which can
    /// clear a Keychain; there is no session here to clear. `.validationFailed` would title a
    /// success "Invalid Input". So: the server's sentence, `.signIn`, not retryable, not an
    /// auth error.
    case emailConfirmedSignInFailed(message: String)

    // Business errors
    case insufficientCredits(required: Int, available: Int)
    /// The caller's PLAN doesn't allow this action (WHALE_FOLLOW_LOCKED, HTTP 403).
    /// Deliberately not folded into `.insufficientCredits`: that case says "top up" and
    /// routes to Buy Credits, and no amount of credits unlocks a follow slot or a gated
    /// section. Same `.upgrade` action, different destination and different sentence.
    case planUpgradeRequired(message: String)
    case notFound(resource: String)
    case validationFailed(message: String)
    case rateLimited(retryAfter: Int)

    /// The App Store transaction belongs to a DIFFERENT Caydex account (409
    /// `PURCHASE_ALREADY_LINKED`). TERMINAL: ownership of a transaction never moves, so no
    /// amount of retrying can clear it.
    ///
    /// Its own case rather than `.forbidden` because "You don't have permission to perform this
    /// action" is materially wrong here — the user is not lacking a permission, their purchase
    /// is attached to another account and they need to sign in with it. And not `.apiError`,
    /// whose `suggestedAction` is `.retry`: this arrived as a retryable 503 SYSTEM_BUSY, which
    /// told the user to "reopen the app shortly" AND kept `StoreKitService` from calling
    /// `Transaction.finish()`, so Apple redelivered the same transaction on every launch
    /// forever, against a condition that can never resolve.
    case purchaseAlreadyLinked(message: String)

    /// The transaction's `appAccountToken` names a DIFFERENT Caydex account, and the server
    /// recorded nothing — nobody has been credited for it.
    ///
    /// Deliberately separate from `.purchaseAlreadyLinked`, because the two demand opposite
    /// handling and getting it wrong destroys a purchase. `.purchaseAlreadyLinked` means the
    /// transaction IS recorded, against someone else — terminal, so `StoreKitService` finishes
    /// it and Apple stops redelivering. This case means the grant was refused BEFORE anything
    /// was written, so finishing it would delete a purchase the user paid for with no
    /// redelivery left to repair it. The transaction must stay unfinished until the buying
    /// account signs in, at which point the same redelivery grants it.
    case purchaseAccountMismatch(message: String)

    /// Apple refunded or cancelled this purchase, so no credits were granted.
    ///
    /// The THIRD distinct answer to "this purchase isn't grantable", and it must stay distinct:
    /// `.purchaseAlreadyLinked` means somebody else was credited, `.purchaseAccountMismatch`
    /// means nobody was and the transaction must be KEPT, and this one means it can never be
    /// grantable by anyone. Terminal AND finishable — the backend used to answer a revoked
    /// purchase with `INVALID_INPUT`, which maps to `.validationFailed`, which
    /// `StoreKitService.handle` does not finish, so Apple redelivered it on every launch
    /// forever with a user-visible error.
    case purchaseRevoked(message: String)

    /// Apple's OWN signature check on the transaction failed, so it was never sent to us.
    ///
    /// The FOURTH answer to "this purchase isn't grantable", and the only one that never
    /// reaches the backend — the other three are decisions the server made. It exists because
    /// `.unknown` was what a caller actually saw: `StoreKitService.handle` reported an
    /// unverified transaction by returning `nil` without throwing, so every sweep produced
    /// `SweepResult{seen > 0, applied: 0, lastError: nil}` and fell back to
    /// "The purchase couldn't be applied. Please try again." Retrying cannot help — the blob
    /// is unverifiable and will fail identically forever — and because `record(_:op:)` was
    /// never reached, no analytics event was emitted either.
    ///
    /// Terminal but NOT finishable: an unverified transaction must never be `finish()`ed
    /// (Apple's guidance, and the file header's rule 2), so it stays in
    /// `Transaction.unfinished` and the sweeps re-report it. That is intentional — the
    /// alternative is discarding something we cannot prove is not a real purchase.
    case purchaseUnverified(message: String)

    /// The transaction's `appAccountToken` names a Caydex account that has since been DELETED
    /// (409 `PURCHASE_OWNER_DELETED`). Nobody can be credited for it here: the buyer's account
    /// is gone, and granting it to whoever is signed in now would hand one person's purchase to
    /// another.
    ///
    /// Its own case because the copy must say what the user CAN do — ask Apple or support for a
    /// refund, and for a subscription, cancel it so it stops charging — and neither neighbour
    /// says that: `.purchaseAccountMismatch` says "sign in with the account that bought it"
    /// (that account no longer exists), `.apiError` offers `.retry` (the next attempt fails
    /// identically). The copy is the SERVER's `user_message`, because it differs by product: a
    /// credit pack has no renewal to cancel. `mapAPIError` falls back to a product-neutral line
    /// of the app's only when the server's is blank.
    ///
    /// TERMINAL AND FINISHABLE (owner decision 2026-12-21, "Finish it"): `StoreKitService.handle`
    /// finishes it, so Apple stops redelivering a purchase that no account can ever claim.
    case purchaseOwnerDeleted(message: String)

    /// A TestFlight / App Review (Sandbox) credit pack the server refused because that pack was
    /// already granted to this account this month (409 `SANDBOX_PURCHASE_LIMIT`). Sandbox
    /// purchases are never charged, so nobody paid for it and nothing is owed.
    ///
    /// Its own case rather than `.apiError`, whose `.retry` would resend a purchase refused the
    /// same way until the month turns. Carries the server's `user_message`; `mapAPIError` falls
    /// back to the app's own sentence only when that is blank. TERMINAL AND FINISHABLE outside
    /// Production: `StoreKitService.handle` finishes it only while `transaction.environment !=
    /// .production`, or the refused test purchase would come back with this error on every
    /// launch; a Production transaction answered with it stays unfinished and is logged at error
    /// level.
    case sandboxPurchaseLimit(message: String)

    /// No installed app can handle a URL we tried to open — `mailto:` with no mail client,
    /// an App Store link on a device without the App Store, and so on.
    ///
    /// Its own case rather than `.unknown`: this is a KNOWN failure mode with a specific,
    /// actionable message, and root invariant #3 is that a known failure must never land on
    /// generic copy. `.unknown` would say "An unexpected error occurred. Please try again."
    /// and offer `.retry` — but retrying is guaranteed to fail again, because nothing on the
    /// device can service the URL. `.contactSupport` is equally wrong when the link that
    /// failed *is* the contact-support link.
    ///
    /// This existed because every `UIApplication.shared.open` in the app discarded its
    /// result. `Profile → Help & Support` therefore did nothing at all on the Simulator,
    /// which ships no Mail app — no UI, no log, for the entire life of the file.
    case noAppToOpenURL(what: String)

    /// A dataset the backend is not licensed to fetch (`FMP_NOT_ENTITLED`, HTTP 409).
    ///
    /// PERMANENT, not transient: the app hides unlicensed features rather than calling
    /// them, so in normal operation this never reaches a user. It exists so that an
    /// accidental blocked call is legible instead of arriving as `.apiError` — which is
    /// unconditionally `.retry`, and retrying a contractual refusal can never succeed.
    case featureUnavailable(message: String)

    /// The ticker is CONFIRMED delisted, so the thing asked for cannot exist for it: a new AI
    /// report (both report doors) or a new price alert (`TICKER_DELISTED`, HTTP 409; owner
    /// decision 2026-11-13, delisting Phase 2).
    ///
    /// Carries the backend's `user_message` verbatim — it names the ticker, the exchange, the
    /// date and, on the report doors, that nothing was charged — so iOS never words it.
    /// PERMANENT: `.goBack`, never `.retry` (a second tap meets the same refusal). Not
    /// `.notFound` either: the ticker exists, and the reports a user already has stay free to
    /// open. Not an auth error, and never a reason to refresh a token.
    case tickerDelisted(message: String)

    /// The chat turn needs a NEWER AI data permission than this device sent in
    /// `X-AI-Consent-Version` (`AI_CONSENT_REQUIRED`, HTTP 403): a chat about a portfolio needs
    /// consent text 4. Refused BEFORE any charge.
    ///
    /// NOT an auth error — the credential is fine, so `isAuthError` stays false and nothing
    /// touches the session. The cure is on this device: `ChatViewModel` brings the consent sheet
    /// back when this build's consent is not held, and the user sends again once it is allowed.
    /// Carries the backend's `user_message` (it also tells a build too old to show the newer
    /// sheet to update). Never `.retry`: an identical request is refused identically.
    case aiConsentRequired(message: String)

    /// Chatting with Cay AI about a portfolio is switched off on the server
    /// (`PORTFOLIO_CHAT_UNAVAILABLE`, HTTP 403; owner 2026-12-10: off until counsel approves).
    /// Refused BEFORE any charge. Carries the backend's `user_message`; PERMANENT for this
    /// request, so `.goBack`, never `.retry`. Not an auth error.
    case portfolioChatUnavailable(message: String)

    /// The account's Saturday-summary record could not be WRITTEN
    /// (`PORTFOLIO_DIGEST_SCHEDULE_UNAVAILABLE`, HTTP 503, `PUT /portfolios/digest/schedule`).
    /// Its own case, not `SETTINGS_UNAVAILABLE`'s `.apiError`: that copy says the settings could
    /// not be LOADED, and this one is read after "Couldn't turn off the weekly summary."
    /// Transient: `PortfolioDigestScheduleSync` keeps a failed OFF and resends it on every
    /// session heal, and re-sends ON on the next one — so the user is told it will be retried and
    /// is offered no button that would resend it. Carries the backend's `user_message`. Not an
    /// auth error: the session is fine.
    case portfolioDigestScheduleUnavailable(message: String)

    // API errors (from backend)
    case apiError(code: String, message: String)

    /// The server no longer serves this app version (APP_UPDATE_REQUIRED). `AppUpdateGate` covers
    /// the app on the same response; this keeps what is underneath from offering a retry.
    case appUpdateRequired(message: String)

    // Generic
    case unknown(message: String)

    var id: String {
        switch self {
        case .noConnection: return "no_connection"
        case .timeout: return "timeout"
        case .serverError(let code): return "server_\(code)"
        case .cancelled: return "cancelled"
        case .unauthorized: return "unauthorized"
        case .tokenExpired: return "token_expired"
        case .forbidden: return "forbidden"
        case .signInRequired(let f): return "sign_in_required_\(f ?? "generic")"
        case .sessionEnded: return "session_ended"
        case .authUnavailable: return "auth_unavailable"
        case .emailNotConfirmed: return "email_not_confirmed"
        case .emailConfirmedSignInFailed: return "email_confirmed_sign_in_failed"
        case .insufficientCredits: return "insufficient_credits"
        case .planUpgradeRequired: return "plan_upgrade_required"
        case .notFound(let r): return "not_found_\(r)"
        case .validationFailed: return "validation"
        case .rateLimited: return "rate_limited"
        case .purchaseAlreadyLinked: return "purchase_already_linked"
        case .purchaseAccountMismatch: return "purchase_account_mismatch"
        case .purchaseRevoked: return "purchase_revoked"
        case .purchaseUnverified: return "purchase_unverified"
        case .purchaseOwnerDeleted: return "purchase_owner_deleted"
        case .sandboxPurchaseLimit: return "sandbox_purchase_limit"
        case .noAppToOpenURL: return "no_app_to_open_url"
        case .featureUnavailable: return "feature_unavailable"
        case .tickerDelisted: return "ticker_delisted"
        case .aiConsentRequired: return "ai_consent_required"
        case .portfolioChatUnavailable: return "portfolio_chat_unavailable"
        case .portfolioDigestScheduleUnavailable: return "portfolio_digest_schedule_unavailable"
        case .appUpdateRequired: return "app_update_required"
        case .apiError(let code, _): return "api_\(code)"
        case .unknown: return "unknown"
        }
    }

    // MARK: - User-Friendly Messages

    var title: String {
        switch self {
        case .noConnection:
            return "No Connection"
        case .timeout:
            return "Request Timeout"
        case .serverError:
            return "Server Error"
        case .unauthorized, .tokenExpired:
            return "Session Expired"
        case .forbidden:
            return "Access Denied"
        case .signInRequired:
            return "Sign In Required"
        case .sessionEnded:
            return "Signed Out"
        case .authUnavailable:
            return "Couldn't Verify Account"
        case .emailNotConfirmed:
            return "Confirm Your Email"
        case .emailConfirmedSignInFailed:
            return "Email Confirmed"
        case .insufficientCredits:
            return "Insufficient Credits"
        case .planUpgradeRequired:
            return "Upgrade Required"
        case .notFound:
            return "Not Found"
        case .validationFailed:
            return "Invalid Input"
        case .rateLimited:
            return "Too Many Requests"
        case .purchaseAlreadyLinked:
            return "Purchase Linked Elsewhere"
        case .purchaseAccountMismatch:
            return "Different Account"
        case .purchaseRevoked:
            return "Purchase Refunded"
        case .purchaseUnverified:
            return "Couldn’t Verify Purchase"
        case .purchaseOwnerDeleted:
            return "Can't add this purchase"
        case .sandboxPurchaseLimit:
            return "Test Purchase Limit"
        case .noAppToOpenURL:
            return "Can’t Open That Here"
        case .featureUnavailable:
            return "Not Available"
        case .tickerDelisted:
            return "No Longer Listed"
        case .aiConsentRequired:
            return "Permission Needed"
        case .portfolioChatUnavailable:
            return "Not Available"
        case .portfolioDigestScheduleUnavailable:
            return "Couldn't Save Setting"
        case .appUpdateRequired:
            return "Update Caydex"
        case .apiError:
            return "Error"
        case .unknown:
            return "Something Went Wrong"
        // Never rendered — `isCancellation` is filtered out before any sink displays it.
        case .cancelled:
            return ""
        }
    }

    var message: String {
        switch self {
        case .noConnection:
            return "Please check your internet connection and try again."
        case .timeout:
            return "The request took too long. Please try again."
        case .serverError:
            return "We're experiencing technical difficulties. Please try again later."
        case .unauthorized, .tokenExpired:
            return "Your session has expired. Please sign in again."
        case .forbidden:
            return "You don't have permission to perform this action."
        case .signInRequired(let feature):
            // Feature-specific copy when the call site supplied it; the generic line otherwise.
            if let feature, !feature.isEmpty {
                return "Sign in to \(feature)."
            }
            return "Sign in to use this feature."
        case .sessionEnded(let message):
            return message.isEmpty ? "Your session has ended. Please sign in again." : message
        case .authUnavailable(let message):
            return message.isEmpty
                ? "We couldn't verify your account just now. Please try again in a moment."
                : message
        case .emailNotConfirmed(let message):
            // No "link": the confirmation email carries a code, and the sign-in screen routes
            // this error to the code screen before any copy is shown.
            return message.isEmpty
                ? "Your email isn't confirmed yet. Enter the code from the confirmation email we sent you."
                : message
        case .emailConfirmedSignInFailed(let message):
            return message.isEmpty
                ? "Your email is confirmed, but we couldn't sign you in just now. Please sign in."
                : message
        case .insufficientCredits(let required, let available):
            // required <= 0 → the amount/balance wasn't plumbed (the backend
            // INSUFFICIENT_CREDITS path carries no required/available on businessError):
            // show the general sentence instead of a nonsensical "needs 0 credits". Both say what
            // the button under them does (`actionTitle`): it adds credits, it does not change a plan.
            if required <= 0 {
                return "You don't have enough credits. Add credits or wait for the monthly reset."
            }
            let price: String = required == 1 ? "1 credit" : "\(required) credits"
            return "This needs \(price), and you have \(available). Add credits to continue."
        case .planUpgradeRequired(let message):
            // The backend's own copy verbatim — it knows WHICH limit was hit and stays
            // number-free so the plan table is the only place the numbers live.
            return message.isEmpty
                ? "Your plan doesn't include this. Upgrade to unlock it."
                : message
        case .notFound(let resource):
            return "The requested \(resource) could not be found."
        case .validationFailed(let msg):
            return msg
        case .purchaseAlreadyLinked(let message):
            return message
        case .purchaseAccountMismatch(let message):
            return message
        case .purchaseRevoked(let message):
            return message
        case .purchaseUnverified(let message):
            return message
        case .purchaseOwnerDeleted(let message):
            return message
        case .sandboxPurchaseLimit(let message):
            return message
        case .noAppToOpenURL(let what):
            return "This device has no app set up to open \(what)."
        case .featureUnavailable(let message):
            return message
        // The backend's sentence. The fallback is reached only by a body with an empty
        // `user_message`, and it claims nothing the server did not say (no ticker, no date,
        // no "you haven't been charged").
        case .tickerDelisted(let message):
            return message.isEmpty ? "This stock is no longer listed." : message
        // The backend's sentence for both. The fallbacks are reached only by a body with an
        // empty `user_message`, and say nothing the server did not.
        case .aiConsentRequired(let message):
            return message.isEmpty
                ? "Cay AI needs your updated AI data permission before it can answer this. If you don't see it, update the app first."
                : message
        case .portfolioChatUnavailable(let message):
            return message.isEmpty
                ? "Chatting with Cay AI about a portfolio isn't available right now. You can still ask Cay AI general questions in a new chat."
                : message
        // The fallback (an empty `user_message`) matches the backend's copy: the sync service
        // does resend it, so the promise holds either way.
        case .portfolioDigestScheduleUnavailable(let message):
            return message.isEmpty
                ? "We couldn't save your weekly summary setting just now. Caydex will try again automatically."
                : message
        case .rateLimited(let seconds):
            // Human units (IOS-AUTH-04): the credential routes refuse for 15 minutes to an
            // hour, and "Please wait 3600 seconds" is not something a person can act on.
            return "Please wait \(Self.waitPhrase(seconds: seconds)) before trying again."
        case .appUpdateRequired(let message):
            return message
        case .apiError(_, let msg):
            return msg
        case .unknown(let msg):
            return msg.isEmpty ? "An unexpected error occurred. Please try again." : msg
        case .cancelled:
            return ""
        }
    }

    /// A `Retry-After` in words: "a moment", "a minute", "about 15 minutes", "about an hour",
    /// "about 3 hours". Rounded to the nearest unit and never more precise than the server's
    /// sliding window deserves. Garbage (0 or negative) reads as "a moment" rather than a
    /// number the user cannot act on.
    static func waitPhrase(seconds: Int) -> String {
        if seconds <= 0 { return "a moment" }
        if seconds <= 90 { return "a minute" }
        let minutes = Int((Double(seconds) / 60).rounded())
        if minutes < 45 { return "about \(minutes) minutes" }
        if minutes < 90 { return "about an hour" }
        let hours = Int((Double(seconds) / 3600).rounded())
        return "about \(hours) hours"
    }

    // MARK: - Suggested Actions

    var suggestedAction: ErrorAction {
        switch self {
        case .noConnection:
            return .waitForConnection
        case .timeout, .serverError:
            return .retry
        case .unauthorized, .tokenExpired:
            return .signIn
        case .forbidden:
            return .goBack
        case .signInRequired, .sessionEnded:
            return .signIn
        case .authUnavailable:
            return .retry
        // `.retry` — the user acts OUTSIDE the app (opens the email), then comes back and
        // tries again. Not `.fixInput`: nothing on the form is wrong.
        case .emailNotConfirmed:
            return .retry
        // `.signIn`, NOT `.retry`: the code is spent, so the only way forward is an ordinary
        // sign-in (or Forgot password when the password itself was refused).
        case .emailConfirmedSignInFailed:
            return .signIn
        case .insufficientCredits, .planUpgradeRequired:
            return .upgrade
        case .notFound:
            return .goBack
        case .validationFailed:
            return .fixInput
        case .rateLimited:
            return .waitAndRetry
        // NOT .retry — the condition can never clear, and a retry button is what kept the
        // StoreKit transaction alive across every launch.
        case .purchaseAlreadyLinked:
            return .contactSupport
        // `.signIn`, NOT `.contactSupport`: the purchase is intact and un-granted, and signing
        // in as the account that bought it is precisely the action that claims it.
        case .purchaseAccountMismatch:
            return .signIn
        // Terminal: a refund can never become grantable, so `.retry` would be a lie and is
        // exactly what left the transaction redelivering.
        case .purchaseRevoked:
            return .contactSupport
        // Also NOT .retry, for the same reason and a different cause: the signature check is
        // deterministic, so the next attempt fails identically. If money did change hands,
        // support is the only route to it.
        case .purchaseUnverified:
            return .contactSupport
        // NOT .retry (the owning account is gone for good, so every attempt fails the same) and
        // NOT .signIn (there is no account left to sign in to): a refund is Apple's or support's.
        case .purchaseOwnerDeleted:
            return .contactSupport
        // NOT .retry: the same pack is refused again until the month turns. Not .contactSupport
        // either: a Sandbox purchase is never charged, so there is nothing to put right.
        case .sandboxPurchaseLimit:
            return .goBack
        // NOT .retry: nothing on the device can service the URL, so a retry is guaranteed to
        // fail. NOT .contactSupport either — the link that failed may BE contact support.
        case .noAppToOpenURL:
            return .goBack
        // NOT .retry: a licence refusal is permanent, so an identical request can never
        // succeed. Same reasoning as .noAppToOpenURL directly above.
        case .featureUnavailable:
            return .goBack
        // NOT .retry: a delisting does not clear on a second tap, and the refusal came before
        // any charge, so there is nothing to retry. Back to the screen the user came from.
        case .tickerDelisted:
            return .goBack
        // NOT .retry: the server refuses an identical request identically. The cure is the
        // consent sheet, which the chat presents itself (`.fixInput` offers no button that
        // could resend; the toast keeps only its ✕).
        case .aiConsentRequired:
            return .fixInput
        // NOT .retry: the feature is switched off, so a second tap meets the same refusal.
        case .portfolioChatUnavailable:
            return .goBack
        // `.waitAndRetry`, NOT `.retry`: the app resends the record by itself
        // (`PortfolioDigestScheduleSync`), so there is nothing for the user to try again — the
        // honest affordance is to wait, as for a rate limit.
        case .portfolioDigestScheduleUnavailable:
            return .waitAndRetry
        // NOT .retry: only installing the update clears it.
        case .appUpdateRequired:
            return .goBack
        case .apiError, .unknown:
            return .retry
        // Never rendered — nothing surfaces a cancellation, so no action is ever offered.
        case .cancelled:
            return .goBack
        }
    }

    /// The words on the button under this error. `.upgrade` opens the credit packs, whose own title
    /// is "Add Credits", so someone out of credits reads that and not "Upgrade".
    var actionTitle: String {
        if case .insufficientCredits = self { return "Add Credits" }
        return suggestedAction.buttonTitle
    }

    /// Nobody is waiting for this result any more, so it must never reach a toast, a banner or
    /// an error state. The two shared sinks — `BaseViewModel.setError` and
    /// `AppState.handleError` — drop it, which covers every call site at once.
    var isCancellation: Bool {
        if case .cancelled = self { return true }
        return false
    }

    var isRetryable: Bool {
        switch self {
        case .timeout, .serverError, .rateLimited, .authUnavailable:
            return true
        // Transient (a 503 write failure); `PortfolioDigestScheduleSync` resends it itself.
        case .portfolioDigestScheduleUnavailable:
            return true
        default:
            return false
        }
    }

    /// True for the routine "we're just offline or signed out" failures that best-effort background
    /// sync (progress/bookmark `hydrate()`) is expected to swallow quietly. Everything else — a decode
    /// / contract drift (surfaces as `.unknown`), a 5xx, an unexpected code — should be LOGGED rather
    /// than silently hiding just-synced content, per the no-silent-swallow rule.
    var isExpectedOffline: Bool {
        switch self {
        // Auth failures used to be in this list, and that was the bug: all ten Learn-store
        // catch blocks are gated on `if !appError.isExpectedOffline`, so a 401/403 on any Learn
        // read or write produced NO output in ANY build configuration. An auth failure is not a
        // routine offline blip — it is exactly the thing worth knowing about — so only genuine
        // connectivity failures qualify now.
        case .noConnection, .timeout:
            return true
        // Nobody asked for this result any more. Logging it would fire on every tab switch.
        case .cancelled:
            return true
        default:
            return false
        }
    }

    /// A genuine authentication failure (the token/session is invalid), as opposed
    /// to a transient network/server error. Used at launch to decide whether to
    /// clear the stored token — a transient offline error must NOT sign the user out.
    var isAuthError: Bool {
        switch self {
        case .unauthorized, .tokenExpired, .sessionEnded:
            return true

        // `.forbidden` was here, and it was dangerous. This property has exactly two callers,
        // both in `restoreAuthState`, and one of them clears BOTH Keychain tokens and discards
        // the device's Learn data. While a missing credential produced 403, that meant an
        // ordinary permission wall at launch could destroy a perfectly valid session. 403 now
        // means only "authenticated but not allowed" (AUTH_FORBIDDEN, EMAIL_NOT_CONFIRMED),
        // which re-authenticating cannot fix, so it must not touch the session.
        //
        // `.emailNotConfirmed` (the typed case EMAIL_NOT_CONFIRMED now maps to) falls to the
        // `default` below for that same reason, and one more: there is no session yet to
        // destroy — the user never got signed in.
        //
        // `.signInRequired` is excluded for the mirror-image reason: no credential was sent, so
        // there is nothing wrong with any credential we hold. It is the SELF-HEAL signal — if a
        // Keychain token exists while we are getting this, the client is running tokenless and
        // should restore, not sign out.
        //
        // `.authUnavailable` is excluded because it is transient by definition.
        default:
            return false
        }
    }

    // MARK: - Factory

    /// Create AppError from any Error
    static func from(_ error: Error) -> AppError {
        // Already an AppError
        if let appError = error as? AppError {
            return appError
        }

        // A structured-concurrency cancellation (`Task.sleep` in a cancelled poll loop) is
        // the same non-event as the URLError form below; without this it read as
        // `.unknown("The operation couldn't be completed. (Swift.CancellationError …)")`.
        if error is CancellationError {
            return .cancelled
        }

        // URLSession errors
        if let urlError = error as? URLError {
            switch urlError.code {
            case .notConnectedToInternet, .networkConnectionLost,
                 .dataNotAllowed, .internationalRoamingOff:
                return .noConnection
            case .timedOut:
                return .timeout
            case .cannotConnectToHost, .cannotFindHost:
                return .serverError(statusCode: 0)
            case .cancelled:
                return .cancelled
            default:
                return .unknown(message: urlError.localizedDescription)
            }
        }

        // API response errors
        if let apiError = error as? APIError {
            return mapAPIError(apiError)
        }

        // StoreKit-layer failures, which never reach the backend at all. Same shape as the
        // `APIError` mapping above: the service throws the low-level typed error, the
        // user-facing case is decided here.
        if let storeKitError = error as? StoreKitError {
            switch storeKitError {
            case .unverified:
                return .purchaseUnverified(
                    message: "Apple couldn’t verify this purchase, so nothing was added to "
                        + "your account. If you were charged, please contact support."
                )
            }
        }

        return .unknown(message: error.localizedDescription)
    }

    private static func mapAPIError(_ error: APIError) -> AppError {
        switch error {
        case .unauthorized:
            return .unauthorized
        case .forbidden:
            return .forbidden

        // Client-side pre-flight: a `.signInRequired` endpoint called with no token. The request
        // was never made, so there is no backend copy to surface — the call site supplies the
        // feature phrase via `AppState.requestSignIn(for:)`.
        case .authRequired:
            return .signInRequired(feature: nil)

        // The six structured auth codes. Each maps to a case whose `isAuthError` /
        // `suggestedAction` semantics match what the client must actually DO — that mapping is
        // the whole point of having distinct codes rather than one AUTH_FAILED.
        case .authError(let code, let message):
            switch code {
            case "AUTH_REQUIRED":
                return .signInRequired(feature: nil)
            case "AUTH_TOKEN_INVALID":
                // Reaching here means the interceptor got a VERDICT, or was told not to ask: the
                // refresh was answered with a rejection (`handleUnrecoverableAuthFailure` already
                // ended the session), the post-refresh retry was refused too, or the caller passed
                // `allowAuthRetry: false` and owns the decision (`AppState.performRestore`). A
                // refresh that merely could not COMPLETE never gets here —
                // `APIClient.transientRefreshError()` surfaces it as AUTH_UNAVAILABLE, because this
                // case is `isAuthError` and `AppState.handleError` signs out on it.
                // It is also what the REFRESH ENDPOINT itself answers (`.refreshToken` is an auth
                // endpoint, so no interceptor runs) — the refresher in iosApp.swift turns exactly
                // this `isAuthError` into `.credentialRejected`, so this case must stay in
                // `isAuthError` — and what a 401 surfaces as before the refresher is wired.
                return .tokenExpired
            case "AUTH_SESSION_EXPIRED", "AUTH_ACCOUNT_NOT_FOUND":
                return .sessionEnded(message: message)
            case "AUTH_UNAVAILABLE":
                return .authUnavailable(message: message)
            case "AUTH_CREDENTIALS_INVALID":
                // What they TYPED was wrong — the session, if any, is untouched. `.validationFailed`
                // carries the server's own wording, is excluded from `isAuthError` (so nothing
                // clears the Keychain) and suggests fixing the field rather than signing in.
                //
                // Before this code existed the backend sent a bare-string 401, which decodes to
                // `.unauthorized` → "Your session has expired. Please sign in again." So a user
                // mistyping their current password was told their session had ended, and because
                // `.unauthorized` triggers a refresh while `.changePassword` is not an auth
                // endpoint, the client refreshed and REPLAYED the request — spending two of the
                // five per-user attempts on one typo.
                return .validationFailed(message: message)
            case "AVATAR_TOO_LARGE", "AVATAR_INVALID_IMAGE":
                // The photo they chose is the problem, and the server's message names it.
                // `.validationFailed` keeps the backend wording, stays out of `isAuthError`
                // (nothing touches the Keychain), and points at the input rather than offering
                // a retry that would fail identically on the same bytes.
                return .validationFailed(message: message)
            // AVATAR_UPLOAD_FAILED is deliberately NOT mapped here. It is ours and transient
            // (Storage or the profile write was unavailable), and the SAME photo will work on
            // the next attempt — which is exactly `.apiError`'s behaviour: it surfaces the
            // backend `user_message` verbatim and offers `.retry`. A typed case would only
            // duplicate that. The two above are mapped because they need `.fixInput` instead:
            // retrying identical bytes fails identically.
            case "AUTH_PASSWORD_REJECTED":
                // The NEW password the user chose was refused by the identity provider —
                // too weak for the project's rules, or found in a breach corpus once leaked-
                // password protection is enabled. Same treatment as AUTH_CREDENTIALS_INVALID:
                // `.validationFailed` carries the server's own wording, is excluded from
                // `isAuthError` (so nothing clears the Keychain), and points at the field.
                //
                // ⚠️ It must NOT become `.unauthorized` or any session case. The credential
                // situation is fine — the user is either mid-registration or already signed in
                // — and treating this as a session failure would sign out someone whose only
                // mistake was picking a bad password. It must also never suggest "retry": the
                // identical password is refused forever.
                return .validationFailed(message: message)
            case "AUTH_PASSWORD_NOT_SET", "AUTH_PASSWORD_ALREADY_SET":
                // ACCOUNT STATE, not a credential failure: the caller is signed in and their
                // session is untouched. `.validationFailed` carries the server's own wording,
                // is excluded from `isAuthError` (so nothing clears the Keychain), and points
                // at the form rather than at sign-in.
                //
                // ⚠️ Must NOT fall through to the `default:` arm below. That returns
                // `.authUnavailable`, which is `isRetryable` — so the UI would offer "Try
                // Again" for a request that is refused identically forever until the account
                // state itself changes, and frame our correct answer as our outage.
                //
                // AUTH_PASSWORD_NOT_SET: an Apple/Google account has no password, so
                // change-password can never succeed for it — the user needs the Set a Password
                // flow instead. AUTH_PASSWORD_ALREADY_SET is the mirror image on
                // `/auth/set-password`.
                return .validationFailed(message: message)
            case "AUTH_PROVIDER_FAILED":
                // Apple/Google identity verification failed. Retryable and non-destructive; the
                // copy must never mention a password, because that flow has none — the old
                // `.unauthorized` fallback sent these users to reset a password they may not have.
                return .authUnavailable(message: message)
            default:
                // An AUTH_* code this build doesn't know. Fail NON-destructively.
                //
                // This used to return `.sessionEnded`, which is a member of `isAuthError`, which
                // is what clears the Keychain in `performRestore`. So shipping a seventh auth
                // code — AUTH_RATE_LIMITED, AUTH_MFA_REQUIRED, anything — would have signed out
                // every user still on the previous build, permanently, the moment the backend
                // first emitted it. Exactly three codes are allowed to destroy a credential
                // (`.claude/rules/auth.md` §3); this arm silently widened that to "and anything
                // new". `.authUnavailable` keeps the credential and keeps retrying, which
                // degrades gracefully and self-corrects when the user updates.
                return .authUnavailable(message: message)
            }
        case .notFound:
            return .notFound(resource: "item")
        case .serverError(let code):
            return .serverError(statusCode: code)
        case .rateLimited(let retryAfter):
            return .rateLimited(retryAfter: retryAfter)
        case .businessError(let code, let message):
            // Map backend error codes. The backend emits the flat code INSUFFICIENT_CREDITS
            // (HTTP 402). required/available aren't carried on businessError, so this uses the
            // general sentence of .insufficientCredits (required==0 → no "needs 0 credits"
            // copy) while still giving the "Insufficient Credits" title + "Add Credits"
            // button instead of a generic .apiError.
            if code == "INSUFFICIENT_CREDITS" {
                return .insufficientCredits(required: 0, available: 0)
            }
            // AVATAR_UPLOAD_FAILED deliberately has NO branch here: `.apiError` surfaces the
            // backend's photo-specific `user_message` ("We couldn't save your photo right
            // now…") and offers `.retry` — the same photo works on the next attempt. A
            // `.serverError(503)` mapping existed briefly on the false premise that
            // `.apiError` "offers no action"; it replaced that copy with the generic
            // "technical difficulties" alert. The `.authError` arm above documents the
            // same decision.
            // This app version is below the server's minimum.
            if code == "APP_UPDATE_REQUIRED" {
                return .appUpdateRequired(message: message)
            }
            // A PLAN gate (403), not a balance one. Kept distinct from the credits branch
            // above because the two send the user to different places: credits → Buy
            // Credits, this → the plan sheet. Buying credits never unlocks a follow slot.
            if code == "WHALE_FOLLOW_LOCKED" {
                return .planUpgradeRequired(message: message)
            }
            // The whale profile build failed upstream (FMP outage / Supabase blip), HTTP
            // 503. Retryable, and the roster row the user tapped is still legitimate, so
            // it carries the backend's own user_message through `.apiError` (whose
            // suggestedAction is .retry). Previously this arrived as a bare
            // `{"detail": "..."}` string that `APIErrorResponse` could not decode at all,
            // so the screen showed a generic failure with no retry affordance.
            if code == "WHALE_PROFILE_UNAVAILABLE" {
                return .apiError(code: code, message: message)
            }
            // TERMINAL — the whale row is gone (unregistered / merged by a registry
            // sync). Retrying cannot succeed, so `.notFound` rather than `.apiError`.
            if code == "WHALE_NOT_FOUND" {
                return .notFound(resource: "investor")
            }
            // Capacity / back-pressure codes (HTTP 409). SYSTEM_BUSY = the whole
            // service is at capacity; TOO_MANY_CONCURRENT_REPORTS = this user's
            // own cap. Both carry a specific backend user_message and want a
            // retry — surface that message verbatim via .apiError (whose
            // suggestedAction is .retry) rather than a generic fallback.
            if code == "SYSTEM_BUSY" || code == "TOO_MANY_CONCURRENT_REPORTS" {
                return .apiError(code: code, message: message)
            }
            // The App Store transaction belongs to a DIFFERENT Caydex account (HTTP 409).
            // TERMINAL — ownership never moves, so retrying can never succeed. Deliberately
            // NOT `.apiError`, whose `suggestedAction` is `.retry`: this used to arrive as a
            // 503 SYSTEM_BUSY telling the user to "reopen the app shortly", which also meant
            // `StoreKitService` never called `Transaction.finish()` and Apple redelivered the
            // same transaction on every launch, forever.
            if code == "PURCHASE_ALREADY_LINKED" {
                return .purchaseAlreadyLinked(message: message)
            }
            // Separate case, separate handling: nothing was recorded server-side, so
            // `StoreKitService` must NOT finish this transaction. Finishing it deletes a
            // purchase the user paid for. See `AppError.purchaseAccountMismatch`.
            if code == "PURCHASE_ACCOUNT_MISMATCH" {
                return .purchaseAccountMismatch(message: message)
            }
            // Apple refunded it. Terminal AND finishable — the backend used to answer this
            // with INVALID_INPUT, which maps to `.validationFailed`, which `handle` does not
            // finish, so the transaction was redelivered on every launch forever.
            if code == "PURCHASE_REVOKED" {
                return .purchaseRevoked(message: message)
            }
            // The account that bought it was deleted (HTTP 409). Terminal for everyone, so not
            // `.apiError` (`.retry`) and not the mismatch case (`.signIn`: nobody can). The
            // server's copy, which knows the product (a credit pack has no future charges to
            // cancel); the app's product-neutral line only when it is blank. FINISHED by
            // `StoreKitService.handle` (see `AppError.purchaseOwnerDeleted`).
            if code == "PURCHASE_OWNER_DELETED" {
                return .purchaseOwnerDeleted(
                    message: message.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        ? "This purchase belongs to a Caydex account that was deleted, so it "
                            + "can't be added here. For a refund, ask Apple or contact support."
                        : message
                )
            }
            // 409 SANDBOX_PURCHASE_LIMIT: a TestFlight / App Review credit pack refused because
            // that pack was already granted to this account this month. Never `.apiError`: its
            // `.retry` meets the same refusal. The server's copy, the app's when it is blank.
            // FINISHED by `StoreKitService.handle` only outside Production (see
            // `AppError.sandboxPurchaseLimit`).
            if code == "SANDBOX_PURCHASE_LIMIT" {
                return .sandboxPurchaseLimit(
                    message: message.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                        ? "Test purchases add credits once per credit pack each month. This test "
                            + "purchase wasn't added, and TestFlight purchases are never charged."
                        : message
                )
            }
            // A theme card tapped after it was deleted → a typed .notFound rather
            // than a generic .apiError (per the "don't fall through" rule).
            if code == "THEME_NOT_FOUND" {
                return .notFound(resource: "theme")
            }
            // 503 THEME_UNAVAILABLE: the theme page could not be read (a backend blip). Retryable,
            // so the backend's own copy through `.apiError`, like TRILLION_CLUB_UNAVAILABLE.
            if code == "THEME_UNAVAILABLE" {
                return .apiError(code: code, message: message)
            }
            // A Trillion-Dollar Club card whose company left the club (or was unpublished)
            // between the Home load and the tap → the same typed .notFound, whose `.goBack`
            // action fits: retrying cannot bring the card back.
            if code == "TRILLION_CLUB_COMPANY_NOT_FOUND" {
                return .notFound(resource: "company")
            }
            // The detail could not be read (a backend blip, HTTP 503). Retryable, so it keeps
            // the backend's own user_message through `.apiError` (suggestedAction .retry),
            // exactly like WHALE_PROFILE_UNAVAILABLE.
            if code == "TRILLION_CLUB_UNAVAILABLE" {
                return .apiError(code: code, message: message)
            }
            // 503 SIGNAL_DETAIL_UNAVAILABLE: a Home signal drill-down (who bought the ticker)
            // could not be built. Retryable, so the backend's own copy through `.apiError` —
            // `SignalTickerDetailView` shows it with Retry. It used to arrive as an empty 200
            // and read as "No congress members bought …" beside a card that said four did.
            if code == "SIGNAL_DETAIL_UNAVAILABLE" {
                return .apiError(code: code, message: message)
            }
            // 503 SENTIMENT_TREND_UNAVAILABLE: the Updates news-tone chart could not be read (a
            // blip, or migration 180 not applied yet). Retryable. The chart's caller hides the
            // chart rather than showing this, but the code must not fall through to a generic.
            if code == "SENTIMENT_TREND_UNAVAILABLE" {
                return .apiError(code: code, message: message)
            }
            // 503 NEWS_UNAVAILABLE: a deeper page of a news feed (a detail News tab's "load
            // more", the Updates timeline) could not be read. Retryable, so the backend's own
            // copy ("We couldn't load older stories. Try again.") through `.apiError`, shown by
            // the feed's inline retry row; never an end of the feed, never a generic message.
            if code == "NEWS_UNAVAILABLE" {
                return .apiError(code: code, message: message)
            }
            // Chat message over the length ceiling (HTTP 400) → a typed validation
            // error (title "Invalid Input", .fixInput action) surfacing the backend's
            // specific message, per the "don't fall through to a generic" rule.
            if code == "CHAT_MESSAGE_TOO_LONG" {
                return .validationFailed(message: message)
            }
            // Per-user daily chat budget exhausted (HTTP 409). Surface the backend
            // user_message verbatim (matches the SYSTEM_BUSY capacity handling above).
            if code == "CHAT_DAILY_LIMIT_REACHED" {
                return .apiError(code: code, message: message)
            }
            // The holdings datastore was transiently unreadable (HTTP 503). This
            // is deliberately NOT an empty feed: the Assets tab purges portfolio
            // tickers that are missing from the feed, so the client must be able
            // to tell "couldn't read" from "you have nothing" or it deletes the
            // user's portfolios. Surface the backend's retry copy verbatim.
            if code == "WATCHLIST_UNAVAILABLE" {
                return .apiError(code: code, message: message)
            }
            // 503 NOTIFICATIONS_UNAVAILABLE: the inbox (or the price-alert list) could not
            // be READ. Same hazard as WATCHLIST_UNAVAILABLE and for the same reason it is
            // not an empty 200 — "you have no notifications" and "we couldn't reach them"
            // are indistinguishable in the UI, and rendering the second as the first is a
            // failure nobody reports. Surface the backend's retry copy verbatim.
            if code == "NOTIFICATIONS_UNAVAILABLE" {
                return .apiError(code: code, message: message)
            }
            // 503 SETTINGS_UNAVAILABLE: the synced preference blob could not be READ. The
            // third member of the same family, and it was the one missing a branch. Same
            // contract: it must never look like "you have no settings", because
            // `SettingsSyncManager` gates its FULL-REPLACE push on "the server state is
            // known" — an empty 200 there opens that gate on a session whose blob was never
            // seen and the next push overwrites ~23 keys with whatever this device holds.
            if code == "SETTINGS_UNAVAILABLE" {
                return .apiError(code: code, message: message)
            }
            // Terms-of-Use acceptance record (migration 218). Never shown to the user: the call
            // runs in the background after sign-in. UNAVAILABLE (503) is retryable and keeps the
            // acceptance queued; UNKNOWN (422) means this build's Terms version was never
            // published, so `TermsAcceptanceRecorder` drops it. Both keep the backend's own code
            // so the recorder (and the log) can tell them apart.
            if code == "TERMS_ACCEPTANCE_UNAVAILABLE" || code == "TERMS_VERSION_UNKNOWN" {
                return .apiError(code: code, message: message)
            }
            // 503 PORTFOLIO_DIGEST_SCHEDULE_UNAVAILABLE: the Saturday-summary ON/OFF record could
            // not be WRITTEN. A typed case, never SETTINGS_UNAVAILABLE's `.apiError`: its copy is
            // about a save the app retries by itself, and it offers no Try Again.
            if code == "PORTFOLIO_DIGEST_SCHEDULE_UNAVAILABLE" {
                return .portfolioDigestScheduleUnavailable(message: message)
            }
            // 500 ACCOUNT_DELETE_INCOMPLETE: the deletion got part way and STOPPED, and the
            // auth row was deliberately kept so a retry can reach the rest — which means the
            // account still exists. That is the one thing the user has to be told, and it is
            // exactly what a generic `.serverError` does not say.
            //
            // This arm is reachable at all only because the backend now sends the structured
            // body: `validateResponse`'s 5xx branch decodes `APIErrorResponse` but has NO
            // `{"detail": ...}` fallback (only the 4xx branch does), so the previous
            // bare-string `HTTPException` was thrown away and rendered as a transient
            // "something went wrong" for an operation that is neither transient nor complete.
            if code == "ACCOUNT_DELETE_INCOMPLETE" {
                return .apiError(code: code, message: message)
            }
            // 409 PRICE_ALERT_LIMIT_REACHED: the request was well-formed and the ACCOUNT is
            // the conflict. `.validationFailed` gets `.fixInput`, which is right — the user
            // must delete an alert — where a retry button could never succeed.
            if code == "PRICE_ALERT_LIMIT_REACHED" {
                return .validationFailed(message: message)
            }
            // 404 PRICE_ALERT_NOT_FOUND: deleted on another device, or never theirs.
            // `.notFound` renders "goBack" rather than a retry that cannot help.
            if code == "PRICE_ALERT_NOT_FOUND" {
                return .notFound(resource: "price alert")
            }
            // 403 AUTH_FORBIDDEN: authenticated, just not permitted. A typed `.forbidden` rather
            // than a generic `.apiError` so it gets "Access Denied" + `.goBack` instead of a
            // retry button that can never succeed — and, critically, so it is NOT an auth error
            // (re-authenticating cannot grant permission, and must not cost the session).
            if code == "AUTH_FORBIDDEN" {
                return .forbidden
            }
            // 403 AUTH_REAUTH_REQUIRED (SEC-11): deleting the account needs a FRESH proof of
            // identity, and the request had none or carried a stale one. The session is fine —
            // `.validationFailed` is outside `isAuthError` (nothing clears the Keychain), keeps the
            // server's wording and points at the confirm step (`.fixInput`). Never `.forbidden`,
            // whose "Access Denied" + goBack would tell the user they may not delete at all.
            if code == "AUTH_REAUTH_REQUIRED" {
                return .validationFailed(
                    message: message.isEmpty
                        ? "For your security, please confirm it's you before deleting your account."
                        : message
                )
            }
            // 503 AUTH_UNAVAILABLE can also arrive on the businessError path (the default arm of
            // validateResponse handles non-401 statuses).
            if code == "AUTH_UNAVAILABLE" {
                return .authUnavailable(message: message)
            }
            // 403 EMAIL_NOT_CONFIRMED. `validateResponse`'s 403 comment has always CLAIMED this
            // routes to `.forbidden`, but no branch existed, so it fell through to `.apiError`:
            // title "Error", action `.retry`. `.forbidden` would be wrong too — it discards the
            // backend's message and says "You don't have permission", which is not the problem.
            // It has its own case because the required action ("go confirm your email") matches
            // none of the existing ones.
            if code == "EMAIL_NOT_CONFIRMED" {
                return .emailNotConfirmed(message: message)
            }
            // 409 AUTH_EMAIL_ALREADY_REGISTERED, from `/auth/register` only: the address already
            // has a confirmed account (owner decision 2026-11-26: say so right away, rather than
            // open a code screen for a code that never comes). The person is on the sign-up form
            // and the cure is to sign in (or Forgot password): `.validationFailed` keeps the
            // server's wording, points at the form, is outside `isAuthError` (nothing touches
            // the Keychain) and is never retryable — the same sign-up is refused every time.
            if code == "AUTH_EMAIL_ALREADY_REGISTERED" {
                return .validationFailed(
                    message: message.isEmpty
                        ? "This email is already in use. Please sign in instead, or use Forgot password on the sign-in screen."
                        : message
                )
            }
            // 400 AUTH_CODE_INVALID: an emailed code — sign-up confirmation, password reset or
            // set-password — was wrong, expired or already used. The user fixes the field or asks
            // for a new code: `.validationFailed` points at the input, keeps the backend wording
            // and is outside `isAuthError`, so no credential is ever touched. Never `.apiError`,
            // whose `.retry` would resend a dead code. (It used to be a bare-string 400 that
            // decoded to `.unknown`.)
            if code == "AUTH_CODE_INVALID" {
                return .validationFailed(
                    message: message.isEmpty
                        ? "That code is invalid or has expired. Check the newest email from us, or send a new code."
                        : message
                )
            }
            // 503 (or 400) AUTH_CONFIRMED_SIGN_IN_FAILED, from `/auth/confirm-email` only: the code
            // was checked and SPENT and the address is confirmed, then the sign-in after it
            // failed. Never `.authUnavailable` (the same 503 status): that is retryable, and a
            // retry sends a dead code. `ConfirmEmailView` keys its locked "confirmed, sign in"
            // state off the raw code; this case gives every other reader the right action.
            if code == "AUTH_CONFIRMED_SIGN_IN_FAILED" {
                return .emailConfirmedSignInFailed(message: message)
            }
            // 503 (or 400) AUTH_CODE_USED, from `/auth/reset-password` and `/auth/set-password`:
            // the code was checked and SPENT, then setting the password failed for a reason other
            // than the password itself. The user must send a new code — `.validationFailed`
            // points at the form (`.fixInput`) and is not retryable, where `.authUnavailable`
            // (the status's usual reading) would offer Try Again with a dead code.
            if code == "AUTH_CODE_USED" {
                return .validationFailed(
                    message: message.isEmpty
                        ? "We couldn't set your new password, and that code has now been used. Send a new code and try again."
                        : message
                )
            }
            // The three password codes arrive HERE, not on the `.authError` arm: their status is
            // 400, and only a 401 reaches `.authError` (IOS-AUTH-08). Their branches there are
            // kept for an older backend that sent a 401. Same mapping, same reasons: what the user
            // chose, or the account's state, is the problem — never the session, and never a
            // retry of an identical request.
            if code == "AUTH_PASSWORD_REJECTED"
                || code == "AUTH_PASSWORD_NOT_SET"
                || code == "AUTH_PASSWORD_ALREADY_SET" {
                return .validationFailed(message: message)
            }
            // 400s from the email change (`/auth/change-email`, audit CC-09): the address typed
            // is already the account's, or the identity provider refused the address itself.
            // Both are what the user typed — `.validationFailed` keeps the server's sentence,
            // points at the form and is outside `isAuthError`, so no credential is touched. Never
            // `.apiError`, whose `.retry` would resend an identical request refused identically.
            // (An address another account holds is NOT one of these: that answer is a 200, and a
            // confirm with nothing pending reads as AUTH_CODE_INVALID, so nothing here can tell
            // anyone which addresses have accounts.)
            if code == "AUTH_EMAIL_UNCHANGED" {
                return .validationFailed(
                    message: message.isEmpty ? "That's already the email on your account." : message
                )
            }
            if code == "AUTH_EMAIL_REJECTED" {
                return .validationFailed(
                    message: message.isEmpty ? "That email address can't be used. Try a different one." : message
                )
            }

            // ── Codes that used to fall through to the generic branch below ──────────────
            //
            // `.apiError` is not silent — it surfaces the backend `user_message` verbatim and
            // its analyticsKey is `api_<CODE>`. What it gets wrong is the TITLE ("Error") and
            // the ACTION: it is unconditionally `.retry`, which is wrong for roughly half of
            // these. Each branch below exists to fix the action.

            // 404s. Retrying cannot conjure the resource; `.notFound` renders `.goBack`.
            if code == "TICKER_NOT_FOUND" {
                return .notFound(resource: "ticker")
            }
            if code == "REPORT_NOT_FOUND" {
                return .notFound(resource: "report")
            }
            // 409 TICKER_DELISTED (owner, 2026-11-13): a new AI report or price alert on a
            // ticker the backend confirmed is delisted, refused BEFORE any charge. Its own case,
            // carrying the backend's sentence: `.apiError` would offer a Retry that meets the
            // same refusal, and `.notFound` would say "could not be found" about a ticker that
            // exists and whose existing reports still open.
            if code == "TICKER_DELISTED" {
                return .tickerDelisted(message: message)
            }
            // 403 AI_CONSENT_REQUIRED (portfolio chat, batch 2): this device's
            // `X-AI-Consent-Version` is older than the turn needs. Its own case so the chat can
            // bring the consent sheet back; NOT `.forbidden` (whose "Access Denied" says the user
            // may not do this at all) and never an auth error — the session stays.
            if code == "AI_CONSENT_REQUIRED" {
                return .aiConsentRequired(message: message)
            }
            // 403 PORTFOLIO_CHAT_UNAVAILABLE: a portfolio chat while the server switch is off.
            // The backend's sentence, `.goBack`; never `.apiError`, whose `.retry` meets the
            // same refusal.
            if code == "PORTFOLIO_CHAT_UNAVAILABLE" {
                return .portfolioChatUnavailable(message: message)
            }
            // 422s. The caller sent something the backend won't accept — `.fixInput`, not a
            // retry of the identical request.
            if code == "INVALID_INPUT" || code == "INVALID_PERSONA" {
                return .validationFailed(message: message)
            }
            // Upstream quota. `.waitAndRetry` instead of an immediate retry that will just
            // burn another rejected call. `retryAfter` cannot come from the payload — APIClient
            // drops `details` when it builds `.businessError` — so 60s is the standing default,
            // matching the 429 branch of `validateResponse`.
            if code == "FMP_RATE_LIMITED" || code == "GEMINI_QUOTA_EXCEEDED"
                || code == "COINGECKO_RATE_LIMITED" {
                return .rateLimited(retryAfter: 60)
            }
            // Upstream down. Honestly a server-side failure, and `.serverError` already says
            // "we're experiencing technical difficulties" with a retry — which IS right here.
            // CoinGecko joins these: it is the crypto price/history source now that FMP's
            // crypto package is off the Order Form. Same client action — an outage there
            // leaves every equity surface working, so this is a retry, not a dead app.
            if code == "FMP_UNAVAILABLE" || code == "GEMINI_UNAVAILABLE"
                || code == "COINGECKO_UNAVAILABLE" {
                return .serverError(statusCode: 503)
            }
            // A dataset outside the signed FMP Order Form. Deliberately NOT left to fall
            // through to `.apiError`, which is unconditionally `.retry` — this refusal is
            // contractual and permanent, so retrying burns a call and shows the same error.
            if code == "FMP_NOT_ENTITLED" {
                return .featureUnavailable(message: message)
            }
            // Deliberately `.apiError`, listed rather than left to fall through: for these
            // three the backend's own `user_message` is the best copy available AND `.retry`
            // is genuinely the right action (the report pipeline is worth another attempt,
            // and REPORT_NOT_READY resolves by asking again). Naming them makes that a
            // decision a reader can check, not an accident of ordering.
            if code == "DATA_INCOMPLETE"
                || code == "REPORT_GENERATION_FAILED"
                || code == "REPORT_NOT_READY"
                // The run overran the pipeline ceiling and was refunded; `.retry` is right
                // and the backend copy says so (it used to arrive as FMP_UNAVAILABLE).
                || code == "REPORT_TIMED_OUT" {
                return .apiError(code: code, message: message)
            }
            // A retry-delete hit a report that already finished. `ResearchViewModel.retryReport`
            // matches this code and shows the finished report instead of charging again — the
            // `.apiError` shape is what lets it pattern-match; `.retry` would be exactly wrong.
            if code == "REPORT_ALREADY_COMPLETED" {
                return .apiError(code: code, message: message)
            }
            return .apiError(code: code, message: message)
        case .decodingError:
            return .unknown(message: "Failed to process server response")
        case .networkError(let underlying):
            return .from(underlying)
        case .unknown(let message):
            return .unknown(message: message)
        }
    }
}

// MARK: - Error Action

enum ErrorAction: Sendable {
    case retry
    case waitAndRetry
    case waitForConnection
    case signIn
    case goBack
    case fixInput
    case upgrade
    case contactSupport

    var buttonTitle: String {
        switch self {
        case .retry:
            return "Try Again"
        case .waitAndRetry:
            return "Wait"
        case .waitForConnection:
            return "OK"
        case .signIn:
            return "Sign In"
        case .goBack:
            return "Go Back"
        case .fixInput:
            return "OK"
        case .upgrade:
            return "Upgrade"
        case .contactSupport:
            return "Contact Support"
        }
    }
}

// MARK: - API Error (Network Layer)

/// Low-level API errors before mapping to AppError
/// @unchecked Sendable because Error types may not conform but are used safely
enum APIError: Error, @unchecked Sendable {
    case unauthorized
    case forbidden
    case notFound
    case serverError(statusCode: Int)
    case rateLimited(retryAfter: Int)
    case businessError(code: String, message: String)
    case decodingError(Error)
    case networkError(Error)
    case unknown(message: String)

    /// Raised by `APIClient` BEFORE the request goes out, when a `.signInRequired` endpoint is
    /// called with no token. Distinct from `.unauthorized` on purpose: nothing is wrong with the
    /// session (there isn't one), so this must never trigger a refresh or touch the Keychain.
    case authRequired

    /// A 401 that carried the structured `{error_code, ...}` body — one of the `AUTH_*` codes.
    /// Separate from `.businessError` so auth failures keep their identity instead of being
    /// indistinguishable from a 404 or a credits error.
    /// One instance is client-made: `APIClient.transientRefreshError()` (a 401 whose refresh
    /// could not complete, surfaced as AUTH_UNAVAILABLE).
    case authError(code: String, message: String)
}

extension APIError {
    /// Whether this failure is worth spending a token refresh on.
    ///
    /// ⚠️ This predicate exists because of a trap. The refresh-and-retry interceptor is written
    /// three times over — `request<T>`, `request` (void) and `downloadData` — and each used to
    /// pattern-match `if case .unauthorized = error`. The moment a 401 started decoding into
    /// `.authError` instead, those matches would stop firing and **token refresh would silently
    /// die app-wide**: every user signed out after 24 hours with no failing test to show it.
    /// Every interceptor now asks this instead, so the set of refreshable failures is defined
    /// once.
    ///
    /// `AUTH_REQUIRED` is deliberately excluded — no credential was sent, so there is nothing to
    /// refresh. `AUTH_ACCOUNT_NOT_FOUND` too: the account is gone and the refresh will fail for
    /// the same reason. Both are handled by the sign-in affordance instead.
    var triggersTokenRefresh: Bool {
        switch self {
        case .unauthorized:
            return true
        case .authError(let code, _):
            return code == "AUTH_TOKEN_INVALID" || code == "AUTH_SESSION_EXPIRED"
        default:
            return false
        }
    }

    /// True when the failure means "you are not signed in", as opposed to "your session broke".
    /// Drives the Sign In Required affordance and must never cost the user a stored credential.
    var isSignInRequired: Bool {
        switch self {
        case .authRequired:
            return true
        case .authError(let code, _):
            return code == "AUTH_REQUIRED"
        default:
            return false
        }
    }
}

// MARK: - Analytics

extension AppError {
    /// Whether a best-effort BACKGROUND path reports this failure
    /// (`Analytics.trackBackgroundFailureOnce`), judged with the RAW error it was mapped from: not
    /// a routine offline blip or a superseded request (`isExpectedOffline`), and not
    /// `APIError.authRequired`, the refusal `APIClient` makes BEFORE sending when no session is
    /// armed (a launch still reconnecting, a signed-out device): routine, not a failing route. A
    /// server's 401 AUTH_REQUIRED maps to the same `.signInRequired`, but that request LEFT the
    /// phone without its credential, so it stays reported (review 2026-12-22).
    func isReportableBackgroundFailure(raw error: Error) -> Bool {
        if let apiError = error as? APIError, case .authRequired = apiError { return false }
        return !isExpectedOffline
    }

    /// A stable, low-cardinality code for analytics dimensions.
    ///
    /// Deliberately NOT `message`: user-facing copy is long, changes with wording
    /// tweaks (silently splitting a metric in two), and — for `.apiError` — can carry
    /// backend-supplied text. Analytics props are for dimensions, never free text.
    var analyticsCode: String {
        switch self {
        case .noConnection:        return "no_connection"
        case .timeout:             return "timeout"
        case .serverError:         return "server_error"
        // Tracked so a spike in superseded requests stays visible, even though the case
        // is never rendered to the user.
        case .cancelled:           return "cancelled"
        case .unauthorized:        return "unauthorized"
        case .tokenExpired:        return "token_expired"
        case .forbidden:           return "forbidden"
        case .signInRequired:      return "sign_in_required"
        case .sessionEnded:        return "session_ended"
        case .authUnavailable:     return "auth_unavailable"
        case .emailNotConfirmed:   return "email_not_confirmed"
        case .emailConfirmedSignInFailed: return "email_confirmed_sign_in_failed"
        case .insufficientCredits: return "insufficient_credits"
        case .planUpgradeRequired: return "plan_upgrade_required"
        case .appUpdateRequired:   return "app_update_required"
        case .notFound:            return "not_found"
        case .validationFailed:    return "validation_failed"
        case .rateLimited:         return "rate_limited"
        case .purchaseAlreadyLinked: return "purchase_already_linked"
        case .purchaseAccountMismatch: return "purchase_account_mismatch"
        case .purchaseRevoked:        return "purchase_revoked"
        case .purchaseUnverified:     return "purchase_unverified"
        case .purchaseOwnerDeleted:   return "purchase_owner_deleted"
        case .sandboxPurchaseLimit:   return "sandbox_purchase_limit"
        case .noAppToOpenURL:      return "no_app_to_open_url"
        case .featureUnavailable:  return "feature_unavailable"
        case .tickerDelisted:      return "ticker_delisted"
        case .aiConsentRequired:   return "ai_consent_required"
        case .portfolioChatUnavailable: return "portfolio_chat_unavailable"
        case .portfolioDigestScheduleUnavailable: return "portfolio_digest_schedule_unavailable"
        // The backend's ErrorCode enum is already a stable machine-readable
        // vocabulary, so it is safe as a dimension. The message is not.
        case .apiError(let code, _): return code
        case .unknown:             return "unknown"
        }
    }
}
