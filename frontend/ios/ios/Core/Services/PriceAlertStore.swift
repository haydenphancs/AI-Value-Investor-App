//
//  PriceAlertStore.swift
//  ios
//
//  The ONE copy of the user's price alerts. Every surface reads this.
//
//  WHY THIS EXISTS
//  ---------------
//  TestFlight: *"Price Rules must be match with the notification icon in the ticker when they
//  set it up."* — a screenshot of ORCL holding an ACTIVE price rule in Tracking → Alerts while
//  the bell in the ORCL detail header sat as an unchanged grey outline.
//
//  It could not have been anything else: nothing in the app knew a ticker had alerts until the
//  bell was tapped. Two view models sat over one endpoint and never spoke —
//  `PriceAlertsViewModel` (per-ticker, owns the create form) and `PriceAlertRulesViewModel`
//  (the cross-ticker list, now folded into this file). `AppState` held no alert state,
//  `NotificationRepository` caches nothing, and the view model that DID know was constructed
//  inside the sheet, i.e. only after the bell was tapped.
//
//  Three defects came out of that one shape, and all three are fixed by having one array:
//    1. The header bell had no state to render.
//    2. A rule created in the bell sheet was invisible in Tracking → Alerts for up to five
//       minutes, because that tab's `loadIfStale` no-opped inside its window. The reverse
//       direction DID update (the sheet refetches on present), so it read as flaky, not stale.
//    3. The tab's caption counted ALL rules while the server quota counts only ACTIVE ones, so
//       "20 of 20" showed while a 21st was still creatable.
//
//  WHY ONE UNFILTERED FETCH IS ENOUGH
//  ----------------------------------
//  `GET /api/v1/alerts/price` returns every alert the user has and takes an OPTIONAL `ticker`
//  filter — the two surfaces were always calling the same route with one different query
//  param. And the response is small by construction: `price_alert_service.py` returns every
//  active rule and only the newest switched-off ones. So one unfiltered load answers "does THIS
//  ticker have alerts" for every ticker, in memory, for free. That is what makes a shared store
//  cheaper than the per-ticker fetch it replaces, rather than an extra cost.
//
//  Modelled on `PortfolioStore` — the same problem (one server-backed collection, several
//  screens that must agree) solved the same way. Deliberately NOT modelled on
//  `AppState.WatchlistState`, which is dead code with zero readers.
//
//  Mutation strategy, per operation and per `PortfolioStore`'s documented split:
//    - create   → SERVER-FIRST. The server mints the id, seeds `last_price` from a live quote
//                 and decides `armed`. A bell badging for an alert that was never created is a
//                 lie about a notification that will never arrive.
//    - toggle   → OPTIMISTIC, then replaced by the server row. Turning the last active alert
//                 off has to un-badge the bell immediately; the round trip stays because
//                 `armed` moves server-side too.
//    - delete   → OPTIMISTIC; a failure puts back that one row.
//  A failure never restores the whole array: another row may have changed in the meantime.
//  Nothing is written to disk, so auth.md §6's "never persist an optimistic value" holds
//  structurally rather than by discipline.
//

import Combine
import Foundation
import os

@MainActor
final class PriceAlertStore: ObservableObject {

    // MARK: - Singleton

    static let shared = PriceAlertStore()

    // MARK: - State

    enum State: Equatable {
        case loading
        case loaded
        case error(String)
        /// A stored credential that has not been validated yet. NOT `signedOut` — this user is
        /// signed in as far as they are concerned, and `AppState.requestSignIn` declines to
        /// prompt during a restore, so a Sign In button here would be inert. (auth.md §5)
        case reconnecting
        case signedOut
    }

    @Published private(set) var state: State = .loading
    /// EVERY alert, across every ticker. The per-ticker views are computed from this.
    @Published private(set) var alerts: [PriceAlertDTO] = []
    @Published private(set) var maxPerUser: Int = 20
    @Published private(set) var maxPerTicker: Int = 3

    private let repository: NotificationRepositoryProtocol
    private let log = Logger(subsystem: "com.phan.caydex", category: "price-alerts")

    /// When the last load that actually SAW the account completed. Drives `loadIfStale` so
    /// re-entering a tab does not refetch on every switch.
    private var lastLoadedAt: Date?

    /// Single-flight, as `PortfolioStore` does it: five detail screens plus the Tracking tab
    /// can all call `loadIfStale` in the same run loop.
    private var loadTask: Task<Void, Never>?

    /// Bumped by `reset()`. A load already past its `await` still runs its completion
    /// branch — cancellation alone does not stop it — so it captures this value and
    /// refuses to publish under a stale one.
    ///
    /// Without it, a fetch account A started that resolved AFTER A signed out re-filled
    /// `alerts` with A's rules and stamped `lastLoadedAt`, which then SUPPRESSED the
    /// reload that would have healed it for the next 5 minutes. Same shape as
    /// `WhaleService.identityEpoch` (auth.md §7).
    private var identityEpoch = 0

    /// Bumped when a create, toggle or delete starts and again when it settles. A list fetched
    /// across either moment may predate the change, so `performLoad` discards it: publishing it
    /// brought a deleted rule back and stamped it fresh for five minutes.
    private var mutationGeneration = 0
    private var mutationsInFlight = 0

    /// Set by `performLoad` when it discarded such a page; `load` then fetches again.
    private var reloadOwed = false
    private static let maxLoadPasses = 3

    /// Long enough that tab-flipping is free, short enough that a rule created on another
    /// device shows up without a manual pull. `nonisolated` because it is used as a DEFAULT
    /// ARGUMENT below, and a default argument is evaluated at the call site under nonisolated
    /// checking — the same rule that forces the repository to be nil-coalesced inside `init`.
    nonisolated static let stalenessWindow: TimeInterval = 5 * 60

    /// Optional + nil-coalesce: `NotificationRepository.init` is MainActor-isolated and a
    /// default argument is checked as nonisolated at the CALL SITE, so the live default is
    /// constructed here, inside this `@MainActor` init.
    init(repository: NotificationRepositoryProtocol? = nil) {
        self.repository = repository ?? NotificationRepository()
    }

    var isEmpty: Bool { alerts.isEmpty }

    // MARK: - Per-ticker reads (the bell's questions)

    /// Alerts on one ticker, as seen from a screen of `assetType`.
    ///
    /// Crypto is matched on the BARE symbol because the app carries both forms — Home hands
    /// over `BTCUSD`, search hands over `BTC`, and `CryptoDetailView` normalizes to bare. A row
    /// written by an older client as `BTCUSD` must still light the bell on `BTC`.
    ///
    /// The bare match is applied ONLY when the CALLER is a crypto screen. Since migration 160
    /// a bare `BTC` / `ETH` / `LTC` is the listed security (the Grayscale trust, the ETF), and
    /// matching every crypto row against the caller's bare symbol handed Bitcoin's rules to
    /// the BTC ETF screen: a badge on the ETF bell, Bitcoin rules listed under the ETF, the
    /// per-ticker cap reached so Add was disabled, and a delete from that sheet removing a
    /// Bitcoin alert. A non-crypto caller matches the exact symbol and skips crypto rows.
    func alerts(for ticker: String, assetType: String? = nil) -> [PriceAlertDTO] {
        let wanted = Self.normalized(ticker)
        let wantedBare = CryptoSymbol.bare(wanted)
        let callerIsCrypto = (assetType ?? "").lowercased() == "crypto"
        return alerts.filter { alert in
            let symbol = Self.normalized(alert.ticker)
            let rowIsCrypto = alert.assetType.lowercased() == "crypto"
            if callerIsCrypto {
                return rowIsCrypto && CryptoSymbol.bare(symbol) == wantedBare
            }
            return !rowIsCrypto && symbol == wanted
        }
    }

    /// What the detail-header bell renders off. ACTIVE only: a rule the user has toggled off
    /// will not fire, so badging for it would promise a notification that is not coming.
    /// The same holds for a rule the server paused because its ticker is delisted — and the
    /// row draws that rule's glyph muted, so the bell must not badge for it either. Likewise an
    /// index or commodity rule, which has no live price to fire on.
    func hasActiveAlerts(ticker: String, assetType: String? = nil) -> Bool {
        alerts(for: ticker, assetType: assetType)
            .filter { !$0.hasNoLivePrice }
            .contains { $0.isActive && !$0.isPausedForDelisting }
    }

    /// Active count — for one ticker, or for the whole account when `ticker` is nil.
    ///
    /// ACTIVE is the only correct basis, and it is what the server counts
    /// (`price_alert_service._count_for_user` filters `is_active = True`). Counting every row
    /// is what made the Tracking caption read "20 of 20" while a 21st was still creatable.
    func activeCount(ticker: String? = nil, assetType: String? = nil) -> Int {
        let pool = ticker.map { alerts(for: $0, assetType: assetType) } ?? alerts
        return pool.filter(\.isActive).count
    }

    private static func normalized(_ symbol: String) -> String {
        symbol.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
    }

    // MARK: - Loading

    func load() async {
        if let running = loadTask, !running.isCancelled {
            await running.value
            return
        }
        let task = Task {
            for _ in 0..<Self.maxLoadPasses {
                self.reloadOwed = false
                await self.performLoad()
                guard self.reloadOwed, !Task.isCancelled else { return }
            }
            self.log.info("price alerts kept changing during every load — keeping the rows on screen")
        }
        loadTask = task
        await task.value
        loadTask = nil
    }

    private func performLoad() async {
        // THREE outcomes, not two. "Not armed right now" is not the same as "signed out": a
        // restore that keeps failing backs off forever, and collapsing that into the sign-in
        // prompt is what once told a signed-in user to sign in, with their own avatar loaded
        // above it.
        //
        // All three are decided from the OUTCOME of the request, never from a pre-flight
        // `auth.status` read (the shape of `HomeDashboardViewModel.performLoad`). This used to
        // open with `guard AppActions.shared.isSignedIn`, and `performRestore` arms the stored
        // token while the status still reads `.restoring` — at launch and on every heal — so
        // that guard refused an ARMED request that would have succeeded. `GET /alerts/price` is
        // `.signInRequired`, so an UNARMED call is refused by `APIClient.buildRequest` before
        // any I/O and arrives typed as `AppError.signInRequired`.

        // With no rows on the screen this is a first load again, and it says so: Alerts waits for
        // these rows to take their places, and took the notice of the last failure for them.
        if state != .loaded { state = .loading }
        let generation = mutationGeneration
        let epoch = identityEpoch
        do {
            let page = try await repository.fetchPriceAlerts(ticker: nil)
            // Only over rows already on screen: with none, even a page that may be one change
            // behind beats a spinner, and the mutation's own settle corrects it.
            if epoch == identityEpoch, state == .loaded,
               generation != mutationGeneration || mutationsInFlight > 0 {
                reloadOwed = true
                return
            }
            // The session that asked for these is over — publishing them would show the
            // previous account's alerts AND stamp them fresh, blocking the heal.
            guard epoch == identityEpoch else { return }
            alerts = page.items
            maxPerUser = page.maxPerUser
            maxPerTicker = page.maxPerTicker
            state = .loaded
            lastLoadedAt = Date()
        } catch {
            // Before the refusal arm too: a refusal asked for under the previous identity must
            // not gate the next account's list.
            guard epoch == identityEpoch else { return }
            let appError = AppError.from(error)
            // Signed out and broken must not look alike: one wants a Sign In button, the other
            // Try Again, and "you have no price alerts" over an auth refusal is a lie.
            if case .signInRequired = appError {
                // No token armed, so APIClient refused before any I/O. "Reconnecting…" for a
                // stored credential that is healing (auth.md §5), the sign-in prompt otherwise.
                alerts = []
                let reconnecting = AppActions.shared.isRestoringSession
                state = reconnecting ? .reconnecting : .signedOut
                // A pass that never saw the account is NEVER fresh — otherwise the staleness
                // window suppresses the very reload that heals the gate.
                lastLoadedAt = nil
                // The designed path while no credential is armed — info, not a failure.
                log.info("load price alerts refused — no armed credential (reconnecting: \(reconnecting, privacy: .public))")
                return
            }
            // A failure that is never logged is diagnosed from nothing. Type + operation, so
            // it is greppable without a repro.
            log.error("load price alerts failed: \(String(describing: type(of: error))): \(appError.message, privacy: .public)")
            // NEVER an empty string. `AppError.message` passes some backend messages through
            // verbatim (`.apiError`, `.validationFailed`), and an empty one rendered as a bare
            // warning triangle over a "Try Again" button with no sentence at all — observed
            // live on this screen.
            let text = appError.message.trimmingCharacters(in: .whitespacesAndNewlines)
            state = .error(text.isEmpty ? "We couldn't load your price alerts." : text)
            alerts = []
            // A pass that never saw the account is NEVER fresh — otherwise the staleness
            // window suppresses the very reload that heals it once the user signs in.
            lastLoadedAt = nil
        }
    }

    /// Reload only if the last successful load has aged out, so tab re-entry and opening a
    /// second detail screen are both free.
    func loadIfStale(maxAge: TimeInterval = PriceAlertStore.stalenessWindow) async {
        if let last = lastLoadedAt, Date().timeIntervalSince(last) < maxAge { return }
        await load()
    }

    // MARK: - Mutate

    /// SERVER-FIRST. Returns true on success so the caller can clear its draft.
    @discardableResult
    func create(
        ticker: String,
        kind: PriceAlertKind,
        threshold: Double,
        assetType: String,
        repeatMode: PriceAlertRepeat
    ) async -> Bool {
        // Same epoch discipline as `performLoad`: a mutation that resolves after `reset()`
        // (sign-out mid-request) must not publish the ended session's row — or its revert
        // snapshot, or a toast about it — into the next account's list (auth.md §7).
        let epoch = identityEpoch
        beginMutation()
        defer { endMutation() }
        do {
            let created = try await repository.createPriceAlert(
                ticker: ticker,
                kind: kind,
                threshold: threshold,
                assetType: assetType,
                repeatMode: repeatMode
            )
            guard epoch == identityEpoch else { return false }
            // A load that landed first may already hold it.
            alerts.removeAll { $0.id == created.id }
            alerts.insert(created, at: 0)
            state = .loaded
            return true
        } catch {
            guard epoch == identityEpoch else { return false }
            // Never a bare `try?` and never a DEBUG-only print: a user-initiated mutation
            // that fails silently looks like a UI glitch and leaves no trace anywhere.
            AppActions.shared.reportMutationFailure(
                AppError.from(error), action: "create that price alert"
            )
            return false
        }
    }

    /// OPTIMISTIC. The bell has to stop badging the instant the last active rule is switched
    /// off — waiting for the round trip leaves the toggle and the bell disagreeing on screen.
    func toggleActive(_ alert: PriceAlertDTO) async {
        let epoch = identityEpoch
        beginMutation()
        defer { endMutation() }
        applyIsActive(!alert.isActive, to: alert.id)
        do {
            let updated = try await repository.updatePriceAlert(
                id: alert.id, threshold: nil, isActive: !alert.isActive, repeatMode: nil
            )
            guard epoch == identityEpoch else { return }
            // The server row, not our guess: `armed` also changes server-side when a rule is
            // re-enabled, and showing a stale one is how "my alert never fires" becomes
            // unexplainable.
            replace(updated)
        } catch {
            // The revert arm is the one that bleeds: putting a pre-sign-out row back into
            // the next account's (empty) list is a cross-account leak.
            guard epoch == identityEpoch else { return }
            // THIS row only — a whole-array snapshot undid a second change made meanwhile.
            applyIsActive(alert.isActive, to: alert.id)
            AppActions.shared.reportMutationFailure(
                AppError.from(error),
                action: alert.isActive ? "turn off that alert" : "turn on that alert"
            )
        }
    }

    func delete(_ alert: PriceAlertDTO) async {
        // Optimistic in MEMORY only — nothing is persisted before the server confirms, so a
        // kill mid-request cannot make a deletion the server never received durable.
        let epoch = identityEpoch
        beginMutation()
        defer { endMutation() }
        let removedAt = alerts.firstIndex { $0.id == alert.id }
        alerts.removeAll { $0.id == alert.id }
        do {
            _ = try await repository.deletePriceAlert(id: alert.id)
            guard epoch == identityEpoch else { return }
            // Again: a first load can land mid-request with the row still in it.
            alerts.removeAll { $0.id == alert.id }
        } catch {
            guard epoch == identityEpoch else { return }
            // THIS row only, where it was. Nil = an earlier tap already removed it.
            if let removedAt, !alerts.contains(where: { $0.id == alert.id }) {
                alerts.insert(alert, at: min(removedAt, alerts.count))
            }
            AppActions.shared.reportMutationFailure(
                AppError.from(error), action: "delete that price alert"
            )
        }
    }

    /// auth.md §7 — this list is the caller's own data and must not survive a session end.
    /// Called from `AppState.discardDataForEndedSession()`, beside `PortfolioStore.shared.reset()`.
    func reset() {
        // Bump FIRST, so a load already past its `await` fails its epoch check below and
        // cannot re-publish the ended session's alerts after this clears them.
        identityEpoch &+= 1
        loadTask?.cancel()
        loadTask = nil
        alerts = []
        maxPerUser = 20
        maxPerTicker = 3
        lastLoadedAt = nil
        state = .loading
    }

    // MARK: - Private

    private func beginMutation() {
        mutationGeneration &+= 1
        mutationsInFlight += 1
    }

    /// Always paired with `beginMutation` by a `defer`, so `reset()` must not zero the count.
    private func endMutation() {
        mutationGeneration &+= 1
        mutationsInFlight -= 1
    }

    private func replace(_ updated: PriceAlertDTO) {
        if let index = alerts.firstIndex(where: { $0.id == updated.id }) {
            alerts[index] = updated
        }
    }

    private func applyIsActive(_ isActive: Bool, to id: String) {
        guard let index = alerts.firstIndex(where: { $0.id == id }) else { return }
        alerts[index] = alerts[index].withIsActive(isActive)
    }
}
