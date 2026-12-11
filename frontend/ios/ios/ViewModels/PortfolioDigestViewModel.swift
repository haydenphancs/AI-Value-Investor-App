//
//  PortfolioDigestViewModel.swift
//  ios
//
//  The weekly Cay AI summary of ONE portfolio (`PortfolioDigestSection`). Contract:
//  `backend/app/schemas/portfolio_digest.py`; models: `Models/PortfolioDigestModels.swift`.
//
//  Two requests, and only two:
//    * GET  `.getPortfolioDigest`      — on appear, on a portfolio switch, on a holdings edit,
//                                        on a plan / sign-in change, on pull-to-refresh, on
//                                        Retry. It only READS.
//    * POST `.generatePortfolioDigest` — ONLY from the user's tap (Generate / Generate new
//                                        summary / Try again / Allow Cay AI), never from a
//                                        load path.
//
//  ISOLATION (the owner's first concern): everything here is about ONE portfolio, the active
//  one. An answer lands only when it is the newest request's (`requestToken`), for the
//  portfolio this card shows (`targetPortfolioId`), that portfolio is STILL the active one
//  (`PortfolioStore.activePortfolioId`), and the body names it (`portfolio_id`). A switch
//  resets everything before the next read goes out, and the card draws nothing of this model
//  for a portfolio id it was not loaded for (`display(for:)`), so one portfolio's summary is
//  never painted under another's name — the same gate as `TrackingViewModel`'s insights path.
//
//  Consent: `APIClient` already sends `X-AI-Consent-Version` on every request. A tap with no
//  current consent opens `AIDataConsentView` first; a `consent_required` answer offers
//  "Allow Cay AI", which opens the same cover and then writes the summary.
//

import Foundation
import Combine
import OSLog

@MainActor
final class PortfolioDigestViewModel: ObservableObject {
    nonisolated private static let log = Logger(subsystem: "com.phan.caydex", category: "portfolio-digest")

    /// Where the card's request stands.
    enum Phase: Equatable {
        /// Nothing asked yet for this portfolio, or the answer was dropped by the gate.
        case idle
        /// A GET is on the wire and nothing for this portfolio is on screen yet.
        case loading
        /// This card's POST is on the wire.
        case generating
        /// The server said `generating`; a GET follows every `pollIntervalNanoseconds`.
        case polling
        /// The server was still writing and no read is scheduled any more (the polls ran out,
        /// or a follow-up read failed or was cancelled): "Check again", never a spinner.
        case pollExhausted
        /// `response` is the target portfolio's answer.
        case settled
        /// The read failed and there is nothing to show for this portfolio.
        case failed
    }

    /// The target portfolio's last answer (nil until one lands for it).
    @Published private(set) var response: PortfolioDigestResponseDTO?
    @Published private(set) var phase: Phase = .idle
    /// The AI-consent cover (`AIDataConsentView`). Settable: the section's presentation reset
    /// takes it down.
    @Published var isConsentPresented = false
    /// True once an answer other than `disabled` landed: the feature is switched on, so the card
    /// keeps its place while a later read is out. False → nothing is drawn until one does, so a
    /// switched-off feature never flashes a card (not even a failed read's Retry).
    @Published private(set) var featureKnownLive = false

    /// The portfolio this card shows, and its holdings when that was set (`holdingsSignature`).
    private(set) var targetPortfolioId: String?
    private var targetSignature: String?
    private var requestToken = 0
    /// A Generate tap waiting on the consent cover.
    private var pendingGenerate = false
    /// A read the load key asked for while this card's POST was on the wire (`load` skips it
    /// then). It runs once the POST's answer has landed, so a holdings write the server
    /// confirmed meanwhile is still read (`runDeferredRead`). Any read clears it.
    private var deferredRead = false
    private var pollTask: Task<Void, Never>?
    private var pollsUsed = 0
    /// Set ONLY by `mock(_:phase:)`: a preview has no active portfolio to match.
    private var pinnedForPreview = false
    private var cancellables = Set<AnyCancellable>()

    /// The server answers `generating` when the caller's wait ran out and the write goes on;
    /// it finishes under PORTFOLIO_DIGEST_DEADLINE_SECONDS (≤ 55 s), so 8 × 5 s covers it.
    nonisolated static let pollIntervalNanoseconds: UInt64 = 5_000_000_000
    nonisolated static let maxPolls = 8

    private let apiClient: APIClient
    private let portfolioStore: PortfolioStore
    private let consentStore: AIConsentStore

    init(apiClient: APIClient = .shared, portfolioStore: PortfolioStore? = nil,
         consentStore: AIConsentStore? = nil) {
        self.apiClient = apiClient
        // `.shared` is @MainActor-isolated: resolved here (this init is @MainActor), not as a
        // default argument evaluated at the call site — the TrackingViewModel pattern.
        self.portfolioStore = portfolioStore ?? PortfolioStore.shared
        self.consentStore = consentStore ?? AIConsentStore.shared
        // Re-render on every store change, so the section's load key (active portfolio, its
        // holdings) is always read fresh.
        self.portfolioStore.objectWillChange
            .sink { [weak self] _ in self?.objectWillChange.send() }
            .store(in: &cancellables)
    }

    // MARK: - What the card shows

    /// True only while this model holds the state of `portfolioId` AND it is the active
    /// portfolio. Everything the card draws goes through this.
    func isShowing(_ portfolioId: String) -> Bool {
        if pinnedForPreview { return true }
        return portfolioId == targetPortfolioId && portfolioId == portfolioStore.activePortfolioId
    }

    /// The card's state for `portfolioId`. Before this model was loaded for it (the frame
    /// between a switch and the next read), it is a placeholder, never the previous one's.
    func display(for portfolioId: String) -> PortfolioDigestDisplay {
        guard isShowing(portfolioId) else { return .loading(showsCard: featureKnownLive) }
        switch phase {
        case .idle, .loading:
            return .loading(showsCard: featureKnownLive)
        case .generating, .polling:
            return .working
        case .pollExhausted:
            return .stillWorking
        case .failed:
            return featureKnownLive ? .unavailable : .loading(showsCard: false)
        case .settled:
            guard let response else {
                return featureKnownLive ? .unavailable : .loading(showsCard: false)
            }
            // No follow-up read is scheduled in this phase, so a `generating` answer offers
            // "Check again" — never a spinner that nothing will end.
            if response.status == .generating { return .stillWorking }
            return Self.display(for: response, appConsentVersion: AIConsentStore.currentVersion)
        }
    }

    /// One answer → one card state. Pure, so the mapping is pinned without a network.
    static func display(for response: PortfolioDigestResponseDTO,
                        appConsentVersion: Int) -> PortfolioDigestDisplay {
        // A newer server's status this build cannot draw: nothing, never a Retry loop.
        if response.statusIsUnrecognised { return .hidden }
        switch response.status {
        case .disabled:
            return .hidden
        case .ready:
            guard let body = response.digest, body.hasContent else { return .unavailable }
            return .ready(body)
        case .outdated:
            guard let body = response.digest, body.hasContent else { return .notGenerated }
            return .outdated(body, response.staleReason)
        case .notGenerated:
            return .notGenerated
        case .generating:
            return .working
        case .degraded:
            return .degraded
        case .capped:
            return .capped
        case .notEnoughData:
            return .notEnoughData
        case .locked:
            return .locked
        case .consentRequired:
            // Granting THIS build's consent text helps only if it is at least the version the
            // server asks for; otherwise only an app update can.
            let needed: Int = response.minConsentVersion ?? appConsentVersion
            return .consentRequired(canGrantHere: appConsentVersion >= needed)
        case .unavailable:
            return .unavailable
        }
    }

    /// The week line under the title, only for the portfolio this model holds.
    func weekLine(for portfolioId: String) -> String? {
        guard isShowing(portfolioId) else { return nil }
        return PortfolioDigestCopy.weekLine(response?.week)
    }

    /// The section's `.task(id:)` key: a change in any part re-reads. The active portfolio and
    /// its holdings come from `PortfolioStore` (re-published through `objectWillChange`).
    ///
    /// The holdings signature follows the store's OPTIMISTIC rows, which change before the
    /// write reaches the server (and a queued write later still), so a read sent on that change
    /// can still see the old rows and answer `ready`. The confirmed-write counter changes only
    /// once the server holds the write, and nothing else changes then — so it is in the key:
    /// every confirmed write reads again (the `TrackingViewModel` snapshot rule).
    ///
    /// `refreshToken` is the host's pull-to-refresh count (`TrackingViewModel.refreshGeneration`):
    /// nothing else in the key moves on a refresh, so without it a card that failed its first
    /// read (drawn as nothing while the feature is not known to be on) stayed hidden until an
    /// edit, a switch or a relaunch (review b2 #9). A refresh only READS — `load` never
    /// generates, and skips the read while this card's POST is on the wire (`deferredRead`).
    func loadKey(portfolioId: String, tier: String, isSignedIn: Bool, refreshToken: Int) -> String {
        let active: String = portfolioStore.activePortfolioId ?? "-"
        let signature: String = holdingsSignature(of: portfolioId)
        let confirmedWrites: Int = portfolioStore.confirmedMutationCount
        return "\(portfolioId)|\(active)|\(signature)|\(confirmedWrites)|\(tier)|\(isSignedIn)|\(refreshToken)"
    }

    /// Every row as entered (ticker, shares, amount). The server's own key also hashes the
    /// entered rows, so any edit here is worth a re-read (it may answer `outdated`).
    func holdingsSignature(of portfolioId: String) -> String {
        guard let group = portfolioStore.portfolios.first(where: { $0.id == portfolioId }) else {
            return ""
        }
        let rows: [String] = group.items.map { item in
            let shares: Double = item.shares ?? -1
            let amount: Double = item.marketValue ?? -1
            return "\(item.ticker.uppercased()):\(shares):\(amount)"
        }
        return rows.sorted().joined(separator: "|")
    }

    // MARK: - Loading (reads only)

    /// Called by the section's `.task(id:)`: on appear, and whenever the load key changes.
    func load(portfolioId: String) async {
        let signature = holdingsSignature(of: portfolioId)
        if portfolioId != targetPortfolioId || signature != targetSignature {
            reset(portfolioId: portfolioId, holdingsSignature: signature)
        } else if phase == .generating {
            // This card's own POST is on the wire; its answer lands first, then this read runs
            // (a holdings write confirmed meanwhile must still be read).
            deferredRead = true
            return
        }
        guard portfolioId == portfolioStore.activePortfolioId else {
            // Not the active portfolio (the list is still landing, or it just switched): send
            // nothing. The key changes again when it becomes active.
            response = nil
            phase = .idle
            return
        }
        // A fresh read restarts the follow-up budget: a summary still being written when the
        // card comes back on screen is polled again, not left on "still being written".
        cancelPoll()
        pollsUsed = 0
        await fetch()
    }

    /// Retry / Check again: re-read this portfolio's summary. Never generates.
    func retryTapped() {
        guard let id = targetPortfolioId, id == portfolioStore.activePortfolioId,
              phase != .generating else { return }
        cancelPoll()
        pollsUsed = 0
        // A summary the server is still writing keeps its spinner while it is checked again;
        // anything else says it is checking.
        phase = response?.status == .generating ? .polling : .loading
        Task { [weak self] in
            await self?.fetch()
        }
    }

    /// Takes down the follow-up reads when the card leaves the screen. The next appearance
    /// reads again (`.task`).
    func stop() {
        cancelPoll()
    }

    private func fetch() async {
        guard let portfolioId = targetPortfolioId else { return }
        requestToken &+= 1
        let token = requestToken
        // This read is the one a load skipped during the POST may have asked for.
        deferredRead = false
        // A summary already on screen stays there while it is re-read; only an empty card
        // says it is checking, and one the server is still writing keeps its spinner.
        if response?.status == .generating {
            phase = .polling
        } else if response == nil && phase != .polling {
            phase = .loading
        }
        do {
            let answer = try await apiClient.request(
                endpoint: .getPortfolioDigest(id: portfolioId),
                responseType: PortfolioDigestResponseDTO.self
            )
            guard admit(token: token, portfolioId: portfolioId, answer: answer) else { return }
            apply(answer)
        } catch {
            guard token == requestToken else { return }
            let appError = AppError.from(error)
            if appError.isCancellation || Task.isCancelled {
                // The view went away or re-keyed; the next appearance reads again.
                phase = restingPhase
                return
            }
            Self.log.warning("portfolio digest: read failed portfolio=\(portfolioId, privacy: .public) — \(String(describing: type(of: error)), privacy: .public): \(String(describing: error), privacy: .public)")
            // Keep what this portfolio already shows; with nothing, say it could not load. A
            // follow-up read of a summary still being written that fails schedules no other
            // read, so it rests on "Check again" (`restingPhase`), never an endless spinner.
            phase = response == nil ? .failed : restingPhase
        }
    }

    /// The phase once no read is on the wire or scheduled for the answer on screen: nothing →
    /// idle; a `generating` answer → `.pollExhausted` (the "Check again" card, since no poll
    /// will end a spinner); any other answer → settled.
    private var restingPhase: Phase {
        guard let response else { return .idle }
        return response.status == .generating ? .pollExhausted : .settled
    }

    // MARK: - Generating (explicit tap only)

    /// Generate this week's summary / Generate new summary / Try again.
    func generateTapped() {
        guard canStartGenerate else { return }
        guard consentStore.hasConsented else {
            pendingGenerate = true
            isConsentPresented = true
            return
        }
        startGenerate()
    }

    /// "Allow Cay AI" on a `consent_required` card.
    func allowCayAITapped() {
        guard canStartGenerate else { return }
        pendingGenerate = true
        isConsentPresented = true
    }

    /// `AIDataConsentView` → Allow: records the consent, then writes the summary it was
    /// opened for.
    func consentAllowed() {
        consentStore.grant()
        isConsentPresented = false
        guard pendingGenerate else { return }
        pendingGenerate = false
        startGenerate()
    }

    /// `AIDataConsentView` → Not now, and the cover's dismissal by any other path (the
    /// presentation reset): nothing is sent.
    func consentClosed() {
        isConsentPresented = false
        pendingGenerate = false
    }

    private var canStartGenerate: Bool {
        guard let id = targetPortfolioId, id == portfolioStore.activePortfolioId else { return false }
        return phase != .generating && phase != .polling
    }

    private func startGenerate() {
        guard let portfolioId = targetPortfolioId else { return }
        Task { [weak self] in
            await self?.generate(portfolioId: portfolioId)
        }
    }

    private func generate(portfolioId: String) async {
        guard portfolioId == targetPortfolioId, canStartGenerate else { return }
        cancelPoll()
        pollsUsed = 0
        requestToken &+= 1
        let token = requestToken
        phase = .generating
        do {
            let answer = try await apiClient.request(
                endpoint: .generatePortfolioDigest(id: portfolioId),
                responseType: PortfolioDigestResponseDTO.self
            )
            guard admit(token: token, portfolioId: portfolioId, answer: answer) else { return }
            apply(answer)
        } catch {
            guard token == requestToken else { return }
            let appError = AppError.from(error)
            if appError.isCancellation || Task.isCancelled {
                phase = restingPhase
                return
            }
            Self.log.error("portfolio digest: generate failed portfolio=\(portfolioId, privacy: .public) — \(String(describing: type(of: error)), privacy: .public): \(String(describing: error), privacy: .public)")
            phase = response == nil ? .failed : restingPhase
            // A user-initiated action: never silent (auth.md §6).
            AppActions.shared.reportMutationFailure(
                error, action: "write this week's portfolio summary",
                signInFeature: "get a weekly portfolio summary"
            )
        }
        await runDeferredRead(portfolioId: portfolioId)
    }

    /// The read a load skipped while the POST was on the wire (`deferredRead`), run once its
    /// answer has landed — only for the portfolio this card still shows and is still active,
    /// and not while follow-up reads are already scheduled (each of those reads afresh).
    private func runDeferredRead(portfolioId: String) async {
        guard deferredRead else { return }
        deferredRead = false
        guard portfolioId == targetPortfolioId, portfolioId == portfolioStore.activePortfolioId,
              phase != .generating, phase != .polling else { return }
        await fetch()
    }

    // MARK: - The isolation gate

    /// True only for the newest request's answer about the portfolio this card shows, while
    /// it is still the active one and the body names it. Anything else is dropped (and a
    /// stale portfolio's state is cleared, never painted).
    private func admit(token: Int, portfolioId: String, answer: PortfolioDigestResponseDTO) -> Bool {
        guard token == requestToken, portfolioId == targetPortfolioId else { return false }
        guard portfolioId == portfolioStore.activePortfolioId else {
            Self.log.info("portfolio digest: dropped an answer for portfolio=\(portfolioId, privacy: .public) — no longer the active portfolio")
            response = nil
            phase = .idle
            return false
        }
        if let named = answer.portfolioId, named.lowercased() != portfolioId.lowercased() {
            Self.log.error("portfolio digest: answer names portfolio=\(named, privacy: .public) for a request about portfolio=\(portfolioId, privacy: .public) — dropped")
            response = nil
            phase = .failed
            return false
        }
        return true
    }

    private func apply(_ answer: PortfolioDigestResponseDTO) {
        response = answer
        featureKnownLive = answer.status != .disabled
        if answer.status == .generating {
            phase = .polling
            schedulePoll()
        } else {
            pollsUsed = 0
            phase = .settled
        }
    }

    // MARK: - Follow-up reads while the server writes

    private func schedulePoll() {
        pollTask?.cancel()
        guard pollsUsed < Self.maxPolls else {
            pollTask = nil
            phase = .pollExhausted
            return
        }
        pollsUsed += 1
        let token = requestToken
        pollTask = Task { [weak self] in
            do {
                try await Task.sleep(nanoseconds: PortfolioDigestViewModel.pollIntervalNanoseconds)
            } catch {
                return // cancelled: the card moved on
            }
            guard let self, token == self.requestToken else { return }
            await self.fetch()
        }
    }

    private func cancelPoll() {
        pollTask?.cancel()
        pollTask = nil
        if phase == .polling { phase = restingPhase }
    }

    private func reset(portfolioId: String, holdingsSignature: String) {
        cancelPoll()
        requestToken &+= 1
        targetPortfolioId = portfolioId
        targetSignature = holdingsSignature
        response = nil
        phase = .idle
        pollsUsed = 0
        pendingGenerate = false
        deferredRead = false
        isConsentPresented = false
    }

    // MARK: - Previews

    /// A ViewModel frozen on one answer, for previews. The preview section never loads, so no
    /// request is sent.
    static func mock(_ answer: PortfolioDigestResponseDTO, phase: Phase = .settled) -> PortfolioDigestViewModel {
        let vm = PortfolioDigestViewModel()
        vm.pinnedForPreview = true
        vm.targetPortfolioId = answer.portfolioId
        vm.response = answer
        vm.phase = phase
        vm.featureKnownLive = true
        return vm
    }

    static var mockReady: PortfolioDigestViewModel { mock(.sampleReady) }
    static var mockOutdated: PortfolioDigestViewModel { mock(.sampleOutdated) }
    static var mockWorking: PortfolioDigestViewModel { mock(.sampleReady, phase: .generating) }
    static var mockLocked: PortfolioDigestViewModel {
        mock(PortfolioDigestResponseDTO(status: .locked, portfolioId: "sample-portfolio",
                                        week: PortfolioDigestResponseDTO.sampleWeek,
                                        requiredTier: "pro"))
    }
    static var mockNotGenerated: PortfolioDigestViewModel {
        mock(PortfolioDigestResponseDTO(status: .notGenerated, portfolioId: "sample-portfolio",
                                        week: PortfolioDigestResponseDTO.sampleWeek))
    }
}
