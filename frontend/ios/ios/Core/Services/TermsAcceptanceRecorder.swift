import Foundation
import os

/// Published versions of the legal documents a user accepts.
enum LegalVersions {
    /// The Terms of Use "Last updated" date as YYYY-MM-DD. Pinned by
    /// `backend/tests/test_terms_acceptance.py` to the date `TermsOfUseView` shows and to the
    /// backend's `TERMS_VERSIONS` (a version the server never published is refused).
    static let terms = "2026-12-10"
}

/// Records, on the server, that the user accepted the Terms of Use (migration 218).
///
/// The sign-in-wrap line under the Sign In button ("By tapping Sign In or Create Account, or
/// continuing with Apple or Google, you agree to the Terms of Use…") is the acceptance; this is
/// the evidence of it: which version, when, by which act. `AuthService` notes one after each
/// sign-in the user TAPPED — never on a silent session restore.
///
/// Best-effort and never in the sign-in's way: the acceptance is queued (one, for the account
/// that just signed in) BEFORE it is sent, so an offline sign-in or a 503 keeps it, and it is
/// retried on the next foreground. It is only ever sent for the account it belongs to, and it
/// is dropped when the session ends (`AppState.discardDataForEndedSession`, auth.md §7).
///
/// A version the server does not know (`TERMS_VERSION_UNKNOWN`) is usually this build reaching
/// users before the backend that publishes its Terms date: it is KEPT, for at most
/// `unknownVersionKeepSeconds` from when it was queued, and sent again only on the usual
/// triggers (a sign-in, a foreground), so it is recorded once that backend is live. Past the
/// window, or with no queued date to measure, it is dropped (review b2 #13).
@MainActor
final class TermsAcceptanceRecorder {
    static let shared = TermsAcceptanceRecorder()

    enum Surface: String {
        case signIn = "sign_in"
        case signUp = "sign_up"
        case apple
        case google
    }

    private struct Pending: Codable, Equatable {
        nonisolated private static let decodeLog = Logger(subsystem: "com.caydex.ios", category: "TermsAcceptance")

        let id: String
        let accountId: String
        let version: String
        let surface: String
        /// When it was queued: bounds how long an unknown version is kept. Nil for a payload an
        /// older build queued (it wrote no date) — decoded, never dropped for the missing field.
        let queuedAt: Date?

        /// The four original keys keep the names an older build wrote.
        enum CodingKeys: String, CodingKey {
            case id, accountId, version, surface, queuedAt
        }

        init(id: String, accountId: String, version: String, surface: String, queuedAt: Date?) {
            self.id = id
            self.accountId = accountId
            self.version = version
            self.surface = surface
            self.queuedAt = queuedAt
        }

        /// Strict for the four fields a send needs; LOSSY for `queuedAt` (missing or unreadable
        /// → nil), so an older build's payload is still sent.
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = try c.decode(String.self, forKey: .id)
            accountId = try c.decode(String.self, forKey: .accountId)
            version = try c.decode(String.self, forKey: .version)
            surface = try c.decode(String.self, forKey: .surface)
            var stamp: Date? = nil
            do {
                stamp = try c.decodeIfPresent(Date.self, forKey: .queuedAt)
            } catch {
                Self.decodeLog.warning("terms acceptance queued date unreadable, kept without it: \(String(describing: error), privacy: .public)")
                stamp = nil
            }
            queuedAt = stamp
        }
    }

    /// 30 days: how long an acceptance the server refused as TERMS_VERSION_UNKNOWN is kept,
    /// measured from when it was queued.
    static let unknownVersionKeepSeconds: TimeInterval = 2_592_000

    /// True while a TERMS_VERSION_UNKNOWN acceptance may still be kept: queued less than
    /// `unknownVersionKeepSeconds` ago. No date (an older build's payload) or one more than a
    /// day in the future (the clock moved) cannot be measured, so it is not kept.
    static func keepsUnknownVersion(queuedAt: Date?, now: Date) -> Bool {
        guard let queuedAt else { return false }
        let age: TimeInterval = now.timeIntervalSince(queuedAt)
        guard age.isFinite, age >= -86_400 else { return false }
        return age < unknownVersionKeepSeconds
    }

    private static let defaultsKey = "terms_acceptance_pending_v1"
    private let defaults: UserDefaults
    private let apiClient: APIClient
    private var isSending = false
    private let log = Logger(subsystem: "com.caydex.ios", category: "TermsAcceptance")

    init(defaults: UserDefaults = .standard, apiClient: APIClient = .shared) {
        self.defaults = defaults
        self.apiClient = apiClient
    }

    /// Queue the acceptance a just-completed sign-in made, then try to send it. Call only after
    /// the new session's token is armed. A missing account id (an older backend) records nothing.
    func noteAcceptance(surface: Surface, accountId: String?) {
        guard let accountId, !accountId.isEmpty else {
            log.warning("terms acceptance not queued: no account id (surface=\(surface.rawValue, privacy: .public))")
            return
        }
        store(Pending(
            id: UUID().uuidString, accountId: accountId,
            version: LegalVersions.terms, surface: surface.rawValue,
            queuedAt: Date()
        ))
        Task { await self.flush(for: accountId) }
    }

    /// Send the queued acceptance if it belongs to `accountId` (the signed-in account). Safe to
    /// call at any time: with nothing queued, or a different account signed in, it does nothing.
    func flush(for accountId: String?) async {
        guard !isSending, let accountId, let pending = load(), pending.accountId == accountId else {
            return
        }
        isSending = true
        defer { isSending = false }
        do {
            try await apiClient.request(
                endpoint: .recordTermsAcceptance(termsVersion: pending.version, surface: pending.surface)
            )
            removeIfStill(pending)
            log.info("terms acceptance recorded version=\(pending.version, privacy: .public) surface=\(pending.surface, privacy: .public)")
        } catch {
            if case .apiError(let code, _) = AppError.from(error), code == "TERMS_VERSION_UNKNOWN" {
                // The server does not publish this build's Terms version (yet): most likely the
                // app reached users before the backend that does. Kept for a bounded time and
                // sent again only on the usual triggers — never retried from here.
                let queued: String = pending.queuedAt.map { $0.ISO8601Format() } ?? "no date"
                if Self.keepsUnknownVersion(queuedAt: pending.queuedAt, now: Date()) {
                    log.error("terms acceptance refused: version \(pending.version, privacy: .public) unknown to the server; kept for a later retry (queued \(queued, privacy: .public))")
                } else {
                    removeIfStill(pending)
                    log.error("terms acceptance refused: version \(pending.version, privacy: .public) unknown to the server past the keep window (queued \(queued, privacy: .public)); dropped")
                }
                return
            }
            // Kept: a later foreground retries it. Never surfaced: the user did nothing wrong.
            log.warning("terms acceptance not recorded yet (kept for retry): \(String(describing: error), privacy: .public)")
        }
    }

    /// The session ended: an acceptance queued for it must never be sent under another account.
    func clearForEndedSession() {
        defaults.removeObject(forKey: Self.defaultsKey)
    }

    // MARK: - Storage

    private func load() -> Pending? {
        guard let data = defaults.data(forKey: Self.defaultsKey) else { return nil }
        do {
            return try JSONDecoder().decode(Pending.self, from: data)
        } catch {
            log.error("terms acceptance queue unreadable, dropped: \(String(describing: error), privacy: .public)")
            defaults.removeObject(forKey: Self.defaultsKey)
            return nil
        }
    }

    private func store(_ pending: Pending) {
        do {
            defaults.set(try JSONEncoder().encode(pending), forKey: Self.defaultsKey)
        } catch {
            log.error("terms acceptance could not be queued: \(String(describing: error), privacy: .public)")
        }
    }

    /// Remove `pending` only if it is still the queued one: a newer sign-in (or a session end)
    /// may have replaced it while the request was in flight.
    private func removeIfStill(_ pending: Pending) {
        if load() == pending { defaults.removeObject(forKey: Self.defaultsKey) }
    }
}
