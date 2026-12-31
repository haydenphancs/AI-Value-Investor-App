//
//  PersonalizationConsentViewModel.swift
//  ios
//
//  Owns the "Personalized explanations" opt-in.
//
//  WHY THE CONSENT LIVES ON THE SERVER, not in UserDefaults like AIConsentStore:
//  this one gates a SERVER-side behaviour (whether the backend folds the reader's
//  preferences into the chat system instruction). A device-local flag would let a second
//  device silently personalize for a user who only consented on the first, and would be
//  lost on reinstall. The backend refuses to apply any profile whose `consented_at` is
//  null, so the stored timestamp IS the gate — not a mirror of it.
//
//  It is deliberately revocable. Consent that cannot be withdrawn is not consent; the
//  PUT sends `accepted_personalization_terms: false` to clear the timestamp, which stops
//  personalization on the very next turn.
//

import Combine
import Foundation

@MainActor
final class PersonalizationConsentViewModel: ObservableObject {

    /// What the row can show. The switch is drawn only for `.known`: an unknown consent must
    /// look like neither On nor Off.
    enum Phase: Equatable { case checking, known, failed }

    /// Whether the reader has consented (mirrors the server's `consented_at`). Starts at the
    /// last answer the server gave this device, so the switch is right on the first frame.
    @Published private(set) var isOn = false
    /// Whether Cay AI is ACTUALLY using it — consent AND an entitled tier AND a
    /// non-empty profile. Shown so a Free user is told the truth rather than being
    /// given a toggle that does nothing.
    @Published private(set) var isApplied = false
    /// The plan that would unlock it, straight from the server so the copy cannot drift
    /// from what was enforced.
    @Published private(set) var requiredTier: String?
    /// True when the reader has actually answered some preference questions.
    @Published private(set) var hasPreferences = false
    /// True when those answers would actually change an answer. Distinct from
    /// `hasPreferences`: a reader can answer every question and land on the house
    /// defaults, which renders nothing — they have stated something, but there is
    /// nothing to apply, and the copy must say so rather than accusing them of silence.
    @Published private(set) var wouldPersonalize = false

    /// The position the reader just chose, while the server is being told. The switch stays
    /// where their finger left it; `isOn` still changes only on the server's answer.
    @Published private(set) var pendingValue: Bool?
    /// Moves when `isOn` changes for any reason but the reader's tap. The row rebuilds its
    /// switch on it, so the new position is simply drawn: no slide nobody asked for.
    @Published private(set) var switchIdentity = 0
    /// False until some answer, stored or live, has been seen.
    @Published private(set) var isKnown = false

    @Published private(set) var isLoading = false
    @Published private(set) var isSaving = false
    @Published var errorMessage: String?
    /// True when the last load failed, so consent state is UNKNOWN. Callers that gate a
    /// flow on it (the paywall) must fall through rather than guess — offering the opt-in
    /// to someone who already consented is annoying; dead-ending a purchase is worse.
    @Published private(set) var hasLoadFailed = false

    private let apiClient: APIClient
    private let store: PersonalizationConsentStore
    private var storeObserver: AnyCancellable?
    /// Only the newest load may settle `isLoading` / `hasLoadFailed`.
    private var loadSeq = 0

    init(apiClient: APIClient = .shared, store: PersonalizationConsentStore? = nil) {
        let store = store ?? .shared
        self.apiClient = apiClient
        self.store = store
        // `$snapshot` replays its current value here, synchronously: the first frame has it.
        storeObserver = store.$snapshot.sink { [weak self] in self?.adopt($0) }
    }

    var phase: Phase {
        if isLoading && (hasLoadFailed || !isKnown) { return .checking }
        if hasLoadFailed { return .failed }
        return isKnown ? .known : .checking
    }

    /// What the switch shows.
    var switchValue: Bool { pendingValue ?? isOn }

    func load() async {
        loadSeq += 1
        let seq = loadSeq
        isLoading = true
        defer { if seq == loadSeq { isLoading = false } }
        do {
            try await read()
            guard seq == loadSeq else { return }
            // Overtaken by a write that then failed, with nothing stored: still unknown.
            hasLoadFailed = !isKnown
            errorMessage = nil
        } catch {
            // The screen went away mid-request; it asks again when it returns.
            guard !Task.isCancelled, seq == loadSeq else { return }
            // Read-only failure: leave the toggle in its last known state rather than
            // flipping it to a value the server never confirmed. Reported, not swallowed.
            hasLoadFailed = true
            errorMessage = AppError.from(error).message
            Analytics.shared.track(.backgroundSyncFailed, [
                "op": .string("personalization_consent_load"),
                "code": .string(AppError.from(error).analyticsCode),
            ])
        }
    }

    /// The switch's setter. Records the choice in the same turn as the tap: through a `Task`
    /// alone the getter would still answer the old value, and the switch would jump back
    /// before the request even left.
    func requestConsent(_ granted: Bool) {
        guard !isSaving else { return }
        isSaving = true
        pendingValue = granted
        Task { await send(granted) }
    }

    /// Grant or revoke. Not optimistic on purpose: this is a consent record, so `isOn`
    /// must show what the SERVER stored, never what we hoped it stored. A failed grant
    /// that looked successful would be the worst possible bug in this particular switch.
    func setConsent(_ granted: Bool) async {
        guard !isSaving else { return }
        isSaving = true
        pendingValue = granted
        await send(granted)
    }

    private func send(_ granted: Bool) async {
        errorMessage = nil
        defer {
            pendingValue = nil
            isSaving = false
        }
        let token = store.beginWrite()
        do {
            let dto = try await apiClient.request(
                endpoint: .updateMyInvestorProfile(
                    body: UpdateInvestorProfileBody(acceptedPersonalizationTerms: granted)
                ),
                responseType: InvestorProfileDTO.self
            )
            store.recordWrite(dto, token: token)
            settleKnown()
        } catch {
            // A lost answer is not a refusal: the server may have stored it. Ask what it holds
            // before saying anything, or a withdrawal that worked is reported as a failure.
            let confirmed = (try? await read()) != nil
            if confirmed { settleKnown() }
            guard confirmed, isOn == granted else {
                if !confirmed { hasLoadFailed = true }
                errorMessage = AppError.from(error).message
                Analytics.shared.track(.backgroundSyncFailed, [
                    "op": .string("personalization_consent_save"),
                    "code": .string(AppError.from(error).analyticsCode),
                ])
                // A user-initiated mutation that fails must SAY SO (auth.md §6). Worst in
                // reverse: a failed REVOKE leaves the user believing they withdrew consent
                // while the server keeps personalizing.
                AppActions.shared.reportMutationFailure(
                    error,
                    action: granted ? "turn on personalized explanations"
                                    : "turn off personalized explanations"
                )
                return
            }
        }
        // Two literal call sites, not a ternary or a `let`: the analytics guard
        // greps for `Analytics.shared.track(.someCase`, so an event name reached
        // through a variable is invisible to it and the metric silently reads
        // "nobody does this" instead of "not instrumented".
        if granted {
            Analytics.shared.track(.personalizationConsentGranted)
        } else {
            Analytics.shared.track(.personalizationConsentWithdrawn)
        }
    }

    private func read() async throws {
        let token = store.readToken()
        let dto = try await apiClient.request(
            endpoint: .getMyInvestorProfile,
            responseType: InvestorProfileDTO.self
        )
        store.recordRead(dto, token: token)
    }

    /// A write (or its check) was answered: any load still in flight is older than it.
    private func settleKnown() {
        loadSeq += 1
        isLoading = false
        hasLoadFailed = !isKnown
    }

    private func adopt(_ snapshot: PersonalizationConsentStore.Snapshot?) {
        let next = snapshot?.isOn ?? false
        // Not the reader's own tap (or it is being undone): draw it in place, do not slide it.
        if next != isOn, pendingValue != next { switchIdentity += 1 }
        isOn = next
        isApplied = snapshot?.isApplied ?? false
        requiredTier = snapshot?.requiredTier
        hasPreferences = snapshot?.hasPreferences ?? false
        wouldPersonalize = snapshot?.wouldPersonalize ?? false
        isKnown = snapshot != nil
    }

    /// Copy for the row's subtitle — honest about which of the four conditions is the
    /// one currently stopping it.
    ///
    /// The PLAN is asked first. It used to come last and read "On — available on Pro": on Free the
    /// switch turned blue, and the line sent the reader off to add answers nothing would use
    /// (2026-12-27).
    ///
    /// `requiredTier` is nil exactly when the plan is not the blocker. The server's `applied` also
    /// reflects the `CHAT_PERSONALIZATION_ENABLED` feature flag, so a consented Pro subscriber can
    /// be `!isApplied` with NO plan problem at all, and must not be told to buy what they have.
    var statusText: String {
        // UNKNOWN is not OFF. On a failed load `isOn` keeps its initial `false`, so the row
        // used to state "Off — answers are the same for everyone" with total confidence while
        // the server's `consented_at` was set and Cay AI was personalizing on the very next
        // turn. The type doc above says callers gating on `hasLoadFailed` must not guess;
        // this is the screen the user acts on, so it must not guess either.
        if phase == .checking { return "Checking…" }
        if hasLoadFailed { return "Couldn't check — tap to retry" }
        if pendingValue != nil { return "Saving…" }
        // The plans by their names, not the server's word for one: Max is "premium" there.
        if requiredTier != nil {
            return isOn ? "Saved, but not used on Free. Works with Pro or Max" : "Off — works with Pro or Max"
        }
        if !isOn { return "Off — answers are the same for everyone" }
        // "Stated nothing" and "stated things that change nothing" are DIFFERENT, and the
        // old copy answered both with the first. A reader who chose "Still learning" +
        // "A bit of both" — the middle option on both onboarding questions — matches the
        // house defaults, so nothing renders into the prompt. Telling them to go and add
        // preferences was simply false: they had answered. See migration 134.
        if !hasPreferences {
            return "On — add your preferences in Learning Preferences above"
        }
        if !wouldPersonalize {
            return "On — your answers match our defaults, so replies look the same. Add a subject to see a difference"
        }
        if !isApplied {
            return "On — not switched on yet, we'll start using it soon"
        }
        // Owner's wording, 2026-11-15 ("Cay AI personal for only you"). It keeps "explains":
        // personalization changes HOW things are explained (Terms §2), never a view about a
        // security, so the row must not read as personal advice.
        return "On — Cay AI explains things just for you"
    }
}
