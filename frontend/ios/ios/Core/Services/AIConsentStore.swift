//
//  AIConsentStore.swift
//  ios
//
//  Consent for sending user-typed content to a third-party AI provider.
//
//  Why this exists: App Review guideline 5.1.2(i), added 13 November 2025, requires that
//  you "clearly disclose where personal data will be shared with third parties, including
//  with third-party AI, and obtain explicit permission before doing so." Ask Cay AI sends
//  the user's typed message to an external AI provider for processing, and there was no
//  consent step — only a privacy-policy mention, which is not "explicit permission".
//
//  Scope note: this gates USER content sent to the provider: typed chat messages, and (from
//  consent v4) the description of one portfolio a portfolio chat or a weekly summary sends —
//  tickers and percentage weights, never amounts, share counts or the portfolio name. It does
//  not gate the AI-generated research reports, which are produced from public market data
//  with no user content in the request: no user id, email, watchlist, or holdings.
//

import Foundation
import Combine

@MainActor
final class AIConsentStore: ObservableObject {
    static let shared = AIConsentStore()

    // `nonisolated` so `acceptedVersionForRequests` can read the keys off the main actor (the
    // project defaults every type to MainActor isolation). They are immutable string constants.
    nonisolated private enum Keys {
        static let granted = "ai_processing_consent_granted"
        static let grantedAt = "ai_processing_consent_granted_at"
        /// Which version of the consent TEXT the user accepted (`currentVersion`).
        static let version = "ai_processing_consent_version"
    }

    /// The version of the consent sheet's text (`AIDataConsentView`). Bump it whenever the
    /// sheet starts disclosing a NEW flow, so everyone who accepted the older text is asked once
    /// more before that flow can run for them — a consent covers only what it said.
    ///   1 — the original sheet. No version key was stored, so every pre-1.1 grant reads as 1.
    ///   2 — 1.1: adds report chat's web search (Brave), whose query is derived from the message.
    ///       Without this, everyone who tapped Allow on 1.0 would reach the search on 1.1
    ///       having never seen the row that discloses it.
    ///   3 — 1.01 (final build, 2026-10-09): web search in ANY chat, both when the user asks and
    ///       automatically when Caydex's own data cannot answer. The backend opens those two flows
    ///       only for a caller whose `X-AI-Consent-Version` header (below) is at least 3, so a
    ///       v1/v2 consent — which described report chat and an explicit ask only — never meets them.
    ///   4 — portfolio AI (2026-12-10): asking Cay AI about one of your portfolios, or for its
    ///       weekly summary, sends a description of that portfolio (tickers, percentage weights,
    ///       sectors, Caydex ratings, dated events, weekly moves; never amounts, share counts or
    ///       the name). The backend serves both only for an `X-AI-Consent-Version` of at least
    ///       `PORTFOLIO_AI_MIN_CONSENT_VERSION` (4), so a v3 consent never meets them.
    ///   5 — the Saturday summary (2026-12-13, owner: "New wording, ask once more"): the weekly
    ///       summary is now written by the server every Saturday morning while Portfolio Insights
    ///       is on, with nobody tapping, so the sheet says so. The backend writes it (the Saturday
    ///       job and the card's first write) and records the schedule only for an
    ///       `X-AI-Consent-Version` of at least `PORTFOLIO_DIGEST_MIN_CONSENT_VERSION` (5).
    ///       Portfolio CHAT still needs 4: its text did not change.
    static let currentVersion = 5

    /// The consent-text version this install has ACCEPTED, for the `X-AI-Consent-Version`
    /// request header — nil while no consent is held (never granted, withdrawn, or dropped when a
    /// session ended), so the header is omitted rather than claiming a consent nobody gave.
    ///
    /// The accepted version, not `currentVersion`: a v2 grant on this build reports 2, and the
    /// server keeps the newer flows closed for it. Same reading as `init` (a grant with no stored
    /// version is the original text, 1).
    ///
    /// `nonisolated` and read straight from `UserDefaults` (thread-safe) because `APIClient` is an
    /// actor and builds every request off the main actor; it must not touch the @Published state.
    nonisolated static func acceptedVersionForRequests(defaults: UserDefaults = .standard) -> Int? {
        guard defaults.bool(forKey: Keys.granted) else { return nil }
        let accepted = (defaults.object(forKey: Keys.version) as? Int) ?? 1
        return accepted > 0 ? accepted : nil
    }

    /// True once the user has explicitly allowed sending chat content for AI processing,
    /// under the CURRENT consent text.
    @Published private(set) var hasConsented: Bool

    /// When the current consent was granted, for the audit trail shown in Settings. Nil while
    /// no current consent is held, so Settings never shows "Allowed <date>" for an older text.
    @Published private(set) var grantedAt: Date?

    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        let granted = defaults.bool(forKey: Keys.granted)
        let accepted = (defaults.object(forKey: Keys.version) as? Int) ?? 1
        let current = granted && accepted >= Self.currentVersion
        self.hasConsented = current
        let ts = defaults.double(forKey: Keys.grantedAt)
        self.grantedAt = (current && ts > 0) ? Date(timeIntervalSince1970: ts) : nil
    }

    func grant() {
        let now = Date()
        defaults.set(true, forKey: Keys.granted)
        defaults.set(now.timeIntervalSince1970, forKey: Keys.grantedAt)
        defaults.set(Self.currentVersion, forKey: Keys.version)
        hasConsented = true
        grantedAt = now
    }

    /// Withdraw consent. 5.1.2(ii)/5.1.1(ii) require an accessible way to withdraw, so
    /// this is exposed in Settings. Chat stops working until it is granted again — that is
    /// the honest consequence, and the UI says so.
    func withdraw() {
        defaults.set(false, forKey: Keys.granted)
        defaults.removeObject(forKey: Keys.grantedAt)
        defaults.removeObject(forKey: Keys.version)
        hasConsented = false
        grantedAt = nil
    }

    /// Drop consent because the SESSION that granted it ended — not because the user withdrew.
    ///
    /// Both keys are device-global, so without this the next account to sign in on this phone
    /// inherits the previous user's "Allow". `ChatViewModel` gates the consent sheet on
    /// `hasConsented`, so it would not present, and the new user's first message would be sent
    /// for AI processing having never been asked. Consent is per person, and it cannot be
    /// inherited from whoever held the phone before.
    ///
    /// Separate from `withdraw()` on purpose: that is a deliberate user action with its own
    /// meaning in Settings, and conflating the two would misreport why consent went away.
    func resetForEndedSession() {
        defaults.removeObject(forKey: Keys.granted)
        defaults.removeObject(forKey: Keys.grantedAt)
        defaults.removeObject(forKey: Keys.version)
        hasConsented = false
        grantedAt = nil
    }
}
