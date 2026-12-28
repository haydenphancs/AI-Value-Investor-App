//
//  TaskPollingManager.swift
//  ios
//
//  Long-Running Task Management with Polling
//
//  Handles AI research generation and other async tasks:
//  1. Start task → Get task ID
//  2. Poll for status every N seconds
//  3. Yield progress updates via AsyncStream
//  4. Complete when done or timeout
//
//  Usage:
//  ```swift
//  for await progress in pollingManager.monitorResearch(reportId: "123") {
//      switch progress {
//      case .progress(let percent, let step):
//          updateUI(percent: percent, step: step)
//      case .completed(let report):
//          showReport(report)
//      case .failed(let error):
//          handleError(error)
//      }
//  }
//  ```
//

import Foundation

// MARK: - Task Progress

/// Progress updates for long-running tasks
enum TaskProgress<T: Sendable>: Sendable {
    case started(taskId: String)
    case progress(percent: Int, step: String)
    case completed(T)
    case failed(AppError)
    /// Nothing was started or charged: a new run would repeat this report of the user's.
    case repeats(taskId: String, isRunning: Bool)
}

// MARK: - Research Status Response

struct ResearchStatusResponse: Sendable {
    let reportId: String
    let status: String
    let progress: Int
    let currentStep: String?
    let errorMessage: String?
    /// Machine-readable failure code, split out of the DB's single `error_message`
    /// TEXT column by `research.py::_split_structured_error`.
    ///
    /// The backend has emitted this since Phase 3 *specifically* so the client can
    /// route a failure (out of credits → Buy Credits; quota → wait; bad ticker →
    /// re-pick) instead of showing one generic retry. No Swift type declared it, so
    /// every failure — `INSUFFICIENT_CREDITS` included — collapsed into a hardcoded
    /// `RESEARCH_FAILED` whose only affordance is Retry, which for a 402 re-issues
    /// the same request and fails again.
    let errorCode: String?
    let estimatedTimeRemaining: Int?

    enum CodingKeys: String, CodingKey {
        case reportId = "report_id"
        case status, progress
        case currentStep = "current_step"
        case errorMessage = "error_message"
        case errorCode = "error_code"
        case estimatedTimeRemaining = "estimated_time_remaining"
    }

    nonisolated var isCompleted: Bool { status == "completed" }
    nonisolated var isFailed: Bool { status == "failed" }
    nonisolated var isProcessing: Bool { status == "pending" || status == "processing" }
    /// Anything that is neither in-flight nor one of the two known outcomes — today
    /// that means `deleted`, which `delete_report` writes when the user removes a
    /// still-generating card. The poll loop MUST stop on it: with no branch for an
    /// unexpected status it fell through to the bottom of the `while` and kept
    /// polling every 3s until the 300s ceiling — ~100 authenticated requests for a
    /// report that no longer exists, while its id stayed in `inFlightReportIds` and
    /// held one of the user's four concurrency slots.
    nonisolated var isTerminalUnknown: Bool { !isProcessing && !isCompleted && !isFailed }
}

extension ResearchStatusResponse: Decodable {
    nonisolated init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.reportId = try container.decode(String.self, forKey: .reportId)
        self.status = try container.decode(String.self, forKey: .status)
        self.progress = try container.decode(Int.self, forKey: .progress)
        self.currentStep = try container.decodeIfPresent(String.self, forKey: .currentStep)
        self.errorMessage = try container.decodeIfPresent(String.self, forKey: .errorMessage)
        self.errorCode = try container.decodeIfPresent(String.self, forKey: .errorCode)
        self.estimatedTimeRemaining = try container.decodeIfPresent(Int.self, forKey: .estimatedTimeRemaining)
    }
}

// MARK: - Research Generation Response

struct ResearchGenerationResponse: Sendable {
    let reportId: String
    let status: String
    let estimatedSeconds: Int?
    let pollUrl: String?
    /// The answer to `askIfRepeat`: `reportId` and `status` are those of the report the user has.
    let isRepeat: Bool?

    enum CodingKeys: String, CodingKey {
        case reportId = "report_id"
        case status
        case estimatedSeconds = "estimated_seconds"
        case pollUrl = "poll_url"
        case isRepeat = "is_repeat"
    }
}

extension ResearchGenerationResponse: Decodable {
    nonisolated init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.reportId = try container.decode(String.self, forKey: .reportId)
        self.status = try container.decode(String.self, forKey: .status)
        self.estimatedSeconds = try container.decodeIfPresent(Int.self, forKey: .estimatedSeconds)
        self.pollUrl = try container.decodeIfPresent(String.self, forKey: .pollUrl)
        self.isRepeat = try container.decodeIfPresent(Bool.self, forKey: .isRepeat)
    }
}

// MARK: - Task Polling Manager

/// Manages polling for long-running tasks like AI research generation
actor TaskPollingManager {

    private let apiClient: APIClient
    private let pollInterval: TimeInterval
    private let maxPollDuration: TimeInterval

    /// Active polling tasks (taskId -> Task)
    private var activeTasks: [String: Task<Void, Never>] = [:]

    // MARK: - Initialization

    init(
        apiClient: APIClient,
        pollInterval: TimeInterval = APIConfig.researchPollInterval,
        maxPollDuration: TimeInterval = APIConfig.researchPollTimeout
    ) {
        self.apiClient = apiClient
        self.pollInterval = pollInterval
        self.maxPollDuration = maxPollDuration
    }

    // MARK: - Research Generation

    /// Start research generation and monitor progress
    func generateAndMonitorResearch(
        stockId: String,
        persona: String,
        askIfRepeat: Bool
    ) -> AsyncThrowingStream<TaskProgress<ResearchReportDetail>, Error> {
        AsyncThrowingStream { continuation in
            let producer = Task {
                do {
                    // 1. Start generation
                    let response = try await apiClient.request(
                        endpoint: .generateResearch(
                            stockId: stockId, persona: persona, askIfRepeat: askIfRepeat),
                        responseType: ResearchGenerationResponse.self
                    )

                    let reportId = response.reportId
                    if response.isRepeat == true {
                        continuation.yield(.repeats(
                            taskId: reportId, isRunning: response.status != "completed"))
                        continuation.finish()
                        return
                    }
                    continuation.yield(.started(taskId: reportId))

                    // 2. Poll for completion
                    let startTime = Date()

                    while true {
                        // Check timeout
                        if Date().timeIntervalSince(startTime) > maxPollDuration {
                            continuation.yield(.failed(.timeout))
                            continuation.finish()
                            return
                        }

                        // Wait before polling
                        try await Task.sleep(nanoseconds: UInt64(pollInterval * 1_000_000_000))

                        // Check status. ONE transient miss must not end the monitor as a
                        // research failure: the phone unlocking mid-request (-1005), a
                        // Railway deploy's few seconds of 502s, a rate-limit — each used to
                        // surface "check your internet connection" as the ANALYSIS failing,
                        // log `reportFailed`, and free a concurrency slot the server still
                        // held, while the card kept advancing through the 5 s list poll. The
                        // loop is already bounded by `maxPollDuration` (→ `.timeout`, which
                        // the VM treats as "the server continues"), so a miss just skips a
                        // tick. Terminal failures (gone, signed out, a contract drift) still end it.
                        let status: ResearchStatusResponse
                        do {
                            status = try await apiClient.request(
                                endpoint: .getResearchStatus(reportId: reportId),
                                responseType: ResearchStatusResponse.self
                            )
                        } catch {
                            let appError = AppError.from(error)
                            if Self.isTransientPollFailure(appError) {
                                print("⏳ [TaskPolling] status poll for \(reportId) missed a tick (\(appError.analyticsCode)) — retrying")
                                continue
                            }
                            continuation.yield(.failed(appError))
                            continuation.finish()
                            return
                        }

                        if status.isProcessing {
                            continuation.yield(.progress(
                                percent: status.progress,
                                step: status.currentStep ?? "Processing..."
                            ))
                        } else if status.isCompleted {
                            // Fetch full report. Same tolerance: the next poll answers
                            // `completed` again and this fetch is retried.
                            let report: ResearchReportDetail
                            do {
                                report = try await apiClient.request(
                                    endpoint: .getResearchReport(reportId: reportId),
                                    responseType: ResearchReportDetail.self
                                )
                            } catch {
                                let appError = AppError.from(error)
                                if Self.isTransientPollFailure(appError) {
                                    print("⏳ [TaskPolling] detail fetch for \(reportId) missed (\(appError.analyticsCode)) — retrying next tick")
                                    continue
                                }
                                continuation.yield(.failed(appError))
                                continuation.finish()
                                return
                            }
                            continuation.yield(.completed(report))
                            continuation.finish()
                            return
                        } else if status.isFailed {
                            continuation.yield(.failed(Self.failure(from: status)))
                            continuation.finish()
                            return
                        } else if status.isTerminalUnknown {
                            // e.g. the user deleted the report while it was generating.
                            // Terminal — stop polling instead of spinning to the timeout.
                            continuation.yield(.failed(Self.terminalUnknown(status)))
                            continuation.finish()
                            return
                        }
                    }
                } catch {
                    continuation.yield(.failed(AppError.from(error)))
                    continuation.finish()
                }
            }
            // A consumer that stops listening (cancelled on an identity change, or gone) ends
            // the poll too. The producer is unstructured, so nothing else cancels it: it kept
            // polling `/status` with whatever token was armed next until `maxPollDuration`.
            continuation.onTermination = { _ in producer.cancel() }
        }
    }

    /// Monitor an existing research report by ID
    func monitorResearch(reportId: String) -> AsyncThrowingStream<TaskProgress<ResearchReportDetail>, Error> {
        AsyncThrowingStream { continuation in
            let producer = Task {
                let startTime = Date()

                while true {
                    // Check timeout
                    if Date().timeIntervalSince(startTime) > maxPollDuration {
                        continuation.yield(.failed(.timeout))
                        continuation.finish()
                        return
                    }

                    do {
                        // Same per-tick tolerance as `generateAndMonitorResearch` — see there.
                        let status: ResearchStatusResponse
                        do {
                            status = try await apiClient.request(
                                endpoint: .getResearchStatus(reportId: reportId),
                                responseType: ResearchStatusResponse.self
                            )
                        } catch {
                            let appError = AppError.from(error)
                            if Self.isTransientPollFailure(appError) {
                                print("⏳ [TaskPolling] status poll for \(reportId) missed a tick (\(appError.analyticsCode)) — retrying")
                                try await Task.sleep(nanoseconds: UInt64(pollInterval * 1_000_000_000))
                                continue
                            }
                            throw appError
                        }

                        if status.isProcessing {
                            continuation.yield(.progress(
                                percent: status.progress,
                                step: status.currentStep ?? "Processing..."
                            ))
                        } else if status.isCompleted {
                            let report: ResearchReportDetail
                            do {
                                report = try await apiClient.request(
                                    endpoint: .getResearchReport(reportId: reportId),
                                    responseType: ResearchReportDetail.self
                                )
                            } catch {
                                let appError = AppError.from(error)
                                if Self.isTransientPollFailure(appError) {
                                    print("⏳ [TaskPolling] detail fetch for \(reportId) missed (\(appError.analyticsCode)) — retrying next tick")
                                    try await Task.sleep(nanoseconds: UInt64(pollInterval * 1_000_000_000))
                                    continue
                                }
                                throw appError
                            }
                            continuation.yield(.completed(report))
                            continuation.finish()
                            return
                        } else if status.isFailed {
                            continuation.yield(.failed(Self.failure(from: status)))
                            continuation.finish()
                            return
                        } else if status.isTerminalUnknown {
                            continuation.yield(.failed(Self.terminalUnknown(status)))
                            continuation.finish()
                            return
                        }

                        // Wait before next poll
                        try await Task.sleep(nanoseconds: UInt64(pollInterval * 1_000_000_000))

                    } catch {
                        continuation.yield(.failed(AppError.from(error)))
                        continuation.finish()
                        return
                    }
                }
            }
            // Same as `generateAndMonitorResearch`: the poll ends with its consumer.
            continuation.onTermination = { _ in producer.cancel() }
        }
    }

    // MARK: - Failure Mapping

    /// A poll miss the NEXT tick can heal. Everything here is either a transport blip, an
    /// upstream hiccup, or the `.restoring` window (`.signInRequired` while a credential is
    /// being re-validated — it heals on re-arm). Terminal by exclusion: the report is gone
    /// (`.notFound`, `RESEARCH_DELETED`), the session is over (`.tokenExpired`,
    /// `.sessionEnded`), the DTO drifted (see the `.unknown` arm), or the task was cancelled.
    ///
    /// `.tokenExpired` stays terminal on purpose. A refresh that could not complete now arrives as
    /// `.authUnavailable` (transient), so `.tokenExpired` here means the refresh was ANSWERED with a
    /// rejection. Retrying it spins a headless monitor to `maxPollDuration` — a new refresh per tick,
    /// or `.signInRequired` pre-flight refusals once the token is cleared — whose `.timeout` arm then
    /// re-adds the ended account's report id to `ResearchViewModel.inFlightReportIds`.
    nonisolated static func isTransientPollFailure(_ error: AppError) -> Bool {
        switch error {
        case .noConnection, .timeout, .serverError, .rateLimited, .authUnavailable,
             .signInRequired:
            return true
        case .unknown(let message):
            // `APIError.decodingError` maps to `.unknown("Failed to process server response")`
            // (AppError.mapAPIError). A drift fails identically every tick, so retrying it
            // only delays the same alert; any other `.unknown` is an unclassified transport
            // error and gets the next tick.
            return message != Self.decodeFailureMessage
        default:
            return false
        }
    }

    /// The exact text `AppError.mapAPIError` gives a `.decodingError`; pinned by the
    /// source-scan test so the two cannot drift apart silently.
    nonisolated static let decodeFailureMessage = "Failed to process server response"

    /// Turn a failed `/status` poll into the same typed `AppError` the rest of the app
    /// uses, preserving the backend's `error_code` so the UI can offer the action that
    /// actually resolves it. `AppError.from(APIError.businessError(...))` owns the
    /// code → case mapping (INSUFFICIENT_CREDITS → `.insufficientCredits`, whose
    /// `suggestedAction` is `.upgrade`), so this adds no second mapping table.
    nonisolated private static func failure(from status: ResearchStatusResponse) -> AppError {
        let message = status.errorMessage ?? "Research generation failed"
        guard let code = status.errorCode, !code.isEmpty else {
            return .apiError(code: "RESEARCH_FAILED", message: message)
        }
        return AppError.from(APIError.businessError(code: code, message: message))
    }

    /// The one code `ResearchViewModel` matches on: a report the user (or a bulk delete)
    /// removed while its monitor was still running. ONE definition — the VM used to
    /// literal-match `"RESEARCH_DELETED"` against a string this file assembled from the
    /// status, and only the VM side was pinned (F21-8).
    nonisolated static let deletedCode = "RESEARCH_DELETED"

    /// A status that is neither in-flight nor a known outcome. Today: `deleted`.
    nonisolated private static func terminalUnknown(_ status: ResearchStatusResponse) -> AppError {
        .apiError(
            code: status.status == "deleted"
                ? Self.deletedCode
                : "RESEARCH_\(status.status.uppercased())",
            message: "This analysis is no longer available."
        )
    }

    // MARK: - Task Management

    /// Cancel a polling task
    func cancelTask(_ taskId: String) {
        activeTasks[taskId]?.cancel()
        activeTasks.removeValue(forKey: taskId)
    }

    /// Cancel all active polling tasks
    func cancelAllTasks() {
        for (_, task) in activeTasks {
            task.cancel()
        }
        activeTasks.removeAll()
    }

    /// Check if a task is being polled
    func isPolling(_ taskId: String) -> Bool {
        activeTasks[taskId] != nil
    }
}

// MARK: - Research Report Detail

/// Full research report from backend
struct ResearchReportDetail: Identifiable, Sendable {
    let id: String
    let userId: String
    let stockId: String
    let ticker: String
    let companyName: String
    let investorPersona: String
    let status: String

    // Report content
    let title: String?
    let executiveSummary: String?
    let investmentThesis: InvestmentThesis?
    let pros: [String]?
    let cons: [String]?
    let moatAnalysis: MoatAnalysis?
    let valuationAnalysis: ValuationAnalysis?
    let riskAssessment: RiskAssessment?
    let fullReport: String?
    let keyTakeaways: [String]?
    // `actionRecommendation` removed 2026-08-14 with the backend field. It carried a
    // literal Buy/Sell/Hold/Watch verdict on a named security that no View rendered.

    // Metadata
    let generationTimeSeconds: Int?
    let tokensUsed: Int?
    let createdAt: String
    let completedAt: String?

    // User interaction
    let userRating: Int?
    let userFeedback: String?

    enum CodingKeys: String, CodingKey {
        case id
        case userId = "user_id"
        case stockId = "stock_id"
        case ticker
        case companyName = "company_name"
        case investorPersona = "investor_persona"
        case status, title
        case executiveSummary = "executive_summary"
        case investmentThesis = "investment_thesis"
        case pros, cons
        case moatAnalysis = "moat_analysis"
        case valuationAnalysis = "valuation_analysis"
        case riskAssessment = "risk_assessment"
        case fullReport = "full_report"
        case keyTakeaways = "key_takeaways"
        case generationTimeSeconds = "generation_time_seconds"
        case tokensUsed = "tokens_used"
        case createdAt = "created_at"
        case completedAt = "completed_at"
        case userRating = "user_rating"
        case userFeedback = "user_feedback"
    }
}

// MARK: - Nonisolated Decodable Conformance

extension ResearchReportDetail: Decodable {
    nonisolated init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        
        self.id = try container.decode(String.self, forKey: .id)
        self.userId = try container.decode(String.self, forKey: .userId)
        self.stockId = try container.decode(String.self, forKey: .stockId)
        self.ticker = try container.decode(String.self, forKey: .ticker)
        self.companyName = try container.decode(String.self, forKey: .companyName)
        self.investorPersona = try container.decode(String.self, forKey: .investorPersona)
        self.status = try container.decode(String.self, forKey: .status)
        
        self.title = try container.decodeIfPresent(String.self, forKey: .title)
        self.executiveSummary = try container.decodeIfPresent(String.self, forKey: .executiveSummary)
        self.investmentThesis = try container.decodeIfPresent(InvestmentThesis.self, forKey: .investmentThesis)
        self.pros = try container.decodeIfPresent([String].self, forKey: .pros)
        self.cons = try container.decodeIfPresent([String].self, forKey: .cons)
        self.moatAnalysis = try container.decodeIfPresent(MoatAnalysis.self, forKey: .moatAnalysis)
        self.valuationAnalysis = try container.decodeIfPresent(ValuationAnalysis.self, forKey: .valuationAnalysis)
        self.riskAssessment = try container.decodeIfPresent(RiskAssessment.self, forKey: .riskAssessment)
        self.fullReport = try container.decodeIfPresent(String.self, forKey: .fullReport)
        self.keyTakeaways = try container.decodeIfPresent([String].self, forKey: .keyTakeaways)
        
        self.generationTimeSeconds = try container.decodeIfPresent(Int.self, forKey: .generationTimeSeconds)
        self.tokensUsed = try container.decodeIfPresent(Int.self, forKey: .tokensUsed)
        self.createdAt = try container.decode(String.self, forKey: .createdAt)
        self.completedAt = try container.decodeIfPresent(String.self, forKey: .completedAt)
        
        self.userRating = try container.decodeIfPresent(Int.self, forKey: .userRating)
        self.userFeedback = try container.decodeIfPresent(String.self, forKey: .userFeedback)
    }
}

// MARK: - Report Sub-Models

struct InvestmentThesis: Sendable {
    let summary: String
    let keyDrivers: [String]
    let risks: [String]
    let timeHorizon: String
    let convictionLevel: String

    enum CodingKeys: String, CodingKey {
        case summary
        case keyDrivers = "key_drivers"
        case risks
        case timeHorizon = "time_horizon"
        case convictionLevel = "conviction_level"
    }
}

extension InvestmentThesis: Decodable {
    nonisolated init(from decoder: Decoder) throws {
        // Every backend field is Optional[...] = None (schemas/research.py). A
        // null/absent subfield must NOT crash the whole report decode (which
        // would surface a completed report as "failed"). decodeIfPresent + a safe
        // default degrades gracefully instead.
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.summary = try container.decodeIfPresent(String.self, forKey: .summary) ?? ""
        self.keyDrivers = try container.decodeIfPresent([String].self, forKey: .keyDrivers) ?? []
        self.risks = try container.decodeIfPresent([String].self, forKey: .risks) ?? []
        self.timeHorizon = try container.decodeIfPresent(String.self, forKey: .timeHorizon) ?? ""
        self.convictionLevel = try container.decodeIfPresent(String.self, forKey: .convictionLevel) ?? ""
    }
}

struct MoatAnalysis: Sendable {
    let moatRating: String
    let moatSources: [String]
    let moatSustainability: String
    let competitivePosition: String
    let barriersToEntry: [String]

    enum CodingKeys: String, CodingKey {
        case moatRating = "moat_rating"
        case moatSources = "moat_sources"
        case moatSustainability = "moat_sustainability"
        case competitivePosition = "competitive_position"
        case barriersToEntry = "barriers_to_entry"
    }
}

extension MoatAnalysis: Decodable {
    nonisolated init(from decoder: Decoder) throws {
        // Backend MoatAnalysis fields are all Optional — decodeIfPresent so a null
        // subfield degrades instead of crashing the whole report decode.
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.moatRating = try container.decodeIfPresent(String.self, forKey: .moatRating) ?? ""
        self.moatSources = try container.decodeIfPresent([String].self, forKey: .moatSources) ?? []
        self.moatSustainability = try container.decodeIfPresent(String.self, forKey: .moatSustainability) ?? ""
        self.competitivePosition = try container.decodeIfPresent(String.self, forKey: .competitivePosition) ?? ""
        self.barriersToEntry = try container.decodeIfPresent([String].self, forKey: .barriersToEntry) ?? []
    }
}

struct ValuationAnalysis: Sendable {
    let valuationRating: String
    let keyMetrics: [String: AnyCodable]
    let historicalContext: String?
    let marginOfSafety: String?

    enum CodingKeys: String, CodingKey {
        case valuationRating = "valuation_rating"
        case keyMetrics = "key_metrics"
        case historicalContext = "historical_context"
        case marginOfSafety = "margin_of_safety"
    }
}

extension ValuationAnalysis: Decodable {
    nonisolated init(from decoder: Decoder) throws {
        // valuation_rating / key_metrics are Optional on the backend — decodeIfPresent
        // so a null value degrades instead of crashing the whole report decode.
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.valuationRating = try container.decodeIfPresent(String.self, forKey: .valuationRating) ?? ""
        self.keyMetrics = try container.decodeIfPresent([String: AnyCodable].self, forKey: .keyMetrics) ?? [:]
        self.historicalContext = try container.decodeIfPresent(String.self, forKey: .historicalContext)
        self.marginOfSafety = try container.decodeIfPresent(String.self, forKey: .marginOfSafety)
    }
}

struct RiskAssessment: Sendable {
    let overallRisk: String
    let businessRisks: [String]
    let financialRisks: [String]
    let marketRisks: [String]

    enum CodingKeys: String, CodingKey {
        case overallRisk = "overall_risk"
        case businessRisks = "business_risks"
        case financialRisks = "financial_risks"
        case marketRisks = "market_risks"
    }
}

extension RiskAssessment: Decodable {
    nonisolated init(from decoder: Decoder) throws {
        // Backend RiskAssessment fields are all Optional — decodeIfPresent so a null
        // subfield degrades instead of crashing the whole report decode.
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.overallRisk = try container.decodeIfPresent(String.self, forKey: .overallRisk) ?? ""
        self.businessRisks = try container.decodeIfPresent([String].self, forKey: .businessRisks) ?? []
        self.financialRisks = try container.decodeIfPresent([String].self, forKey: .financialRisks) ?? []
        self.marketRisks = try container.decodeIfPresent([String].self, forKey: .marketRisks) ?? []
    }
}

// MARK: - Backend Report List Item

/// Decodable DTO matching backend GET /research/reports response items.
/// Maps to local AnalysisReport for UI display.
struct BackendReportListItem: Sendable {
    let id: String
    let stockId: String?
    let ticker: String
    let companyName: String?
    let industry: String?
    let investorPersona: String
    let status: String
    let title: String?
    let executiveSummary: String?
    let overallScore: Double?
    let fairValueEstimate: Double?
    let progress: Int?
    let currentStep: String?
    let createdAt: String
    /// When work actually STARTED (after the agent semaphore); nil while queued. Optional so
    /// old backend builds decode unchanged. See `ResearchViewModel.applyClientSideTimeoutPass`.
    let processingStartedAt: String?
    let completedAt: String?
    let userRating: Int?
    /// The CLAIM flag: set once the refund was claimed (the one-shot compare-and-set), which is
    /// BEFORE the refund itself runs. Retry's balance gate depends on exactly that meaning — a
    /// claimed row's DELETE refunds nothing — so it is never served from `refundConfirmed`.
    let isRefunded: Bool?
    let creditsCharged: Int?
    /// Whether the refund behind `isRefunded` actually LANDED (`refund_outcome`, migration
    /// 195). false = claimed but not confirmed ("Refund pending"); nil = an older backend, or a
    /// database without the column — keep the legacy "Refunded N credits" chip.
    let refundConfirmed: Bool?

    enum CodingKeys: String, CodingKey {
        case id
        case stockId = "stock_id"
        case ticker
        case companyName = "company_name"
        case industry
        case investorPersona = "investor_persona"
        case status, title
        case executiveSummary = "executive_summary"
        case overallScore = "overall_score"
        case fairValueEstimate = "fair_value_estimate"
        case progress
        case currentStep = "current_step"
        case createdAt = "created_at"
        case processingStartedAt = "processing_started_at"
        case completedAt = "completed_at"
        case userRating = "user_rating"
        case isRefunded = "is_refunded"
        case creditsCharged = "credits_charged"
        case refundConfirmed = "refund_confirmed"
    }
}

extension BackendReportListItem: Decodable {
    nonisolated init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try container.decode(String.self, forKey: .id)
        self.stockId = try container.decodeIfPresent(String.self, forKey: .stockId)
        self.ticker = try container.decode(String.self, forKey: .ticker)
        self.companyName = try container.decodeIfPresent(String.self, forKey: .companyName)
        self.industry = try container.decodeIfPresent(String.self, forKey: .industry)
        self.investorPersona = try container.decode(String.self, forKey: .investorPersona)
        self.status = try container.decode(String.self, forKey: .status)
        self.title = try container.decodeIfPresent(String.self, forKey: .title)
        self.executiveSummary = try container.decodeIfPresent(String.self, forKey: .executiveSummary)
        self.overallScore = try container.decodeIfPresent(Double.self, forKey: .overallScore)
        self.fairValueEstimate = try container.decodeIfPresent(Double.self, forKey: .fairValueEstimate)
        self.progress = try container.decodeIfPresent(Int.self, forKey: .progress)
        self.currentStep = try container.decodeIfPresent(String.self, forKey: .currentStep)
        self.createdAt = try container.decode(String.self, forKey: .createdAt)
        // Absent on old backend builds and on queued rows: never a decode failure.
        self.processingStartedAt = try container.decodeIfPresent(String.self, forKey: .processingStartedAt)
        self.completedAt = try container.decodeIfPresent(String.self, forKey: .completedAt)
        self.userRating = try container.decodeIfPresent(Int.self, forKey: .userRating)
        self.isRefunded = try container.decodeIfPresent(Bool.self, forKey: .isRefunded)
        self.creditsCharged = try container.decodeIfPresent(Int.self, forKey: .creditsCharged)
        // Absent on a backend that predates it: never a decode failure.
        self.refundConfirmed = try container.decodeIfPresent(Bool.self, forKey: .refundConfirmed)
    }
}

extension BackendReportListItem {
    /// This row's place in the list, the way the server's `before` reads it.
    var listCursor: String { "\(createdAt)|\(id)" }

    /// The server's own order. On the text it sent, not on a parsed `Date`: that keeps milliseconds
    /// only, and two reports can share one. (UTC throughout, so the text sorts as the time does.)
    func isOlder(than other: BackendReportListItem) -> Bool {
        (createdAt, id) < (other.createdAt, other.id)
    }
}

// MARK: - Backend Credits Response

/// Decodable DTO matching backend GET /users/me/credits response.
///
/// `ResearchViewModel.loadCredits()` decodes it, renders it on the Research card and writes it
/// through to `AppState.user.credits` (`CreditInfo.init(_:)` below) — so it must carry EVERY
/// `CreditInfo` field. Dropping `granted_total` / `granted_used` would make `monthlyTotal` /
/// `monthlyUsed` fall back to the lifetime-combined figures, and the Account card's
/// "Monthly Credits 4/50" would read 24/1250 for anyone who ever bought a pack.
struct BackendCreditsResponse: Sendable {
    let total: Int
    let used: Int
    let remaining: Int
    let resetsAt: String?
    /// The pool split. Optional because the app and backend deploy independently — a build
    /// carrying this type can hit a Railway instance that predates credit packs.
    ///
    /// Without it the Research card structurally cannot tell which part of the balance
    /// expires, and it printed "Renews <date>" over a total that includes never-expiring
    /// purchased credits.
    let grantedRemaining: Int?
    let purchasedRemaining: Int?
    /// The GRANTED pool's own totals — what the Account card's used/total fraction reads.
    let grantedTotal: Int?
    let grantedUsed: Int?

    enum CodingKeys: String, CodingKey {
        case total, used, remaining
        case resetsAt = "resets_at"
        case grantedRemaining = "granted_remaining"
        case purchasedRemaining = "purchased_remaining"
        case grantedTotal = "granted_total"
        case grantedUsed = "granted_used"
    }
}

extension BackendCreditsResponse: Decodable {
    nonisolated init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.total = try container.decode(Int.self, forKey: .total)
        self.used = try container.decode(Int.self, forKey: .used)
        self.remaining = try container.decode(Int.self, forKey: .remaining)
        self.resetsAt = try container.decodeIfPresent(String.self, forKey: .resetsAt)
        // decodeIfPresent, not decode: these are Optional AND may be absent from an older
        // backend. `decode` on an absent key throws even for an Optional type.
        self.grantedRemaining = try container.decodeIfPresent(Int.self, forKey: .grantedRemaining)
        self.purchasedRemaining = try container.decodeIfPresent(Int.self, forKey: .purchasedRemaining)
        self.grantedTotal = try container.decodeIfPresent(Int.self, forKey: .grantedTotal)
        self.grantedUsed = try container.decodeIfPresent(Int.self, forKey: .grantedUsed)
    }
}

extension CreditInfo {
    /// The shared balance from the Research tab's own read — field for field, so the write-through
    /// into `AppState.user.credits` loses nothing (see `BackendCreditsResponse`).
    init(_ response: BackendCreditsResponse) {
        self.init(
            total: response.total,
            used: response.used,
            remaining: response.remaining,
            resetsAt: response.resetsAt,
            grantedRemaining: response.grantedRemaining,
            purchasedRemaining: response.purchasedRemaining,
            grantedTotal: response.grantedTotal,
            grantedUsed: response.grantedUsed
        )
    }
}
