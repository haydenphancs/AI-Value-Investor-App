//
//  OnboardingViewModel.swift
//  ios
//
//  Owns the first-run ticker capture.
//
//  DESIGN RULE: onboarding may never trap or stall the user. Every network call here
//  is best-effort and OPTIMISTIC — a tap toggles local selection instantly and the
//  backend write happens behind it. If the write fails, the user still reaches the
//  app and the chip stays ticked, but NOTHING sends that pick again by itself. So the
//  last page names what is not there and offers it again (`pickSummary`), and a failure
//  after that is reported once the pages are gone. Blocking a first-run screen on a flaky
//  connection is a far worse outcome than a watchlist that is one ticker short.
//

import Combine
import Foundation

@MainActor
final class OnboardingViewModel: ObservableObject {

    /// Tickers the user has selected, in tap order.
    @Published private(set) var selected: [String] = []
    /// Symbols added via search that aren't in the suggested grid, so they can be
    /// rendered as extra chips.
    @Published private(set) var extraSuggestions: [OnboardingTicker] = []
    @Published var showSearch = false

    /// The last write per ticker, so the next tap on it waits for the answer: what THIS visit put on
    /// the account, nil when the ticker was there before.
    ///
    /// Only that may be deleted by an un-tap. These pages also show on a new phone of an account that
    /// has its lists already: there the second tap on Apple took it out of every portfolio, with the
    /// amount typed for it (2026-12-27).
    private var writes: [String: Task<WatchlistAddResponseDTO?, Never>] = [:]

    /// What became of each pick, for the last page. The chip stays ticked whatever this says.
    private enum SaveState { case saving, saved, failed(Error) }
    @Published private var saveStates: [String: SaveState] = [:]
    /// The asset class each pick was sent with, so "Try Again" sends the same one. None: undeclared
    /// (see `toggle`).
    private var declaredTypes: [String: String] = [:]
    /// Tickers that an un-tap leaves alone although they may be there, each with what to say then: the
    /// answer to the save was lost, or another group had the ticker already.
    private var unconfirmed: [String: Error] = [:]
    /// Un-taps that could not take the ticker back, each with why.
    private var removeErrors: [String: Error] = [:]
    /// The save of the answers. Its value is why they are not saved, nil once they are.
    private var preferencesSave: Task<Error?, Never>?

    private let apiClient: APIClient

    init(apiClient: APIClient = .shared) {
        self.apiClient = apiClient
    }

    /// A deliberately broad, recognisable starter set — large caps across sectors plus
    /// crypto — so almost any user finds something they care about without searching.
    /// Not a recommendation list, and never presented as one.
    static let suggestions: [OnboardingTicker] = [
        OnboardingTicker(symbol: "AAPL", name: "Apple"),
        OnboardingTicker(symbol: "NVDA", name: "NVIDIA"),
        OnboardingTicker(symbol: "MSFT", name: "Microsoft"),
        OnboardingTicker(symbol: "TSLA", name: "Tesla"),
        OnboardingTicker(symbol: "AMZN", name: "Amazon"),
        OnboardingTicker(symbol: "GOOGL", name: "Alphabet"),
        OnboardingTicker(symbol: "META", name: "Meta"),
        OnboardingTicker(symbol: "BTC", name: "Bitcoin"),
        OnboardingTicker(symbol: "AMD", name: "AMD"),
        OnboardingTicker(symbol: "COST", name: "Costco"),
        OnboardingTicker(symbol: "JPM", name: "JPMorgan"),
        OnboardingTicker(symbol: "DIS", name: "Disney"),
    ]

    /// The suggestions that are coins. Sent undeclared, the server stores one as its pair (BTC →
    /// BTCUSD); a bare BTC in a list is the Grayscale ETF.
    private static let coinSuggestions: Set<String> = ["BTC"]

    var allChips: [OnboardingTicker] { Self.suggestions + extraSuggestions }

    func isSelected(_ symbol: String) -> Bool {
        selected.contains(symbol.uppercased())
    }

    /// Toggle a ticker. Local state updates immediately; the backend follows.
    func toggle(_ ticker: OnboardingTicker) {
        let symbol = ticker.symbol.uppercased()
        if let idx = selected.firstIndex(of: symbol) {
            selected.remove(at: idx)
            self.remove(symbol)
        } else {
            selected.append(symbol)
            Analytics.shared.track(.watchlistAdded, ["ticker": .string(symbol)])
            // UNDECLARED on purpose for the curated chips: "BTC — Bitcoin" (above) relies
            // on the backend's nil→coin rule to land as BTCUSD. Every other chip is an
            // equity whose bare symbol names no coin, so nil resolves to the stock.
            self.add(symbol, assetType: nil)
        }
    }

    /// A result chosen from the search sheet. Adds a chip so the choice is visible
    /// alongside the suggestions rather than vanishing into an invisible count.
    ///
    /// `assetType` defaults to "stock" because `TargetSearchSheet` filters its results to
    /// equities (`type == "stock"`) — and an equity picked from search must be DECLARED:
    /// sent undeclared, "LTC" (LTC Properties), "BCH" (Banco de Chile), "ATOM" (Atomera),
    /// "LINK" (Interlink) and "SOL" (Emeren) are resolved toward the coin by the backend
    /// and stored as Litecoin / Bitcoin Cash / Cosmos / Chainlink / Solana.
    func addFromSearch(symbol: String, name: String, assetType: String? = "stock") {
        let upper = symbol.uppercased()
        guard !upper.isEmpty else { return }
        if !allChips.contains(where: { $0.symbol == upper }) {
            extraSuggestions.append(OnboardingTicker(symbol: upper, name: name))
        }
        guard !isSelected(upper) else { return }
        selected.append(upper)
        Analytics.shared.track(.watchlistAdded, ["ticker": .string(upper)])
        self.add(upper, assetType: assetType ?? "stock")
    }

    // MARK: - Learning preferences
    //
    // Captured on EVERY tier, applied only on Pro/Max (the server decides and says so in
    // the response). Free users get their answers acknowledged rather than a control that
    // silently does nothing.
    //
    // ⚠️ Content preferences ONLY — no finances, risk tolerance, time horizon, tax
    // situation or goals. That omission is what keeps the app's output impersonal; see
    // InvestorProfileModels.swift. Do not add a risk-tolerance step to this screen.

    @Published var experienceLevel: InvestorExperienceLevel?
    @Published var explanationStyle: InvestorExplanationStyle?
    @Published private(set) var topics: [InvestorTopic] = []

    /// Nothing here is required — every preference step is skippable, and a half-filled
    /// profile is more useful than none.
    var hasAnyPreference: Bool {
        experienceLevel != nil || explanationStyle != nil || !topics.isEmpty
    }

    func isTopicSelected(_ topic: InvestorTopic) -> Bool { topics.contains(topic) }

    /// Toggle a topic chip. Local only — the whole profile is saved once, at the end,
    /// rather than one PUT per tap (unlike the tickers, which are individually
    /// meaningful server-side).
    func toggleTopic(_ topic: InvestorTopic) {
        if let idx = topics.firstIndex(of: topic) {
            topics.remove(at: idx)
        } else {
            topics.append(topic)
        }
    }

    /// Persist the profile. Best-effort and fire-and-forget, per this file's rule: a
    /// failed write must never hold up first run. Skipped entirely when the user
    /// answered nothing, so a straight "Skip" doesn't write an all-defaults row that
    /// would then read back as `has_profile: true`.
    func savePreferences() {
        guard hasAnyPreference else { return }
        let body = UpdateInvestorProfileBody(
            experienceLevel: experienceLevel,
            explanationStyle: explanationStyle,
            topics: topics.isEmpty ? nil : topics
        )
        preferencesSave = Task { await self.putProfile(body) }
    }

    /// nil once the answers are saved, otherwise why they are not (`reportFailuresAfterLeaving`).
    private func putProfile(_ body: UpdateInvestorProfileBody) async -> Error? {
        do {
            try await apiClient.request(endpoint: .updateMyInvestorProfile(body: body))
            return nil
        } catch {
            // Same posture as the watchlist writes above: non-fatal, not rolled back,
            // but release-visible. A systematically failing profile write would leave
            // the personalization feature with no data and no signal that it is empty.
            Analytics.shared.track(.backgroundSyncFailed, [
                "op": .string("onboarding_investor_profile"),
                "code": .string(AppError.from(error).analyticsCode),
            ])
            #if DEBUG
            print("⚠️ [Onboarding] investor profile save failed: \(error)")
            #endif
            return error
        }
    }

    func trackCompleted() {
        Analytics.shared.track(.onboardingCompleted, [
            "count": .int(keptCount),
            "prefs": .int(answeredPreferenceCount),
        ])
    }

    /// Answered preference questions, for the funnel event. Computed into a `let` at the
    /// call site rather than inline in the props literal — a ternary inside that literal
    /// is read as a second key by the analytics prop-key scan (see notification_kinds).
    private var answeredPreferenceCount: Int {
        var n = topics.count
        if experienceLevel != nil { n += 1 }
        if explanationStyle != nil { n += 1 }
        return n
    }

    func trackSkipped() {
        Analytics.shared.track(.onboardingSkipped, ["count": .int(keptCount)])
    }

    // MARK: - What became of the picks

    /// Picks that are not on the account, in tap order. One that was un-ticked is no pick any more.
    private var notSaved: [String] { selected.filter { failure(of: $0) != nil } }

    /// Picks that are saved, or on their way.
    var keptCount: Int { selected.count - notSaved.count }

    /// What the last page says.
    var pickSummary: OnboardingPickSummary {
        let isSaving = selected.contains { symbol in
            if case .saving? = saveStates[symbol] { return true }
            return false
        }
        return OnboardingPickSummary(picked: selected.count, notSaved: notSaved, isSaving: isSaving)
    }

    private func failure(of symbol: String) -> Error? {
        if case .failed(let error)? = saveStates[symbol] { return error }
        return nil
    }

    /// "Try Again" on the last page: each pick that is not there, sent as it was the first time.
    func retryNotSaved() {
        for symbol in notSaved {
            self.add(symbol, assetType: declaredTypes[symbol])
        }
    }

    /// For after the pages are gone, because they cover the toasts. Waits for every save still on
    /// its way, then says in ONE message what is not saved: two toasts would replace each other.
    func reportFailuresAfterLeaving() {
        let account = AppActions.shared.currentAccountId
        Task {
            for write in writes.values { _ = await write.value }
            let preferencesError = await preferencesSave?.value
            // A save or a removal can land while its answer is lost, so the live list decides again.
            // One that cannot be read clears nothing.
            let untapped = removeErrors.keys.sorted().filter { !isSelected($0) }
            var tickers: [String]?
            if !notSaved.isEmpty || !untapped.isEmpty { tickers = await activeTickers() }
            let notAdded = notSaved.filter { holds(tickers, $0) != true }
            let notRemoved = untapped.filter { holds(tickers, $0) != false }
            // Somebody else's failure by now, or nobody's.
            guard AppActions.shared.currentAccountId == account else { return }

            var missed: [String] = []
            if !notAdded.isEmpty {
                missed.append("add \(OnboardingPickSummary.names(notAdded)) to your watchlist")
            }
            if !notRemoved.isEmpty {
                missed.append("remove \(OnboardingPickSummary.names(notRemoved)) from your watchlist")
            }
            if preferencesError != nil {
                missed.append("save your learning preferences")
            }
            let pickError = notAdded.last.flatMap { failure(of: $0) }
            let removeError = notRemoved.last.flatMap { removeErrors[$0] }
            guard let error = pickError ?? removeError ?? preferencesError else { return }
            AppActions.shared.reportMutationFailure(error, action: missed.joined(separator: " or "))
        }
    }

    // MARK: - Best-effort backend sync

    private func add(_ symbol: String, assetType: String?) {
        declaredTypes[symbol] = assetType
        saveStates[symbol] = .saving
        let earlier = writes[symbol]
        writes[symbol] = Task {
            // Not nil when an un-tap could not take it back: it is still there, and still ours.
            let ours = await earlier?.value
            // Again: an earlier tap's save may have ended while this one waited for it.
            saveStates[symbol] = .saving
            do {
                let added = try await apiClient.request(
                    endpoint: .addToWatchlist(stockId: symbol, assetType: assetType),
                    responseType: WatchlistAddResponseDTO.self
                )
                saveStates[symbol] = .saved
                // On the watchlist, but not in the portfolio that Tracking opens on.
                if added.inActiveGroup == false {
                    saveStates[symbol] = .failed(APIError.unknown(message: "Please try again."))
                }
                if added.alreadyTracked == true, unconfirmed[symbol] == nil {
                    // Another group had it; this tap put it in the active one as well.
                    unconfirmed[symbol] = APIError.unknown(
                        message: "Tickers you already had in another group stay in Tracking.")
                }
                return added.alreadyTracked == false ? added : ours
            } catch {
                // The live list decides, not the answer: a ticker that was there already is
                // refused (409), and a save can land while its answer is lost.
                if Self.mayHaveLanded(error) { unconfirmed[symbol] = error }
                if holds(await activeTickers(), symbol) == true {
                    saveStates[symbol] = .saved
                    return ours
                }
                saveStates[symbol] = .failed(error)
                // Intentionally non-fatal, and deliberately NOT rolled back in the UI:
                // un-checking a chip they just tapped because of a network blip is confusing.
                // The last page names it and offers it again (`pickSummary`).
                // Release-visible. Onboarding is where the guest watchlist is BUILT, and a
                // silently-dropped ticker here is the difference between a populated first run and
                // an empty one — the activation metric this screen exists to move.
                Analytics.shared.track(.backgroundSyncFailed, [
                    "op": .string("onboarding_watchlist_add"),
                    "code": .string(AppError.from(error).analyticsCode),
                ])
                #if DEBUG
                print("⚠️ [Onboarding] add \(symbol) failed: \(error)")
                #endif
                return ours
            }
        }
    }

    /// Whether a save that failed can have landed all the same.
    static func mayHaveLanded(_ error: Error) -> Bool {
        switch error as? APIError {
        case .unknown?, .authRequired?:
            return false  // the refusal of a ticker that is there already; never sent
        case .networkError(let cause)?:
            return ChatViewModel.errorIfNeverSent(cause) == nil
        default:
            return true
        }
    }

    /// What the ACTIVE group holds, read live. It is the one the server files every add in, and the
    /// one that Tracking opens on and that Updates and the alerts follow. nil when it cannot be read.
    private func activeTickers() async -> [String]? {
        let store = PortfolioStore.shared
        guard await store.loadPortfolios() else { return nil }
        return store.activePortfolio?.tickers
    }

    /// Whether this pick is among them, nil when nobody knows.
    private func holds(_ tickers: [String]?, _ symbol: String) -> Bool? {
        let isCoin = declaredTypes[symbol] == nil && Self.coinSuggestions.contains(symbol)
        return tickers?.contains(isCoin ? CryptoSymbol.pair(symbol) : symbol)
    }

    private func remove(_ symbol: String) {
        let earlier = writes[symbol]
        writes[symbol] = Task {
            guard let added = await earlier?.value else {
                removeErrors[symbol] = unconfirmed[symbol]
                return nil
            }
            do {
                try await apiClient.request(
                    endpoint: .removeFromWatchlist(stockId: added.ticker, assetType: added.assetType)
                )
                removeErrors[symbol] = nil
                return nil
            } catch {
                removeErrors[symbol] = error
                Analytics.shared.track(.backgroundSyncFailed, [
                    "op": .string("onboarding_watchlist_remove"),
                    "code": .string(AppError.from(error).analyticsCode),
                ])
                #if DEBUG
                print("⚠️ [Onboarding] remove \(symbol) failed: \(error)")
                #endif
                return added
            }
        }
    }
}

/// A selectable ticker chip. Local to onboarding — deliberately not a domain model,
/// so this screen carries no dependency on the watchlist/search response shapes.
struct OnboardingTicker: Identifiable, Equatable {
    var id: String { symbol }
    let symbol: String
    let name: String
}

/// What the last page says about the picks. Plain values only, so that every case can be run
/// without the app (tests/test_ios_app_check_2026_12_28_account_swift.py).
nonisolated struct OnboardingPickSummary: Equatable {
    let picked: Int
    /// The picks that are not on the account, in tap order.
    let notSaved: [String]
    let isSaving: Bool

    /// Whether "Try Again" has anything to send.
    var offersRetry: Bool { !isSaving && !notSaved.isEmpty }

    var text: String {
        if picked == 0 {
            return "Add tickers any time from the star icon. Head to Research to generate your first AI analysis on any company."
        }
        if isSaving { return "Saving your picks…" }
        if notSaved.isEmpty {
            let picks = picked == 1 ? "Your pick is" : "Your \(picked) picks are"
            // Every plan's rule rather than this account's: these pages do not know the plan, and
            // they also show on a new phone of an account that pays and has its tickers already.
            return "\(picks) in the Tracking tab. Updates has news for one ticker on Free, more on Pro and Max. Next, try a full AI analysis in the Research tab."
        }
        let names = Self.names(notSaved)
        let saved = picked - notSaved.count
        guard saved > 0 else {
            return "We couldn't add \(names). Try again, or add \(notSaved.count == 1 ? "it" : "them") later in Tracking."
        }
        return "\(saved) of your \(picked) picks \(saved == 1 ? "is" : "are") in the Tracking tab. We couldn't add \(names)."
    }

    /// "COST" · "COST and DIS" · "COST, DIS and JPM" · "COST, DIS, JPM and 2 more".
    static func names(_ symbols: [String]) -> String {
        var parts = Array(symbols.prefix(3))
        if symbols.count > parts.count { parts.append("\(symbols.count - parts.count) more") }
        guard parts.count > 1 else { return parts.first ?? "" }
        return parts.dropLast().joined(separator: ", ") + " and " + parts[parts.count - 1]
    }
}
