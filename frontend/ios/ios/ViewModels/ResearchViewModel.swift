//
//  ResearchViewModel.swift
//  ios
//
//  ViewModel for Research screen - MVVM Architecture
//  Fetches real data from backend for reports, credits, and manages AI generation.
//

import Foundation
import Combine

@MainActor
class ResearchViewModel: ObservableObject {
    // MARK: - Published Properties
    @Published var selectedTab: ResearchTab = .research
    @Published var searchText: String = ""
    @Published var quickTickers: [QuickTicker] = QuickTicker.defaults
    @Published var personas: [AnalysisPersona] = AnalysisPersona.allCases
    /// The analyst the Research tab has pre-selected.
    ///
    /// `private(set)` on purpose: every user-driven change must go through `selectPersona(_:)`
    /// so it can mark `personaManuallyChosen`. The two picker surfaces
    /// (`PersonaSelectionSection`, `PersonasSheet`) used to write straight through
    /// `$viewModel.selectedPersona`, which would bypass that flag silently. `ContentView` now
    /// hands them a `Binding` whose setter calls the method, and this access level is what
    /// turns a future direct binding into a compile error instead of a quiet regression.
    @Published private(set) var selectedPersona: AnalysisPersona = AnalysisPersona.settingsDefault
    /// True once the user has tapped an analyst during THIS visit to the Research tab.
    /// Reset by `researchTabDidActivate()`, so a manual pick wins until they leave and return.
    private var personaManuallyChosen = false
    /// The account that made that pick, so reconnecting the SAME account keeps it.
    private var personaPickOwnerId: String?
    @Published var features: [AnalysisFeature] = AnalysisFeature.allFeatures
    /// Optional on purpose: nil = "not loaded yet / couldn't load". It used to
    /// default to a hardcoded 47-credit mock and STAY there when the fetch failed,
    /// so every user saw a fabricated balance that contradicted their real one.
    ///
    /// A MIRROR of `AppState.user.credits`, which is what the tab DISPLAYS. Kept because the
    /// Generate / Retry gates read it, and `loadCredits()` (pinned by tests) still writes it —
    /// then hands the same answer to AppState, which may refuse an out-of-order one; the
    /// view's `.onChange` feeds every AppState change back here through `adoptSharedCredits`.
    @Published var creditBalance: CreditBalance?
    @Published var trendingAnalyses: [TrendingAnalysis] = TrendingAnalysis.mockTrending
    @Published var analysisCost: AnalysisCost = .standard
    /// Backend ids of reports this session has launched that are still in
    /// flight (pending/processing). Bounded by `maxConcurrentGenerations` —
    /// drives the Generate button's enable/spinner state and gates new runs.
    @Published var inFlightReportIds: Set<String> = []
    /// Per-report live progress (percent + step) streamed from each
    /// generation's /status poll and mirrored onto its processing card.
    /// Keyed by backend report id.
    @Published var liveProgress: [String: (progress: Int, step: String)] = [:]
    @Published var error: String?
    /// Generate, Retry or Run Again would buy a report the user already has.
    @Published var repeatPurchase: RepeatPurchase?

    /// Max reports one user may run at once. Mirrors the backend
    /// `MAX_CONCURRENT_REPORTS_PER_USER` cap (the server is the source of truth,
    /// enforcing it atomically pre-charge); this is the client-side gate.
    let maxConcurrentGenerations = 4

    // Reports Tab Properties
    @Published var reports: [AnalysisReport] = []
    /// Set once, kept: restored in `init` and written on every pick (TestFlight 1.0 (9),
    /// "set up once and permanently keep them" — the sort used to fall back to Newest First on
    /// every launch). The restore in `init` does not fire this observer, which is fine: `reports`
    /// is empty then, and every rebuild of it in `loadReports()` ends in `sortReports()`.
    @Published var reportSortOption: ReportSortOption = .dateNewest {
        didSet {
            sortReports()
            UserDefaults.standard.set(reportSortOption.storageID, forKey: Self.reportSortKey)
        }
    }
    /// Empty until a real community feed exists. It used to default to compiled-in mock
    /// testimonials, which a release build would have shown as if real users wrote them.
    @Published var communityInsights: [CommunityInsight] = []

    // MARK: - Reports Tab: Search + Multi-Select
    /// Distinct from `searchText` (which drives the Research-tab stock target
    /// search + generateAnalysis). This one only filters the Reports list.
    @Published var reportSearchText: String = ""
    @Published var isReportSearchActive: Bool = false
    /// The persona filter tags the user chose, exactly as persisted — including a tag whose chip
    /// is not on screen right now. Changed only by `togglePersonaTag(_:)`, which also saves it;
    /// READ from the store in `init` and again in `handleIdentityChange`. No `didSet` save on
    /// purpose: that re-read must not write the store back.
    @Published private var savedPersonaKeys: Set<String> = []

    /// Persona keys selected as filter tags (empty = show all personas): the SAVED tags that
    /// have a chip in the row, i.e. a persona `personas` still serves.
    ///
    /// Derived, never written back. Now that the tags survive a relaunch, a saved tag for an
    /// analyst the backend has since stopped serving would otherwise keep filtering the list
    /// with no chip anywhere to switch it off — this screen has no "clear filters" control, so
    /// the user could never get their other reports back. Intersecting here hides it instead,
    /// and keeps it in the store so it comes back if that analyst is served again.
    var selectedPersonaKeys: Set<String> {
        savedPersonaKeys.intersection(personas.map(\.key))
    }
    @Published var isSelectingReports: Bool = false
    /// Keyed by `backendId` — the server row id, which `AnalysisReport.id` now also derives
    /// from — so a selection survives the 5s poll reload. Mock rows have no `backendId` and
    /// are therefore not selectable — which is fine, they can't be deleted either.
    @Published var selectedReportIds: Set<String> = []
    @Published var isDeletingReports: Bool = false
    @Published var showDeleteConfirm: Bool = false

    // Search results (as-you-type)
    @Published var searchResults: [StockSearchResult] = []
    /// True when the Reports tab has nothing to show because the user is signed out —
    /// distinct from "you have no reports yet", which needs different copy.
    ///
    /// ⚠️ This is a SNAPSHOT taken during `loadReports()`, not a live read of auth. It was
    /// previously written once from `init` — which runs at launch, while session restore is
    /// still in flight — and nothing ever recomputed it, so a signed-in user was told to sign
    /// in for the rest of the app run. Anything that changes auth MUST re-run `loadReports()`;
    /// `ResearchViewWithBinding` does that on `.task(id: isActiveTab)` and through
    /// `.reloadOnIdentityChange`. A pass is only ever gated by APIClient REFUSING the request
    /// (no token armed), and the disarm that causes that bumps `identityGeneration`, so the
    /// heal that re-arms it always reaches `handleIdentityChange`.
    /// `private(set)`: the gate is decided ONLY from a list outcome inside `loadReports()`, so no
    /// view can write it from a pre-flight auth read (the defect this whole pass removed).
    @Published private(set) var requiresSignInForReports: Bool = false

    /// A credential is stored but not yet armed. Renders as "Reconnecting…", never as the
    /// sign-in prompt: this user is not signed out, and `AppState.requestSignIn` deliberately
    /// refuses to prompt in this window anyway, so the button would do nothing.
    @Published private(set) var isReconnectingReports: Bool = false

    /// What the Reports list may say about `reports` (see `ReportsListPhase`). `private(set)`: only
    /// an outcome of the list load, a retry or an identity change moves it.
    @Published private(set) var reportsPhase: ReportsListPhase = .loading

    /// Counts the list ANSWERS applied to `reports` — not refusals, failures or dropped answers.
    /// `performBackendLoad` compares it across its run to know whether a list arrived.
    private var appliedReportAnswers = 0

    /// When `loadBackendData()` last brought a list. Drives `loadIfStale()` so re-entering the
    /// tab does not refetch on every switch. Deliberately NOT set on a pass APIClient refused
    /// (signed out / reconnecting) nor on one whose list never arrived — those must stay
    /// eligible for an immediate reload.
    private var lastLoadedAt: Date?

    /// Request ordering for `loadReports()`. Its callers overlap (the 5 s poll, every running
    /// generation's stream, pull-to-refresh, retry, delete), and nothing orders their answers:
    /// a list GET sent before a report completed but answered after the completion reload
    /// flipped the finished card back to a dimmed PROCESSING card for one poll. An outcome is
    /// applied only when it is newer than the last one applied.
    private var reportsRequestSeq = 0
    private var reportsAppliedSeq = 0
    /// How many reports one list read asks for (`loadReports`), newest first.
    private static let reportsPageSize = 50
    /// How many a read below that page asks for (`loadOlderReports`): the server's maximum.
    private static let olderReportsPageSize = 100
    /// Every row the server has sent, newest first: the newest page, then the older ones.
    /// `reports` is built from it, less the rows dismissed here.
    private var backendReportsHeld: [BackendReportListItem] = []
    /// Until this is `.complete` the account may own reports the list does not show: "Select All"
    /// cannot reach those, and the delete confirmation says so.
    @Published private(set) var olderReportsPhase: OlderReportsPhase = .unknown
    private var olderReportsTask: Task<Void, Never>?
    /// The next list answer also reads what is below its page. Every full load asks for that; the
    /// 5 s poll and a running report's re-reads want the newest page only.
    private var wantsOlderReports = true

    /// Bumped on every identity change, so a load that started under the previous identity
    /// never stamps `lastLoadedAt` for the new one.
    private var identityEpoch = 0

    /// How long a completed load stays fresh.
    ///
    /// Mirrors the SHAPE of `HomeDashboardViewModel.stalenessWindow` but deliberately not its
    /// value: Home is pinned to 60s to match the server's `_CACHE_TTL_SECONDS`, while reports
    /// change on human timescales, so 300s. Do not "unify" them.
    ///
    /// `nonisolated` for the same reason as Home's — it is a default argument on
    /// `loadIfStale(maxAge:)`, and a default argument is checked as nonisolated at the call
    /// site. Safe: an immutable `Sendable` literal.
    nonisolated private static let stalenessWindow: TimeInterval = 300

    @Published var isSearching: Bool = false
    @Published var showSearchResults: Bool = false

    // Sheet presentation flags
    @Published var showCreditsSheet: Bool = false
    @Published var showPersonasSheet: Bool = false
    @Published var showProfileSheet: Bool = false
    @Published var showTargetSearchSheet: Bool = false

    /// Currently chosen company. Constraint: only one ticker at a time.
    /// Setting this also drives `searchText` so `generateAnalysis()` keeps working.
    @Published var selectedTarget: StockSearchResult?

    // MARK: - Dependencies
    private let apiClient: APIClient
    private let stockRepository: StockRepository
    private let pollingManager: TaskPollingManager
    private var searchTask: Task<Void, Never>?
    private var reportsPollTask: Task<Void, Never>?
    /// One status monitor per `generateAnalysis()` tap, keyed by a per-tap token (the report id
    /// is not known until the POST answers) and stamped with the ACCOUNT that tapped. Each
    /// removes itself when it ends.
    ///
    /// `handleIdentityChange` cancels every monitor another account owns, and every arm checks
    /// its owner is still `AppActions.shared.currentAccountId`. Left running, a monitor outlived
    /// the account that started it: after sign-out every `/status` tick is refused pre-flight as
    /// `.signInRequired`, which the poller treats as transient, so it ran to its 300 s deadline
    /// and the poll-timeout arm re-inserted the ENDED account's report id into
    /// `inFlightReportIds` (the next account's Generate cap) and restarted the list poll.
    ///
    /// Keyed on the account, not on `identityEpoch`, so a reconnect of the SAME account (the
    /// `.restoring → .authenticated` heal also reaches `handleIdentityChange`) keeps its monitors:
    /// live progress, the completion reload and the refund adoption all keep working.
    private var generationMonitors: [UUID: GenerationMonitor] = [:]

    private struct GenerationMonitor {
        /// `AppActions.shared.currentAccountId` at the tap.
        let ownerId: String
        let task: Task<Void, Never>
    }

    /// The account whose runs `inFlightReportIds` / `liveProgress` hold (every insert comes from
    /// a monitor, so from a known owner). `handleIdentityChange` keeps the slots only while the
    /// account is unchanged — a reconnect is not a reason to under-count the Generate cap.
    private var inFlightOwnerId: String?
    private var cancellables = Set<AnyCancellable>()

    /// Backend report IDs the client has locally given up on because they've
    /// been .processing past its timeout clock (see `startedTimeoutSeconds`). Survives across
    /// loadReports() calls so a stubborn backend "processing" row stays
    /// flipped to .failed in the UI. Cleared per-id when the backend reports
    /// a terminal status (.ready / .failed).
    private var locallyTimedOutReportIds: Set<String> = []

    /// Local age-out for a report the server has already given up on. Two clocks,
    /// because the server has two:
    ///
    /// - A STARTED report (`processingStartedAt` set) is killed and refunded by the
    ///   server's `RESEARCH_PIPELINE_TIMEOUT_SECONDS` (600 s) counted from work START —
    ///   after the agent semaphore. 660 s from that stamp is past the kill with margin.
    /// - A report still QUEUED (no stamp) is aged from `date` (`created_at`) against the
    ///   server's own queue-abandon window: `RECON_QUEUE_ABANDONED_THRESHOLD_SECONDS` is
    ///   derived from the caps and is 11,400 s at current settings, and the sweep refunds a
    ///   queued row only past it. This clock must be AT LEAST that (pinned by
    ///   `test_research_list_timeout_contract.py`): at 1,800 s it flipped a healthy queued
    ///   report to "failed" 2.7 hours before the server would, the flip STOPPED the list
    ///   poll (nothing was `.processing` any more), the report then completed unseen, and
    ///   Retry deleted it — a completed row is a plain soft-delete with no refund — and
    ///   charged 20 credits again. Since followers of a deduplicated run now stamp
    ///   `processing_started_at` when their leader holds its slot, the only rows on this
    ///   clock are leaders genuinely waiting for an agent slot.
    ///
    /// This used to be one 600 s clock from `created_at` for every row, which flipped a
    /// report queued for two minutes to "failed" while the server was still generating it —
    /// and Retry then charged a second 20 credits (see `retryReport`).
    private let startedTimeoutSeconds: TimeInterval = 660
    private let queuedTimeoutSeconds: TimeInterval = 12000

    /// Where each of those clocks STARTS, per backend id — the instant THIS device first
    /// saw the row on that clock (`stamped` = it carried `processingStartedAt`; a row that
    /// gains its stamp moves from the queued clock to the started clock and re-anchors).
    ///
    /// Both clocks are aged on the DEVICE clock from that anchor, never by subtracting a
    /// server stamp (`processing_started_at`, `created_at` — the server's `now()`) from the
    /// device's `Date()`. Nothing in the client is anchored to server time, so a phone with
    /// "Set Automatically" off and its clock 15 min fast read `now - started` as 900 s on the
    /// first stamped list load — past the 660 s clock — and flipped every STARTED report to
    /// "failed" the moment it began: no Refunded chip, no explanation, and Retry then
    /// DELETED (refunded) the live run and started another that flipped the same way. The
    /// user could never see a report finish and every retry threw away a ~17-Gemini run.
    /// Aged from first observation, skew cancels: both ends are device time. The cost is
    /// an undercount of at most one poll interval (or a backgrounded gap), which only
    /// DELAYS the flip — safe, because the server's own sweep kills and refunds at 600 s
    /// and the re-read then shows that. Pruned to the rows the server still lists on every
    /// server-truth pass, so it cannot grow with deleted ids or survive an account change.
    private var timeoutClockAnchors: [String: (stamped: Bool, firstSeen: Date)] = [:]

    /// Backend report IDs the user has retried out of (or otherwise
    /// dismissed). The failed card disappears from the list immediately
    /// on retry tap; we then filter these out of every loadReports()
    /// result so it doesn't pop back when the backend still returns the
    /// stale failed row. In-memory only — app restart resets it.
    private var dismissedReportIds: Set<String> = []
    /// Backend ids whose Retry is in flight. Taken SYNCHRONOUSLY at the tap, before the
    /// Task's first await, so a second tap on the still-visible card during the credits
    /// pre-read cannot spawn a second DELETE + a second 20-credit generation (W2 E-1).
    private var retryInFlightIds: Set<String> = []
    /// What the previous applied list said about each row's credits, by backend id — what
    /// `noteCreditMovingChanges(in:)` diffs the next list against. nil = no baseline yet for
    /// this identity: the first list after a launch or an identity change only records.
    private var reportCreditMarks: [String: ReportCreditMark]?
    private struct ReportCreditMark: Equatable {
        let inFlight: Bool
        let failed: Bool
        let refunded: Bool
        /// `refund_confirmed`: nil = unknown (older backend), false = refund pending.
        let confirmed: Bool?
        /// `credits_charged > 0` — an absent amount counts as charged (unknown → re-read).
        let charged: Bool
    }

    // MARK: - Reports list preferences (device-only)

    /// The Reports tab's sort and persona filter, kept on THIS device (product decision,
    /// 2026-10-01).
    ///
    /// The SORT is a display preference, the same standing as `caydex_preferred_chart_type` and
    /// `TrackingView.sortOption`: never cleared at session end or on identity change.
    /// Stored as `ReportSortOption.storageID`, never the menu label.
    private static let reportSortKey = "caydex_reports_sort"
    /// A sorted `[String]` of persona keys. A FILTER, so unlike the sort it does not outlive the
    /// session: `AppState.discardDataForEndedSession()` removes it (auth.md §7, like the Activity
    /// chip's `ActivityFilter.storageKey`) — the next account would otherwise open Reports
    /// already narrowed by the previous user's tags. Not private for that reason.
    static let personaFilterKey = "caydex_reports_persona_filter"

    /// The saved sort, or nil when nothing usable is stored. A garbage id is NOT repaired
    /// here — the default is shown and the store keeps whatever it holds until the next pick.
    private static func storedReportSort() -> ReportSortOption? {
        UserDefaults.standard.string(forKey: reportSortKey).flatMap(ReportSortOption.init(storageID:))
    }

    /// The saved persona filter, minus any key `AnalysisPersona.allCases` does not know. Such a
    /// key can never match a row: `AnalysisReport.from` maps an unknown backend persona to
    /// Buffett, so every report's `persona.key` is one of `allCases`.
    private static func storedPersonaFilter() -> Set<String> {
        let known = Set(AnalysisPersona.allCases.map(\.key))
        let stored = UserDefaults.standard.stringArray(forKey: personaFilterKey) ?? []
        return Set(stored).intersection(known)
    }

    // MARK: - Initialization
    init(prefilledTicker: String? = nil, apiClient: APIClient = .shared) {
        self.apiClient = apiClient
        self.stockRepository = StockRepository(apiClient: apiClient)
        self.pollingManager = TaskPollingManager(apiClient: apiClient)
        if let ticker = prefilledTicker {
            _searchText = Published(initialValue: ticker)
        }
        // Restore the Reports list's saved sort + persona filter. Through the wrappers, so the
        // sort's `didSet` does not run: nothing is written back, and a coerced fallback can never
        // overwrite the stored choice. The sort reaches the rows through `loadReports()`.
        if let savedSort = Self.storedReportSort() {
            _reportSortOption = Published(initialValue: savedSort)
        }
        _savedPersonaKeys = Published(initialValue: Self.storedPersonaFilter())
        // Start with static data immediately, then load real data
        quickTickers = QuickTicker.defaults
        personas = AnalysisPersona.allCases
        features = AnalysisFeature.allFeatures
        trendingAnalyses = TrendingAnalysis.mockTrending

        // Search is handled by the dedicated TargetSearchSheet — no debounce here.

        // Adopt a purchase the moment the backend records it.
        //
        // `creditBalance` is a mirror of `AppState.user.credits` (see its declaration). Buying
        // credits from this very tab used to leave it at its pre-purchase value: the Generate
        // button stayed disabled and the "insufficient credits" copy stayed on screen until a
        // manual pull-to-refresh or a relaunch. The most likely reaction to paying and seeing
        // nothing change is a refund request, or a second purchase. AppState's own
        // `refreshEntitlement` reads the balance too; the two reads are ordered by send time,
        // so whichever answer is newer is the one that stands.
        //
        // `.caydexEntitlementChanged` is the single funnel `StoreKitService` posts from for BOTH
        // interactive purchases and `Transaction.updates` replays, so this also covers a pack
        // that lands while the app is backgrounded.
        entitlementObserver = NotificationCenter.default.addObserver(
            forName: .caydexEntitlementChanged, object: nil, queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in await self?.loadCredits() }
        }

        // Drop the card of a report deleted on its own screen. Nothing told this list, so the
        // dead card stayed and every tap on it led to "Report No Longer Available" (and, before
        // 2026-12-20, to a 20-credit regeneration nobody asked for).
        reportDeletedObserver = NotificationCenter.default.addObserver(
            forName: .caydexReportDeleted, object: nil, queue: .main
        ) { [weak self] note in
            guard let reportId = note.userInfo?[TickerReportViewModel.deletedReportIdKey] as? String else { return }
            Task { @MainActor [weak self] in self?.adoptDeletedReport(reportId) }
        }

        // Adopt a changed "Default Analyst" without waiting for a relaunch.
        //
        // TWO notifications, answering two different failure modes:
        //
        //  • `.caydexDefaultPersonaChanged` — the user just changed it in Settings. Settings is
        //    a `fullScreenCover` above the whole tree, so dismissing it rebuilds nothing and
        //    there is no view-update path that would otherwise reach this ViewModel.
        //
        //  • `.caydexSettingsHydrated` — the SERVER's value has just landed in UserDefaults.
        //    `SettingsSyncManager.hydrate()` runs from `AppState.onAuthenticated()`, i.e. AFTER
        //    this ViewModel is constructed, so on a fresh install or a new device the stored
        //    default arrives too late for the property initializer above and the tab would open
        //    on Buffett even on a cold launch.
        //
        // They differ in ONE way, and it is load-bearing: the explicit change FORCES, the
        // server hydrate does not.
        //
        // Settings is reached through `ProfileView`, a `.fullScreenCover` on this very screen —
        // and a cover does not change `\.isActiveTab`, so `researchTabDidActivate()` does NOT
        // fire on the way back. Without `force` the sequence "tap an analyst → open Settings →
        // change Default Analyst → return" would leave the tapped analyst in place, which is
        // the reported bug wearing a different hat. Deliberately changing the setting is the
        // more recent and more explicit statement of intent, so it wins over an earlier tap.
        //
        // A hydrate is the opposite: it is background sync the user did not ask for, and it
        // fires on every foreground and network-restore, so it must never yank a manual pick.
        defaultPersonaObservers = [
            (Notification.Name.caydexDefaultPersonaChanged, true),
            (Notification.Name.caydexSettingsHydrated, false),
        ].map { name, force in
            NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor [weak self] in self?.applyDefaultPersona(force: force) }
            }
        }

        // Deliberately NO load here — same rule as `UpdatesViewModel.init` and
        // `TrackingViewModel.init`.
        //
        // `ContentView` opacity-mounts all five tabs in one ZStack, so this initializer runs
        // at app launch for every user, including one who never opens the Research tab. That
        // made `loadBackendData()` — four requests (`/research/reports`, `/users/me/credits`,
        // `/research/trending`, `/research/personas`) — unconditional launch traffic. The
        // view's `.task(id: isActiveTab)` calls `loadIfStale()` when the tab first becomes
        // active, and `.reloadOnIdentityChange` covers signing in or out while already here.
    }

    /// Token for the `.caydexEntitlementChanged` observer, removed on deinit.
    private var entitlementObserver: NSObjectProtocol?
    /// Token for the `.caydexReportDeleted` observer, removed on deinit.
    private var reportDeletedObserver: NSObjectProtocol?
    /// Tokens for the two "Default Analyst" observers, removed on deinit.
    private var defaultPersonaObservers: [NSObjectProtocol] = []

    deinit {
        if let entitlementObserver {
            NotificationCenter.default.removeObserver(entitlementObserver)
        }
        if let reportDeletedObserver {
            NotificationCenter.default.removeObserver(reportDeletedObserver)
        }
        for observer in defaultPersonaObservers {
            NotificationCenter.default.removeObserver(observer)
        }
    }

    // MARK: - Backend Data Loading

    /// Load real reports + credits + trending + personas from the backend.
    /// Falls back to mock/static defaults on failure.
    /// The load currently in flight, if any. Concurrent callers JOIN it.
    ///
    /// Tab activation and the identity-change reload land within milliseconds of each other
    /// on a signed-in launch, and each one fanned out four requests because nothing here
    /// consulted an in-flight flag — only `lastLoadedAt`, which is not yet set while the
    /// first load is still running.
    private var loadTask: Task<Void, Never>?

    private func loadBackendData() async {
        if let running = loadTask, !running.isCancelled {
            await running.value
            return
        }
        wantsOlderReports = true
        let task = Task { [weak self] in
            guard let self else { return }
            await self.performBackendLoad()
            // Cleared HERE, as the task's own last act, rather than after `await
            // task.value` below. Between a task finishing and its awaiting caller
            // being resumed, a THIRD caller can run and observe a completed-but-still
            // -registered task: it would "join" something already done and return
            // instantly without ever loading. That is a silently skipped refresh —
            // and for `handleIdentityChange` it would mean adopting a load that
            // completed under the PREVIOUS identity.
            //
            // Not when `retryReportsLoad()` cancelled this one: the slot already holds its
            // replacement.
            if !Task.isCancelled { self.loadTask = nil }
        }
        loadTask = task
        await task.value
    }

    private func performBackendLoad() async {
        let epoch = identityEpoch
        let answersBefore = appliedReportAnswers
        async let reportsTask: () = loadReports()
        async let creditsTask: () = loadCredits()
        async let trendingTask: () = loadTrending()
        async let personasTask: () = loadPersonas()
        _ = await (reportsTask, creditsTask, trendingTask, personasTask)

        // Only a load that actually saw the account counts as fresh. Marking the signed-out or
        // reconnecting pass as fresh would let the 5-minute window suppress the reload that
        // heals it — i.e. the staleness guard would re-create the bug it is sitting next to.
        // Nor a load that straddled an identity change: its reports answer was dropped as
        // superseded, so stamping it would let the window suppress the new account's load.
        guard epoch == identityEpoch else { return }
        if !requiresSignInForReports && !isReconnectingReports {
            if appliedReportAnswers != answersBefore {
                lastLoadedAt = Date()
            } else if !Task.isCancelled {
                // The list never arrived. Stamping this pass kept "No analyses yet" on screen
                // for five minutes after the server was back. (Cancelled = a retry replaced this
                // load, and that one speaks for the list.)
                noteReportsDidNotArrive()
            }
        }
    }

    /// A full load ended without a list. `loadReports()` has already said why when there were no
    /// rows (`.failed`); this covers what it cannot: rows still on screen (a pull-to-refresh that
    /// fails must not end without a word), and a first load that ended with no outcome at all (a
    /// cancelled request), which would otherwise spin forever.
    private func noteReportsDidNotArrive() {
        if !reports.isEmpty {
            reportsPhase = .stale
        } else if reportsPhase == .loading {
            reportsPhase = .failed(message: AppError.unknown(message: "").message)
        }
    }

    /// "Try Again" on the list's failed or not-refreshed notice.
    ///
    /// The notice goes away at the tap (a spinner, or the bare rows), so a slow retry never looks
    /// like a dead button; it comes back if this load fails too.
    ///
    /// REPLACES a load that is still running instead of joining it: that load's list read may be
    /// the very one that failed while a slower request keeps it open, and joining would end the
    /// retry without asking for the list at all.
    ///
    /// The poll is re-armed as on tab entry: it ends itself on an empty list, so after a failed
    /// first load nothing else would move a report that is still running.
    func retryReportsLoad() {
        if isDeletingReports { return }   // its own last step re-reads the list
        reportsPhase = reports.isEmpty ? .loading : .loaded
        loadTask?.cancel()
        Task { [weak self] in
            await self?.loadBackendData()
            self?.startReportsPolling()
        }
    }

    /// Reload only if the last successful load has aged out.
    ///
    /// Mirrors `HomeDashboardViewModel.loadIfStale` so tab re-entry is cheap. A signed-out or
    /// mid-restore state is never "fresh" (see `loadBackendData`), so arriving on the tab after
    /// signing in always refetches.
    ///
    /// Nor is a list whose newest read brought nothing. The stamp dates the last GOOD answer: with
    /// the stamp alone, a refresh that failed a minute after it left "Couldn't refresh your
    /// analyses" up for the rest of the window, over a server that was long back.
    ///
    /// The older reports are asked for again on their own when only their read failed.
    func loadIfStale(maxAge: TimeInterval = ResearchViewModel.stalenessWindow) async {
        if olderReportsPhase == .failed { retryOlderReports() }
        if reportsPhase == .loaded, let last = lastLoadedAt, Date().timeIntervalSince(last) < maxAge { return }
        await loadBackendData()
    }

    /// The signed-in identity changed — these reports belong to the previous one.
    ///
    /// Clearing first matters in the sign-OUT direction: nothing in
    /// `AppState.discardDataForEndedSession()` reaches into this ViewModel, so without it the
    /// previous account's analyses (ticker, score, fair value) stayed on screen for whoever
    /// used the device next.
    func handleIdentityChange(isActiveTab: Bool) async {
        // CLEAR FIRST, UNCONDITIONALLY — before the `isActiveTab` gate below. The reload is
        // deferred for a hidden tab, but the previous account's data must not survive in this
        // ViewModel waiting to be rendered (.claude/rules/auth.md §7).
        //
        // Stop every generation monitor ANOTHER account owns, BEFORE the clears below: each holds
        // this ViewModel and would otherwise write its report id back into the slots and the
        // poll this method is about to reset (see `generationMonitors`). Cancelling the consumer
        // ends its stream, whose `onTermination` cancels the `/status` poller too. A cancelled
        // monitor raises no alert, and the server-side run is untouched: the reload below lists
        // it, and the 5 s list poll carries it. Signed out (`account == nil`) matches no owner,
        // so every monitor stops; a reconnect of the same account keeps its own.
        let account = AppActions.shared.currentAccountId
        let kept = generationMonitors.filter { $0.value.ownerId == account }
        for (key, monitor) in generationMonitors where kept[key] == nil { monitor.task.cancel() }
        generationMonitors = kept
        dropReportsHeld()
        reports = []
        selectedReportIds = []
        isSelectingReports = false
        creditBalance = nil
        lastLoadedAt = nil
        // The next identity's list is unread, not empty.
        reportsPhase = .loading
        identityEpoch &+= 1
        // Every list answer still in flight was asked for by the PREVIOUS identity: none of
        // them may land in this ViewModel (auth.md §7), so mark them all as superseded.
        reportsAppliedSeq = reportsRequestSeq
        error = nil
        repeatPurchase = nil
        // The previous account's in-flight bookkeeping must not gate or poll for the next
        // one: a non-empty `locallyTimedOutReportIds` keeps the 5 s list poll alive against
        // an account that never owned those ids, and `inFlightReportIds` would hold the
        // Generate button at the concurrency cap for reports the new account cannot see.
        stopReportsPolling()
        locallyTimedOutReportIds = []
        dismissedReportIds = []
        // The next account's first list is a baseline, never a diff against this one's rows.
        reportCreditMarks = nil
        // The slots and live progress belong to `inFlightOwnerId`: kept for a reconnect of that
        // same account (its runs are still running, and still counted by the server), dropped
        // for anyone else.
        if account == nil || account != inFlightOwnerId {
            inFlightReportIds = []
            liveProgress = [:]
            inFlightOwnerId = nil
        }
        // The analyst is per-ACCOUNT, so it must not survive a sign-out or an account switch
        // either. `SettingsSyncManager.clearLocalForEndedSession()` removes the stored key on
        // sign-out and the next account's `hydrate()` writes its own, so re-deriving here is
        // what keeps this ViewModel from rendering the previous user's choice. `force` because
        // their manual pick is exactly what must not carry over. The same account healing from a
        // bad connection is not that: its pick stays, or the next Generate is charged for an
        // analyst nobody chose.
        if personaPickOwnerId == nil || personaPickOwnerId != account {
            applyDefaultPersona(force: true)
        } else {
            applyDefaultPersona()
        }
        // The persona filter tags, by the same re-derive: `discardDataForEndedSession()` removes
        // the stored tags when a session ends, so re-reading the store drops the ended account's
        // tags from this long-lived ViewModel too. A RE-READ, never `= []`: a transient-restore
        // heal of the SAME account also lands here, and clearing would erase that user's filter.
        // The sort is a device preference and is deliberately left alone.
        savedPersonaKeys = Self.storedPersonaFilter()

        // Fetch only if the user is actually looking at this tab. Clearing above nils the
        // freshness stamp, so `.task(id: isActiveTab)` re-loads on the next activation — a load
        // of its own: joined, one still running for the previous identity would end with nothing
        // applied and leave "Loading your analyses…" up for good.
        if !isActiveTab { loadTask?.cancel() }
        guard isActiveTab else { return }
        // Wait out a load already in flight instead of JOINING it: its reports answer was just
        // marked superseded, so joining would end this reload with nothing applied.
        if let running = loadTask, !running.isCancelled {
            await running.value
        }
        await loadBackendData()
        // The poll was stopped above; re-arm it for this identity. It exits on its own once
        // nothing is in flight.
        startReportsPolling()
    }

    /// Fetch active personas from GET /research/personas.
    func loadPersonas() async {
        print("👤 ResearchVM: Loading personas from backend...")
        do {
            let backend: [BackendPersona] = try await apiClient.request(
                endpoint: .getPersonas,
                responseType: [BackendPersona].self
            )
            print("✅ ResearchVM: Loaded \(backend.count) personas")
            let mapped = backend.map(AnalysisPersona.from)
            guard !mapped.isEmpty else { return }
            self.personas = mapped
            // Re-derive against the list the backend actually serves.
            //
            // This deliberately does NOT assign `selectedPersona` itself — that would be a
            // third writer and defeat the single-writer design `private(set)` exists to
            // enforce. It also does not fall back to `mapped[0]`, as it used to: GET
            // /research/personas has no ORDER BY, so "first" is whatever row order Postgres
            // happened to return, and arbitrary row order must never decide a user-visible
            // default.
            //
            // `force` only when the current selection is gone. Otherwise a hand-picked analyst
            // that IS still served survives, while the non-forced call still lets a
            // `default_persona` synced from a newer build — a key with no hardcoded case, which
            // resolved to Buffett at launch — be adopted now that the real list is here.
            let stillServed = mapped.contains { $0.key == self.selectedPersona.key }
            self.applyDefaultPersona(force: !stillServed)
        } catch {
            print("⚠️ ResearchVM: Failed to load personas — \(error). Keeping fallbacks.")
        }
    }

    /// Fetch trending analyses from GET /research/trending.
    func loadTrending() async {
        print("📈 ResearchVM: Loading trending analyses from backend...")
        do {
            let backendTrending: [BackendTrendingAnalysis] = try await apiClient.request(
                endpoint: .getTrendingAnalyses,
                responseType: [BackendTrendingAnalysis].self
            )
            print("✅ ResearchVM: Loaded \(backendTrending.count) trending themes")
            let mapped = backendTrending.map(TrendingAnalysis.from)
            if !mapped.isEmpty {
                self.trendingAnalyses = mapped
            }
        } catch {
            print("⚠️ ResearchVM: Failed to load trending — \(error). Keeping current data.")
            // Keep existing (mock) value
        }
    }

    /// Detect reports stuck in .processing past their timeout clock,
    /// register their backend IDs, and flip them to `.failed` locally so the
    /// ReportCard's failed branch (with the Retry button) appears. Runs
    /// against `self.reports` in-place after every load attempt. Mock
    /// reports without a `backendId` are skipped — the timeout only applies
    /// to real backend-tracked generations.
    ///
    /// Only for `showReportsHeld()`, which has JUST rebuilt `reports` from the server's rows, so a
    /// terminal row may clear its flag. Rows left on screen by a FAILED list GET still carry
    /// this client's own flip (`withClientTimeout()` renders `.failed`), and reading that as
    /// "the server says failed" removed the id — so the next tick saw nothing in flight, the
    /// poll exited, and the report completed (or was swept and refunded) into a list nobody
    /// re-read. The card stayed "failed" with no Refunded chip until a manual refresh.
    private func applyClientSideTimeoutPass() {
        let now = Date()
        var inFlightIds = Set<String>()
        reports = reports.map { report in
            guard let backendId = report.backendId else { return report }
            // Backend gave us a terminal status — trust it, clear any prior flag.
            if report.status == .ready || report.status == .failed {
                locallyTimedOutReportIds.remove(backendId)
                timeoutClockAnchors.removeValue(forKey: backendId)
                return report
            }
            inFlightIds.insert(backendId)
            // Still .processing — age out against the clock the server actually uses, but
            // from the instant THIS device first saw the row on that clock (see
            // `timeoutClockAnchors`): the server stamps are read only to pick the clock,
            // never subtracted from the device's `Date()`.
            let stamped = report.processingStartedAt != nil
            let anchor: Date
            if let existing = timeoutClockAnchors[backendId], existing.stamped == stamped {
                anchor = existing.firstSeen
            } else {
                anchor = now
                timeoutClockAnchors[backendId] = (stamped: stamped, firstSeen: now)
            }
            let limit = stamped ? startedTimeoutSeconds : queuedTimeoutSeconds
            let timedOut = now.timeIntervalSince(anchor) > limit
            if timedOut {
                locallyTimedOutReportIds.insert(backendId)
            }
            if locallyTimedOutReportIds.contains(backendId) {
                return report.withClientTimeout()
            }
            return report
        }
        // The list endpoint hides deleted rows, so an anchor for an id the server no
        // longer lists would otherwise live for the rest of the process — same leak the
        // flag set had (`formIntersection` in `loadReports`).
        timeoutClockAnchors = timeoutClockAnchors.filter { inFlightIds.contains($0.key) }
    }

    /// Builds `reports` from the rows held, less the ones deleted here.
    ///
    /// Not over rows the user is picking from: one that moves under the finger gets another report
    /// selected, and what is selected is deleted. `exitSelectionMode()` catches up.
    private func showReportsHeld() {
        if isSelectingReports && !reports.isEmpty { return }
        reports = backendReportsHeld
            .filter { !dismissedReportIds.contains($0.id) }
            .map { AnalysisReport.from($0) }
        applyClientSideTimeoutPass()
        sortReports()
        applyLiveProgress()   // keep the in-flight row at the live stream %
    }

    /// Fetch user's research reports from GET /research/reports
    func loadReports() async {
        // Reports belong to an account, so a signed-out user has none to load. THREE outcomes,
        // not two — "not armed right now" is not "signed out" — and all three are decided from
        // the OUTCOME of the request, never from a pre-flight `auth.status` read (the same shape
        // as HomeDashboardViewModel.performLoad and TrackingViewModel.loadTrackingFeed).
        //
        // At launch `primeStoredCredential` arms the token while the status still reads
        // `.restoring`. An up-front `isSignedIn` check refused that ARMED request, showed
        // "Reconnecting…", and nothing re-ran the load once the restore succeeded — the tab
        // stayed stuck until a pull-to-refresh. `.getMyReports` is `.signInRequired`, so an
        // UNARMED call is refused by `APIClient.buildRequest` before any I/O (never sent as a
        // guest) and arrives here typed as `AppError.signInRequired`.
        reportsRequestSeq &+= 1
        let seq = reportsRequestSeq

        print("📋 ResearchVM: Loading reports from backend...")
        do {
            let backendReports: [BackendReportListItem] = try await apiClient.request(
                endpoint: .getMyReports(limit: 50),   // keep equal to `reportsPageSize`
                responseType: [BackendReportListItem].self
            )
            // Older than the last APPLIED outcome: a newer answer is already on screen. Dropped
            // BEFORE the drain, the slot release and the assignment below, so a stale list cannot
            // revert a finished card to processing. Ordering is by SEND time: a list read before a
            // new report's row was committed can still miss that row (see releaseFinishedSlots).
            guard seq > reportsAppliedSeq else {
                print("ℹ️ ResearchVM: superseded list answer dropped (seq \(seq) ≤ \(reportsAppliedSeq))")
                return
            }
            reportsAppliedSeq = seq
            requiresSignInForReports = false
            isReconnectingReports = false
            print("✅ ResearchVM: Loaded \(backendReports.count) reports from backend")
            backendReportsHeld = Self.placing(
                backendReports, size: Self.reportsPageSize, below: nil, in: backendReportsHeld)
            // DRAIN the local-timeout set to ids the server still lists — against the RAW
            // rows, before the dismissed filter, so a retry's pre-check still sees a row it
            // has dismissed but not yet deleted. The list endpoint hides deleted rows, so an
            // id retired by Retry, by a bulk delete, or by a delete on another device never
            // came back through the pass and its flag never cleared: `startReportsPolling`
            // read the non-empty set as "something in flight" and issued the list GET every
            // 5 s for the rest of the process (~720/h).
            // The pass below re-inserts any row that is still genuinely stuck.
            locallyTimedOutReportIds.formIntersection(Set(backendReportsHeld.map(\.id)))
            // Release client concurrency slots the SERVER has finished with: an id whose
            // row is completed / failed, or no longer listed (deleted elsewhere). Slots
            // held past the 300 s poll deadline (see the poll-timeout arm) end here, so
            // the button's "N analyses are running" tracks the server, not the monitor.
            releaseFinishedSlots(against: backendReports)
            showReportsHeld()
            appliedReportAnswers &+= 1
            reportsPhase = .loaded
            if backendReports.count < Self.reportsPageSize {
                // A page that is not full is the whole account.
                olderReportsTask?.cancel()
                olderReportsTask = nil
                olderReportsPhase = .complete
            } else if wantsOlderReports {
                loadOlderReports(below: backendReports.last)
            }
            wantsOlderReports = false
            noteCreditMovingChanges(in: backendReports)
        } catch {
            // NEVER fabricate. This used to fall back to `AnalysisReport.mockReports` when the
            // list was empty, which showed invented analyses — with tickers, scores and fair
            // values — as if they were the user's own. A failed load is not a set of reports.
            let appError = AppError.from(error)
            // A cancelled tick (tab switch mid-load) is nobody's failure: no sync-failed
            // analytics, and never a blank "cancelled" alert over the list.
            guard !appError.isCancellation else { return }
            // An outcome older than the last applied one says nothing about now: it must not
            // clear, gate or alert over a newer list. Logged, never swallowed.
            guard seq > reportsAppliedSeq else {
                print("ℹ️ ResearchVM: superseded list outcome dropped (seq \(seq) ≤ \(reportsAppliedSeq), \(appError.analyticsCode))")
                return
            }
            if case .signInRequired = appError {
                // No token armed, so APIClient refused before any I/O. The newest truth about
                // the session: an OLDER armed answer landing later must not lift this gate.
                reportsAppliedSeq = seq
                dropReportsHeld()
                // The rows go below: whatever lifts the gate must read them again first.
                reportsPhase = .loading
                // Drop rows nothing can refresh, and say WHY the list is empty: "Reconnecting…"
                // for a stored credential that is healing (auth.md §5), the sign-in prompt
                // otherwise. A refusal is neither a sync failure nor an alert — the 5 s poll
                // would raise one per tick — and it never stamps `lastLoadedAt`
                // (`performBackendLoad` reads these two flags).
                reports = []
                let reconnecting = AppActions.shared.isRestoringSession
                isReconnectingReports = reconnecting
                requiresSignInForReports = !reconnecting
                return
            }
            // A real failure is not an account gate.
            requiresSignInForReports = false
            isReconnectingReports = false
            Analytics.shared.track(.backgroundSyncFailed, [
                "op": .string("load_reports"),
                "code": .string(appError.analyticsCode),
            ])
            // Rows already here stay, the stale ones still age out, and a report whose delete
            // failed comes back.
            showReportsHeld()
            if reports.isEmpty {
                reportsPhase = .failed(message: appError.message)
                // The box is for the Research side, where the list is not in view. On the Reports
                // side the list says it itself, with a Try Again the box would only cover.
                if selectedTab != .reports { self.error = appError.message }
            }
        }
    }

    // MARK: - Older reports

    /// `held` with `page` in its place: the rows directly below `edge` (nil = the newest ones). A
    /// full page says nothing about what is under its last row, so what is held there stays; a
    /// shorter one is the end of the list.
    private static func placing(
        _ page: [BackendReportListItem], size: Int,
        below edge: BackendReportListItem?, in held: [BackendReportListItem]
    ) -> [BackendReportListItem] {
        var rows = page
        if let edge { rows = held.filter { !$0.isOlder(than: edge) } + rows }
        if page.count >= size, let last = page.last { rows += held.filter { $0.isOlder(than: last) } }
        return rows
    }

    /// Read every report below `edge`, a page at a time. One read at a time: a newer one, which
    /// goes over the whole list again, replaces the one that is running.
    ///
    /// The list used to end at the newest 50, so an account's oldest reports could never be opened
    /// again (2026-12-27). In the background and to the end, not a page per scroll: search, the
    /// analyst tags and the other sort orders look at `reports`, and would leave out a report that
    /// is not loaded without a word.
    private func loadOlderReports(below edge: BackendReportListItem?) {
        guard let edge else { return }
        olderReportsTask?.cancel()
        // A list that is whole already is only being refreshed: nothing to announce.
        if olderReportsPhase != .complete { olderReportsPhase = .loading }
        olderReportsTask = Task { [weak self] in
            guard let self else { return }
            do {
                var edge = edge
                var isLastPage = false
                while !isLastPage {
                    let page: [BackendReportListItem] = try await self.apiClient.request(
                        endpoint: .getMyReports(limit: Self.olderReportsPageSize, before: edge.listCursor),
                        responseType: [BackendReportListItem].self
                    )
                    // Cancelled = these rows are gone, not this account's, or being read again.
                    // Whoever cancelled it has set the state.
                    guard !Task.isCancelled else { return }
                    guard page.allSatisfy({ $0.isOlder(than: edge) }) else {
                        throw APIError.unknown(message: "GET /research/reports ignored `before`")
                    }
                    self.backendReportsHeld = Self.placing(
                        page, size: Self.olderReportsPageSize, below: edge, in: self.backendReportsHeld)
                    self.showReportsHeld()
                    isLastPage = page.count < Self.olderReportsPageSize
                    edge = page.last ?? edge
                }
                if self.olderReportsPhase == .loading {
                    self.olderReportsPhase = self.isHoldingOlderReportsBack ? .heldBack : .complete
                }
            } catch {
                guard !Task.isCancelled else { return }
                let appError = AppError.from(error)
                print("⚠️ ResearchVM: the older reports did not load — \(appError.analyticsCode): \(error)")
                Analytics.shared.track(.backgroundSyncFailed, [
                    "op": .string("load_older_reports"),
                    "code": .string(appError.analyticsCode),
                ])
                // A refresh that failed took nothing away: the list is as whole as it was.
                if self.olderReportsPhase == .loading { self.olderReportsPhase = .failed }
            }
            self.olderReportsTask = nil
        }
    }

    /// "Try Again" on the older-reports notice: goes on below the last one that arrived.
    func retryOlderReports() {
        loadOlderReports(below: backendReportsHeld.last)
    }

    /// The rows held go, with any read of older ones: a new identity, or a refused read.
    private func dropReportsHeld() {
        olderReportsTask?.cancel()
        olderReportsTask = nil
        olderReportsPhase = .unknown
        backendReportsHeld = []
        wantsOlderReports = true
    }

    /// Some older reports have arrived but are not in the list: the user is picking from it.
    private var isHoldingOlderReportsBack: Bool {
        let shown = Set(reports.compactMap(\.backendId))
        return backendReportsHeld.dropFirst(Self.reportsPageSize)
            .contains { !shown.contains($0.id) && !dismissedReportIds.contains($0.id) }
    }

    /// A report that is still running but no longer on the newest page, which is all the poll reads.
    private var isOlderReportRunning: Bool {
        backendReportsHeld.dropFirst(Self.reportsPageSize)
            .contains { $0.status == "pending" || $0.status == "processing" }
    }

    /// Fetch user's credit balance from GET /users/me/credits — and hand it to
    /// `AppState.user.credits`, the one balance the app displays.
    func loadCredits() async {
        // No up-front `isSignedIn` check — it refused the ARMED request during `.restoring` and
        // left the balance hidden after the restore succeeded (see `loadReports`).
        // `.getUserCredits` is `.signInRequired`, so a caller with no token armed is refused by
        // `APIClient` before any I/O and can never reach the shared guest sentinel's 100,000
        // seeded credits (which once showed guests "99,999,530 credits remaining").
        //
        // The send-order ticket is taken BEFORE the request, like the epoch below: AppState
        // applies this answer only if no read sent after it has landed already.
        let ticket = AppActions.shared.beginCreditsRead()
        let epoch = identityEpoch
        print("💳 ResearchVM: Loading credits from backend...")
        do {
            let backendCredits: BackendCreditsResponse = try await apiClient.request(
                endpoint: .getUserCredits,
                responseType: BackendCreditsResponse.self
            )
            // Asked for by the PREVIOUS identity: `handleIdentityChange` cleared the balance and
            // reloads it for the new one, so this answer must not land (auth.md §7).
            guard epoch == identityEpoch else {
                print("ℹ️ ResearchVM: credits answer from a previous identity dropped")
                return
            }
            print("✅ ResearchVM: Credits loaded — \(backendCredits.remaining) remaining of \(backendCredits.total)")
            self.creditBalance = CreditBalance.from(backendCredits)
            // Write through to the shared balance. Refused (an older read than the one shown,
            // or another identity's), mirror the balance that won instead of keeping this one.
            if case .superseded(let current) = AppActions.shared.adoptCredits(CreditInfo(backendCredits), from: ticket) {
                self.creditBalance = current.map { CreditBalance.from($0) }
            }
        } catch {
            if case .signInRequired = AppError.from(error) {
                // Refused for want of an armed token: hide the badge rather than keep a balance
                // this session can no longer refresh. Not a failure — no warning per poll. Only
                // for the identity that asked: a refusal from before an identity change must not
                // hide the new account's balance.
                guard epoch == identityEpoch else {
                    print("ℹ️ ResearchVM: credits refusal from a previous identity dropped")
                    return
                }
                creditBalance = nil
                return
            }
            // Leave `creditBalance` nil rather than inventing a number — the UI hides
            // the badge/card instead of showing a balance the user doesn't have.
            print("⚠️ ResearchVM: Failed to load credits — \(error). Leaving balance unknown.")
        }
    }

    /// Mirror `AppState.user.credits` into `creditBalance`, which the Generate gates read.
    ///
    /// Called by `ResearchViewWithBinding`'s `.onChange(of: appState.user.credits, initial:
    /// true)`. An assignment and nothing else — no request, no call back into AppState — so a
    /// write there can never loop back into another write.
    func adoptSharedCredits(_ info: CreditInfo?) {
        creditBalance = info.map { CreditBalance.from($0) }
    }

    /// Pull-to-refresh. Deliberately raises no loading flag: the system refresh control IS the
    /// indicator. This used to also drive a full-screen dark scrim plus a second spinner over
    /// the whole tab (TestFlight 1.0 (9): "the whole screen here is blink").
    func refresh() async {
        guard !isDeletingReports else { return }   // don't race the delete fan-out
        await loadBackendData()
    }

    // MARK: - Reports Tab Live Polling

    /// Drop every in-flight id whose server row is terminal ("completed" / "failed")
    /// or absent from the raw list. "pending" and "processing" keep their slot.
    private func releaseFinishedSlots(against backendReports: [BackendReportListItem]) {
        guard !inFlightReportIds.isEmpty else { return }
        let stillRunning = Set(
            backendReports
                .filter { $0.status == "pending" || $0.status == "processing" }
                .map(\.id)
        )
        let finished = inFlightReportIds.subtracting(stillRunning)
        for id in finished {
            inFlightReportIds.remove(id)
            liveProgress[id] = nil
        }
        if !finished.isEmpty {
            print("🔓 ResearchVM: released \(finished.count) concurrency slot(s) the server finished with")
        }
    }

    /// Re-read the shared balance when the list shows that credits moved somewhere this
    /// device's own triggers (the generation monitor, a delete, a retry) cannot see.
    ///
    /// SYNCHRONOUS on purpose — no `await`, no `Task`: it runs inside `loadReports`' do-block
    /// after the assignment, where nothing may suspend (the stale-answer guard holds only at
    /// the instant it ran). The re-reads it starts are fire-and-forget through AppState,
    /// which joins and orders them.
    ///
    /// Credit-moving, against the previous applied list (raw rows, before the dismissed filter):
    ///  • a row newly REFUNDED, or whose refund newly CONFIRMED — the credits came back;
    ///  • a row newly FAILED. If it was charged, also ONE settle re-read a few seconds later,
    ///    whatever `is_refunded` says: the failure (and the refund claim) can be visible a
    ///    round trip before the refund RPC commits, and the list poll stops once nothing is in
    ///    flight, so no later list would notice the refund landing;
    ///  • a row this device did not start (not in `inFlightReportIds`) — charged on another
    ///    device, whatever state it reached before this list saw it;
    ///  • an in-flight row that vanished without being dismissed here — deleted elsewhere,
    ///    which refunds it.
    private func noteCreditMovingChanges(in rows: [BackendReportListItem]) {
        var marks: [String: ReportCreditMark] = [:]
        for row in rows {
            marks[row.id] = ReportCreditMark(
                inFlight: row.status == "pending" || row.status == "processing",
                failed: row.status == "failed",
                refunded: row.isRefunded == true,
                confirmed: row.refundConfirmed,
                charged: (row.creditsCharged ?? 1) > 0
            )
        }
        defer { reportCreditMarks = marks }
        guard let before = reportCreditMarks else { return }
        var moved = false
        var settle = false
        for (id, mark) in marks {
            guard let old = before[id] else {
                if !inFlightReportIds.contains(id) { moved = true }
                continue
            }
            if mark.refunded && !old.refunded { moved = true }
            if mark.confirmed == true && old.confirmed != true { moved = true }
            if mark.failed && !old.failed {
                moved = true
                if mark.charged { settle = true }
            }
        }
        for (id, old) in before where marks[id] == nil && old.inFlight && !dismissedReportIds.contains(id) {
            moved = true
        }
        if moved {
            print("💳 ResearchVM: the reports list shows credits moved — re-reading the balance")
            AppActions.shared.refreshCredits()
        }
        if settle { AppActions.shared.refreshCreditsAfterSettle() }
    }

    /// Poll the reports list every 5s while any report is in-flight.
    /// Called when the user switches to the Reports tab. Self-terminates
    /// once no processing/pending reports remain — no need to cancel
    /// manually in that case.
    func startReportsPolling() {
        stopReportsPolling()
        reportsPollTask = Task { [weak self] in
            // 5s cadence balances "card animates" with FMP/Supabase load.
            // Each tick is a single Supabase query — no FMP cost.
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 5_000_000_000)
                if Task.isCancelled { return }
                guard let self = self else { return }
                // Don't churn the list mid-selection — a reload can reorder rows
                // under the user. Skip this tick;
                // the task stays alive and resumes once selection ends.
                if self.isSelectingReports { continue }
                // A card this client flipped to "failed" on its own clock is NOT terminal on
                // the server: it is still queued or running there, and it heals only by
                // re-reading. The poll used to exit the moment nothing was `.processing`,
                // which was exactly when the flipped card most needed it — the report then
                // completed into a list nobody re-read.
                let hasInflight = self.reports.contains { $0.status == .processing }
                    || !self.locallyTimedOutReportIds.isEmpty
                if !hasInflight {
                    // A list still loading, or its older half, may bring one that is running.
                    if self.olderReportsTask != nil || self.loadTask != nil { continue }
                    return
                }
                if self.isOlderReportRunning, self.olderReportsTask == nil { self.wantsOlderReports = true }
                await self.loadReports()
            }
        }
    }

    func stopReportsPolling() {
        reportsPollTask?.cancel()
        reportsPollTask = nil
    }

    /// Mirror the live generation stream onto the in-flight report row so the
    /// processing card animates in real time. The GET /reports list query's
    /// stored progress can lag the per-report /status poll the stream uses, so
    /// without this the card freezes at the last list-refreshed value (e.g. 5%
    /// while the stream is already at 20%). No-op once the row goes ready/failed.
    private func applyLiveProgress() {
        guard !reports.isEmpty else { return }
        for (rid, lp) in liveProgress where lp.progress > 0 {
            guard let idx = reports.firstIndex(where: { $0.backendId == rid }),
                  reports[idx].status == .processing else { continue }
            reports[idx].progress = Double(lp.progress) / 100.0
            if !lp.step.isEmpty {
                reports[idx].currentStep = lp.step
            }
        }
    }

    // MARK: - Search

    private func setupSearchDebounce() {
        $searchText
            .debounce(for: .milliseconds(300), scheduler: RunLoop.main)
            .removeDuplicates()
            .sink { [weak self] query in
                guard let self else { return }
                let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
                if trimmed.isEmpty {
                    self.searchResults = []
                    self.showSearchResults = false
                    self.searchTask?.cancel()
                    return
                }
                self.performSearch(query: trimmed)
            }
            .store(in: &cancellables)
    }

    private func performSearch(query: String) {
        searchTask?.cancel()
        searchTask = Task { [weak self] in
            guard let self else { return }
            self.isSearching = true
            self.showSearchResults = true
            do {
                let results = try await self.stockRepository.searchStocks(query: query, limit: 8)
                if !Task.isCancelled {
                    self.searchResults = results
                    self.isSearching = false
                }
            } catch {
                if !Task.isCancelled {
                    self.searchResults = []
                    self.isSearching = false
                }
            }
        }
    }

    // `selectSearchResult(_:)` used to live here. It was DEAD — the only call site,
    // `SearchView.swift:72`, resolves to `SearchViewModel`'s method of the same name — and it
    // wrote `searchText` WITHOUT `selectedTarget`, which is precisely the shape that made the
    // chip and the charged ticker disagree. Deleted rather than left as a loaded gun; use
    // `applyPrefilledTicker(_:)` or `selectTarget(_:)`, both of which write the pair.

    func dismissSearchResults() {
        showSearchResults = false
    }

    // MARK: - Actions

    /// The single writer for a USER-driven analyst change.
    ///
    /// Both picker surfaces route here through the `Binding` built in `ContentView`, so this is
    /// the one place that can mark the selection as deliberate. Anything that sets
    /// `selectedPersona` without going through here is a default being applied, not a choice.
    func selectPersona(_ persona: AnalysisPersona) {
        selectedPersona = persona
        personaManuallyChosen = true
        personaPickOwnerId = AppActions.shared.currentAccountId ?? AppActions.shared.restoringAccountId
    }

    /// Re-read Settings → "Default Analyst" and adopt it.
    ///
    /// No-op once the user has picked an analyst by hand during this visit, unless `force` —
    /// which is for an identity change, where the previous account's choice must not carry over.
    func applyDefaultPersona(force: Bool = false) {
        guard force || !personaManuallyChosen else { return }
        if force { personaManuallyChosen = false }
        selectedPersona = AnalysisPersona.settingsDefault(in: personas)
    }

    /// The Research tab just became visible.
    ///
    /// Clearing the manual-override flag here is what makes the setting's own promise
    /// ("Pre-selected for new research") true: a one-off pick applies to the visit it was made
    /// in, and coming back to the tab starts from the user's stated default again.
    func researchTabDidActivate() {
        personaManuallyChosen = false
        applyDefaultPersona()
    }

    func selectQuickTicker(_ ticker: QuickTicker) {
        searchText = ticker.symbol
        searchResults = []
        showSearchResults = false
        selectedTarget = StockSearchResult(
            ticker: ticker.symbol,
            companyName: ticker.symbol,
            exchange: nil,
            sector: nil,
            logoUrl: nil,
            type: "stock"
        )
    }

    // MARK: - Target Selection

    func openTargetSearch() {
        showTargetSearchSheet = true
    }

    func selectTarget(_ result: StockSearchResult) {
        selectedTarget = result
        searchText = result.ticker
        showTargetSearchSheet = false
    }

    func clearTarget() {
        selectedTarget = nil
        searchText = ""
    }

    /// Adopt a ticker handed over by "AI Deep Research" on a detail screen.
    ///
    /// ⚠️ THIS MUST SET BOTH FIELDS, and that is not tidiness — they are read by different code.
    /// `TargetSelectionSection` renders `selectedTarget` and only falls back to `searchText` when
    /// it is nil, while `generateAnalysis()` takes the ticker from `searchText`. The handoff used
    /// to write `searchText` alone, so a target left over from an earlier `TargetSearchSheet`
    /// pick kept rendering — the user saw the OLD company in the chip and Generate spent 20
    /// credits on the NEW one. A displayed target that is not the target being charged for is a
    /// money bug, not a display bug.
    ///
    /// Mirrors `selectQuickTicker` above, including using the symbol as the display name: the
    /// route carries a ticker only, and the chip shows the ticker prominently either way.
    func applyPrefilledTicker(_ ticker: String) {
        let symbol = ticker.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !symbol.isEmpty else { return }
        searchText = symbol
        searchResults = []
        showSearchResults = false
        selectedTarget = StockSearchResult(
            ticker: symbol,
            companyName: symbol,
            exchange: nil,
            sector: nil,
            logoUrl: nil,
            type: "stock"
        )
    }

    func generateAnalysis(askIfRepeat: Bool = true) {
        print("🔬 ResearchVM: generateAnalysis() tapped — searchText='\(searchText)', persona=\(selectedPersona.backendKey), credits=\(creditBalance?.credits.description ?? "unknown")")

        // Bounded concurrency: a user may run up to `maxConcurrentGenerations`
        // reports at once (e.g. 4 personas on one ticker, or 1 persona on 4
        // tickers). The backend enforces the same cap atomically pre-charge;
        // this is the client gate + a debounce against a tap double-firing.
        guard activeGenerationCount < maxConcurrentGenerations else {
            print("⚠️ ResearchVM: at concurrency cap (\(maxConcurrentGenerations)), ignoring tap.")
            error = "You can run up to \(maxConcurrentGenerations) analyses at once — wait for one to finish."
            return
        }

        // AI generation is account-only. Ask BEFORE spending anything — `APIClient` would refuse
        // the request anyway (`authPolicy == .signInRequired`), but reaching that as an error is
        // a worse experience than being invited to sign in.
        //
        // Note this is not the old `showSignInPrompt`, which was dead code that never fired and
        // was deleted: at the time, research really was guest-capable, so gating it would have
        // removed a working feature. What changed is the policy — the guest allowance keyed on a
        // client-supplied `X-Guest-Id`, so rotating that header bought unlimited ~17-Gemini-call
        // generations. Credits are FK-bound to a real account and can't be rotated; a free
        // account gets 50 credits against a 20-credit report, so 2/month vs the guest's 1.
        guard AppActions.shared.isSignedIn else {
            AppActions.shared.requestSignIn(for: "generate AI analysis")
            return
        }

        let ticker = searchText.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !ticker.isEmpty else {
            print("⚠️ ResearchVM: bailed — ticker is empty after trimming. Surfacing error.")
            error = "Please select a ticker first."
            return
        }
        // Unknown balance (nil) does NOT block: the backend charges atomically and
        // returns 402 INSUFFICIENT_CREDITS, which is the real authority. Blocking on a
        // balance we failed to fetch would lock a paying user out of the feature.
        if let balance = creditBalance, balance.credits < analysisCost.credits {
            print("⚠️ ResearchVM: bailed — insufficient credits (\(balance.credits) < \(analysisCost.credits)).")
            // The global host, not this tab's "Error / OK" alert: `.insufficientCredits`
            // carries `.upgrade`, whose button opens Buy Credits, and the copy names the
            // cost and the balance instead of a bare "Insufficient credits".
            AppActions.shared.handleError(
                AppError.insufficientCredits(required: analysisCost.credits, available: balance.credits)
            )
            return
        }

        selectedTab = .reports
        if isSelectingReports { exitSelectionMode() }   // the new card would wait for "Done"
        error = nil

        let personaKey = selectedPersona.backendKey
        let analyst = selectedPersona.compactName

        print("🔬 ResearchVM: Generating analysis for \(ticker) with persona \(personaKey)...")

        // Each generation runs its OWN monitor Task + stream so up to
        // `maxConcurrentGenerations` can run concurrently without cross-talk.
        // `startedId` is captured per-Task so terminal cleanup targets the
        // right report id. TaskPollingManager is an actor handing back an
        // independent stream per call, so concurrent monitors are safe.
        //
        // Registered in `generationMonitors` and stamped with the ACCOUNT that tapped, so it never
        // outlives that account: `handleIdentityChange` cancels it once another account (or
        // nobody) holds the session, and every arm below re-checks `monitorMayAct(owner)` before
        // it touches this ViewModel. `isSignedIn` above implies a profile (`applyProfile` runs
        // before `.authenticated` is published), so a nil here is a broken invariant, not a
        // signed-out user: refuse loudly rather than run an unowned monitor.
        guard let owner = AppActions.shared.currentAccountId else {
            print("❌ ResearchVM: generateAnalysis — signed in with no profile id; refusing the tap")
            error = "Your account is still loading. Try again in a moment."
            return
        }
        let monitorKey = UUID()
        let task = Task { [weak self] in
            guard let self = self else { return }
            defer { self.generationMonitors[monitorKey] = nil }
            // The account may have changed between the tap and this Task's first run. The POST
            // below would then charge 20 credits to the NEXT account for the previous one's tap.
            guard self.monitorMayAct(owner) else {
                print("🛑 ResearchVM: generation for \(ticker) dropped — the account that tapped is no longer signed in")
                return
            }
            var startedId: String?
            let tapTime = Date()

            do {
                let stream = await self.pollingManager.generateAndMonitorResearch(
                    stockId: ticker,
                    persona: personaKey,
                    askIfRepeat: askIfRepeat
                )

                // Track the last percent we used to refresh the list,
                // so we don't hammer the backend on every tick.
                var lastListRefreshPercent = -1

                for try await progress in stream {
                    // Every arm below writes this ViewModel's per-account bookkeeping.
                    guard self.monitorMayAct(owner) else {
                        print("🛑 ResearchVM: monitor for \(ticker) outlived its identity — stopped")
                        return
                    }
                    switch progress {
                    case .started(let taskId):
                        Analytics.shared.track(.reportRequested, [
                            "ticker": .string(ticker),
                            "persona": .string(personaKey),
                        ])
                        print("🔬 ResearchVM: Research started — report ID: \(taskId)")
                        startedId = taskId
                        self.inFlightReportIds.insert(taskId)
                        self.inFlightOwnerId = owner
                        self.liveProgress[taskId] = (progress: 0, step: "Research initiated...")
                        // Surface the new pending row in the Reports list
                        // immediately so the processing card appears the
                        // moment the user switches tabs.
                        await self.loadReports()
                        // The POST that answered `.started` just precharged the report's
                        // credits: show the debit now, not after the run ends.
                        await self.loadCredits()

                    case .repeats(let existingId, let isRunning):
                        print("🔬 ResearchVM: a new \(ticker) report would repeat \(existingId) — asking first")
                        let ready = { self.reports.first { $0.backendId == existingId && $0.status == .ready } }
                        if ready() == nil {
                            // Still being made, or made on another device since the list was read.
                            await self.loadReports()
                            guard self.monitorMayAct(owner) else { return }
                            if isRunning { self.startReportsPolling() }
                        }
                        let request = ResearchRerunRequest(
                            ticker: ticker, personaKey: personaKey, ownerId: owner, askIfRepeat: false)
                        // It waits its turn: behind an open report or sheet it could not show, and
                        // the answer to another question would wipe it. Two taps are one question.
                        while self.repeatPurchase != nil || ModalPresentationProbe.isAnythingPresented {
                            if self.repeatPurchase?.request == request { return }
                            try? await Task.sleep(nanoseconds: 300_000_000)
                            guard self.monitorMayAct(owner) else { return }
                        }
                        self.repeatPurchase = RepeatPurchase(
                            request: request, analyst: analyst, isRunning: isRunning, report: ready())

                    case .progress(let percent, let step):
                        print("🔬 ResearchVM: Progress \(percent)% — \(step)")
                        if let id = startedId {
                            self.liveProgress[id] = (progress: percent, step: step)
                        }
                        self.applyLiveProgress()   // update this card now
                        // Refresh the list at 25% boundaries so the card
                        // animates without spamming Supabase. The poller
                        // in startReportsPolling() is the steady-state
                        // updater; this is a coarser belt-and-braces.
                        let bucket = (percent / 25) * 25
                        if bucket > lastListRefreshPercent {
                            lastListRefreshPercent = bucket
                            await self.loadReports()
                        }

                    case .completed(let report):
                        Analytics.shared.track(.reportCompleted, [
                            "ticker": .string(ticker),
                            "persona": .string(personaKey),
                        ])
                        print("✅ ResearchVM: Research complete for \(ticker) — \(report.title ?? "Untitled")")
                        if let id = startedId {
                            self.inFlightReportIds.remove(id)
                            self.liveProgress[id] = nil
                        }
                        // Reload reports and credits from backend to get fresh data
                        await self.loadReports()
                        await self.loadCredits()

                    case .failed(let appError):
                        if let id = startedId {
                            self.inFlightReportIds.remove(id)
                            self.liveProgress[id] = nil
                        }
                        // The user deleted this card while it was generating (or it was
                        // deleted from another device): the monitor's next poll reads
                        // `deleted`, which the polling manager reports as a terminal failure.
                        // That is the outcome the user asked for, not an error — it used to
                        // pop an "Error: This analysis is no longer available" alert over the
                        // list they had just cleaned, and log a `reportFailed`.
                        if let id = startedId, self.dismissedReportIds.contains(id) {
                            print("🗑️ ResearchVM: monitor for \(id) ended after the user deleted it — no alert")
                            continue
                        }
                        if case .apiError(let code, _) = appError, code == TaskPollingManager.deletedCode {
                            print("🗑️ ResearchVM: report was deleted elsewhere — no alert")
                            await self.loadReports()
                            // That delete refunded the charge on the other device; this
                            // one's balance was read before it.
                            await self.loadCredits()
                            continue
                        }
                        // The monitor was cancelled (account switch, app teardown): nobody
                        // is waiting on it, and the report itself is not failed.
                        if appError.isCancellation {
                            print("🛑 ResearchVM: monitor for \(ticker) cancelled — no alert")
                            continue
                        }
                        if case .timeout = appError, startedId != nil {
                            // CLIENT-side poll timeout only — NOT a real
                            // failure. The backend keeps generating; the
                            // report still resolves in the Reports list
                            // (startReportsPolling), and if it never delivers
                            // the server-side reconciliation sweep refunds the
                            // credits. Don't surface a hard error — keep the
                            // in-flight card and point the user at the Reports
                            // tab.
                            //
                            // `startedId != nil` is what makes this the POLL's timeout:
                            // with no `.started` yet, the only producer of `.timeout` is
                            // the POST itself (F09-10).
                            Analytics.shared.track(.reportFailed, [
                                "ticker": .string(ticker),
                                "reason": .string(appError.analyticsCode),
                            ])
                            print("⏳ ResearchVM: client poll timed out — report continues on the server")
                            // The run is STILL LIVE on the server and still counts against
                            // its per-user cap, so it keeps its client slot too: the removal
                            // at the top of this arm used to free it, re-enabling Generate
                            // under a report that was still running — and the next tap met
                            // the server's 409 alert (review finding, 2026-09-19). The list
                            // poll releases the slot the moment the row leaves
                            // pending/processing (`loadReports`).
                            if let id = startedId {
                                self.inFlightReportIds.insert(id)
                                self.inFlightOwnerId = owner
                            }
                            await self.loadReports()
                            // The identity can end during that await; its poll was reset then.
                            guard self.monitorMayAct(owner) else { return }
                            self.startReportsPolling()
                            // The run may have been refunded server-side already (swept, or failed between
                            // this monitor's last poll and the deadline). Its own epoch guard drops an answer
                            // for another identity.
                            await self.loadCredits()
                        } else if case .timeout = appError {
                            // The POST to /research/generate timed out BEFORE a report id
                            // came back. The server may have committed the row and charged
                            // 20 credits, or never received it — unknowable from here. This
                            // used to be classified as the benign poll timeout above: no
                            // error, no in-flight card, and the next tap could charge a
                            // second time. Reload the list and the wallet so a charge that
                            // landed is visible, adopt a fresh processing row for this
                            // (ticker, persona) silently if one appears, and otherwise say so.
                            Analytics.shared.track(.reportFailed, [
                                "ticker": .string(ticker),
                                "reason": .string("post_timeout"),
                            ])
                            print("⏳ ResearchVM: POST timed out before a report id — reconciling with the list")
                            await self.loadReports()
                            await self.loadCredits()
                            // Never adopt from, or alert over, the NEXT account's list.
                            guard self.monitorMayAct(owner) else { return }
                            // A minute of slack on the row's stamp: the phone's clock and
                            // the server's need not agree to the second.
                            let adopted = self.reports.first {
                                $0.ticker.uppercased() == ticker.uppercased()
                                    && $0.persona.backendKey == personaKey
                                    && $0.status == .processing
                                    && $0.date >= tapTime.addingTimeInterval(-60)
                            }
                            if let adopted, let adoptedId = adopted.backendId {
                                // Adopt by LIST: the row is already a processing card, and
                                // the 5 s list poll carries it to completion. NOT into
                                // `inFlightReportIds` — no monitor owns that id, so nothing
                                // would ever remove it and one of the four concurrency slots
                                // stayed burned for the session (W2 E-2).
                                print("✅ ResearchVM: POST timed out but the report row exists — adopting \(adoptedId) via the list")
                                self.startReportsPolling()
                            } else {
                                self.error = "We couldn't confirm the request — check your Reports before retrying."
                                self.startReportsPolling()
                            }
                        } else {
                            // `code` only — never the message, which can carry backend text.
                            Analytics.shared.track(.reportFailed, [
                                "ticker": .string(ticker),
                                "reason": .string(appError.analyticsCode),
                            ])
                            print("❌ ResearchVM: Research failed — \(type(of: appError)): \(appError.message)")
                            // A failure a purchase fixes (402 INSUFFICIENT_CREDITS, a plan
                            // limit) goes to the GLOBAL error host, whose Upgrade button opens
                            // Buy Credits; this tab's own alert only offers "OK".
                            if appError.suggestedAction == .upgrade {
                                AppActions.shared.handleError(appError)
                            } else {
                                self.error = appError.message
                            }
                            // Refresh so the failed card appears in the list — and adopt
                            // the server's refund, which no other trigger reports to this
                            // monitor.
                            await self.loadReports()
                            await self.loadCredits()
                        }
                    }
                }
            } catch {
                print("❌ ResearchVM: Research stream error — \(type(of: error)): \(error)")
                guard self.monitorMayAct(owner) else { return }
                if let id = startedId {
                    self.inFlightReportIds.remove(id)
                    self.liveProgress[id] = nil
                }
                // `AppError.from`, not `localizedDescription`. `APIError` does not conform to
                // `LocalizedError`, so this rendered "The operation couldn't be completed.
                // (ios.APIError error 4.)" on the app's most expensive action — and since report
                // generation became `.signInRequired`, the pre-flight `APIError.authRequired`
                // throw is now a ROUTINE outcome on this exact path, not a rare one.
                let failure = AppError.from(error)
                // Same routing as the `.failed` arm: a purchase remedy goes to Buy Credits.
                if failure.suggestedAction == .upgrade {
                    AppActions.shared.handleError(failure)
                } else {
                    self.error = failure.message
                }
            }
        }
        // Registered before the Task's first run: both are main-actor, and this method is
        // synchronous, so the body cannot start until this assignment has happened.
        generationMonitors[monitorKey] = GenerationMonitor(ownerId: owner, task: task)
    }

    /// Whether work started by `owner` (a generation monitor, a retry) may still write this
    /// ViewModel: that account still holds the session (a LIVE read, so the window between a
    /// sign-out and `handleIdentityChange` running is covered too) and the task was not cancelled.
    private func monitorMayAct(_ owner: String) -> Bool {
        owner == AppActions.shared.currentAccountId && !Task.isCancelled
    }

    /// "Run Again" from a report (`TickerReportView`): the same `generateAnalysis()` a Generate
    /// tap runs, for that report's ticker and analyst. Handed over by `ResearchViewWithBinding`
    /// once the report has closed.
    ///
    /// Through the two single writers, as `retryReport` does: `applyPrefilledTicker` (the chip
    /// must show the ticker being charged for) and `selectPersona` (asking for THAT analyst again
    /// is a manual pick, so a re-applied default cannot overwrite it). `generateAnalysis()` then
    /// runs every guard a Generate tap does — the cap, sign-in, the balance — and is what moves
    /// the segment to Reports.
    ///
    /// Synchronous on purpose: nothing can run between the owner check and the charge. The
    /// request crossed a presentation teardown to get here, so one tapped by an account that no
    /// longer holds the session is dropped — never charged to whoever holds it now, and no alert.
    func rerunAnalysis(_ request: ResearchRerunRequest) {
        guard request.ownerId == AppActions.shared.currentAccountId else {
            print("🛑 ResearchVM: Run Again for \(request.ticker) dropped — the account that tapped is no longer signed in")
            return
        }
        // The served list first, so the Research tab shows the served name and description; the
        // built-in table second. No default: a paid run must never borrow an analyst nobody asked for.
        guard let persona = personas.first(where: { $0.key == request.personaKey })
                ?? AnalysisPersona.forPersonaToken(request.personaKey) else {
            print("⚠️ ResearchVM: Run Again for \(request.ticker) refused — unknown persona '\(request.personaKey)'")
            error = "That analyst isn't available right now."
            return
        }
        applyPrefilledTicker(request.ticker)
        selectPersona(persona)
        generateAnalysis(askIfRepeat: request.askIfRepeat)
    }

    func addMoreCredits() {
        showCreditsSheet = true
    }

    func viewAllPersonas() {
        showPersonasSheet = true
    }

    func showProfile() {
        showProfileSheet = true
    }

    // MARK: - Reports Tab Actions
    func sortReports() {
        switch reportSortOption {
        case .dateNewest:
            reports.sort { $0.date > $1.date }
        case .dateOldest:
            reports.sort { $0.date < $1.date }
        case .ratingHigh:
            reports.sort { ($0.rating ?? 0) > ($1.rating ?? 0) }
        case .ratingLow:
            reports.sort { ($0.rating ?? 0) < ($1.rating ?? 0) }
        }
    }

    // MARK: - Reports Tab: Derived (search + grouping)

    /// `reports` filtered by the selected persona tags AND the search query.
    /// Persona tags (if any) restrict to those personas; the search then matches
    /// ticker, company name, persona full name ("Cathie Wood") or agent label
    /// ("Wood Agent"), case-insensitive. `reports` is already sorted in place by
    /// sortReports(), so this preserves the chosen sort order.
    var filteredReports: [AnalysisReport] {
        var result = reports

        // Persona filter tags (OR across selected personas; empty = all). Read once: it is
        // derived (an intersection), so reading it inside the closure would rebuild it per row.
        let personaKeys = selectedPersonaKeys
        if !personaKeys.isEmpty {
            result = result.filter { personaKeys.contains($0.persona.key) }
        }

        // Search query: as it is typed, or a company the way people write it ("coca cola",
        // "BRK.B"), as in the chat history.
        let q = TypedSearch.key(reportSearchText.trimmingCharacters(in: .whitespacesAndNewlines))
        if !q.isEmpty {
            result = result.filter { report in
                [report.ticker, report.companyName, report.persona.name, report.persona.agentLabel]
                    .contains { TypedSearch.key($0).contains(q) }
                    || TypedSearch.names(q, ticker: report.ticker, company: report.companyName)
            }
        }

        return result
    }

    /// Filtered reports grouped into time bands, ordered newest → oldest.
    /// Empty bands are omitted so no stray section header renders. The Sort
    /// option orders cards WITHIN each band (since `filteredReports` is sorted).
    var groupedReports: [ReportSectionGroup] {
        let buckets = Dictionary(grouping: filteredReports) { ReportTimeSection.bucket(for: $0.date) }
        return ReportTimeSection.allCases.compactMap { section in
            guard let rows = buckets[section], !rows.isEmpty else { return nil }
            return ReportSectionGroup(section: section, reports: rows)
        }
    }

    var selectedReportCount: Int { selectedReportIds.count }

    /// Toggle a persona filter tag on/off. The only place the saved filter CHANGES (the identity
    /// handler only re-reads it), and the only place it is saved — so it changes only on a tap.
    func togglePersonaTag(_ persona: AnalysisPersona) {
        if selectedPersonaKeys.contains(persona.key) {
            savedPersonaKeys.remove(persona.key)
        } else {
            savedPersonaKeys.insert(persona.key)
        }
        UserDefaults.standard.set(savedPersonaKeys.sorted(), forKey: Self.personaFilterKey)
    }

    // MARK: - Reports Tab: Selection + Delete

    func toggleReportSelection(_ report: AnalysisReport) {
        guard let bid = report.backendId else { return }   // mock rows aren't selectable
        if selectedReportIds.contains(bid) {
            selectedReportIds.remove(bid)
        } else {
            selectedReportIds.insert(bid)
        }
    }

    /// Server ids of the rows the list is showing right now (search + persona tags applied).
    /// Select All works on these, never on `reports`: a row a filter is hiding must not be
    /// swept into a delete the user cannot see.
    private var visibleReportIds: Set<String> {
        Set(filteredReports.compactMap(\.backendId))
    }

    var canSelectAllReports: Bool { !visibleReportIds.isEmpty }

    var areAllVisibleReportsSelected: Bool {
        let visible = visibleReportIds
        return !visible.isEmpty && visible.isSubset(of: selectedReportIds)
    }

    /// Select every visible report; when they all are already, clear the WHOLE selection
    /// (hidden picks included), so "Deselect All" can never leave something behind.
    func toggleSelectAllReports() {
        if areAllVisibleReportsSelected {
            selectedReportIds.removeAll()
        } else {
            selectedReportIds.formUnion(visibleReportIds)
        }
    }

    /// Body of the delete confirmation. Select All makes it easy to include a report that is
    /// still generating, or one picked before a filter hid it, so both are named here — and it
    /// reaches only what is loaded, so older reports turning up afterwards is said up front.
    var deleteConfirmMessage: String {
        var lines: [String] = []
        let generating = reports.filter { report in
            report.status == .processing
                && (report.backendId.map { selectedReportIds.contains($0) } ?? false)
        }.count
        if generating > 0 {
            lines.append("\(generating) still generating will be cancelled.")
        }
        let hidden = selectedReportIds.subtracting(visibleReportIds).count
        if hidden > 0 {
            lines.append("\(hidden) not shown by your current filter.")
        }
        if olderReportsPhase != .complete && areAllVisibleReportsSelected {
            lines.append("Older reports not in the list yet are not included.")
        }
        lines.append("This can't be undone.")
        return lines.joined(separator: " ")
    }

    func exitSelectionMode() {
        isSelectingReports = false
        selectedReportIds.removeAll()
        showReportsHeld()   // what arrived meanwhile
        if olderReportsPhase == .heldBack { olderReportsPhase = .complete }
    }

    /// A report was deleted on its own screen, and the server confirmed it: forget the row here,
    /// as `deleteSelectedReports()` does. No request: `dismissedReportIds` keeps an older list
    /// answer already in flight from bringing the card back.
    func adoptDeletedReport(_ reportId: String) {
        guard !reportId.isEmpty else { return }
        dismissedReportIds.insert(reportId)
        reports.removeAll { $0.backendId == reportId }
        selectedReportIds.remove(reportId)
        inFlightReportIds.remove(reportId)
        liveProgress[reportId] = nil
        locallyTimedOutReportIds.remove(reportId)
    }

    /// Delete every selected report. Fans out DELETEs, at most `maxParallelDeletes` at a
    /// time (Select All can pick the whole list), against the existing per-report endpoint
    /// (soft-delete, idempotent → safe to parallel).
    /// Rows are removed optimistically and seeded into `dismissedReportIds` so a
    /// subsequent poll/loadReports() can't resurrect them. On partial failure the
    /// failed ids are un-dismissed and the list is reconciled via loadReports().
    func deleteSelectedReports() async {
        guard !selectedReportIds.isEmpty, !isDeletingReports else { return }
        isDeletingReports = true
        defer { isDeletingReports = false }

        let ids = Array(selectedReportIds)
        // Which of these has the user NOT seen finished? The cards of a list being picked from stand
        // still, and a card THIS client flipped to "failed" on its own clock is failed only locally:
        // the server may have finished either. Their DELETE carries the retry intent, which the
        // backend refuses with `REPORT_ALREADY_COMPLETED` on a finished row instead of
        // soft-deleting it unrefunded. A deliberate delete of a card shown as completed stays a
        // plain delete. (Bulk-deleting a "failed, not refunded" card that had actually completed
        // forfeited 20 credits for a report the user never saw.) Read before the list is rebuilt.
        let notSeenFinished = locallyTimedOutReportIds
            .union(reports.filter { $0.status == .processing }.compactMap(\.backendId))
            .intersection(ids)

        // Optimistic removal: the list is shown again without them.
        for id in ids { dismissedReportIds.insert(id) }
        exitSelectionMode()
        // Whether any are left is only known from the closing read below while older ones are not
        // loaded. Not "No analyses yet" for as long as 50 deletes take.
        if reports.isEmpty, olderReportsPhase != .complete || reportsPhase != .loaded { reportsPhase = .loading }
        // Release the client-side concurrency slots too. `inFlightReportIds` gates the
        // Generate button (`isAtConcurrencyCap`), and deleting four still-generating
        // cards used to leave all four ids in it — so the button stayed spinning and
        // refused new work until the app was relaunched, for reports that no longer
        // existed. The monitoring stream stops on its own now that the poll loop has a
        // terminal branch for `deleted`.
        for id in ids {
            inFlightReportIds.remove(id)
            liveProgress[id] = nil
        }

        // Parallel fan-out. A Sendable tri-state, so no `any Error` crosses the boundary.
        enum Outcome: Sendable { case deleted, failed, completedInstead }
        var failedIds: [String] = []
        var keptIds: [String] = []
        let maxParallelDeletes = 6
        await withTaskGroup(of: (String, Outcome).self) { group in
            var pending = ids[...]
            func startNext() {
                guard let rid = pending.popFirst() else { return }
                let forRetry = notSeenFinished.contains(rid)
                group.addTask { [apiClient] in
                    do {
                        try await apiClient.request(
                            endpoint: .deleteReport(reportId: rid, forRetry: forRetry)
                        )
                        return (rid, .deleted)
                    } catch {
                        if case .apiError(let code, _) = AppError.from(error),
                           code == "REPORT_ALREADY_COMPLETED" {
                            return (rid, .completedInstead)
                        }
                        return (rid, .failed)
                    }
                }
            }
            for _ in 0..<maxParallelDeletes { startNext() }
            for await (rid, outcome) in group {
                startNext()
                switch outcome {
                case .deleted:
                    // The list endpoint hides deleted rows, so nothing would ever clear
                    // this flag — and a non-empty set keeps the 5 s poll alive forever.
                    locallyTimedOutReportIds.remove(rid)
                case .failed:
                    failedIds.append(rid)
                    dismissedReportIds.remove(rid)   // allow the failed row to come back
                case .completedInstead:
                    // The server finished it: nothing was deleted or charged. Show it.
                    keptIds.append(rid)
                    dismissedReportIds.remove(rid)
                    locallyTimedOutReportIds.remove(rid)
                }
            }
        }

        // Every in-flight DELETE refunded server-side, and `creditBalance` was read BEFORE
        // that. `generateAnalysis` gates on the local number, so deleting a generating card
        // left the Generate button refusing ("Insufficient credits") work the server would
        // accept until the next completion or a pull-to-refresh — and read as "deleting it
        // lost the 20 credits". Unknown-then-reload, as `retryReport` does: nil never blocks.
        creditBalance = nil
        await loadCredits()

        // Always reconcile. Rows that failed to delete (or finished) reappear, and reports that
        // were not loaded move up: after Select All an account with more would otherwise sit on
        // "No analyses yet". The older ones too: a delete that worked but whose answer got lost
        // would otherwise leave its card there.
        wantsOlderReports = true
        await loadReports()
        // That read failed over rows that came in meanwhile: nothing else would say so.
        if reportsPhase == .loading, !reports.isEmpty { noteReportsDidNotArrive() }
        if !failedIds.isEmpty {
            let n = failedIds.count
            self.error = "Couldn't delete \(n) report\(n == 1 ? "" : "s"). Please try again."
        } else if !keptIds.isEmpty {
            let n = keptIds.count
            self.error = n == 1
                ? "That analysis had actually finished — it was kept, not deleted."
                : "\(n) analyses had actually finished — they were kept, not deleted."
        }
    }

    /// Regenerate a report the user was shown as failed.
    ///
    /// ⚠️ THE DELETE IS NOT COSMETIC — it is what stops a double charge.
    ///
    /// A card reaches `.failed` two ways. The backend may genuinely have failed it
    /// (already refunded, via the `is_refunded` CAS). Or `applyClientSideTimeoutPass`
    /// flipped it locally (`startedTimeoutSeconds` from `processing_started_at`, or
    /// `queuedTimeoutSeconds` from `created_at` for a row that never started) — and the
    /// queued arm can still fire on a report the server is working on: a queued report
    /// waits behind the 8-slot agent semaphore, and the reconciliation sweep does not
    /// consider a never-started row abandoned until `RECON_QUEUE_ABANDONED_THRESHOLD_SECONDS`,
    /// which is DERIVED from the caps and is ~11,400s at current settings. Retrying in
    /// that window charged a second 20 credits for a report that was still coming, and
    /// the original was added to `dismissedReportIds`, so it completed into a list the
    /// user never saw it in.
    ///
    /// `DELETE /research/reports/{id}` resolves that: it claims the row through the
    /// same at-most-once `is_refunded` compare-and-set the sweep uses and refunds an
    /// in-flight report, while a genuinely-failed (already refunded) row is a plain
    /// soft-delete. Either way the user is made whole BEFORE being charged again, and
    /// the abandoned row cannot later complete unseen.
    func retryReport(_ report: AnalysisReport) {
        guard report.status == .failed else { return }
        // Same cap as generateAnalysis() — only block the retry (and the
        // pre-emptive dismissal of the failed card) when already AT the
        // concurrency cap; otherwise the card would vanish with no replacement.
        guard activeGenerationCount < maxConcurrentGenerations else {
            print("⚠️ ResearchVM: at concurrency cap, ignoring retry tap.")
            error = "You can run up to \(maxConcurrentGenerations) analyses at once — wait for one to finish."
            return
        }
        // The refund-independent guards `generateAnalysis()` runs, BEFORE the card is
        // dismissed and the row deleted (F09-9): a signed-out tap used to delete the
        // failed card first and then bounce off the sign-in gate, leaving neither report.
        guard AppActions.shared.isSignedIn else {
            AppActions.shared.requestSignIn(for: "retry this analysis")
            return
        }
        // Stamped like a generation monitor (see `generationMonitors`): every await in the Task
        // below is a window in which the account can change, and its last step charges 20
        // credits to whoever holds the session by then — a retry tapped by one account must
        // never delete, adopt or charge for another.
        guard let owner = AppActions.shared.currentAccountId else {
            print("❌ ResearchVM: retryReport — signed in with no profile id; refusing the tap")
            error = "Your account is still loading. Try again in a moment."
            return
        }
        // Re-entry guard, taken BEFORE the Task: the F09-9 reorder moved the card's dismissal
        // behind an await, so the enabled button stayed on screen during the credits read
        // and a double tap ran the whole path twice (two DELETEs, two charges).
        if let id = report.backendId {
            guard !retryInFlightIds.contains(id) else {
                print("🔄 ResearchVM: retry for \(id) already in flight — ignoring the second tap")
                return
            }
            retryInFlightIds.insert(id)
        }
        print("🔄 ResearchVM: Retrying report for \(report.ticker)...")
        let ticker = report.ticker
        let persona = report.persona
        let backendId = report.backendId

        Task { [weak self] in
            guard let self else { return }
            defer { if let backendId { self.retryInFlightIds.remove(backendId) } }
            @MainActor func stillOwner(_ step: String) -> Bool {
                guard self.monitorMayAct(owner) else {
                    print("🛑 ResearchVM: retry for \(ticker) stopped after \(step) — the account that tapped is no longer signed in")
                    return false
                }
                return true
            }
            if backendId != nil, report.isRefunded {
                // An already-refunded row's DELETE is a plain soft-delete — no refund is
                // coming — so the balance guard can run up front: a fresh read below the
                // cost means the retry cannot start, and the failed card must stay. For an
                // UNREFUNDED row the DELETE is what refunds, so a pre-DELETE balance would
                // refuse a retry the refund is about to fund; that case keeps the
                // post-DELETE reload below and lets the backend's 402 be the authority.
                await self.loadCredits()
                guard stillOwner("the credits read") else { return }
                if let balance = self.creditBalance, balance.credits < self.analysisCost.credits {
                    print("⚠️ ResearchVM: retry refused before the delete — insufficient credits (\(balance.credits) < \(self.analysisCost.credits))")
                    if report.refundIsPending {
                        // This row's refund is claimed but has NOT landed, so the user is owed
                        // the credits they lack: never an upsell to Buy Credits. The card stays
                        // (with its "Refund pending" line) and nothing is deleted — deleting it
                        // would refund nothing either, and the backend's 402 would refuse the
                        // charge on this balance anyway.
                        self.error = "This analysis's refund hasn't landed yet, so there aren't enough credits to retry. Try again once it has."
                    } else {
                        AppActions.shared.handleError(
                            AppError.insufficientCredits(required: self.analysisCost.credits, available: balance.credits)
                        )
                    }
                    return
                }
            }
            // Drop the failed card now — both from the in-memory list and from the
            // dismiss-set so the next loadReports() doesn't re-surface it. The new
            // processing card will appear when generateAnalysis() spawns the next report.
            if let backendId {
                self.dismissedReportIds.insert(backendId)
                self.reports.removeAll { $0.backendId == backendId }
            }
            if let backendId {
                // A card THIS client flipped is failed only on its own clock; the server may
                // have finished it since. Ask before deleting — a completed row would be a
                // plain, unrefundable soft-delete followed by a second 20-credit charge.
                if self.locallyTimedOutReportIds.contains(backendId),
                   await self.serverSaysCompleted(backendId) {
                    guard stillOwner("the status check") else { return }
                    print("🔄 ResearchVM: \(backendId) completed on the server — showing it instead of retrying")
                    self.adoptCompletedInsteadOfRetrying(backendId)
                    return
                }
                // The status check above may have suspended; the DELETE goes out with whatever
                // token is armed NOW.
                guard stillOwner("the status check") else { return }
                do {
                    try await self.apiClient.request(
                        endpoint: .deleteReport(reportId: backendId, forRetry: true)
                    )
                    // The refund went to the account that tapped; nothing below is theirs to do
                    // under another account.
                    guard stillOwner("the delete") else { return }
                    print("🔄 ResearchVM: released prior report \(backendId) before retrying")
                    // Deleted rows never come back through the list, so the flag would
                    // otherwise outlive the card and keep the 5 s poll running for good.
                    // AFTER the delete, not before: the `contains` check above is what
                    // gates the completed pre-check.
                    self.locallyTimedOutReportIds.remove(backendId)
                } catch {
                    guard stillOwner("the delete") else { return }
                    let appError = AppError.from(error)
                    // The server's belt for the race the status check above can lose: the
                    // report completed between the check and the delete. Nothing was
                    // deleted or charged; show the finished report.
                    if case .apiError(let code, _) = appError, code == "REPORT_ALREADY_COMPLETED" {
                        print("🔄 ResearchVM: \(backendId) already completed — retry refused by the server, adopting it")
                        self.adoptCompletedInsteadOfRetrying(backendId)
                        return
                    }
                    // Surface and STOP. Charging again while the original may still be
                    // live is the exact outcome this method exists to prevent, and a
                    // silent revert is banned on a user-initiated mutation.
                    print("❌ ResearchVM: retry aborted — could not release \(backendId): \(appError.message)")
                    self.dismissedReportIds.remove(backendId)
                    self.error = "Couldn't retry that analysis just yet. Please try again in a moment."
                    await self.loadReports()   // put the card back
                    return
                }
                // The DELETE just refunded the original (or a server-side failure already
                // had). `creditBalance` last read BEFORE that refund, and `generateAnalysis`
                // gates on it — so with 10 local / 30 server the retry was refused as
                // "Insufficient credits" AFTER the failed card had been deleted, leaving
                // neither report. Unknown-then-reload: nil never blocks (the backend's 402
                // is the authority), and the reload adopts the refund when it succeeds.
                self.creditBalance = nil
                await self.loadCredits()
            }
            // The last step charges 20 credits to whoever holds the session NOW.
            guard stillOwner("the delete") else { return }
            // Set the target as late as possible so an await above cannot let the
            // user's own selection be overwritten by a stale one.
            //
            // Through `applyPrefilledTicker`, not a bare `searchText` write: the chip renders
            // `selectedTarget`, so retrying TSLA while a stale AAPL target sat there showed
            // AAPL and charged TSLA.
            self.applyPrefilledTicker(ticker)
            // Through `selectPersona`, not a bare assignment: retrying a report is the user
            // asking for THAT analyst again, so it must count as a manual pick and survive a
            // subsequent `applyDefaultPersona()`.
            self.selectPersona(persona)
            self.generateAnalysis()
        }
    }

    /// Whether the server reports this report as finished. Conservative: any failure to
    /// read is `false`, so the retry proceeds through the DELETE — whose retry-intent
    /// refusal is the second, race-free line of defence.
    private func serverSaysCompleted(_ backendId: String) async -> Bool {
        struct Status: nonisolated Decodable { let status: String }
        do {
            let s: Status = try await apiClient.request(
                endpoint: .getResearchStatus(reportId: backendId),
                responseType: Status.self
            )
            return s.status.lowercased() == "completed"
        } catch {
            print("⚠️ ResearchVM: status pre-check for \(backendId) failed — \(AppError.from(error).message)")
            return false
        }
    }

    /// The retry target turned out to be a finished report: un-dismiss it, drop the
    /// local timeout flag and reload so the completed card appears where the failed one
    /// was. Nothing was deleted and nothing was charged.
    private func adoptCompletedInsteadOfRetrying(_ backendId: String) {
        dismissedReportIds.remove(backendId)
        locallyTimedOutReportIds.remove(backendId)
        Task { [weak self] in
            guard let self else { return }
            await self.loadReports()
            await self.loadCredits()
        }
    }

    func joinDiscussion() {
        print("Join discussion tapped")
    }

    func likeInsight(_ insight: CommunityInsight) {
        print("Liked insight from: \(insight.userName)")
    }

    func commentOnInsight(_ insight: CommunityInsight) {
        print("Comment on insight from: \(insight.userName)")
    }

    func shareInsight(_ insight: CommunityInsight) {
        print("Share insight from: \(insight.userName)")
    }

    // MARK: - Computed Properties
    /// A company is chosen. Deliberately says nothing about credits: a balance below the cost
    /// used to switch the button off, so the tap that opens Buy Credits (`generateAnalysis`,
    /// `.insufficientCredits`) could never happen, and someone who had run out met a grey button
    /// with no reason and no way to buy (2026-12-27). Nothing is charged by leaving it active:
    /// `generateAnalysis()` checks the balance before it sends anything, and the server charges
    /// atomically.
    var canGenerateAnalysis: Bool { !searchText.isEmpty }

    /// Number of reports this session currently has in flight.
    var activeGenerationCount: Int { inFlightReportIds.count }

    /// True once the user hits the concurrency cap — the Generate button is
    /// disabled under an at-cap notice and can't start another until one finishes.
    var isAtConcurrencyCap: Bool { activeGenerationCount >= maxConcurrentGenerations }

    /// Whether a tap on Generate does something: under the cap and a ticker chosen. NOT the
    /// credits gate — that one answers the tap (see `canGenerateAnalysis`).
    var canStartNewGeneration: Bool {
        activeGenerationCount < maxConcurrentGenerations && canGenerateAnalysis
    }

    var selectedPersonaDescription: String {
        selectedPersona.description
    }

    /// "Quality Style Analysis" — the STYLE word, not the last word of the display
    /// name (which reads "Compounder" / "Seeker" since the personas were renamed off
    /// real surnames). Matches AnalysisDescriptionCard.styleTitle.
    var analysisStyleTitle: String {
        "\(selectedPersona.shortName) Style Analysis"
    }
}
