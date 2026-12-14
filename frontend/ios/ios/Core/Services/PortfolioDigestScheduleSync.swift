//
//  PortfolioDigestScheduleSync.swift
//  ios
//
//  Tells the server whether this account gets the weekly portfolio summary written every
//  Saturday morning (owner 2026-12-13: "Saturday morning, no button (Recommended)"; "this will
//  apply for the users who turn on the portfolio insights"; "Yes, keep it on the server").
//
//  The two things that decide it live on this phone — the account's Portfolio Insights switch
//  (`TrackingViewModel.isInsightsEnabledStored(accountId:)`, one UserDefaults key PER ACCOUNT)
//  and the Cay AI permission (`AIConsentStore`) — and the server's Saturday job runs with nobody
//  tapping, so it cannot read them from a request. This reports them
//  (`PUT /portfolios/digest/schedule`, migration 220). A written summary costs ~2 model calls,
//  so an OFF the user asked for must land.
//
//  WHOSE event: the signed-in profile (`AppActions.currentAccountId`), else — in the cold-launch
//  `.restoring` window, before the profile loads — the stored credential's account
//  (`AppActions.restoringAccountId`, the launch read's `sub`; never a Keychain read here). With
//  neither, nothing is kept or sent: only logged.
//
//    * ON  — Insights turned on, the permission granted while Insights is on, or a session-ready
//            while both hold (heals a report lost offline; at most once per `healInterval` per
//            account). Sent only with the CURRENT permission (`hasConsented`, v5: the screen that
//            says the summary is written each Saturday).
//    * OFF — Insights turned off, or the permission withdrawn in Settings. KEPT per account
//            (`Keys.keptOffs`, `[account id: sequence]`, a monotonic `Keys.offSequence`),
//            written SYNCHRONOUSLY in `send` before anything is queued, so an OFF made while
//            reconnecting, one queued behind a hung request, or one lost to process death is
//            still there for its account. A success clears it only if its sequence is unchanged;
//            a failure leaves it; it is reported (auth.md §6: a user-initiated change).
//            A newer ON for the same account drops that account's entry at once (newest intent
//            wins); another account's entry is never touched.
//
//  `sessionReady()` runs on a sign-in, a session heal, every foreground and every network
//  restore (`AppState`), and is self-gating (signed in only). For the signed-in account it
//  resends a kept OFF — unless that account's Insights is on again with the permission held,
//  in which case the newer state wins and the ON heal runs instead.
//
//  Every delivery re-checks, right before its request, that the session is still signed in AS
//  the account it was meant for; if not it sends nothing (a kept OFF stays for its owner).
//
//  Never sends OFF just because a phone has Insights off: a second phone where the switch was
//  never turned on would otherwise stop the account's summaries. Sign-out sends nothing (the
//  record is the account's, not this device's), and clears neither the kept OFFs nor the
//  per-account switches — both are that account's, resumed when it signs back in. Account
//  deletion removes the record server-side (ON DELETE CASCADE).
//

import Foundation
import os

@MainActor
final class PortfolioDigestScheduleSync {
    static let shared = PortfolioDigestScheduleSync()

    nonisolated private static let log = Logger(subsystem: "com.phan.caydex", category: "portfolio-digest-schedule")

    nonisolated private enum Keys {
        /// `[account id: sequence]`: every OFF an account asked for that has not landed yet.
        /// Only that account's session ever sends it.
        static let keptOffs = "PortfolioDigestScheduleSync.keptOffs"
        /// Monotonic stamp for each kept OFF, so a delivery clears only the OFF it carried.
        static let offSequence = "PortfolioDigestScheduleSync.offSequence"
    }

    /// How often a session-ready heal may resend ON while nothing changed.
    static let healInterval: TimeInterval = 6 * 3600

    private let apiClient: APIClient
    private let defaults: UserDefaults
    private let consentStore: AIConsentStore
    /// Every report runs after the one before it, so a quick on → off → on lands in order.
    private var tail: Task<Void, Never>?
    private var lastHealOn: (account: String, at: Date)?

    init(apiClient: APIClient = .shared, defaults: UserDefaults = .standard,
         consentStore: AIConsentStore? = nil) {
        self.apiClient = apiClient
        self.defaults = defaults
        self.consentStore = consentStore ?? AIConsentStore.shared
    }

    // MARK: - Events

    /// The Portfolio Insights switch was turned on by the user.
    func insightsTurnedOn() {
        guard let account = eventAccount("ON (Insights on)") else { return }
        guard consentStore.hasConsented else {
            // The summary card asks for the permission; `permissionGranted` reports ON then. A
            // kept OFF stays: without the permission the record must stay off.
            Self.log.info("digest schedule: Insights on without the current permission — ON waits for it")
            return
        }
        send(enabled: true, account: account, userInitiated: true)
    }

    /// The Portfolio Insights switch was turned off by the user.
    func insightsTurnedOff() {
        guard let account = eventAccount("OFF (Insights off)") else { return }
        send(enabled: false, account: account, userInitiated: true)
    }

    /// The Cay AI permission was granted (from the summary card or the chat sheet).
    func permissionGranted() {
        guard let account = eventAccount("ON (permission granted)") else { return }
        guard TrackingViewModel.isInsightsEnabledStored(accountId: account, defaults: defaults) else { return }
        send(enabled: true, account: account, userInitiated: true)
    }

    /// The Cay AI permission was withdrawn in Settings: no Saturday summary for this account.
    func permissionWithdrawn() {
        guard let account = eventAccount("OFF (permission withdrawn)") else { return }
        send(enabled: false, account: account, userInitiated: true)
    }

    /// A signed-in session is ready (a sign-in, a heal, a foreground, the network back). For THIS
    /// account: resends a kept OFF — unless Insights is on again with the permission held, which
    /// drops it — and otherwise, while Insights is on with the current permission, reports ON at
    /// most once per `healInterval`.
    func sessionReady() {
        guard AppActions.shared.isSignedIn, let account = AppActions.shared.currentAccountId else { return }
        let wantsOn = TrackingViewModel.isInsightsEnabledStored(accountId: account, defaults: defaults)
            && consentStore.hasConsented
        if let kept = keptOffSequence(for: account) {
            guard wantsOn else {
                enqueue(enabled: false, account: account, sequence: kept, userInitiated: false)
                return
            }
            // The newest state says ON: the kept OFF is stale. Drop it and heal ON at once.
            removeKeptOff(for: account, ifSequence: kept)
            lastHealOn = nil
        }
        guard wantsOn else { return }
        if let last = lastHealOn, last.account == account,
           Date().timeIntervalSince(last.at) < Self.healInterval {
            return
        }
        lastHealOn = (account, Date())
        enqueue(enabled: true, account: account, sequence: nil, userInitiated: false)
    }

    // MARK: - Whose

    /// The account an event belongs to: the signed-in profile, else the stored credential's
    /// account while it reconnects. nil → logged, nothing kept or sent.
    private func eventAccount(_ event: String) -> String? {
        guard let account = AppActions.shared.currentAccountId ?? AppActions.shared.restoringAccountId else {
            Self.log.warning("digest schedule: \(event, privacy: .public) dropped — no account to record it for (signed out)")
            return nil
        }
        return account
    }

    // MARK: - Sending

    private func send(enabled: Bool, account: String, userInitiated: Bool) {
        // The newest intent wins, and is recorded BEFORE anything is queued: an OFF must survive
        // a reconnect, a hung request ahead of it, or the process dying.
        let sequence: Int?
        if enabled {
            removeKeptOff(for: account)
            sequence = nil
        } else {
            sequence = keepOff(for: account)
            lastHealOn = nil
        }
        guard AppActions.shared.isSignedIn, AppActions.shared.currentAccountId == account else {
            // Reconnecting (or another account's session): nothing to send to now. A kept OFF is
            // resent by this account's next session-ready; an ON is healed there.
            if enabled { lastHealOn = nil }
            Self.log.info("digest schedule: \(enabled ? "ON" : "OFF", privacy: .public) not sent now — no armed session for its account\(enabled ? "" : "; kept", privacy: .public)")
            return
        }
        enqueue(enabled: enabled, account: account, sequence: sequence, userInitiated: userInitiated)
    }

    private func enqueue(enabled: Bool, account: String, sequence: Int?, userInitiated: Bool) {
        let previous = tail
        tail = Task { [weak self] in
            await previous?.value
            await self?.deliver(enabled: enabled, account: account, sequence: sequence, userInitiated: userInitiated)
        }
    }

    private func deliver(enabled: Bool, account: String, sequence: Int?, userInitiated: Bool) async {
        // Right before the request: this may have waited behind an earlier report while the
        // account signed out or switched. Never send one account's record under another's token.
        guard AppActions.shared.isSignedIn, AppActions.shared.currentAccountId == account else {
            if enabled { lastHealOn = nil }
            Self.log.info("digest schedule: \(enabled ? "ON" : "OFF", privacy: .public) not sent — the session is no longer its account's\(enabled ? "" : "; kept for it", privacy: .public)")
            return
        }
        // A resend carries the kept OFF it found; if that already landed (an earlier resend) or a
        // newer ON dropped it, there is nothing left to send.
        if !enabled, !userInitiated, keptOffSequence(for: account) != sequence {
            Self.log.info("digest schedule: kept OFF already landed or superseded — resend skipped")
            return
        }
        do {
            try await apiClient.request(endpoint: .setPortfolioDigestSchedule(enabled: enabled))
            if !enabled, let sequence {
                removeKeptOff(for: account, ifSequence: sequence)
            }
            Self.log.info("digest schedule: \(enabled ? "ON" : "OFF", privacy: .public) recorded")
        } catch {
            if enabled { lastHealOn = nil }
            Self.log.error("digest schedule: \(enabled ? "ON" : "OFF", privacy: .public) failed — \(String(describing: type(of: error)), privacy: .public): \(String(describing: error), privacy: .public)")
            let appError = AppError.from(error)
            guard userInitiated, !appError.isCancellation else { return }
            // An OFF is what stops the Saturday summary: the user must know it did not land
            // (it stays kept and is resent on the next session-ready). A failed ON is healed there.
            AppActions.shared.reportMutationFailure(
                error,
                action: enabled ? "turn on the weekly summary" : "turn off the weekly summary",
                signInFeature: "get a weekly portfolio summary"
            )
        }
    }

    // MARK: - Kept OFFs (per account)

    private func keptOffs() -> [String: Int] {
        guard let stored = defaults.dictionary(forKey: Keys.keptOffs) else { return [:] }
        return stored.compactMapValues { $0 as? Int }
    }

    private func keptOffSequence(for account: String) -> Int? {
        keptOffs()[account]
    }

    /// Records an OFF for `account` — synchronously — and returns its sequence.
    private func keepOff(for account: String) -> Int {
        let sequence = defaults.integer(forKey: Keys.offSequence) &+ 1
        defaults.set(sequence, forKey: Keys.offSequence)
        var kept = keptOffs()
        kept[account] = sequence
        defaults.set(kept, forKey: Keys.keptOffs)
        return sequence
    }

    /// Drops `account`'s kept OFF — only if it still carries `sequence`, when one is given.
    private func removeKeptOff(for account: String, ifSequence sequence: Int? = nil) {
        var kept = keptOffs()
        guard let current = kept[account] else { return }
        if let sequence, current != sequence { return }
        kept.removeValue(forKey: account)
        defaults.set(kept, forKey: Keys.keptOffs)
    }
}
