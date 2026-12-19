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
//    * POST `.generatePortfolioDigest` — the summary is written by the server every Saturday
//                                        morning (owner 2026-12-13: "Saturday morning, no
//                                        button"), so the card has no Generate button. The app
//                                        writes only the FIRST one ("Write their first one right
//                                        away"): `autoWriteIfDue` after a read that found no
//                                        summary for this week, once per portfolio-week per app
//                                        run, with the current Cay AI permission — and right
//                                        after the user taps Allow Cay AI on the card.
//
//  ISOLATION (the owner's first concern): everything here is about ONE portfolio, the active
//  one. An answer lands only when it is the newest request's (`requestToken`), for the
//  portfolio this card shows (`targetPortfolioId`), that portfolio is STILL the active one
//  (`PortfolioStore.activePortfolioId`), and the body names it (`portfolio_id`). A switch
//  resets everything before the next read goes out, and the card draws nothing of this model
//  for a portfolio id it was not loaded for (`display(for:)`), so one portfolio's summary is
//  never painted under another's name — the same gate as `TrackingViewModel`'s insights path.
//
//  Consent: `APIClient` already sends `X-AI-Consent-Version` on every request. With no current
//  consent (v5) nothing is written: a week with no summary, and a `consent_required` answer,
//  offer "Allow Cay AI", which opens `AIDataConsentView` and then writes the summary.
//
//  A shown summary is never replaced by a refusal: a `capped`, `degraded` or `unavailable`
//  answer keeps it on screen (`keepsShownSummary`) — the "limit is reached" card that replaced
//  the owner's summary on 2026-12-13 cannot come back. "Shown" is `lastShownSummary`, the last
//  summary drawn for THIS portfolio, which a `generating` answer does not overwrite: the
//  automatic first write answers `generating` over last week's summary, and a follow-up read
//  answering `unavailable` (or polls that run out) brings that summary back, never an error card.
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
    /// The last answer that drew a summary (`drawsSummary`: ready / outdated with content) for
    /// the portfolio this card shows. A `generating` answer leaves it as it is (the summary it
    /// replaced comes back if the write ends in a refusal, a failed read or run-out polls); any
    /// other answer that replaces it clears it, and so does every path that clears `response`
    /// (a portfolio switch, a dropped answer), so one portfolio's summary is never kept for
    /// another. Written only alongside `response`, which publishes the change.
    private var lastShownSummary: PortfolioDigestResponseDTO?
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
    /// An Allow Cay AI tap waiting on the consent cover: the summary is written once it is allowed.
    private var pendingGenerate = false
    /// The portfolio-weeks this app run already tried to write automatically
    /// (`autoWriteKey`). Static: the card's model is rebuilt on every remount, the app run is not.
    private static var autoWritesTried = Set<String>()
    /// The portfolio-weeks a write answered `capped` in this app run (`autoWriteKey`), recorded
    /// in `generate` before the isolation gate. Only the POST answers `capped`; a later read of
    /// the same week answers `none`, and the card must not promise that portfolio a Saturday
    /// summary again (2026-12-14 review).
    private static var cappedWeeks = Set<String>()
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
        // The card's state reads the permission (`display(for:)`): re-render when it changes.
        self.consentStore.objectWillChange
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
    /// Where the card would say "couldn't be loaded" or "still being written", a summary this
    /// portfolio already showed (`lastShownSummary`) is drawn instead (`keptSummaryDisplay`).
    func display(for portfolioId: String) -> PortfolioDigestDisplay {
        guard isShowing(portfolioId) else { return .loading(showsCard: featureKnownLive) }
        return onScreen().display
    }

    /// The card `display(for:)` draws and the answer it comes from: the kept summary where the
    /// phase would say "couldn't be loaded" / "still being written", else the last admitted
    /// answer. The week line reads the same answer, so a kept (earlier) summary never sits
    /// under this week's date. Called only behind the `isShowing` gate.
    private func onScreen() -> (display: PortfolioDigestDisplay, answer: PortfolioDigestResponseDTO?) {
        let state: PortfolioDigestDisplay = phaseDisplay()
        switch state {
        case .unavailable, .stillWorking:
            if let kept = keptSummaryDisplay() { return (kept, lastShownSummary) }
            return (state, response)
        case .working:
            // The spinner for a write has a week line only when the answer on hand is that
            // write's own (`generating`, this week); before it lands `response` is still the
            // earlier week's answer the write was started from.
            return (state, response?.status == .generating ? response : nil)
        default:
            return (state, response)
        }
    }

    /// The card's state from the phase and the last admitted answer alone (`display(for:)`
    /// applies the kept summary over it). Called only behind `display(for:)`'s gate.
    private func phaseDisplay() -> PortfolioDigestDisplay {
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
            let drawn: PortfolioDigestDisplay = Self.display(
                for: response, appConsentVersion: AIConsentStore.currentVersion,
                hasCurrentConsent: consentStore.hasConsented
            )
            // A week a write was refused for (`capped`) reads back as `none`: still no promise.
            if case .notGenerated = drawn, isCappedThisWeek() { return .noSummaryThisWeek }
            return drawn
        }
    }

    /// This card's portfolio-week answered `capped` earlier in this app run (`cappedWeeks`).
    private func isCappedThisWeek() -> Bool {
        guard let portfolioId = targetPortfolioId else { return false }
        return Self.cappedWeeks.contains(Self.autoWriteKey(portfolioId: portfolioId, now: Date()))
    }

    /// `lastShownSummary` as the card drew it (`.ready` / `.outdated`), or nil when this
    /// portfolio has no summary to keep (or the current permission would not draw it).
    private func keptSummaryDisplay() -> PortfolioDigestDisplay? {
        guard let lastShownSummary else { return nil }
        let kept: PortfolioDigestDisplay = Self.display(
            for: lastShownSummary, appConsentVersion: AIConsentStore.currentVersion,
            hasCurrentConsent: consentStore.hasConsented
        )
        switch kept {
        case .ready, .outdated: return kept
        default: return nil
        }
    }

    /// One answer → one card state. Pure, so the mapping is pinned without a network.
    /// `hasCurrentConsent` false: a week with no summary of its own offers "Allow Cay AI" (the
    /// app writes nothing without it, and neither does the Saturday job).
    static func display(for response: PortfolioDigestResponseDTO,
                        appConsentVersion: Int,
                        hasCurrentConsent: Bool) -> PortfolioDigestDisplay {
        // A newer server's status this build cannot draw: nothing, never a Retry loop.
        if response.statusIsUnrecognised { return .hidden }
        switch response.status {
        case .disabled:
            return .hidden
        case .ready:
            guard let body = response.digest, body.hasContent else { return .unavailable }
            return .ready(body)
        case .outdated:
            let earlierWeek: Bool = response.staleReason == .newWeek
            guard let body = response.digest, body.hasContent else {
                return hasCurrentConsent ? .notGenerated : .consentRequired(canGrantHere: true)
            }
            if earlierWeek && !hasCurrentConsent { return .consentRequired(canGrantHere: true) }
            return .outdated(body, response.staleReason)
        case .notGenerated:
            return hasCurrentConsent ? .notGenerated : .consentRequired(canGrantHere: true)
        case .generating:
            return .working
        case .degraded:
            // A write that failed: no button (owner 2026-12-13), the next summary is
            // Saturday's. A summary already on screen never gets here (`keepsShownSummary`).
            return .notGenerated
        case .capped:
            // The account's weekly limit. The Saturday job writes at most a set number of
            // portfolios an account-week, so a portfolio past it is capped EVERY week: a line
            // that promises nothing (never "Saturday", never "limit reached" — owner 2026-12-13).
            return .noSummaryThisWeek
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
        return PortfolioDigestCopy.weekLine(onScreen().answer?.week)
    }

    /// The rating changes of the summary on screen, for the Snapshots card ("Recent changes"), or
    /// nil while this card draws no summary. Same gate and same answer as the card itself.
    func ratingChanges(for portfolioId: String) -> PortfolioRatingChanges? {
        guard isShowing(portfolioId) else { return nil }
        let shown = onScreen()
        let week: String? = PortfolioDigestCopy.weekLine(shown.answer?.week)
        switch shown.display {
        case .ready(let digest):
            return PortfolioRatingChanges(portfolioId: portfolioId, digest: digest, weekText: week,
                                          staleReason: nil)
        case .outdated(let digest, let reason):
            return PortfolioRatingChanges(portfolioId: portfolioId, digest: digest, weekText: week,
                                          staleReason: reason)
        default:
            return nil
        }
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
            lastShownSummary = nil
            phase = .idle
            return
        }
        // A fresh read restarts the follow-up budget: a summary still being written when the
        // card comes back on screen is polled again, not left on "still being written".
        cancelPoll()
        pollsUsed = 0
        await fetch()
        autoWriteIfDue(portfolioId: portfolioId)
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

    // MARK: - Writing (the first one only; Saturday's are the server's)

    /// "Write their first one right away" (owner 2026-12-13): after a load's read, a week with no
    /// summary of its own (`wantsFirstWrite`) is written once per portfolio-week per app run, and
    /// only with the current Cay AI permission (otherwise the card offers Allow Cay AI). A pull
    /// to refresh, a remount or a Retry never writes it twice; a failed or refused write waits for
    /// Saturday's (or the next app run). A summary written before a holdings change is NOT
    /// rewritten: next Saturday's uses the new holdings.
    private func autoWriteIfDue(portfolioId: String) {
        guard portfolioId == targetPortfolioId, portfolioId == portfolioStore.activePortfolioId,
              phase == .settled, let response, Self.wantsFirstWrite(response),
              consentStore.hasConsented else { return }
        let key: String = Self.autoWriteKey(portfolioId: portfolioId, now: Date())
        guard !Self.autoWritesTried.contains(key) else { return }
        startGenerate(userInitiated: false)
    }

    /// No summary for this week: none at all, or only an earlier week's. Pure.
    nonisolated static func wantsFirstWrite(_ response: PortfolioDigestResponseDTO) -> Bool {
        switch response.status {
        case .notGenerated: return true
        case .outdated: return response.staleReason == .newWeek
        default: return false
        }
    }

    /// One key per portfolio per summary week. The week flips Saturday 00:00 New York time (the
    /// server's `covered_week`), so the key is the date of the latest Saturday there. Pure.
    nonisolated static func autoWriteKey(portfolioId: String, now: Date) -> String {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "America/New_York") ?? TimeZone.current
        let weekday: Int = calendar.component(.weekday, from: now)   // Sunday 1 … Saturday 7
        let sinceSaturday: Int = weekday % 7                          // Saturday 0 … Friday 6
        let dayStart: Date = calendar.startOfDay(for: now)
        let saturday: Date = calendar.date(byAdding: .day, value: -sinceSaturday, to: dayStart) ?? dayStart
        let parts = calendar.dateComponents([.year, .month, .day], from: saturday)
        let stamp = String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
        return "\(portfolioId.lowercased())|\(stamp)"
    }

    /// A shown summary stays on screen when the next answer has nothing better: a refused
    /// (`capped`), failed (`degraded`) or unreachable (`unavailable`) answer never replaces it.
    /// `shown` is `lastShownSummary` (never `response`, which a `generating` answer replaces).
    /// Pure.
    nonisolated static func keepsShownSummary(shown: PortfolioDigestResponseDTO?,
                                              answer: PortfolioDigestResponseDTO) -> Bool {
        guard let shown, drawsSummary(shown) else { return false }
        switch answer.status {
        case .capped, .degraded, .unavailable: return true
        default: return false
        }
    }

    /// An answer that draws a summary: `ready` or `outdated`, with content. Pure.
    nonisolated static func drawsSummary(_ response: PortfolioDigestResponseDTO) -> Bool {
        (response.status == .ready || response.status == .outdated)
            && response.digest?.hasContent == true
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
        // Insights is on (this card shows only then): Saturday's summaries start for the account.
        PortfolioDigestScheduleSync.shared.permissionGranted()
        isConsentPresented = false
        guard pendingGenerate else { return }
        pendingGenerate = false
        startGenerate(userInitiated: true)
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

    private func startGenerate(userInitiated: Bool) {
        guard let portfolioId = targetPortfolioId, canStartGenerate else { return }
        // Counted before the request goes out: whatever it answers, this app run does not
        // write this portfolio-week again on its own.
        Self.autoWritesTried.insert(Self.autoWriteKey(portfolioId: portfolioId, now: Date()))
        Task { [weak self] in
            await self?.generate(portfolioId: portfolioId, userInitiated: userInitiated)
        }
    }

    private func generate(portfolioId: String, userInitiated: Bool) async {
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
            // A refusal counts for this portfolio-week even when the card moved on meanwhile (a
            // portfolio switch or holdings edit drops the answer below): this app run never
            // POSTs that week again, so the record must not depend on the answer being drawn.
            if answer.status == .capped {
                Self.cappedWeeks.insert(Self.autoWriteKey(portfolioId: portfolioId, now: Date()))
            }
            guard admit(token: token, portfolioId: portfolioId, answer: answer) else { return }
            apply(answer)
        } catch {
            guard token == requestToken else { return }
            let appError = AppError.from(error)
            if appError.isCancellation || Task.isCancelled {
                phase = restingPhase
                return
            }
            Self.log.error("portfolio digest: generate failed portfolio=\(portfolioId, privacy: .public) userInitiated=\(userInitiated, privacy: .public) — \(String(describing: type(of: error)), privacy: .public): \(String(describing: error), privacy: .public)")
            phase = response == nil ? .failed : restingPhase
            // After the user's Allow Cay AI tap: never silent (auth.md §6). The automatic first
            // write is not the user's action: logged above, and the card keeps what it shows.
            if userInitiated {
                AppActions.shared.reportMutationFailure(
                    error, action: "write this week's portfolio summary",
                    signInFeature: "get a weekly portfolio summary"
                )
            }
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
            lastShownSummary = nil
            phase = .idle
            return false
        }
        if let named = answer.portfolioId, named.lowercased() != portfolioId.lowercased() {
            Self.log.error("portfolio digest: answer names portfolio=\(named, privacy: .public) for a request about portfolio=\(portfolioId, privacy: .public) — dropped")
            response = nil
            lastShownSummary = nil
            phase = .failed
            return false
        }
        return true
    }

    private func apply(_ answer: PortfolioDigestResponseDTO) {
        featureKnownLive = answer.status != .disabled
        if Self.keepsShownSummary(shown: lastShownSummary, answer: answer) {
            Self.log.info("portfolio digest: kept the shown summary over a \(answer.status.rawValue, privacy: .public) answer portfolio=\(self.targetPortfolioId ?? "-", privacy: .public)")
            // The summary is the answer on screen again (a `generating` answer may have
            // replaced it while the write ran); the refusal itself is never kept.
            response = lastShownSummary
            pollsUsed = 0
            phase = .settled
            return
        }
        response = answer
        if Self.drawsSummary(answer) {
            lastShownSummary = answer
        } else if answer.status != .generating {
            // What the card says now (locked, Allow Cay AI, no summary yet, …) replaces the
            // summary: nothing is kept for it. A `generating` answer keeps it.
            lastShownSummary = nil
        }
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
        lastShownSummary = nil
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
    static var mockCapped: PortfolioDigestViewModel {
        mock(PortfolioDigestResponseDTO(status: .capped, portfolioId: "sample-portfolio",
                                        week: PortfolioDigestResponseDTO.sampleWeek))
    }
}
