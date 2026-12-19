//
//  PersonalizationConsentStore.swift
//  ios
//
//  The last answer the server gave about "Personalized Explanations", kept on the device so
//  the Settings switch can be drawn in its true position on the FIRST frame.
//
//  Without it the switch started at its hard-coded Off and slid to On when the request landed,
//  on every single visit: a control that moves by itself, over a consent record.
//
//  This is a display cache, never the gate. The server still decides whether a profile is
//  applied (`consented_at`), and every visit re-reads it. One shared instance, so a save in
//  Learning Preferences or on the paywall is already reflected when Settings is drawn again.
//
//  Keyed by no user id, so it ends with the session (`AppState.discardDataForEndedSession`).
//

import Combine
import Foundation

@MainActor
final class PersonalizationConsentStore: ObservableObject {
    static let shared = PersonalizationConsentStore()

    nonisolated struct Snapshot: Codable, Equatable, Sendable {
        /// The reader has consented (mirrors the server's `consented_at`).
        var isOn: Bool
        /// Cay AI is actually using the answers.
        var isApplied: Bool
        /// The plan that would unlock it, or nil when the plan is not what stops it.
        var requiredTier: String?
        var hasPreferences: Bool
        var wouldPersonalize: Bool
    }

    /// nil = this device has no answer yet. Never "off".
    @Published private(set) var snapshot: Snapshot?

    private static let key = "personalization_consent_snapshot"
    private let defaults: UserDefaults
    /// Moves whenever a write starts or lands, and when the session ends. A read that began
    /// before that is older than what is stored and is dropped (a GET overtaken by the user's
    /// own tap would otherwise flip the switch back).
    private var generation: UInt64 = 0
    private var isPrefetching = false

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        // An unreadable value is "no answer yet", which shows the checking state.
        snapshot = defaults.data(forKey: Self.key)
            .flatMap { try? JSONDecoder().decode(Snapshot.self, from: $0) }
    }

    /// Call before a GET and hand the result to `recordRead`.
    func readToken() -> UInt64 { generation }

    /// Call before a PUT: every read already in flight is now out of date.
    func beginWrite() -> UInt64 {
        generation &+= 1
        return generation
    }

    /// Store a GET's answer. False when a newer write or a session end overtook it.
    @discardableResult
    func recordRead(_ dto: InvestorProfileDTO, token: UInt64) -> Bool {
        guard token == generation else { return false }
        store(dto)
        return true
    }

    /// Store a PUT's answer. False when the session ended (or another write began) meanwhile.
    @discardableResult
    func recordWrite(_ dto: InvestorProfileDTO, token: UInt64) -> Bool {
        guard token == generation else { return false }
        generation &+= 1
        store(dto)
        return true
    }

    func clearForEndedSession() {
        generation &+= 1
        snapshot = nil
        defaults.removeObject(forKey: Self.key)
    }

    /// Ask once, from the screen before Settings, when this device has no answer yet. A failure
    /// is only logged: Settings asks again and reports its own.
    func prefetchIfUnknown(apiClient: APIClient = .shared) async {
        guard snapshot == nil, !isPrefetching else { return }
        isPrefetching = true
        defer { isPrefetching = false }
        let token = readToken()
        do {
            let dto = try await apiClient.request(
                endpoint: .getMyInvestorProfile,
                responseType: InvestorProfileDTO.self
            )
            recordRead(dto, token: token)
        } catch {
            guard !Task.isCancelled else { return }
            Analytics.shared.track(.backgroundSyncFailed, [
                "op": .string("personalization_consent_prefetch"),
                "code": .string(AppError.from(error).analyticsCode),
            ])
        }
    }

    private func store(_ dto: InvestorProfileDTO) {
        let next = Snapshot(
            isOn: dto.consentedAt != nil,
            isApplied: dto.applied,
            requiredTier: dto.requiredTier,
            hasPreferences: !dto.isEmpty,
            wouldPersonalize: dto.wouldPersonalize
        )
        guard next != snapshot else { return }
        snapshot = next
        if let data = try? JSONEncoder().encode(next) { defaults.set(data, forKey: Self.key) }
    }
}
