//
//  InvestorPreferencesViewModel.swift
//  ios
//
//  Owns the Settings editor for the reader's learning preferences.
//
//  WHY THIS EXISTS. The preferences were captured during first-run onboarding and then
//  UNEDITABLE FOREVER: onboarding is gated behind `@AppStorage("has_completed_onboarding")`
//  and never runs again, and nothing else in the app referenced the vocabulary. Meanwhile
//  the Settings row told readers to "add some interests in Settings to give it something
//  to use" — an instruction that could not be followed for the life of the install, on a
//  feature they had just paid for and consented to.
//
//  It also makes an empty profile RECOVERABLE. A reader who skipped onboarding, or whose
//  one-shot best-effort PUT failed on a flaky first-run connection, previously had no way
//  back: their answers were gone and the feature was permanently inert.
//
//  Edits are PARTIAL by design. `UpdateInvestorProfileBody` omits nil fields and the
//  backend's `sanitize_updates` writes only the columns present, so saving this screen
//  cannot clear a field it does not show. A single-choice answer the reader un-selected HERE
//  is sent by name in `clearedFields`.
//

import Combine
import Foundation

@MainActor
final class InvestorPreferencesViewModel: ObservableObject {

    @Published var experienceLevel: InvestorExperienceLevel?
    @Published var explanationStyle: InvestorExplanationStyle?
    @Published var answerDepth: InvestorAnswerDepth?
    @Published var topics: Set<InvestorTopic> = []
    @Published var learningGoals: Set<InvestorLearningGoal> = []

    @Published private(set) var isLoading = false
    @Published private(set) var isSaving = false
    /// True once a load has landed. Until then the editor must not offer Save — writing
    /// the empty in-memory state over a stored profile would clear it.
    @Published private(set) var isLoaded = false
    @Published private(set) var hasLoadFailed = false
    private let apiClient: APIClient
    /// Every answer also refreshes the consent row in Settings, which shows the same profile.
    private let consentStore: PersonalizationConsentStore
    /// The single-choice answers the server holds, by wire name. One of these that is empty on
    /// screen at Save time was un-selected by the reader.
    private var answeredScalars: Set<String> = []

    init(apiClient: APIClient = .shared, consentStore: PersonalizationConsentStore? = nil) {
        self.apiClient = apiClient
        self.consentStore = consentStore ?? .shared
    }

    var canSave: Bool { isLoaded && !isSaving }

    /// Fill the form once. Never again after that: `.task` re-runs when the screen re-appears,
    /// and a second answer would replace the choices the reader has made but not saved.
    func load() async {
        guard !isLoaded, !isLoading else { return }
        isLoading = true
        hasLoadFailed = false
        defer { isLoading = false }
        let token = consentStore.readToken()
        do {
            let dto = try await apiClient.request(
                endpoint: .getMyInvestorProfile,
                responseType: InvestorProfileDTO.self
            )
            consentStore.recordRead(dto, token: token)
            apply(dto)
            isLoaded = true
        } catch {
            guard !Task.isCancelled else { return }
            // The screen draws its own "Couldn't load" state; an alert titled "Couldn't save"
            // used to open on top of it.
            hasLoadFailed = true
            Analytics.shared.track(.backgroundSyncFailed, [
                "op": .string("investor_preferences_load"),
                "code": .string(AppError.from(error).analyticsCode),
            ])
        }
    }

    /// True when the server stored the answers. On false the failure has been reported.
    func save() async -> Bool {
        guard canSave else { return false }
        isSaving = true
        defer { isSaving = false }
        let token = consentStore.beginWrite()
        do {
            let dto = try await apiClient.request(
                endpoint: .updateMyInvestorProfile(body: UpdateInvestorProfileBody(
                    experienceLevel: experienceLevel,
                    explanationStyle: explanationStyle,
                    answerDepth: answerDepth,
                    topics: Array(topics),
                    learningGoals: Array(learningGoals),
                    clearedFields: clearedFields
                )),
                responseType: InvestorProfileDTO.self
            )
            consentStore.recordWrite(dto, token: token)
            apply(dto)
            return true
        } catch {
            // A user-initiated mutation that fails must SAY SO (auth.md §6). These are the
            // reader's own answers; losing them silently is the failure this whole screen
            // exists to prevent. The form keeps them, and the screen stays open.
            AppActions.shared.reportMutationFailure(error, action: "save your learning preferences")
            return false
        }
    }

    private var clearedFields: [String]? {
        var cleared: [String] = []
        if experienceLevel == nil { cleared.append("experience_level") }
        if explanationStyle == nil { cleared.append("explanation_style") }
        if answerDepth == nil { cleared.append("answer_depth") }
        cleared = cleared.filter { answeredScalars.contains($0) }
        return cleared.isEmpty ? nil : cleared
    }

    private func apply(_ dto: InvestorProfileDTO) {
        // Only pre-select what the reader actually ANSWERED. A stored value equal to the
        // column default is indistinguishable from "never asked" in the value columns —
        // which is exactly the confusion `answered_fields` was added to resolve — so
        // showing it as chosen would put words in their mouth.
        let answered = Set(dto.answeredFields)
        answeredScalars = answered
        experienceLevel = answered.contains("experience_level") ? dto.experienceLevel : nil
        explanationStyle = answered.contains("explanation_style") ? dto.explanationStyle : nil
        answerDepth = answered.contains("answer_depth") ? dto.answerDepth : nil
        topics = Set(dto.topics)
        learningGoals = Set(dto.learningGoals)
    }
}
