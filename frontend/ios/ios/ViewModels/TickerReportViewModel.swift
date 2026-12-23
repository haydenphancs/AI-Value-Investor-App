//
//  TickerReportViewModel.swift
//  ios
//
//  ViewModel for the Ticker Report screen - MVVM Architecture
//  Fetches real data from GET /stocks/{ticker}/report backend endpoint.
//

import Foundation
import Combine

extension Notification.Name {
    /// Posted after the server confirmed a delete made on the report's own screen, with the
    /// `research_reports` id under `TickerReportViewModel.deletedReportIdKey`. A broadcast,
    /// not a view callback: this screen also opens from notification covers on other tabs,
    /// which have no link to the Research list that must drop the card.
    static let caydexReportDeleted = Notification.Name("caydexReportDeleted")
}

@MainActor
class TickerReportViewModel: ObservableObject {
    // MARK: - Published Properties
    @Published var reportData: TickerReportData?
    @Published var isLoading: Bool = false
    @Published var error: String?

    /// What the error view's primary button should DO. Defaults to `.retry`, which is right
    /// for the transient majority (network, 5xx, generation timeout) and is what the screen
    /// offered unconditionally before. Set from `AppError.from(_:).suggestedAction` so an
    /// error that retrying cannot fix — chiefly a 402 out-of-credits — routes somewhere that
    /// can actually resolve it.
    @Published var errorAction: ErrorAction = .retry

    /// A failure that must NOT replace the report already on screen — chiefly a failed
    /// pull-to-refresh.
    ///
    /// `body` renders `reportData` before `error`, so setting `error` while a report is
    /// loaded produced NOTHING: the user pulled down, the request failed, the spinner
    /// retracted, and the app said nothing at all. A silent failure on a user-initiated
    /// action is exactly what the app-wide rule forbids. This drives a dismissible
    /// banner over the existing content instead.
    @Published var transientError: String?

    /// What the banner above can offer, and which action it is about. A refused regeneration
    /// (out of credits, a delisted ticker) lands in the same banner as a failed refresh; it
    /// used to be titled "Couldn't refresh" and never offered Buy Credits.
    @Published var transientErrorAction: ErrorAction = .retry
    @Published var transientErrorIsRegeneration = false

    /// The report is still owed, because no session was armed when this screen asked for it.
    ///
    /// A cold launch FROM a report-ready push opens this screen while the session is still
    /// `.restoring` (about half a second on a good network, minutes on a bad one), so
    /// `loadReport()` cannot fetch yet. That exit used to leave every state false, and the
    /// screen rendered the bare background: no header, no spinner, no way out, and nothing
    /// retried once the session arrived. The owner hit it tapping a report push on the lock
    /// screen on 2026-11-05. The view re-runs `loadReport()` when auth reaches `.authenticated`.
    @Published private(set) var awaitingSession = false

    // AI chat input (bound directly to CaydexAIChatBar in the View). The bar's onSend now seeds
    // the unified full-screen chat (AIChatScreen) with report context — see TickerReportView.
    @Published var aiInputText: String = ""

    // MARK: - Private Properties
    private let ticker: String
    /// The persona the ROUTE asked for — what Path B regenerates under. Not exposed: the
    /// report chat reads the persona of the report actually on screen (`reportData.agent`),
    /// because this defaults to warren_buffett on a notification route with no persona.
    private let persona: String
    /// Backend research_reports row ID. When present, the fetch path
    /// prefers the cached `ticker_report_data` JSONB (instant) over a
    /// fresh /stocks/{ticker}/report call (~30-60s + FMP cost).
    ///
    /// Cleared when Path B puts a NEWER report on screen (2026-12-20): that door saves no
    /// `research_reports` row, so the old id would share the old PDF, ground the chat on the
    /// old report and delete the wrong row.
    private var reportId: String?
    /// The analyst the ROUTE named, nil when it named none. `persona` then holds a default,
    /// which must never be borrowed for a saved paid run.
    private let routePersona: String?
    private var loadAttempts: Int = 0

    /// Whether OPENING this screen may fall through to the billable Path B on a miss.
    ///
    /// False for the notification route AND the Reports list. A "report ready" row lives 90
    /// days in the inbox, so tapping it after the report was DELETED (Path A answers
    /// REPORT_NOT_READY) used to regenerate for 20 credits with no prompt, and the fresh
    /// report was not even saved to the Reports list. A Reports card can be just as dead: it
    /// stayed tappable after a delete on this screen or on another device (2026-12-20).
    /// Opening a report is not a purchase decision, so both show `needsPaidRegeneration`
    /// instead and wait for the explicit "Regenerate · N credits" button.
    private let allowPaidOnOpen: Bool

    // Deep Dive Modules - stored once to avoid regenerating UUIDs on every access
    let deepDiveModules: [DeepDiveModule] = [
        DeepDiveModule(title: "Recent Price Movement", iconName: "chart.xyaxis.line", type: .recentPriceMovement),
        DeepDiveModule(title: "The Revenue Engine", iconName: "dollarsign.circle", type: .revenueEngine),
        DeepDiveModule(title: "Fundamentals & Growth", iconName: "chart.bar.fill", type: .fundamentalsGrowth),
        DeepDiveModule(title: "Future Forecast", iconName: "binoculars.fill", type: .futureForecast),
        DeepDiveModule(title: "Insider & Management", iconName: "person.2.fill", type: .insiderManagement),
        DeepDiveModule(title: "Hidden Market Signals", iconName: "eye.fill", type: .hiddenMarketSignals),
        DeepDiveModule(title: "Industry & Competitive Moat", iconName: "shield.fill", type: .moatCompetition),
        DeepDiveModule(title: "Macro-Economic & Geopolitical", iconName: "globe", type: .macroGeopolitical),
        DeepDiveModule(title: "Valuation & Institutions", iconName: "building.columns.fill", type: .wallStreetConsensus)
    ]

    // MARK: - Initialization
    init(ticker: String, persona: String = "warren_buffett") {
        self.ticker = ticker
        self.persona = persona
        self.routePersona = persona
        self.reportId = nil
        self.allowPaidOnOpen = true
        loadReport()
    }

    /// Init from a Reports-tab `AnalysisReport`. Carries the backend
    /// row ID so we can hit the cached ticker_report_data JSONB and
    /// preserves the persona the report was generated with.
    init(report: AnalysisReport) {
        self.ticker = report.ticker
        self.persona = report.persona.backendKey
        self.routePersona = report.persona.backendKey
        self.reportId = report.backendId
        // NEVER bill from a tap on a list card — see `allowPaidOnOpen`.
        self.allowPaidOnOpen = false
        loadReport()
    }

    /// Init from a NOTIFICATION route — the same three fields `init(report:)` carries, but
    /// from a `route` dict rather than a list row.
    ///
    /// "PLUG analysis is ready" used to open `TickerDetailView`, so the body's promise ("tap
    /// to read the full report") was never kept. Routing it to this screen needs the persona:
    /// a ticker holds one report per persona, so `init(ticker:)`'s `warren_buffett` default
    /// would have opened the wrong one for five of the six PLUG notifications in one feed.
    ///
    /// `reportId` reaches the cached `ticker_report_data` JSONB directly. Both are optional
    /// because rows written before the backend sent `persona` have neither — that path
    /// degrades to the default persona rather than failing.
    init(ticker: String, persona: String?, reportId: String?) {
        self.ticker = ticker
        self.persona = persona ?? "warren_buffett"
        self.routePersona = (persona?.isEmpty ?? true) ? nil : persona
        // An empty id is no id: Path A would request `/research/reports//ticker-report`.
        self.reportId = (reportId?.isEmpty ?? true) ? nil : reportId
        // NEVER bill from a notification tap — see `allowPaidOnOpen`.
        self.allowPaidOnOpen = false
        loadReport()
    }

    /// Preview-only initializer: sets data synchronously, no async Task.
    init(ticker: String, preloadedReport: TickerReportData) {
        self.ticker = ticker
        self.persona = "warren_buffett"
        self.routePersona = nil
        self.reportId = nil
        self.allowPaidOnOpen = true
        self.reportData = preloadedReport
        self.isLoading = false
    }

    // MARK: - Data Loading

    func loadReport() {
        // The direct report path runs the SAME pipeline for the same cost as
        // /research/generate on a cache miss (~17 Gemini + ~20 FMP calls), so it carries the
        // same account requirement. Gating only /research/generate would have made that gate
        // cosmetic — this is the other door into the identical spend.
        guard AppActions.shared.isSignedIn else {
            // Record what is owed BEFORE leaving: this exit must never leave the screen with
            // nothing to draw. See `awaitingSession`.
            awaitingSession = true
            error = nil
            AppActions.shared.requestSignIn(for: "view AI analysis")
            isLoading = false
            return
        }

        awaitingSession = false
        isLoading = true
        error = nil
        clearTransientError()
        // Reset the ACTION too. It is sticky state — a previous 402 leaves `.upgrade`
        // behind, so the next unrelated failure (a timeout, say) offered "Get Credits"
        // to a user with a full balance and no way to retry.
        errorAction = .retry
        loadAttempts += 1

        Task { [weak self] in
            guard let self = self else { return }
            await self._fetchReport(allowPaidGeneration: self.allowPaidOnOpen)
        }
    }

    /// True when a refresh found no cached report and the only way forward COSTS 20 CREDITS.
    /// The view renders an explicit "Regenerate" affordance; nothing spends until it is tapped.
    @Published var needsPaidRegeneration: Bool = false

    /// Pull-to-refresh. **Never bills.**
    ///
    /// This used to call `_fetchReport()` directly, which skips `loadReport`'s sign-in gate and
    /// falls through to the BILLABLE Path B on a cache miss. That is not a rare state: the
    /// backend cache is close-ALIGNED, not a rolling TTL — `is_cache_fresh` compares against
    /// the most recent weekday 6:00pm ET — so a report generated at 5:55pm ET is stale at
    /// 6:00pm. Open the screen, wait ten minutes, pull down, and 20 credits are gone with no
    /// dialog and no cost disclosure. Same session, no backgrounding needed.
    ///
    /// A pull gesture is a reflex. It must not be able to spend money, so a miss surfaces the
    /// cost and waits for a deliberate tap instead. That removes the whole class rather than
    /// putting a modal in front of a gesture people repeat.
    func refresh() async {
        guard AppActions.shared.isSignedIn else {
            AppActions.shared.requestSignIn(for: "view AI analysis")
            return
        }
        clearTransientError()
        // In its own task: SwiftUI cancels a `.refreshable` task when the view re-renders, and a
        // cancelled request comes back as an error with no words.
        await Task { await self._fetchReport(allowPaidGeneration: false) }.value
    }

    /// The deliberate, disclosed spend. Only reachable from the "Regenerate · N credits"
    /// button the view shows when `needsPaidRegeneration` is true.
    func regenerateForCredits() async {
        guard AppActions.shared.isSignedIn else {
            AppActions.shared.requestSignIn(for: "generate AI analysis")
            return
        }
        needsPaidRegeneration = false
        clearTransientError()
        isLoading = true
        await _fetchReport(allowPaidGeneration: true)
    }

    /// Bumped by every plan-change re-read: only the newest may write (a purchase and then its
    /// restore can land two in a row, and the older answer was shaped by the older plan).
    private var entitlementReloadGeneration = 0

    /// Bumped FIRST by every plan change this screen hears, before the re-read's own guard, so a
    /// change heard while the first load is still running counts too. A load remembers it when
    /// it starts, and one that lands under a newer value re-reads once (`rereadIfThePlanMoved`).
    private var entitlementChangesHeard = 0

    /// Re-read the report after the plan changed, keeping it on screen. **Never bills.**
    ///
    /// The report is plan-shaped (owner 2026-12-21, "Gate it like Holders"): the server
    /// withholds its Congress block from Free and raises `congress_locked`. The copy on screen
    /// was shaped by the plan it was read under, so someone who bought Pro from the lock kept
    /// the lock, and a lapsed plan kept Congress, until the screen closed.
    ///
    /// A SAVED report is re-read by its row (Path A's free read). One with no saved row came
    /// from Path B (which clears `reportId`) under this screen's ticker and analyst, so it is
    /// re-read through the report's CACHED READ for the same pair, a route of its own
    /// (`getCachedTickerReport`, `GET /stocks/{ticker}/report/cached`): the server answers from
    /// its free caches only and never charges, generates or joins a generation. Never the
    /// billable route: a plan change is not a report purchase. An answer replaces the report
    /// only while it is the newest re-read and the same report (company and analyst). Nobody
    /// asked for this read, so a failure (a 404 once the cached report has aged out, or from a
    /// server older than that route; a network error) keeps the report and logs: no banner, no
    /// alert, no error view.
    func reloadAfterEntitlementChange() async {
        entitlementChangesHeard &+= 1
        guard AppActions.shared.isSignedIn, reportData != nil else { return }
        entitlementReloadGeneration &+= 1
        let generation = entitlementReloadGeneration
        let savedId = reportId
        let endpoint: APIEndpoint
        let target: String
        if let savedId {
            endpoint = .getResearchTickerReport(reportId: savedId)
            target = "report \(savedId)"
        } else {
            endpoint = .getCachedTickerReport(ticker: ticker, persona: persona)
            target = "\(ticker)/\(persona) (no saved row)"
        }
        do {
            let response: TickerReportAPIResponse = try await APIClient.shared.request(
                endpoint: endpoint,
                responseType: TickerReportAPIResponse.self
            )
            // A newer plan change owns it, or another report replaced this one meanwhile.
            guard generation == entitlementReloadGeneration, reportId == savedId else { return }
            let fresh = response.toTickerReportData()
            // And it must be the report on screen: the same company and the same analyst.
            guard let shown = reportData, shown.symbol == fresh.symbol, shown.agent == fresh.agent else {
                print("⚠️ [TickerReport] Plan-change re-read of \(target) answered \(fresh.symbol)/\(fresh.agent), not the report on screen: keeping it")
                return
            }
            reportData = fresh
            print("✅ [TickerReport] \(target) re-read after a plan change")
        } catch {
            // APIClient wraps cancellation into a network error, so check the task instead.
            guard !Task.isCancelled else { return }
            print("⚠️ [TickerReport] Plan-change re-read of \(target) failed, keeping the report on screen: \(type(of: error)): \(error)")
        }
    }

    /// A load asked for under an older plan comes back shaped by that plan (the server reads the
    /// plan when the request arrives), and it can land AFTER the change's own re-read ran, or
    /// when that re-read found nothing on screen. Re-read once for the plan now in force, through
    /// the same free, fenced `reloadAfterEntitlementChange`: never billable, never an alert, and
    /// it starts no load, so never a loop. (Its bump can cost a load still running one more free
    /// read, never more.)
    private func rereadIfThePlanMoved(since entitlementAtStart: Int) {
        guard entitlementAtStart != entitlementChangesHeard else { return }
        Task { [weak self] in await self?.reloadAfterEntitlementChange() }
    }

    /// What a paid run from "Report No Longer Available" should generate: the route's ticker
    /// and the analyst the route NAMED. nil when it named none, so a saved run never borrows
    /// the default analyst.
    var savedRunTarget: (ticker: String, personaKey: String)? {
        guard !ticker.isEmpty, let personaKey = routePersona else { return nil }
        return (ticker, personaKey)
    }

    /// The Buy Credits sheet closed. Whatever was bought (or not), an "out of credits" message
    /// no longer describes anything the user can check, and its only button sold more credits.
    ///
    /// Offers the PRICED button again and never fetches: a paid call from a sheet's dismissal
    /// would charge with no tap. Someone who bought nothing is refused again before any charge.
    func resumeAfterCreditsSheet() {
        if reportData != nil {
            if transientErrorAction == .upgrade { clearTransientError() }
            return
        }
        guard errorAction == .upgrade else { return }
        error = nil
        errorAction = .retry
        needsPaidRegeneration = true
    }

    func clearTransientError() {
        transientError = nil
        transientErrorAction = .retry
        transientErrorIsRegeneration = false
    }

    /// The backend `ErrorCode`s that mean "this stored report isn't available", as opposed to
    /// "we couldn't reach it". Only these justify falling through to the BILLABLE live fetch.
    ///
    /// Sourced from `research.py::get_research_ticker_report`, which documents its own
    /// contract: REPORT_NOT_FOUND (no row), REPORT_NOT_READY (still generating),
    /// DATA_INCOMPLETE (completed but the JSONB column was empty). Keep in step with it —
    /// `/list-error-codes` verifies the enum on both sides.
    private static let fallthroughErrorCodes: Set<String> = [
        "REPORT_NOT_FOUND",
        "REPORT_NOT_READY",
        "DATA_INCOMPLETE",
    ]

    /// True when the stored report is genuinely absent, so regenerating is the right move.
    ///
    /// Everything else — network, timeout, 5xx, rate-limit, decode, auth — is a TRANSPORT or
    /// CONTRACT failure. Those must surface, because falling through spends the user's money
    /// on a report they already paid for.
    static func reportIsGenuinelyUnavailable(_ error: Error) -> Bool {
        guard let apiError = error as? APIError else { return false }
        switch apiError {
        case .notFound:
            return true
        case .businessError(let code, _):
            return fallthroughErrorCodes.contains(code)
        default:
            // .networkError, .decodingError, .serverError, .rateLimited, .unauthorized,
            // .forbidden, .unknown — all mean "we could not read it", not "it is not there".
            return false
        }
    }

    /// Core fetch logic — shared by loadReport() and refresh()
    private func _fetchReport(allowPaidGeneration: Bool = true) async {
        let attempt = self.loadAttempts
        // The plan this load was asked under: a change heard before it lands is applied after it.
        let entitlementAtStart = entitlementChangesHeard
        print("📊 [TickerReport] Loading report for \(self.ticker) with persona \(self.persona) (attempt \(attempt))...")

        // Path A — cached JSONB on a known research_reports row.
        // This is the fast path when navigating from the Reports tab:
        // the report was already generated, the full TickerReportResponse
        // is stored in ticker_report_data, and this returns instantly
        // with zero new FMP/Gemini calls.
        if let reportId = self.reportId {
            do {
                let response: TickerReportAPIResponse = try await APIClient.shared.request(
                    endpoint: .getResearchTickerReport(reportId: reportId),
                    responseType: TickerReportAPIResponse.self
                )
                print("✅ [TickerReport] Cache hit via report \(reportId) for \(response.symbol) (persona=\(self.persona))")
                self.reportData = response.toTickerReportData()
                self.error = nil
                self.isLoading = false
                self.rereadIfThePlanMoved(since: entitlementAtStart)
                return
            } catch {
                // ⚠️ FALL THROUGH ONLY WHEN THE REPORT GENUINELY ISN'T THERE.
                //
                // Path B below is BILLABLE: on a cache miss it runs the full ~17 Gemini +
                // ~20 FMP pipeline and charges 20 credits. This `catch` used to be
                // unqualified, so ANY failure reaching it — a network blip, a timeout, a
                // transient 500, a rate-limit, or a Codable `decodingError` — silently
                // re-bought a report the user already owns.
                //
                // The realistic case: you open last week's report from the Reports tab, the
                // connection hiccups, that (ticker, persona) cache row has since rotated out
                // of the close cycle → 20 credits, no prompt, no way to tell it happened.
                // A DTO drift is worse still: the decode fails every time, so that report
                // charges on EVERY open, forever.
                //
                // The backend documents exactly three "not there" outcomes for this route
                // (research.py `get_research_ticker_report`), and only those may fall through.
                // A refresh may confirm the report is gone, but must never BUY a new one.
                // Surface the cost instead and let the user decide.
                if !allowPaidGeneration {
                    if Self.reportIsGenuinelyUnavailable(error) {
                        self.needsPaidRegeneration = true
                        self.error = nil
                        self.clearTransientError()
                    } else {
                        // A refresh that failed for TRANSPORT reasons. The report the
                        // user is reading is still valid and still on screen, so this
                        // goes to the banner — writing `error` here set a field the
                        // view can never reach while `reportData` is non-nil.
                        let appError = AppError.from(error)
                        if appError.isCancellation, self.reportData != nil {
                            // Nothing failed and its message is empty: the report stays as it is.
                            self.isLoading = false
                            return
                        }
                        if self.reportData == nil {
                            self.error = appError.message
                            self.errorAction = appError.suggestedAction
                        } else {
                            self.transientError = appError.message
                        }
                    }
                    self.isLoading = false
                    return
                }
                if Self.reportIsGenuinelyUnavailable(error) {
                    print("⚠️ [TickerReport] Cached ticker_report_data unavailable for \(reportId): \(type(of: error)): \(error.localizedDescription). Falling back to live fetch.")
                } else {
                    print("❌ [TickerReport] Cached report \(reportId) failed to load (\(type(of: error)): \(error)) — NOT falling through to a billable regeneration.")
                    self.isLoading = false
                    if self.reportData == nil {
                        self.error = self.userFriendlyError(error)
                        // Same routing as Path B below — this branch used to leave
                        // `errorAction` at whatever a previous failure had set.
                        self.errorAction = AppError.from(error).suggestedAction
                    } else {
                        self.transientError = AppError.from(error).message
                    }
                    return
                }
            }
        }

        // Path B — generate (or hit the 24h ticker_report_data cache
        // by ticker+persona) via the public ticker-report endpoint.
        //
        // ⚠️ Guarded here too, not only in Path A's catch. When `reportId` is nil — the direct
        // navigation from search or the watchlist — Path A is skipped ENTIRELY, so a refresh
        // arrives straight here. Without this a pull-to-refresh on any ticker opened that way
        // bills on the first stale close-cycle boundary.
        if !allowPaidGeneration {
            if self.reportData != nil {
                // A report is on screen with no saved row behind it: it came from Path B, whose
                // only re-read is the billable route. It has not "aged out", so never say so.
                self.transientError = "This report isn't saved in your Reports list, so there is nothing newer to load. Use Run Again in the menu for a fresh one."
            } else {
                self.needsPaidRegeneration = true
            }
            self.isLoading = false
            return
        }

        do {
            let response: TickerReportAPIResponse = try await APIClient.shared.request(
                endpoint: .getTickerReport(ticker: self.ticker, persona: self.persona),
                responseType: TickerReportAPIResponse.self
            )

            print("✅ [TickerReport] Report loaded successfully for \(response.symbol)")
            print("   Quality Score: \(response.qualityScore)")
            print("   Agent: \(response.agent)")
            print("   Sections: fundamentals=\(response.fundamentalMetrics.count), criticalFactors=\(response.criticalFactors.count)")

            let reportData = response.toTickerReportData()
            self.reportData = reportData
            self.error = nil
            // This report has no saved row: drop the id of the one it replaced.
            self.reportId = nil
            self.isLoading = false
            self.rereadIfThePlanMoved(since: entitlementAtStart)

        } catch {
            // Surface the underlying error type so future debugging
            // can distinguish APIError.notFound vs decoding vs network.
            print("❌ [TickerReport] Failed to load report: \(type(of: error)): \(error)")
            if let apiError = error as? APIError {
                print("   API Error: \(apiError)")
            }
            print("   Error details: \(error.localizedDescription)")

            self.isLoading = false
            if self.reportData == nil {
                self.error = self.userFriendlyError(error)
                // What the user can actually DO about it.
                //
                // The message copy below stays bespoke (it names the ticker, which
                // `AppError` cannot), but the ACTION is taken from `AppError.from(_:)` so this
                // screen agrees with every other surface about where an error sends you. It
                // used to be dropped entirely: a 402 INSUFFICIENT_CREDITS carries
                // `action: "upgrade"`, but the error view offered only Retry — which re-issues
                // the identical request and 402s again — with no route to Buy Credits. A user
                // out of credits was stuck in a loop on the one screen that could sell them the
                // fix (SYSTEM_DESIGN_GUIDELINES §9b.7).
                self.errorAction = AppError.from(error).suggestedAction
                if case .timeout = AppError.from(error) {
                    // The server keeps working on a run this phone stopped waiting for.
                    self.error = "This is taking longer than usual. Your report may still be finishing, so try again in a moment."
                }
                // Don't set reportData — let the error view show with retry button
            } else {
                // "Regenerate · N credits" tapped over a report already on screen
                // (`regenerateForCredits`) and refused — e.g. 409 TICKER_DELISTED once the
                // cached report aged out, refused before any charge. `body` renders
                // `reportData` before `error`, so writing `error` here showed the old report
                // back with no word at all. The banner is the one surface over a loaded
                // report, the same routing as Path A's refresh failures above.
                self.transientErrorAction = AppError.from(error).suggestedAction
                self.transientErrorIsRegeneration = true
                self.transientError = AppError.from(error).message
            }
        }
        // Re-read the shared balance on EVERY outcome of the paid door: a cache miss
        // precharges the report's credits (refunded if it is not delivered), a transport
        // failure says nothing about whether the server charged, and `regenerateForCredits`
        // arrives here too. Nothing else on this screen would ever tell the Research badge or
        // the Account card. Fire-and-forget through AppState, which joins and orders reads;
        // Path A (free) and the refresh-only early returns above do not reach this line.
        AppActions.shared.refreshCredits()
    }

    // MARK: - Detailed-Analysis PDF

    /// Which PDF sheet to present (nil = none). `.view` opens the in-app viewer;
    /// `.share` opens the viewer and immediately offers the iOS share sheet.
    @Published var pdfSheet: PDFSheet?

    enum PDFSheet: Identifiable {
        case view, share
        var id: String { self == .view ? "view" : "share" }
    }

    /// The detailed-analysis PDF exists only for saved research reports (rows
    /// with a backend id). Direct/ad-hoc fetches (reportId == nil) can't export.
    var canExportPDF: Bool { reportId != nil }
    var pdfReportId: String? { reportId }

    /// Delete acts on the saved row, so a report without one offers no Delete.
    var canDelete: Bool { reportId != nil }

    /// The `research_reports` row this screen is rendering, when it has one.
    ///
    /// Sent to the chat so it can ground on the FROZEN report on screen rather than
    /// on `ticker_report_cache`, which is close-aligned and goes stale at the next
    /// weekday 18:00 ET — after which a saved report resolved to no context at all
    /// and the assistant silently answered from live market data instead.
    var backendReportId: String? { reportId }

    func shareTapped() {
        guard reportId != nil else { return }
        pdfSheet = .share
    }

    func viewDetailedAnalysis() {
        guard reportId != nil else { return }
        pdfSheet = .view
    }

    /// Soft-delete this report via DELETE /research/reports/{id}. Returns
    /// true on success so the caller can dismiss the screen. No-op when
    /// the report isn't backed by a research_reports row (reportId is nil
    /// for ad-hoc fetches from Trending Analyses, where there's nothing
    /// to delete on the server).
    ///
    /// A failure is a toast, never `error`: Delete exists only over a loaded report, and
    /// `body` draws `reportData` before `error`, so that message could not be seen.
    func deleteReport() async -> Bool {
        guard let reportId = self.reportId else {
            print("🗑️ [TickerReport] Delete tapped but no reportId — skipping")
            return false
        }
        do {
            try await APIClient.shared.request(endpoint: .deleteReport(reportId: reportId))
            print("🗑️ [TickerReport] Report \(reportId) deleted")
            // Only once the server confirmed it, or a failed delete would hide a live report.
            NotificationCenter.default.post(
                name: .caydexReportDeleted, object: nil,
                userInfo: [Self.deletedReportIdKey: reportId]
            )
            return true
        } catch {
            print("❌ [TickerReport] Delete failed: \(error)")
            AppActions.shared.reportMutationFailure(error, action: "delete this report")
            return false
        }
    }

    /// `userInfo` key of `.caydexReportDeleted`. `nonisolated`: read in an observer closure.
    nonisolated static let deletedReportIdKey = "reportId"

    // MARK: - Error Helpers

    private func userFriendlyError(_ error: Error) -> String {
        if let apiError = error as? APIError {
            switch apiError {
            case .networkError:
                // The app-wide copy (offline / timed out). A cancelled request has no words.
                let message = AppError.from(apiError).message
                return message.isEmpty ? "Something went wrong. Please try again." : message

            // Phase 3: backend now emits {error_code, user_message, …}
            // on the report-pipeline endpoints, surfaced as
            // .businessError. Route by code so users see actionable
            // copy (retry vs. wait vs. check symbol) and our logs
            // carry the underlying cause.
            case .businessError(let code, let message):
                switch code {
                case "TICKER_NOT_FOUND":
                    return "Ticker '\(ticker)' wasn't found. Check the symbol and try again."
                // Refused before any charge. The backend's own sentence (ticker, exchange, date,
                // "you haven't been charged"), through the typed AppError case so this screen and
                // the Research tab say the same thing; its `.goBack` action means no Retry.
                case "TICKER_DELISTED":
                    return AppError.from(apiError).message
                case "INVALID_PERSONA":
                    return "That investor persona isn't supported."
                case "INVALID_INPUT":
                    return message.isEmpty
                        ? "The request was invalid. Please try again."
                        : message
                case "FMP_RATE_LIMITED":
                    return "Market data is rate-limited right now. Please try again in a minute."
                case "FMP_UNAVAILABLE":
                    return "Our market data provider is temporarily unavailable. Try again shortly."
                case "GEMINI_QUOTA_EXCEEDED":
                    return "AI analysis quota exceeded. Please try again in a few minutes."
                case "GEMINI_UNAVAILABLE":
                    return "The AI analysis engine is temporarily unavailable. Try again shortly."
                case "DATA_INCOMPLETE":
                    return "We couldn't gather enough data for \(ticker) to produce a full report."
                case "REPORT_GENERATION_FAILED":
                    return "Report generation failed. Please try again."
                case "REPORT_NOT_FOUND":
                    return "That report no longer exists."
                case "REPORT_NOT_READY":
                    return "The report is still generating. Try again in a few seconds."
                case "INSUFFICIENT_CREDITS":
                    return "You're out of credits. Upgrade your tier or wait for the monthly reset."
                default:
                    // Unknown code — show backend's user_message
                    // verbatim so we still surface the cause without
                    // shipping an iOS update.
                    return message.isEmpty
                        ? "Something went wrong. Please try again."
                        : message
                }

            case .serverError(let code):
                return "Server error (\(code)). The AI report generation may have timed out. Try again."
            case .notFound:
                return "Ticker '\(ticker)' was not found. Check the symbol and try again."
            case .decodingError:
                return "Received unexpected data from the server. This is a bug — please report it."
            case .rateLimited(let retryAfter):
                return "You've hit a request limit. Try again in \(retryAfter)s."
            case .unauthorized:
                return "Your session expired. Please sign in again."
            case .forbidden:
                return "You don't have access to this. If this seems wrong, contact support."
            // The report endpoints are guest-capable, so neither of these should be reachable
            // here — but routing them through `AppError` rather than inventing local copy keeps
            // the wording identical to every other auth surface in the app.
            case .authRequired, .authError:
                return AppError.from(apiError).message
            case .unknown(let message):
                return message.isEmpty
                    ? "Something went wrong. Please try again."
                    : message
            }
        }
        return "Could not load report. Please check your connection and try again."
    }
}
