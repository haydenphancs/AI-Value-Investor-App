//
//  TickerDetailViewModel.swift
//  ios
//
//  ViewModel for the Ticker Detail screen
//

import Foundation
import SwiftUI
import Combine
import os

@MainActor
class TickerDetailViewModel: ObservableObject {
    // MARK: - Published Properties

    @Published var tickerData: TickerDetailData?
    /// Fast price+chart snapshot from `/overview/core`, painted the instant it
    /// arrives so the screen isn't blank while the full `tickerData` loads. Once
    /// `tickerData` (full) lands it supersedes this (the view prefers `tickerData`).
    @Published var coreData: TickerCoreData?
    /// The News tab's feed: every loaded row, what is on screen, and the server paging
    /// (`NewsFeedPager`, shared with the ETF / index / crypto / commodity tabs).
    @Published private(set) var newsPager = NewsFeedPager()
    /// The rows on screen.
    var newsArticles: [TickerNewsArticle] { newsPager.visible }
    /// TRUE from the start: the news fetch runs at t0 with every other tab, so the tab's
    /// first frame is its loading state, never a premature "No News Available".
    @Published var isNewsLoading: Bool = true
    /// Set only when the news fetch FAILED (routed through `AppError`). With no article on
    /// screen the tab shows it with a retry, instead of stating "No News Available".
    @Published private(set) var newsError: String?
    /// More rows in memory, or another server page to ask for.
    var hasMoreNews: Bool { newsPager.hasMore }
    @Published var isLoadingMoreNews: Bool = false
    @Published var analystRatingsData: AnalystRatingsData?
    @Published var sentimentAnalysisData: SentimentAnalysisData?
    @Published var technicalAnalysisData: TechnicalAnalysisData?
    @Published var isAnalystLoaded: Bool = false
    @Published var isSentimentLoaded: Bool = false
    @Published var isTechnicalLoaded: Bool = false
    @Published var earningsData: EarningsData? {
        didSet { recomputeValuationPriceHistory() }
    }
    @Published var growthData: GrowthSectionData?
    @Published var profitPowerData: ProfitPowerSectionData?
    /// True while the shown Growth / Profit Power build lost a company DATA leg (an
    /// upstream statement leg failed — `failedDataLegs`). For the cards' `isDegraded`, so a
    /// tab or series emptied by an outage reads "temporarily unavailable", not as a fact
    /// about the company. A peer-only gap ("benchmarks", "profile") never sets it.
    @Published private(set) var growthIsDegraded: Bool = false
    @Published private(set) var profitPowerIsDegraded: Bool = false
    /// True while the shown Growth / Profit Power / Health Check build lost only its PEER
    /// lookup (`degraded` holds "benchmarks", `peerLookupFailed`): the company's figures are
    /// complete, the medians are missing, and the card says so in one muted line. Never a
    /// retry notice (a peer-only gap is in `nonDataLegReasons`). Cleared on a failed fetch.
    @Published private(set) var growthPeerUnavailable: Bool = false
    @Published private(set) var profitPowerPeerUnavailable: Bool = false
    @Published private(set) var healthCheckPeerUnavailable: Bool = false
    /// 2026-12-21 (FIN-STATE-1 / HC-IOS-1 / HC-IOS-2): true while the shown Health Check build
    /// lost a company DATA leg (`failedDataLegs`) or its profile read (the Altman Z row and the
    /// financial-row gate go with it), yet still scored something: the badge then rates only
    /// the rows drawn, and the card and Cay AI say so. A snapshot card is never degraded.
    @Published private(set) var healthCheckIsDegraded: Bool = false
    /// 2026-12-21 (FIN-STATE-2): true while the shown Signal of Confidence build could not check
    /// FMP's buyback figure against the company's filing (`degraded` holds "buyback_check"):
    /// the figure can be employee tax withholding, so the card withholds the buyback yield and
    /// status and Cay AI is told they could not be checked. A snapshot card is never unchecked.
    @Published private(set) var signalOfConfidenceBuybacksUnchecked: Bool = false
    @Published var signalOfConfidenceData: SignalOfConfidenceSectionData?
    @Published var revenueBreakdownData: RevenueBreakdownData?
    @Published var healthCheckData: HealthCheckSectionData?
    @Published var holdersData: HoldersData? {
        didSet { recomputeValuationPriceHistory() }
    }
    /// ~2 years of daily closes for the Valuation card's Caydex Fair Value chart, and the
    /// label for its window. Derived from data the tab fetches already bring (earnings' daily
    /// history, else the 13F payload's daily prices — the report's own source); never a
    /// fetch of its own, and never the 1D header chart. Empty until one of them lands.
    @Published private(set) var valuationPriceHistory: [Double] = []
    @Published private(set) var valuationPriceHistoryLabel: String?
    @Published var technicalAnalysisDetailData: TechnicalAnalysisDetailData?
    @Published var isTechnicalDetailLoading: Bool = false
    /// Set only when the technical fetch failed — the card used to simply vanish, so a
    /// transient blip looked identical to an unsupported asset and offered no way back.
    /// Same split as IndexDetailViewModel: a 404 is permanent, anything else retryable.
    @Published var technicalUnavailableMessage: String?
    @Published var technicalIsRetryable: Bool = false
    /// False until the six Financials fetches settle, so the tab can show a
    /// skeleton instead of six indistinguishable blank cards.
    @Published var isFinancialsLoaded: Bool = false
    /// The first Financials fetch failure of this load, routed through `AppError.from(_:)`.
    /// With every section missing it becomes the tab's failure card (with a retry) instead
    /// of "isn't available for this company" — a network failure is not a property of the
    /// company. nil when every fetch answered (an empty answer is not a failure).
    @Published var financialsError: String?
    /// The Financials sections of the CURRENT run that have settled (data, empty answer or
    /// failure). The tab draws a skeleton slot for each section still pending, so a fast
    /// section is never held behind the slowest one. Reset only by a fresh load — a retry
    /// keeps its cards on screen.
    @Published private(set) var settledFinancialsSections: Set<FinancialsSection> = []
    /// Display names of the sections whose fetch FAILED this load, for the tab's inline
    /// retry notice when the other sections did load. A typed backend error is no longer
    /// auto-retried by `APIClient`, so this notice is the retry.
    @Published var financialsFailedSections: [String] = []
    /// True while `retryFinancials()` re-runs the six fetches — the tab's "Retrying…".
    @Published private(set) var isRetryingFinancials: Bool = false
    /// Which Financials run may write. Bumped by every run (a fresh load or a retry); a fetch
    /// that resolves after a newer run started writes NOTHING — no section, no failure, no
    /// settle — so a retry overtaken by pull-to-refresh cannot settle the tab, or name a
    /// failed section, in the middle of the newer load (and a slow stale response cannot
    /// overwrite a newer one).
    private var financialsGeneration: Int = 0
    /// Same contract for the Holders tab. Without it, `holdersData == nil` was
    /// indistinguishable from "still loading", so a failed fetch (e.g. the cold
    /// 12-call FMP build exceeding the 30s URLSession timeout — `.networkError`
    /// is NOT retried by APIClient) left the tab on "Loading holders data..."
    /// forever, with no spinner, no message and no way to retry.
    @Published var isHoldersLoaded: Bool = false
    /// User-facing message when the holders fetch failed. Routed through
    /// `AppError.from(_:)` — never a raw backend string.
    @Published var holdersError: String?
    @Published var isLoading: Bool = false
    @Published var errorMessage: String?
    @Published var selectedTab: TickerDetailTab = .overview

    /// Which Recent Activities sub-tab to open on, when a deep link named one.
    /// Read once by `RecentActivitiesSection`; `nil` means "use your own default".
    let initialHoldersSection: RecentActivitiesTab?
    @Published var selectedChartRange: ChartTimeRange = .oneDay
    @Published var isFavorite: Bool = false
    /// Bumped on every star tap. `checkWatchlistStatus()` captures it before its GET and
    /// re-checks it after, so a snapshot already in flight when the user tapped is
    /// discarded instead of reverting them.
    ///
    /// A generation counter, NOT the sticky Bool this used to be: `checkWatchlistStatus()`
    /// re-runs from the error-state Retry, and a sticky flag pinned the local value for
    /// the life of the screen — ignoring a genuine change made on another device. The four
    /// sibling detail screens now use the identical guard.
    private var favoriteToggleGeneration: Int = 0
    @Published var aiInputText: String = ""
    @Published var pendingAIQuery: String?
    @Published var pendingTickerNavigation: String?

    /// External link to show in the in-app browser. Set via `openExternal(_:into:)`
    /// and presented by the Screen's `.inAppBrowser(link:)` — a ViewModel cannot
    /// present a view itself.
    @Published var browserLink: BrowserLink?

    // Chart settings
    @Published var chartSettings = ChartSettings()
    /// The ONE place this screen names its asset class: the screen passes it to
    /// `TickerChartView`, and init resolves the remembered range/interval against it.
    let chartAssetContext: ChartAssetContext = .stock
    /// Moves ONLY when the bars on screen are for a different (range, interval, extended
    /// hours) than the previous write's, or are the first bars for their stamp — the chart
    /// then resets to the range's default window. A live tick, the core→full swap and a
    /// pull-to-refresh keep the stamp, so they keep the user's pan position. It used to bump
    /// on core, on full and on "count changed", which threw the user back to the right edge
    /// every time a 30 s tick added a candle.
    @Published var chartDataVersion: Int = 0
    @Published var chartEventDates: ChartEventDates?
    /// A `fetchChartEvents` read is in flight.
    private var isFetchingChartEvents = false
    /// The range / interval the bars on screen were REQUESTED for (captured at request time,
    /// never the pill at landing time). The pill flips on the tap and the bars arrive later;
    /// the chart maps the bars by these, not by the pill.
    @Published var chartDataRange: ChartTimeRange?
    @Published var chartDataInterval: ChartInterval?
    /// True only when a fetch for a NEW range / interval / session FAILED (an empty answer is
    /// not a failure), so the chart shows "Couldn't load this range" instead of the previous
    /// range's bars under the new pill (`chartPlaceholder`). Reset by the next chart write.
    @Published private(set) var chartLoadFailed: Bool = false
    /// Older bars, paged in as the user pans left. The screen hands its plain `state` to
    /// `TickerChartView`; every chart write below is `absorb`ed so the store stays contiguous.
    let chartHistory: ChartHistoryLoader

    // Analysis tab toggles (6M/1Y, 24H/7D) are NOT here: they are device preferences held
    // in `@AppStorage` by `TickerDetailView`. A per-ViewModel copy reset them on every pushed
    // ticker and relaunch — do not re-add one, or seed one from UserDefaults at init.

    // MARK: - API Data (live from backend)
    @Published var stockDetail: StockDetail?
    @Published var stockQuote: StockQuote?
    /// The pre-market / after-hours print and the last session's after-hours bars (owner,
    /// 2026-12-08): the header's second line (`ExtendedHoursMove`, measured from the header's
    /// own price) and the 1D chart's gray tail. Nil in the regular session and when nothing
    /// traded after the bell. Kept OUT of `TickerDetailData` on purpose: the snapshot store,
    /// the quote poll's last-bar patch and the chart's own bars never see it.
    @Published private(set) var extendedHours: ExtendedHoursSnapshot?
    /// The night session for the 24-hour 1D chart: whether the server offers it, and its bars
    /// while the chart asks for them (`ExtendedHoursFeed`).
    @Published private(set) var offersOvernight = false
    @Published private(set) var overnightBars: OvernightBars?
    /// The chart's bars were fetched after their newest day's bell (`noteChartFetched`).
    @Published private(set) var chartSessionIsComplete = false
    private var chartFetchedAt: Date?

    // MARK: - Private Properties

    private let tickerSymbol: String
    private let stockRepository: StockRepository
    private var cancellables = Set<AnyCancellable>()
    /// Serialises news enrichment so the News-tab-appear trigger and a
    /// fetch/load-more completion cannot fire the same paid batch twice.
    private var isEnrichingNews = false
    /// A trigger (a reveal, a page, the tab appearing) returned at `enrichVisibleArticles`'s
    /// guard while a run was out: the run takes its rows before it stops (review #7).
    private var enrichAskedDuringRun = false
    /// The screen is on screen (`screenAppeared` / `screenDisappeared`, from the view's
    /// appear / disappear). An enrichment run sends a batch only while it is: the run is an
    /// unstructured task holding this view model, so nothing else stops it after a pop.
    private var isScreenVisible = false
    private var chartRefreshTask: Task<Void, Never>?
    private var quotePollTask: Task<Void, Never>?
    /// Owns the `/extended-hours` reads and their cadence; republished as `extendedHours`.
    private let extendedHoursFeed: ExtendedHoursFeed
    /// The in-flight full load, so `refresh()` can await it and a second
    /// concurrent load can be coalesced instead of racing.
    private var loadTask: Task<Void, Never>?
    /// The overview phase in flight (`startOverviewPhase`). Its own handle, apart from
    /// `loadTask`: the tabs no longer wait for it, the header's Retry re-runs it alone, and
    /// a plan change awaits only it.
    private var overviewTask: Task<Bool, Never>?
    /// True once the latest overview phase built `tickerData` (the overview or its fallback).
    private var isOverviewLoaded = false
    /// Raised by `refresh()` (pull-to-refresh) for the one `loadTickerData()` call it makes, and
    /// lowered by that call: a pull that JOINS a load still in flight re-fetches the overview.
    private var refreshWantsOverview = false
    /// `tickerData` is a LIVE overview (`applyOverview`), not the overview-failed fallback. A
    /// later failed refresh keeps such a model on screen instead of replacing it with the
    /// fallback's partial one (`runOverviewPhase`).
    private var tickerDataIsLiveOverview = false
    /// A conservative lower bound on when the header's price was read upstream: a request's
    /// start, less the cache ages that may sit in front of it (`headerReadSlack…`). Decides
    /// whether the header already holds the last regular close (`catchUpHeaderAfterBell`).
    private var headerPriceAsOf: Date?
    /// The same bound for the Key Statistics on screen (the overview's or the fallback's):
    /// the poll patches their session figures only while they belong to the session that is
    /// open (`patchingSessionKeyStatistics`).
    private var keyStatisticsAsOf: Date?
    /// The session the rows describe (`MarketHoursUtil.numbersSessionDay`) whose Key Statistics
    /// re-fetch the poll already started (`refetchSessionKeyStatisticsIfNeeded`): one per
    /// session per screen, whatever its outcome, so a failed one is never re-sent every tick.
    private var keyStatisticsRefetchSession: Date?
    /// The load's tab group reached the report warm while the overview had failed: a later
    /// successful overview retry fires it (`startOverviewPhase`).
    private var reportPrewarmAwaitsOverview = false
    /// Which holders fetch may write. Bumped by every fetch; one that resolves after a newer
    /// one started writes NOTHING — so a load's answer fetched under the old plan cannot
    /// overwrite the entitlement refresh's unlocked payload.
    private var holdersGeneration = 0
    /// Monotonic token for `refreshOverviewAfterEntitlementChange()`: only the newest
    /// plan change's overview may write the screen.
    private var overviewRefreshGeneration = 0
    /// Monotonic token for chart fetches. Each fetchChartData captures the value
    /// before awaiting and only applies its result if still current — so a slow
    /// response for a no-longer-selected range can't clobber a newer one
    /// (last-write-wins during rapid range/interval switching).
    private var chartRequestGen = 0
    /// True while the range observer assigns the range's default interval, so the
    /// interval observer doesn't ALSO re-fetch (one range change would otherwise fire
    /// two chart requests when the range crosses an interval boundary).
    private var suppressIntervalReload = false

    /// What a set of chart bars was fetched FOR. Extended hours is part of it: the toggle
    /// refetches a different session, and the chart must reset its window for it.
    private struct ChartBarsStamp: Equatable {
        let range: ChartTimeRange
        let interval: ChartInterval
        let extendedHours: Bool
    }

    /// The bars on screen were asked for at `instant`.
    private func noteChartFetched(at instant: Date) {
        chartFetchedAt = instant
        let newest = tickerData?.chartPricePoints.last ?? coreData?.chartPricePoints.last
        let day = String((newest?.date ?? "").prefix(10))
        let complete = MarketHoursUtil.sessionHadClosed(day, at: instant)
        if complete != chartSessionIsComplete { chartSessionIsComplete = complete }
    }

    /// The night's bars follow a session the chart may hold only part of: the 30 s chart refresh
    /// stops at 20:00 ET, so a screen left at 10:30 and reopened at 22:00 still has the morning.
    /// Fetches the 1D bars once; nothing else does until 04:00. Without a night to draw (the
    /// switch or the toggle off) this never asks.
    private func refreshChartBeforeNight() {
        guard Self.feedWantsOvernightBars(range: selectedChartRange,
                                          drawsOvernight: chartSettings.drawsOvernight),
              delisting == nil,
              chartSettings.selectedInterval.isIntraday,
              let night = overnightBars?.tradeDate,
              let newest = (tickerData?.chartPricePoints ?? coreData?.chartPricePoints)?.last?.date,
              night > String(newest.prefix(10)),
              let sessionEnd = MarketHoursUtil.afterHoursEnd(beforeNightFor: night),
              (chartFetchedAt ?? .distantPast) < sessionEnd else { return }
        Task { [weak self] in
            guard let self else { return }
            await self.fetchChartData(self.tickerSymbol, range: self.selectedChartRange)
        }
    }

    /// The stamp of the bars on screen (the last chart write). nil before the first one.
    private var lastChartStamp: ChartBarsStamp?
    /// Whether that write carried any bars (see `recordChartWrite`).
    private var lastChartWriteHadBars = false
    /// The stamp whose bars the bars-only FIRST PAINT drew (core had none for a 3M+ open),
    /// until the full overview lands. Those bars come from `/stocks/{t}/chart`, which keeps
    /// today's unfinished daily bar, while the overview's 3M/6M/1Y chart stops at the last
    /// settled close: replacing them dropped the newest candle a few seconds after it drew.
    /// A range tap draws from the same route, so the first-paint bars are the consistent ones.
    private var firstPaintChartStamp: ChartBarsStamp?
    /// The `/chart` read in flight (its stamp and generation), until it settles. The overview
    /// lets one for its own stamp land instead of superseding it and asking again: that
    /// answer already carries today's candle (fix-pass review round 3, FP-STOCK-FLOW-3).
    private var inFlightChartFetch: (stamp: ChartBarsStamp, gen: Int)?
    private let log = Logger(subsystem: "com.caydex.ios", category: "TickerDetailViewModel")

    // MARK: - On-device snapshot (instant re-open)

    /// The overview painted from the on-device ticker snapshot while the live overview
    /// loads: the fundamentals cards as kept, every quote-derived key statistic and every
    /// performance period withheld ("—", `TickerDetailSnapshot.blankingQuoteFields`). NEVER
    /// written into `tickerData`: the header price, the chart, the quote poll and Cay AI read
    /// that, and an old quote must never be shown as live.
    @Published private(set) var snapshotOverview: TickerDetailData?
    /// The parts on screen from the snapshot, each with its stamp (what "Updated …" says). A
    /// part leaves when its live answer lands; a failed live answer keeps it.
    @Published private(set) var snapshotPaintedParts: [TickerDetailSnapshotPart: Date] = [:]
    private let snapshotStore: TickerDetailSnapshotStore
    /// The snapshot is read once per screen, on its first load.
    private var hasStartedSnapshotPaint = false
    /// Parts whose LIVE answer has landed: a snapshot read that finishes later never paints
    /// over them.
    private var liveLandedParts: Set<TickerDetailSnapshotPart> = []
    /// Parts whose latest LIVE fetch settled as a failure (or an outage-degraded answer) and
    /// has not landed since. With a snapshot copy on screen the tab's notice says the refresh
    /// failed and offers a retry, instead of "Refreshing." forever. Kept apart from the paint,
    /// so it holds whichever of the snapshot read and the failed fetch lands first.
    @Published private(set) var liveFailedParts: Set<TickerDetailSnapshotPart> = []

    // MARK: - Initialization

    /// `initialTab` / `initialHoldersSection` seed the screen for a NOTIFICATION DEEP
    /// LINK — "Insider activity in ACHR" opens ACHR on Holders → Insiders instead of
    /// making the user find it. Both default to the ordinary entry point, so the six
    /// existing call sites are unchanged.
    ///
    /// Seeding here rather than in `.onAppear` matters: the tab bar reads `selectedTab`
    /// on first render, so a later assignment shows Overview for a frame and then jumps.
    init(
        tickerSymbol: String,
        stockRepository: StockRepository? = nil,
        initialTab: TickerDetailTab = .overview,
        initialHoldersSection: RecentActivitiesTab? = nil,
        snapshotStore: TickerDetailSnapshotStore? = nil
    ) {
        self.tickerSymbol = tickerSymbol
        let repository = stockRepository ?? StockRepository.shared
        self.stockRepository = repository
        self.snapshotStore = snapshotStore ?? TickerDetailSnapshotStore.shared
        // Same repository as every other fetch here, so an injected one serves the older
        // pages too.
        self.chartHistory = ChartHistoryLoader(asset: .stocks, repository: repository)
        self.extendedHoursFeed = ExtendedHoursFeed(asset: .stocks, symbol: tickerSymbol)
        self.selectedTab = initialTab
        self.initialHoldersSection = initialHoldersSection

        // Open on the user's last range and that range's interval, resolved for a STOCK
        // (a 2Y picked on crypto opens 1Y here — the stock routes 400 "2Y"). Done BEFORE
        // the sinks below: they are `.dropFirst()`-ed, so this fires nothing and `.task`'s
        // first core + overview requests already carry the restored pair. Read-only — a
        // fallback is never stored over the preference.
        let restored = ChartSelectionMemory.restoredSelection(in: chartAssetContext, screenDefault: selectedChartRange)
        selectedChartRange = restored.range
        chartSettings.selectedInterval = restored.interval

        // Observe chart range changes: auto-set default interval and fetch new chart data
        $selectedChartRange
            .dropFirst() // Skip initial value
            .removeDuplicates()
            .sink { [weak self] range in
                guard let self = self else { return }
                self.log.debug("chart range changed to \(range.rawValue, privacy: .public)")
                // Assigning the interval fires the interval observer SYNCHRONOUSLY;
                // suppress its re-fetch so a range change drives exactly one chart
                // request (not two when the range crosses an interval boundary).
                self.suppressIntervalReload = true
                self.chartSettings.selectedInterval = ChartSelectionMemory.rememberedInterval(for: range, in: self.chartAssetContext)
                self.suppressIntervalReload = false
                self.extendedHoursFeed.setWantsOvernightBars(Self.feedWantsOvernightBars(
                    range: range, drawsOvernight: self.chartSettings.drawsOvernight))
                self.extendedHoursFeed.setInterval(ExtendedHoursFeed.tailInterval(
                    range: range, interval: self.chartSettings.selectedInterval))

                // Restart or stop chart refresh timer based on new range
                // Gated on the interval ALONE. This used to also require
                // `livePriceManager.isConnected`; with the FMP stream gone that
                // conjunct would be permanently false and the intraday chart would
                // never refresh again.
                if range.defaultInterval.isIntraday {
                    self.startChartRefreshTimer()
                } else {
                    self.stopChartRefreshTimer()
                }

                Task { [weak self] in
                    guard let self = self else { return }
                    await self.fetchChartData(self.tickerSymbol, range: range)
                }
            }
            .store(in: &cancellables)

        // Observe interval changes and re-fetch chart data (manual interval picker)
        chartSettings.$selectedInterval
            .dropFirst()
            .removeDuplicates()
            .sink { [weak self] interval in
                guard let self = self else { return }
                // Skip the re-fetch the range observer already owns (see suppress flag).
                guard !self.suppressIntervalReload else { return }
                // `interval` is the NEW value (the sink fires before the property is set).
                self.extendedHoursFeed.setInterval(ExtendedHoursFeed.tailInterval(
                    range: self.selectedChartRange, interval: interval))
                Task { [weak self] in
                    guard let self = self else { return }
                    await self.fetchChartData(self.tickerSymbol, range: self.selectedChartRange)
                }
            }
            .store(in: &cancellables)

        // Observe extended hours toggle and re-fetch chart data
        chartSettings.$showExtendedHours
            .dropFirst()
            .removeDuplicates()
            .sink { [weak self] showExtended in
                guard let self = self else { return }
                // `showExtended` is the NEW value (the sink fires before the property is set).
                self.extendedHoursFeed.setWantsOvernightBars(Self.feedWantsOvernightBars(
                    range: self.selectedChartRange,
                    drawsOvernight: showExtended && self.chartSettings.showOvernight))
                // The flag only reaches the request on an intraday interval
                // (`showExtendedHours && selectedInterval.isIntraday`), so on a daily chart a
                // refetch would be byte-identical. The visible screen cannot get here on daily
                // (the toggle is hidden), but a stacked screen now does — `ChartSettings`
                // syncs a change made on the screen above. Moving to 1D/1W later refetches
                // through the range sink with the current flag.
                guard self.chartSettings.selectedInterval.isIntraday else { return }
                Task { [weak self] in
                    guard let self = self else { return }
                    await self.fetchChartData(self.tickerSymbol, range: self.selectedChartRange)
                }
            }
            .store(in: &cancellables)

        // "Earnings Dates" turned on: fetch the dates the load skipped while it was off (the
        // sink fires before the property is set, so `show` is the NEW value).
        chartSettings.$showEarningsDates
            .dropFirst()
            .removeDuplicates()
            .sink { [weak self] show in
                guard let self, show, self.chartEventDates == nil, self.delisting == nil else { return }
                Task { [weak self] in
                    guard let self else { return }
                    await self.fetchChartEvents(self.tickerSymbol)
                }
            }
            .store(in: &cancellables)

        // The 24-hour chart needs no new chart request: the night's bars come from the feed and
        // are drawn around the bars in hand.
        chartSettings.$showOvernight
            .dropFirst()
            .removeDuplicates()
            .sink { [weak self] showOvernight in
                guard let self = self else { return }
                self.extendedHoursFeed.setWantsOvernightBars(Self.feedWantsOvernightBars(
                    range: self.selectedChartRange,
                    drawsOvernight: showOvernight && self.chartSettings.showExtendedHours))
            }
            .store(in: &cancellables)

        // The screen reads `chartHistory.state` through this view model, so the loader's
        // changes must re-render it.
        chartHistory.objectWillChange
            .sink { [weak self] _ in self?.objectWillChange.send() }
            .store(in: &cancellables)

        extendedHoursFeed.onChange = { [weak self] snapshot in
            self?.extendedHours = snapshot
        }
        extendedHoursFeed.onOvernightChange = { [weak self] isOffered, bars in
            self?.offersOvernight = isOffered
            self?.overnightBars = bars
            self?.refreshChartBeforeNight()
        }
        extendedHoursFeed.setWantsOvernightBars(Self.feedWantsOvernightBars(
            range: selectedChartRange, drawsOvernight: chartSettings.drawsOvernight))
    }

    /// Whether the feed reads the night's bars: the 24-hour chart is on, on the 1D range. Every
    /// 1D interval draws them, 1 min included: since 2026-12-22 the backend reads a 1-minute
    /// chart's night at 1 minute and says so (`bar_interval`).
    static func feedWantsOvernightBars(range: ChartTimeRange, drawsOvernight: Bool) -> Bool {
        range == .oneDay && drawsOvernight
    }

    /// The tail's interval for the chart on screen (5 minutes off 1D).
    private var extendedHoursInterval: String {
        ExtendedHoursFeed.tailInterval(range: selectedChartRange, interval: chartSettings.selectedInterval)
    }

    // MARK: - Public Methods

    func loadTickerData() {
        // One-shot: raised by `refresh()` (pull-to-refresh) for the call it makes right after,
        // so only that call re-fetches the overview when it joins a load in flight. The
        // screen's `.task` on every re-appear and the failure card's Retry never raise it.
        let wantsOverview = refreshWantsOverview
        refreshWantsOverview = false
        // In parallel with the first core read, so the after-hours line paints with the
        // header rather than a round trip after it. A delisted listing stops it in
        // `startLivePriceUpdates`; the move itself is never shown for one.
        if delisting == nil {
            extendedHoursFeed.resume(interval: extendedHoursInterval)
        }
        // Coalesce concurrent loads. Without this, repeated pull-to-refresh (or
        // a refresh landing on top of the initial .task) ran N overlapping
        // loads that all wrote the same @Published properties with no ordering
        // guarantee — the six Financials sections could end up sourced from
        // DIFFERENT loads. Mirrors the guards on fetchChartData / loadMoreNews.
        //
        // Keyed on `loadTask` ALONE, not `isLoading`: `isLoading` belongs to the
        // overview phase, while `loadTask` spans every tab fetch (holders' cold build,
        // technical's 45 s), and is cleared (via defer) only when the slowest one settles.
        if let existing = loadTask, !existing.isCancelled {
            // The overview FAILED while the tabs are still loading: the header's Retry (and
            // pull-to-refresh) re-runs the overview ALONE. Joining would make the tap do
            // nothing until holders / technical finished — up to a minute.
            if errorMessage != nil, overviewTask == nil {
                print("🔁 TickerDetailVM: overview failed while the tabs still load — retrying the overview only")
                _ = startOverviewPhase(tickerSymbol)
            } else if wantsOverview, overviewTask == nil {
                // Pull-to-refresh after the overview landed, while the slow tabs still run:
                // `refresh()` has already dropped the cached overview, and joining alone would
                // re-request nothing for the header, Key Statistics or the chart. Same safe
                // path as the retry above: the overview writes only through `applyOverview`.
                log.info("pull-to-refresh joins the load in flight for \(self.tickerSymbol, privacy: .public) — re-fetching the overview alone")
                _ = startOverviewPhase(tickerSymbol)
            } else {
                print("⏳ TickerDetailVM: load already in flight — joining it")
            }
            return
        }

        // A new Financials run: anything still in flight from an earlier load or a
        // `retryFinancials()` is now stale and writes nothing.
        financialsGeneration &+= 1
        // A repeat load (the screen re-appears after a pushed screen pops, pull-to-refresh)
        // keeps a section settled that the last COMPLETE run answered with nothing to draw
        // (an unscored Health Check, no Signal of Confidence quarter): such an answer is never
        // cached, so it goes back to the network, and resetting it drew a skeleton slot for one
        // round trip that then vanished and jumped the cards below. A section that failed, or
        // that has a card, is reset as before (its card stays on screen either way).
        let answeredEmpty = financialsSectionsAnsweredEmpty()
        isFinancialsLoaded = false
        settledFinancialsSections = answeredEmpty
        financialsError = nil
        financialsFailedSections = []
        // 2026-12-21 (FIN-STATE-4): as `retryFinancials`, the snapshot notice says "Refreshing."
        // while this run fetches the six, not the last run's "Couldn't refresh" over a Try Again
        // that does nothing until it settles. The settle records this run's failures again.
        liveFailedParts.subtract(TickerDetailSnapshotPart.financialSections)
        isHoldersLoaded = false
        holdersError = nil
        // BOTH technical flags, together. Clearing only the message would leave every
        // branch of the Analysis tab false (no data, loaded, no message) and the card
        // would vanish; leaving both would keep a stale "Try Again" live for the whole
        // reload, and a tap on it races the reload that is already fetching the same
        // thing. Same pairing as CryptoDetailViewModel.refresh().
        isTechnicalLoaded = false
        technicalUnavailableMessage = nil
        // Analyst / sentiment / news: back to "pending" only when there is nothing on
        // screen, so a pull-to-refresh does not flash their skeletons over real data.
        // Every tab fetch below settles its own flags, on success AND on failure.
        if analystRatingsData == nil { isAnalystLoaded = false }
        if sentimentAnalysisData == nil { isSentimentLoaded = false }
        newsError = nil
        if newsArticles.isEmpty { isNewsLoading = true }
        reportPrewarmAwaitsOverview = false

        // The on-device snapshot paints first (disk only, off main), never in front of a
        // live answer: every fetch below still starts now and replaces it as it lands.
        startSnapshotPaint(tickerSymbol)

        // The overview is its own phase, never in front of the tabs (it is the slow call:
        // 5 s typical, 15 s cold). A retry already in flight is reused, not doubled.
        let overview = overviewTask ?? startOverviewPhase(tickerSymbol)

        // Every tab fetch starts NOW, at t0, beside the overview — none of them reads
        // `tickerData`. Each settles its own flags; a run overtaken by a newer one writes
        // nothing and the newer run settles them instead.
        loadTask = Task { [weak self] in
            guard let self = self else { return }
            defer { self.loadTask = nil }

            let ticker = self.tickerSymbol
            print("📊 TickerDetailVM: Loading data for \(ticker) from API (tabs at t0)...")

            await withTaskGroup(of: Void.self) { group in
                group.addTask {
                    // The six Financials fetches settle the tab ON THEIR OWN (see the method).
                    async let financials: Void = self.fetchFinancialSections(ticker)
                    async let holders: Void = self.fetchHolders(ticker)
                    _ = await overview.value
                    _ = await (financials, holders)
                    // After the screen's own calls: the warm's ~38-call FMP fan-out no
                    // longer competes with them.
                    await self.prewarmReportCollectionIfEligible(ticker, overviewLoaded: self.isOverviewLoaded)
                }
                group.addTask { await self.fetchStockNews(ticker) }
                group.addTask { await self.fetchAnalystAnalysis(ticker) }
                // The E markers are drawn only while "Earnings Dates" is on (off by default):
                // with it off the read was a request per open for nothing. Turning it on
                // fetches through the `showEarningsDates` sink.
                if self.chartSettings.showEarningsDates {
                    group.addTask { await self.fetchChartEvents(ticker) }
                }
                group.addTask { await self.checkWatchlistStatus() }
            }

            // If the feed is empty/failed, stay empty (TickerNewsContent shows its
            // honest "No News Available" state, or its failure card). NEVER seed
            // sampleDataForTicker — those are hardcoded APPLE headlines attributed to THIS
            // ticker, and they leak into the Cay AI news context.
        }
    }

    /// Starts the overview phase (fast core + full overview, with its fallback) and returns
    /// its handle. `true` when `tickerData` was built. A failure surfaces `errorMessage` for
    /// the header and settles NO tab flag: every tab settles itself.
    private func startOverviewPhase(_ ticker: String) -> Task<Bool, Never> {
        isLoading = true
        errorMessage = nil
        isOverviewLoaded = false
        let task = Task { [weak self] () -> Bool in
            guard let self = self else { return false }
            defer { self.overviewTask = nil }
            let loaded = await self.runOverviewPhase(ticker)
            self.isOverviewLoaded = loaded
            // A RETRY that succeeded after the load's tab group already skipped the warm
            // (the first overview had failed): fire it now.
            if loaded, self.reportPrewarmAwaitsOverview {
                self.reportPrewarmAwaitsOverview = false
                await self.prewarmReportCollectionIfEligible(ticker, overviewLoaded: true)
            }
            return loaded
        }
        overviewTask = task
        return task
    }

    /// The overview phase's body. Returns true when `tickerData` was built (the overview, or
    /// the fallback from the detail + quote calls).
    private func runOverviewPhase(_ ticker: String) async -> Bool {
        // Fast core (parallel with the overview): paint price + chart the instant it
        // lands — reuses only the quote + intraday chart + profile, so it returns
        // in ~0.5s instead of waiting for the full overview's slow historical
        // aggregation. Guarded so a late core never overwrites the full model.
        Task { [weak self] in
            guard let self else { return }
            // What core's bars are FOR, captured before the await (see `recordChartWrite`).
            let coreRange = self.selectedChartRange
            let coreInterval = self.chartSettings.selectedInterval
            let ext = self.chartSettings.showExtendedHours && self.chartSettings.selectedInterval.isIntraday
            let coreRequestedAt = Date()
            let core: StockOverviewCoreResponseDTO
            do {
                core = try await self.stockRepository.getStockOverviewCore(
                    ticker: ticker, range: coreRange.rawValue,
                    interval: coreInterval.rawValue,
                    extendedHours: ext
                )
            } catch {
                // Advisory: the full overview still owns the chart and the error state. But a
                // failure is LOGGED — a decode failure here (contract drift) cost every stock
                // screen its instant first paint with nothing in the logs to say why.
                guard !Task.isCancelled, !AppError.from(error).isCancellation else { return }
                self.log.error("overview core failed for \(ticker, privacy: .public) (range \(coreRange.rawValue, privacy: .public), interval \(coreInterval.rawValue, privacy: .public)): \(String(describing: error), privacy: .public)")
                return
            }
            if self.tickerData == nil {
                let coreData = core.toCoreData()
                self.coreData = coreData
                let coreStamp = ChartBarsStamp(range: coreRange, interval: coreInterval, extendedHours: ext)
                self.recordChartWrite(coreData.chartPricePoints, stamp: coreStamp)
                self.noteChartFetched(at: coreRequestedAt)
                // Core carries bars for 1D/1W only (the server's `fast_only`). A screen
                // that opens on a remembered 3M+ sat on the placeholder until the full
                // overview landed (2-11 s cold); the bars-only route answers in
                // ~0.1-0.7 s. Only while the pills still ask for core's stamp: a tap
                // during the core fetch already fetched its own bars.
                if coreData.chartPricePoints.isEmpty, self.selectedChartStamp == coreStamp {
                    // Advisory: the overview is still in flight and owns the chart's
                    // error state; a failed ask here must not put "Couldn't load this
                    // range" over the shimmer while the real answer is coming.
                    await self.fetchChartData(ticker, range: coreRange, reportFailure: false)
                    if self.tickerData == nil, self.lastChartStamp == coreStamp, self.lastChartWriteHadBars {
                        self.firstPaintChartStamp = coreStamp
                    }
                }
            }
        }

        // Get price/chart data — show the header as soon as this arrives
        do {
            let useExtendedHours = self.chartSettings.showExtendedHours && self.chartSettings.selectedInterval.isIntraday
            // Range + interval the overview is fetched for, captured now (before
            // the await) so we can detect a selection change during the slow load.
            let requestedRange = self.selectedChartRange
            let requestedInterval = self.chartSettings.selectedInterval
            let requestedExtended = useExtendedHours
            let requestedStamp = ChartBarsStamp(range: requestedRange, interval: requestedInterval, extendedHours: requestedExtended)
            // Captured BEFORE the request: an account change in flight voids the save.
            let snapshotEpoch = self.snapshotStore.epoch
            let plan = AppActions.shared.currentEntitlementStamp
            let overviewRequestedAt = Date()
            let fetch: RepositoryFetch<StockOverviewResponseDTO>
            do {
                fetch = try await self.stockRepository.fetchStockOverview(
                    ticker: ticker, range: requestedRange.rawValue,
                    interval: requestedInterval.rawValue,
                    extendedHours: useExtendedHours
                )
            } catch {
                // A live "no such symbol": the snapshot of it goes too — the file, and EVERY
                // part painted from it (not only the overview), and a read still in flight
                // paints nothing.
                if case .notFound = AppError.from(error) {
                    self.snapshotStore.forget(ticker: ticker, epoch: snapshotEpoch)
                    self.closeSnapshotForMissingSymbol()
                }
                throw error
            }
            let response = fetch.value
            await self.applyOverview(response, ticker: ticker, requested: requestedStamp,
                                     fetchedAt: fetch.capturedAt)
            self.noteLiveOverviewApplied(requestedAt: overviewRequestedAt, fetchedAt: fetch.capturedAt)
            self.keepSnapshot(.overview(response), fetch, plan: plan, epoch: snapshotEpoch, ticker: ticker)
            self.log.debug("overview loaded for \(ticker, privacy: .public)")
        } catch {
            // The fallback below owns the chart from here; a later refresh must not keep
            // bars because of this load's first paint.
            self.firstPaintChartStamp = nil
            if self.tickerData != nil, self.tickerDataIsLiveOverview {
                // A pull-to-refresh or a re-appear failed while a COMPLETE live overview is on
                // screen: keep it. The fallback is a partial model (no performance, snapshots,
                // peers or benchmark; Open / Day High / Day Low "--"), so replacing a good
                // screen with it lost half the tab with nothing saying the refresh failed. The
                // quote poll below keeps the header moving.
                self.log.warning("overview refresh failed for \(ticker, privacy: .public) — keeping the live overview on screen: \(String(describing: error), privacy: .public)")
            } else {
                self.log.error("overview failed for \(ticker, privacy: .public), falling back to separate calls: \(String(describing: error), privacy: .public)")
                // Only THIS attempt's answers may build the model: a quote or profile left by
                // an earlier fallback (whose fetches below may fail now) would put an old price
                // back on the header under a clock-derived "Market Open" badge.
                self.stockQuote = nil
                self.stockDetail = nil
                let fallbackRequestedAt = Date()
                // Fallback: use existing separate API calls + sample data for missing sections
                await withTaskGroup(of: Void.self) { group in
                    group.addTask { await self.fetchStockDetail(ticker) }
                    group.addTask { await self.fetchStockQuote(ticker) }
                }
                // No finite, positive price from either source (both failed, or FMP prices a
                // halted / delisted listing at 0): there is no header to draw — building one
                // anyway painted "$0.00 ▲ +0.00 (+0.00%)" in green as this company's quote.
                // Surface the failure instead (the header's failure card + Retry). The tabs
                // are NOT settled here: each tab fetch is running on its own and settles its
                // own flags (marking them failed here showed Holders / Technical as failed
                // while their fetches were still running, or had already succeeded).
                if Self.fallbackHeaderSource(quote: self.stockQuote, detail: self.stockDetail) == nil {
                    self.errorMessage = AppError.from(error).message
                    self.log.error("fallback yielded no usable price for \(ticker, privacy: .public) (quote price \(String(describing: self.stockQuote?.price), privacy: .public), profile price \(String(describing: self.stockDetail?.price), privacy: .public)) — surfacing the load error")
                    self.isLoading = false
                    return false
                }
                // Carries the bars already on screen (core's, already stamped and absorbed),
                // so this is not a new chart write; the fetch below is.
                self.tickerData = self.buildTickerDetailData()
                self.tickerDataIsLiveOverview = false
                // Both reads may be cache hits: the quote's 120 s client entry on top of the
                // server's own cache.
                let fallbackAsOf = fallbackRequestedAt.addingTimeInterval(-Self.headerReadSlackCachedSeconds)
                self.headerPriceAsOf = fallbackAsOf
                self.keyStatisticsAsOf = fallbackAsOf
                // Live (if partial) figures now own the tab: the snapshot overview leaves.
                self.dropSnapshotPaint(.overview)
                self.log.debug("built fallback detail for \(ticker, privacy: .public): stockDetail=\(self.stockDetail != nil), stockQuote=\(self.stockQuote != nil)")
                // Fetch real chart data for the fallback path
                await self.fetchChartData(ticker, range: self.selectedChartRange)
            }
        }

        // Show UI immediately — price/chart/overview are ready
        self.isLoading = false

        // Arm the live price poll + chart refresh. UNCONDITIONAL: the loops gate every
        // tick on the wall clock (`MarketHoursUtil.isMarketActive()`), whereas
        // `tickerData.marketStatus` is the value the fetch captured — gating on it
        // latched a screen opened while closed shut for the whole next session.
        self.startLivePriceUpdates()
        return true
    }

    /// Fire-and-forget: warm the report's persona-neutral collection cache for this ticker,
    /// so a later Generate Analysis skips the FMP fan-out. Best-effort — never blocks or
    /// affects the detail view (detached from `loadTask`, so the 202 does not hold the
    /// pull-to-refresh spinner).
    ///
    /// Skipped unless the overview loaded (a bogus symbol would warm nothing), for a delisted
    /// listing, and when signed out — checked HERE, at fire time, so a sign-out mid-load is
    /// covered. A load whose overview failed parks the warm (`reportPrewarmAwaitsOverview`)
    /// and a successful overview retry fires it.
    private func prewarmReportCollectionIfEligible(_ ticker: String, overviewLoaded: Bool) async {
        guard overviewLoaded else {
            reportPrewarmAwaitsOverview = true
            return
        }
        guard delisting == nil, !Task.isCancelled, AppActions.shared.isSignedIn else { return }
        let repository = stockRepository
        Task {
            try? await repository.prewarmReportCollection(ticker: ticker)
        }
    }

    /// Writes a fetched overview to the screen. The ONE apply path: `runOverviewPhase()`
    /// and `refreshOverviewAfterEntitlementChange()` both call it, so the
    /// two can never map, merge or stamp an overview differently.
    ///
    /// - Parameters:
    ///   - requestedStamp: the (range, interval, extended hours) the overview was fetched
    ///     FOR, captured before the await.
    ///   - keepBarsOnScreen: keep the chart bars already drawn whatever the overview carries.
    ///     The entitlement refresh passes true: only the snapshots are tier-shaped, and the
    ///     overview's 3M+ chart stops at the last settled close, so swapping the bars on
    ///     screen for it would drop today's candle the moment a purchase lands.
    private func applyOverview(_ response: StockOverviewResponseDTO, ticker: String,
                               requested requestedStamp: ChartBarsStamp,
                               fetchedAt: Date = Date(),
                               keepBarsOnScreen: Bool = false) async {
        // If the user changed the range, the interval, OR the extended-hours
        // toggle while the (slow) overview was loading — now possible because
        // the fast-core chart is interactive — the overview's chart is for the
        // OLD selection. Re-fetch so the chart matches the current selection
        // instead of silently reverting (the tickerData write below is not
        // gen-guarded).
        let currentExtended = self.chartSettings.showExtendedHours && self.chartSettings.selectedInterval.isIntraday
        let selectionChanged = self.selectedChartRange != requestedStamp.range
            || self.chartSettings.selectedInterval != requestedStamp.interval
            || currentExtended != requestedStamp.extendedHours
        let shownBars = self.tickerData?.chartPricePoints ?? self.coreData?.chartPricePoints ?? []
        var display = response.toDisplayModel()
        // Keep the bars already on screen (their stamps already describe them, so this
        // is not a chart write) when
        //  - the caller asked to (`keepBarsOnScreen`) and there are bars to keep;
        //  - the selection changed during the load: the overview's chart is for the
        //    OLD selection, and stepping back to it would flash an old range (or a
        //    third one) under the veil; the catch-up below fetches the current one;
        //  - the overview came back with NO bars for the stamp already on screen (a
        //    pull-to-refresh blip): no reason to blank a good chart.
        //  - the bars-only first paint already drew THIS stamp (see `firstPaintChartStamp`):
        //    the same route a range tap uses, with today's unfinished bar the
        //    overview's daily slice leaves out.
        //  - the bars on screen are a daily-or-coarser slice for THIS stamp that runs past the
        //    overview's: they came from `/chart`, which keeps today's unfinished candle, and
        //    the overview's 3M/6M/1Y slice stops at the last settled close. Pull-to-refresh,
        //    a pop back to the screen and a re-open within the cache TTL all replaced them
        //    and the candle vanished until another range tap (FLOW-2 / stock-chart-1).
        //  - the overview's answer is OLDER than the bars on screen (a repository cache hit
        //    is as old as its answer): a two-minute-old chart must not cover newer bars.
        let drewFirstPaint = self.firstPaintChartStamp == requestedStamp
            && self.lastChartStamp == requestedStamp && !shownBars.isEmpty
        self.firstPaintChartStamp = nil
        let sameStampShown: Bool = self.lastChartStamp == requestedStamp && !shownBars.isEmpty
        let shownNewestDay: String = String((shownBars.last?.date ?? "").prefix(10))
        let overviewNewestDay: String = String((display.chartPricePoints.last?.date ?? "").prefix(10))
        let shownRunsPastOverview: Bool = sameStampShown && !requestedStamp.interval.isIntraday
            && shownNewestDay > overviewNewestDay
        let overviewIsOlder: Bool = sameStampShown && fetchedAt < (self.chartFetchedAt ?? .distantPast)
        let keepShownBars = self.lastChartStamp != nil
            && ((keepBarsOnScreen && !shownBars.isEmpty)
                || selectionChanged
                || drewFirstPaint
                || shownRunsPastOverview
                || overviewIsOlder
                || (display.chartPricePoints.isEmpty && sameStampShown))
        // The overview's DAILY slice stops at the last settled close, so from the open until
        // the close cycle turns it has no candle for today. When its bars are WRITTEN here
        // (nothing kept) — a new screen opened on a cached overview, or a warm overview that
        // beat the bars-only first paint — the chart ended yesterday under a live header until
        // the next range tap (fix-pass review of FLOW-2, 2026-12-21). Daily on 3M/6M/1Y only:
        // the weekly, monthly and ALL `/chart` answers come from the same settled history as
        // the overview's, and a delisted listing has no today (review round 3).
        let overviewMissesToday: Bool = !keepShownBars && requestedStamp.interval == .daily
            && requestedStamp.range != .all && display.delisting == nil
            && Self.barsMissTodaysSession(newestDay: overviewNewestDay)
        // A `/chart` read for this very stamp is already in flight (the first paint, or an
        // earlier re-read): it brings today's candle, so let it land rather than supersede it
        // and send the same request again.
        let inFlightCoversToday: Bool = overviewMissesToday
            && self.inFlightChartFetch.map { $0.stamp == requestedStamp && $0.gen == self.chartRequestGen } == true
        // The header the same way: the quote poll wrote a newer price than a cached answer
        // carries, so a re-open within the TTL does not step the price back for up to 15 s.
        if let shown = self.tickerData, let asOf = self.headerPriceAsOf, fetchedAt < asOf,
           shown.delisting == nil, display.delisting == nil {
            display.currentPrice = shown.currentPrice
            display.priceChange = shown.priceChange
            display.priceChangePercent = shown.priceChangePercent
            display.changeKnown = shown.changeKnown
            display.marketStatus = shown.marketStatus
        }
        if keepShownBars {
            display.chartPricePoints = shownBars
            self.tickerData = display
        } else if (response.incompleteSections ?? []).contains("chart") && display.chartPricePoints.isEmpty {
            // The server could not read this range's bars (`incomplete_sections` holds "chart":
            // an FMP 429 / 5xx on the chart read, every other section filled). That empty write
            // is a FAILED load, not "No chart data": the placeholder says "Couldn't load this
            // range", and one `/chart` re-read (the route a range tap uses) tries again off the
            // load's path; a failure keeps the note, bars replace it (OV-COMPAT-1, 2026-12-22).
            // No `noteChartFetched`: nothing was fetched. A changed selection already gets its
            // catch-up fetch below, and re-reading the OLD range would land over it.
            self.tickerData = display
            self.recordChartWrite([], stamp: requestedStamp, failed: true)
            if !selectionChanged {
                let range: ChartTimeRange = requestedStamp.range
                Task { [weak self] in
                    await self?.fetchChartData(ticker, range: range)
                }
            }
        } else {
            self.tickerData = display
            self.recordChartWrite(display.chartPricePoints, stamp: requestedStamp)
            // When the overview's ANSWER was read (a cache hit is older than this call): the
            // "session complete" mark must not credit cached bars with a later close.
            self.noteChartFetched(at: fetchedAt)
            // The overview's bars won the race for this stamp: a first-paint
            // `/chart` answer still in flight must not land over them afterwards — unless
            // it is the one that brings today's candle (above).
            if !display.chartPricePoints.isEmpty && !inFlightCoversToday { self.chartRequestGen += 1 }
        }
        // The live overview owns the tab: the snapshot overview leaves.
        self.markLiveLanded(.overview)
        let keptBarsAreOlder: Bool = shownRunsPastOverview
            && fetchedAt >= (self.chartFetchedAt ?? .distantPast)
        if selectionChanged {
            await self.fetchChartData(ticker, range: self.selectedChartRange)
        } else if !keepBarsOnScreen && !drewFirstPaint
                    && (keptBarsAreOlder || (overviewMissesToday && !inFlightCoversToday)) {
            // Re-read the bars from the route a range tap uses, which keeps today's candle:
            // the kept daily bars are older than this overview (a pull-to-refresh), or the
            // overview's own bars stop before today. Advisory (a failure keeps the bars on
            // screen) and off the load's path: the screen must not wait for it to un-veil.
            // `fetchChartData`'s generation drops it if the user picks another range first.
            let range: ChartTimeRange = requestedStamp.range
            Task { [weak self] in
                await self?.fetchChartData(ticker, range: range, reportFailure: false)
            }
        }
    }

    /// Whether today's (ET) regular session has opened and `newestDay` ("yyyy-MM-dd") is
    /// before today: daily bars ending there have no candle for today yet. False on a
    /// weekend, a holiday and before 09:30, where the last settled close IS the newest bar.
    nonisolated static func barsMissTodaysSession(newestDay: String, now: Date = Date()) -> Bool {
        let today: String = MarketHoursUtil.etDayKey(at: now)
        let session: String = MarketHoursUtil.etDayKey(at: MarketHoursUtil.numbersSessionDay(at: now))
        guard session == today, !newestDay.isEmpty else { return false }
        return newestDay < today
    }

    // MARK: - Live Price

    /// Starts the 15-second REST price refresh.
    ///
    /// Was `connectLivePrice()`, which opened an FMP WebSocket and treated this poll as a
    /// standby. The stream is gone — streaming is excluded from the FMP Order Form and the
    /// socket had been answering `401` and then going silent anyway — so REST polling is
    /// now the ONLY price source, not a fallback. It therefore runs unconditionally: every
    /// `isConnected` check below was removed rather than left to evaluate false, because a
    /// `false` there used to mean "the socket is down, poll now" and silently reading as
    /// "poll forever" by accident is not something the next reader should have to infer.
    func startLivePriceUpdates() {
        // A delisted listing has no live price: nothing to poll, no intraday bars to refresh,
        // and a poll's "live tick" would rewrite the badge to a clock-based "Market Open".
        // Gated HERE rather than at the callers (the load's arm, didBecomeActive and the
        // range sink stay unconditional), so every path that arms the poll is covered.
        guard delisting == nil else {
            stopLivePriceUpdates()
            log.info("\(self.tickerSymbol, privacy: .public) is delisted — no quote poll, no chart refresh")
            return
        }
        // Symmetric with `stopLivePriceUpdates()`, which stops BOTH: the 1D chart timer
        // used to be armed only from the initial load, so after a background/foreground
        // cycle the price kept polling while the intraday chart stayed frozen.
        startChartRefreshTimer()
        extendedHoursFeed.resume(interval: extendedHoursInterval)
        refreshChartBeforeNight()
        quotePollTask?.cancel()
        quotePollTask = Task { [weak self] in
            while !Task.isCancelled {
                guard let self = self else { break }
                guard MarketHoursUtil.isMarketActive() else {
                    // Key Statistics from an older session than the one the rows describe now
                    // (a pre-market load brought back on Saturday or after 20:00): the same
                    // once-per-session re-fetch `pollQuotePrice` starts inside the window.
                    self.refetchSessionKeyStatisticsIfNeeded()
                    // No session: the poll sleeps, so this is the only thing that moves the
                    // header past the bell (the final close, the closed badge). A no-op once
                    // the header holds that close.
                    await self.catchUpHeaderAfterBell()
                    try? await Task.sleep(nanoseconds: 60_000_000_000)
                    continue
                }
                await self.pollQuotePrice()
                try? await Task.sleep(nanoseconds: 15_000_000_000) // 15 seconds
            }
        }
    }

    func stopLivePriceUpdates() {
        stopChartRefreshTimer()
        stopQuotePoll()
        extendedHoursFeed.stop()
    }

    private func stopQuotePoll() {
        quotePollTask?.cancel()
        quotePollTask = nil
    }

    /// Fetches the latest quote via REST and updates tickerData.
    private func pollQuotePrice() async {
        // Before the fetch: a delisted listing has no live quote (`startLivePriceUpdates`
        // normally stops the loop first; this covers a tick already scheduled, and a label
        // that arrived through a path that does not stop the loop). Stop the loop too, so it
        // does not wake as a no-op for the rest of the visit. Safe: this runs on the main
        // actor from the loop's own task, with no await between the check and the stop, so
        // the task it cancels is the one calling it.
        guard delisting == nil else {
            stopQuotePoll()
            return
        }
        do {
            // Key Statistics from an older session than the one the rows describe now (a
            // pre-market load carries the LAST session's Open / Day High / Day Low / Volume) are
            // never patched below, and nothing else re-reads them while the screen stays up:
            // one overview re-fetch per session. Before the quote read, so a failed read does
            // not hold it back.
            refetchSessionKeyStatisticsIfNeeded()
            // maxAge 0 — this poll IS the freshness mechanism. Served from the default
            // 120s quote cache it advanced the header price at most once every two
            // minutes while presenting as a 15-second live feed.
            let readStartedAt = Date()
            let quote = try await stockRepository.getStockQuote(ticker: tickerSymbol, maxAge: 0)
            // The quote can report the delisting itself: a screen opened before the backend
            // confirmed it (the first view lost its short wait) picks the label up here.
            if let delisted = quote.delisting {
                applyDelistingFromPoll(delisted)
                return
            }
            // After the await: the overview may have landed delisted while this poll was in
            // flight. Nothing below — the price, the "Market Open" heal — may then run.
            guard let shown = self.tickerData, shown.delisting == nil, let price = quote.price else { return }
            // A non-finite or non-positive print is no price: never "$0.00" on the header.
            guard price.isFinite, price > 0 else {
                log.warning("REST poll for \(self.tickerSymbol, privacy: .public) carried no usable price (\(price)) — header kept")
                return
            }
            // The header now holds this read (the server's quote cache sits in front of it).
            self.headerPriceAsOf = readStartedAt.addingTimeInterval(-Self.headerReadSlackQuoteSeconds)
            var data = shown

            data.currentPrice = price
            if let change = quote.change {
                data.priceChange = change
                // A real change has arrived: the "—" placeholder must not outlive it.
                data.changeKnown = true
            }
            if let changePct = quote.changePercent {
                data.priceChangePercent = changePct
                data.changeKnown = true
            }
            // A live tick is proof the session is on: heal the badge the last fetch left
            // behind (see `MarketHoursUtil.liveSessionStatus`). Never the other way here —
            // "closed" is written by a fetch that carries the close stamp, or once no session
            // is on by the after-bell catch-up (`catchUpHeaderAfterBell`).
            if let live = MarketHoursUtil.liveSessionStatus() {
                data.marketStatus = live
            }

            // Update the last candle — the interval the bars ON SCREEN were fetched for, not
            // the pill (right after a 3M→1D tap the bars are still daily) — only when it is
            // the candle still trading (`livePatchedBars`).
            let barsInterval: ChartInterval = self.chartDataInterval ?? self.chartSettings.selectedInterval
            if let patched = Self.livePatchedBars(data.chartPricePoints, interval: barsInterval, price: price) {
                data.chartPricePoints = patched
            }

            // Day High / Day Low / Volume follow the tape while the session they were fetched
            // in is open: the header used to climb above a "Day High" frozen at load time.
            var keyStatisticsMoved = false
            if let patched = Self.patchingSessionKeyStatistics(
                data, quote: quote, price: price, statisticsAsOf: self.keyStatisticsAsOf, now: Date()
            ) {
                data = patched
                keyStatisticsMoved = true
            }

            // Every `tickerData` write re-renders the whole screen, chart included; a quiet
            // tape answers the same quote tick after tick. Write only what someone would see.
            guard keyStatisticsMoved || Self.pollChangesWhatIsShown(from: shown, to: data) else { return }
            self.tickerData = data
            log.debug("REST poll updated \(self.tickerSymbol, privacy: .public) price to \(price)")
        } catch {
            guard !Task.isCancelled else { return }
            log.error("REST poll failed for \(self.tickerSymbol, privacy: .public): \(String(describing: error), privacy: .public)")
        }
    }

    /// Starts the ONE overview re-fetch a session allows when the Key Statistics on screen are
    /// not from the session the rows describe now (`sessionKeyStatisticsRefetchDue`). A screen
    /// loaded before about 09:34 ET and left open kept the previous session's Open / Day High /
    /// Day Low / Volume under today's labels all session, beside a live "Market Open" header
    /// (final review 2026-12-22, ios-viewmodels-1); one brought back after the bell, or on a
    /// weekend, from a load before the session it now sits behind kept them too. Called by the
    /// 15 s poll (`pollQuotePrice`) and by the loop's 60 s tick outside the active window.
    ///
    /// The path a pull-to-refresh takes when it joins a load: this ticker's client cache is
    /// dropped (an entry stored before the open would replay the last session's figures), then
    /// the overview phase ALONE, which writes only through `applyOverview` and stamps the
    /// statistics through `noteLiveOverviewApplied`. Never `loadTickerData()`: the Financials
    /// fetchers and the news pager are left as they are. The session is spent BEFORE the fetch
    /// starts: a failure keeps the live overview on screen (`runOverviewPhase`), is logged, and
    /// waits for the next load. A phase already in flight (a re-appear, the header's Retry) is
    /// not doubled and spends nothing: it stamps its own statistics, judged on the next tick.
    private func refetchSessionKeyStatisticsIfNeeded(now: Date = Date()) {
        guard !Task.isCancelled, isScreenVisible, delisting == nil, tickerData != nil else { return }
        guard let session = Self.sessionKeyStatisticsRefetchDue(statisticsAsOf: keyStatisticsAsOf, now: now) else { return }
        guard keyStatisticsRefetchSession != session, overviewTask == nil else { return }
        keyStatisticsRefetchSession = session
        let stampedAt: String = keyStatisticsAsOf.map { String(describing: $0) } ?? "never"
        log.warning("[keystats-session-refetch] \(self.tickerSymbol, privacy: .public): Key Statistics stamped \(stampedAt, privacy: .public) are not from the session the rows describe now (\(String(describing: session), privacy: .public)) — re-fetching the overview once")
        stockRepository.invalidate(symbol: tickerSymbol)
        let phase: Task<Bool, Never> = startOverviewPhase(tickerSymbol)
        Task { [weak self] in
            let built: Bool = await phase.value
            guard let self else { return }
            if Self.sessionKeyStatisticsRefetchDue(statisticsAsOf: self.keyStatisticsAsOf, now: Date()) == session {
                self.log.warning("[keystats-session-refetch] \(self.tickerSymbol, privacy: .public): the re-fetch (built: \(built)) left Key Statistics that are not this session's — kept until the next load")
            }
            // The phase re-arms the poll when it lands (`runOverviewPhase`). A screen left while
            // it ran had stopped it (`onDisappear`): stop it again, never a poll behind a push.
            if !self.isScreenVisible {
                self.stopLivePriceUpdates()
            }
        }
    }

    /// The session the Key Statistics rows describe now (`MarketHoursUtil.numbersSessionDay`,
    /// the Swift copy of the backend's `ohl_target_session`: today from the 09:30 open, else the
    /// last completed session, until the next open) when the statistics on screen must be
    /// re-fetched for it, else nil. It is also the once-per-session key the caller keeps.
    ///  - Regular session open: only from `headerReadSlackCachedSeconds` after the open (an
    ///    overview read from then on is stamped inside it, `noteLiveOverviewApplied`), and when
    ///    the statistics are not stamped inside THIS open session — the session test
    ///    `patchingSessionKeyStatistics` makes, so a re-fetch always hands the poll figures it
    ///    patches: no stamp, a pre-market stamp (the backend fills those rows from the LAST
    ///    completed session), an after-hours or overnight one, or an earlier day's session.
    ///  - Otherwise (pre-market, after hours, overnight, a weekend, a holiday, a half-day
    ///    afternoon): when the session of the stamp (a lower bound on the read) is not the one
    ///    the rows describe now — a pre-market load brought back after the bell, an evening
    ///    load brought back after the next close (final review 2026-12-22, collateral of
    ///    ios-viewmodels-1). That session does not move before the next open, so a re-fetch's
    ///    own stamp always falls in it and the trigger goes quiet.
    static func sessionKeyStatisticsRefetchDue(statisticsAsOf: Date?, now: Date) -> Date? {
        let session: Date = MarketHoursUtil.numbersSessionDay(at: now)
        guard MarketHoursUtil.isRegularSessionOpen(at: now) else {
            guard let asOf = statisticsAsOf else { return session }
            guard MarketHoursUtil.numbersSessionDay(at: asOf) == session else { return session }
            return nil
        }
        let settled: Date = now.addingTimeInterval(-headerReadSlackCachedSeconds)
        guard MarketHoursUtil.isRegularSessionOpen(at: settled) else { return nil }
        let close: Date = MarketHoursUtil.lastRegularClose(before: now)
        guard MarketHoursUtil.lastRegularClose(before: settled) == close else { return nil }
        guard let asOf = statisticsAsOf else { return session }
        guard MarketHoursUtil.isRegularSessionOpen(at: asOf) else { return session }
        guard MarketHoursUtil.lastRegularClose(before: asOf) == close else { return session }
        return nil
    }

    /// `bars` with the live regular-session `price` written into the newest bar, or nil when
    /// that bar is not the one still trading. All of these must hold:
    ///  - the regular session is open now and today's bell has not rung (a 13:00 half-day
    ///    closes early; `isRegularSessionOpen` alone says "open" until 16:00);
    ///  - the newest bar is dated TODAY in New York. At 09:30 the 1D bars in hand still end
    ///    with the previous session's 15:55 bar until the first bar of the day is served, and
    ///    the poll used to paint the gap into that old candle (2026-12-21 deep check, FLOW-3);
    ///  - an intraday bar is a regular-hours bar: the quote is the regular price, never a
    ///    pre/after-hours print, so an Extended Hours bar is left alone;
    ///  - or a DAILY bar: today's candle (from `/chart`) follows the price while the session
    ///    trades instead of freezing at the fetch. Never a weekly or monthly bar.
    static func livePatchedBars(_ bars: [StockPricePoint], interval: ChartInterval, price: Double,
                                now: Date = Date()) -> [StockPricePoint]? {
        guard price.isFinite, price > 0, let newest = bars.last else { return nil }
        guard MarketHoursUtil.isRegularSessionOpen(at: now) else { return nil }
        let today: String = MarketHoursUtil.etDayKey(at: now)
        guard !MarketHoursUtil.sessionHadClosed(today, at: now) else { return nil }
        guard newest.date.hasPrefix(today) else { return nil }
        if interval.isIntraday {
            guard !newest.isExtendedHours else { return nil }
        } else {
            guard interval == .daily else { return nil }
        }
        let high: Double = max(newest.high ?? price, price)
        let low: Double = min(newest.low ?? price, price)
        var out: [StockPricePoint] = bars
        out[out.count - 1] = StockPricePoint(
            date: newest.date, close: price, open: newest.open,
            high: high, low: low, volume: newest.volume
        )
        return out
    }

    /// What the 15 s poll can change on screen: the header (price, change, change %, the
    /// change-known state, the market badge) and the patched last candle.
    /// One comparison per statement: a long `||` chain of `!=` over mixed types is the shape
    /// that makes the type checker slow.
    private static func pollChangesWhatIsShown(from old: TickerDetailData, to new: TickerDetailData) -> Bool {
        if old.currentPrice != new.currentPrice { return true }
        if old.priceChange != new.priceChange { return true }
        if old.priceChangePercent != new.priceChangePercent { return true }
        if old.changeKnown != new.changeKnown { return true }
        if old.marketStatus.displayText != new.marketStatus.displayText { return true }
        let oldLast: StockPricePoint? = old.chartPricePoints.last
        let newLast: StockPricePoint? = new.chartPricePoints.last
        return oldLast != newLast
    }

    /// A poll's quote said the listing is delisted while the shown model did not: put the
    /// label on the model the header shows (the full one, else the core) and stop polling.
    private func applyDelistingFromPoll(_ delisted: DelistedListing) {
        if var data = tickerData {
            data.delisting = delisted
            tickerData = data
        } else if var core = coreData {
            core.delisting = delisted
            coreData = core
        }
        log.info("\(self.tickerSymbol, privacy: .public): the quote poll reports a delisting — stopping the poll")
        stopLivePriceUpdates()
    }

    // MARK: - Chart Refresh Timer

    private func startChartRefreshTimer() {
        // A delisted listing has no intraday bars to refresh.
        guard delisting == nil else {
            stopChartRefreshTimer()
            return
        }
        chartRefreshTask?.cancel()
        chartRefreshTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 30_000_000_000) // 30 seconds
                guard !Task.isCancelled else { break }
                guard let self = self else { break }
                // The range sink can arm this before the overview lands; a delisting that
                // arrives later ends the loop here.
                guard self.delisting == nil else { break }

                // Only refresh if market is active and we're on an intraday interval
                guard self.chartSettings.selectedInterval.isIntraday,
                      MarketHoursUtil.isMarketActive() else { continue }

                await self.fetchChartData(self.tickerSymbol, range: self.selectedChartRange)
            }
        }
    }

    private func stopChartRefreshTimer() {
        chartRefreshTask?.cancel()
        chartRefreshTask = nil
    }

    // MARK: - API Fetching

    private func fetchStockDetail(_ ticker: String) async {
        do {
            let detail = try await stockRepository.getStock(ticker: ticker)
            self.stockDetail = detail
            print("✅ TickerDetailVM: Got stock detail for \(ticker) — price: \(detail.price ?? 0)")
        } catch {
            // Non-fatal on its own: the quote may still carry a price (`fallbackHeaderSource`).
            log.warning("fallback profile read failed for \(ticker, privacy: .public): \(String(describing: error), privacy: .public)")
        }
    }

    private func fetchStockQuote(_ ticker: String) async {
        do {
            let quote = try await stockRepository.getStockQuote(ticker: ticker)
            self.stockQuote = quote
            print("✅ TickerDetailVM: Got quote for \(ticker) — price: \(quote.price ?? 0)")
        } catch {
            // Non-fatal on its own: the profile may still carry a price (`fallbackHeaderSource`).
            log.warning("fallback quote read failed for \(ticker, privacy: .public): \(String(describing: error), privacy: .public)")
        }
    }

    private func fetchStockNews(_ ticker: String) async {
        self.isNewsLoading = true
        do {
            let response = try await stockRepository.getStockNews(
                ticker: ticker, limit: NewsFeedPager.serverPageSize
            )
            let apiNews = response.articles
            let cached = response.cached ?? false
            print("✅ TickerDetailVM: Got \(apiNews.count) news articles for \(ticker) (cached: \(cached))")

            // Convert all API news to UI models, dropping unrenderable rows
            // (no parseable date) instead of stamping them "now" — matches the
            // Updates screen so the SAME feed shows the SAME articles. Shown
            // IMMEDIATELY with raw data; deeper pages come from the server.
            self.newsPager.takeFirstPage(response) { mapApiToUiArticle($0) }
            self.newsError = nil
            self.isNewsLoading = false

            // Enrich ONLY if the News tab is the one being viewed. Enriching on
            // every ticker open — before the user ever taps News — spent the
            // expensive `flash` model on the ~majority of opens that never read
            // news. If the user is already on News when the list lands, enrich
            // now; otherwise `newsTabAppeared()` handles it when they switch.
            if selectedTab == .news {
                await enrichVisibleArticles()
            }
        } catch {
            print("⚠️ TickerDetailVM: Failed to fetch news for \(ticker): \(error)")
            // APIClient wraps cancellation into `.networkError`: a cancelled fetch is not a
            // failure to show. Articles already on screen stay (a failed refresh).
            guard !Task.isCancelled else {
                self.isNewsLoading = false
                return
            }
            // A cancellation that arrives without this task being cancelled carries an empty
            // message: it drew a failure card with no reason on it.
            guard !AppError.from(error).isCancellation else {
                self.isNewsLoading = false
                return
            }
            self.newsError = AppError.from(error).message
        }
        self.isNewsLoading = false
    }

    /// The News tab's Try Again (shown only with no article on screen).
    func retryNews() async {
        guard !isNewsLoading else {
            print("⏳ TickerDetailVM: news for \(tickerSymbol) already loading — retry skipped")
            return
        }
        isNewsLoading = true
        newsError = nil
        await fetchStockNews(tickerSymbol)
    }

    private enum AnalysisPayload: Sendable {
        case ratings(AnalystRatingsData?)
        case sentiment(SentimentAnalysisData?)
        case technical(TechnicalAnalysisData?)
        /// The technical fetch failed: the message to show and whether a retry can help.
        case technicalFailed(message: String, retryable: Bool)
    }

    private func fetchChartEvents(_ ticker: String) async {
        // One read at a time: the toggle's sink and a load can both ask.
        guard !isFetchingChartEvents else { return }
        isFetchingChartEvents = true
        defer { isFetchingChartEvents = false }
        do {
            let events = try await stockRepository.getChartEvents(ticker: ticker)
            self.chartEventDates = events
            log.debug("chart events for \(ticker, privacy: .public): \(events.earningsDates.count) earnings, \(events.dividendDates.count) dividends")
        } catch {
            // Non-fatal: the chart simply draws no event markers.
            log.error("chart events failed for \(ticker, privacy: .public): \(String(describing: error), privacy: .public)")
        }
    }

    /// Rebuilds `valuationPriceHistory` from whichever daily series is usable. Filters FIRST
    /// and only then falls back: a long earnings history can be stale or cover the wrong
    /// window, and must not hide a good holders series. Dates are "yyyy-MM-dd", so the
    /// window test is a plain string comparison.
    private func recomputeValuationPriceHistory() {
        let cutoff = Self.valuationWindowStart()
        func usable(_ rows: [(date: String, price: Double)]) -> [(date: String, price: Double)] {
            var byDate: [String: Double] = [:]
            for row in rows where row.price.isFinite && row.price > 0 {
                let day = String(row.date.prefix(10))
                guard day.count == 10, day >= cutoff else { continue }
                byDate[day] = row.price
            }
            return byDate.sorted { $0.key < $1.key }.map { (date: $0.key, price: $0.value) }
        }
        let fromEarnings = usable((earningsData?.dailyPriceHistory ?? []).map { (date: $0.date, price: $0.price) })
        let fromHolders = usable((holdersData?.hedgeFundsData.dailyPrices ?? []).map { (date: $0.date, price: $0.price) })
        let chosen = fromEarnings.count >= 2 ? fromEarnings : fromHolders
        let prices = chosen.count >= 2 ? chosen.map(\.price) : []
        let label = chosen.count >= 2
            ? CaydexFairValue.pricePeriodLabel(from: chosen.first?.date, to: chosen.last?.date)
            : nil
        if prices != valuationPriceHistory { valuationPriceHistory = prices }
        if label != valuationPriceHistoryLabel { valuationPriceHistoryLabel = label }
    }

    /// "yyyy-MM-dd" of the day two years ago (UTC) — the report's window.
    private static func valuationWindowStart() -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        f.dateFormat = "yyyy-MM-dd"
        let start = Calendar(identifier: .gregorian).date(byAdding: .day, value: -730, to: Date()) ?? Date()
        return f.string(from: start)
    }

    // MARK: - Financials tab

    /// Display order of the Financials sections — the failure notice names them in the
    /// order the tab draws them, not in whatever order their fetches happened to fail.
    private static let financialsSectionOrder = FinancialsSection.allCases.map(\.displayName)

    /// Sections of the current Financials run still in flight — the tab draws a skeleton
    /// slot for each.
    var pendingFinancialsSections: Set<FinancialsSection> {
        Set(FinancialsSection.allCases).subtracting(settledFinancialsSections)
    }

    /// True while the Valuation chart's history may still arrive. It comes ONLY from
    /// earnings' daily closes, else the 13F payload's daily prices (holders), so it waits for
    /// those two alone — not for all six Financials sections. Once both have settled with
    /// nothing usable, the card shows the estimate as text.
    var isValuationPriceHistoryLoading: Bool {
        valuationPriceHistory.isEmpty
            && (!settledFinancialsSections.contains(.earnings) || !isHoldersLoaded)
    }

    /// True while the overview (which carries the valuation snapshot) is still loading. The
    /// Analysis tab's other cards now land before it, so the Valuation card reserves its slot
    /// instead of popping in above them.
    var isValuationSnapshotPending: Bool {
        tickerData == nil && errorMessage == nil
    }

    /// Sections the last COMPLETE Financials run settled with nothing to draw and no failure
    /// (see `loadTickerData`). Empty while a run or a retry is still in flight: a partial
    /// run's settled set says nothing about the sections it has not answered yet.
    private func financialsSectionsAnsweredEmpty() -> Set<FinancialsSection> {
        guard isFinancialsLoaded, !isRetryingFinancials else { return [] }
        let failed = Set(financialsFailedSections)
        return settledFinancialsSections.filter { section in
            guard !failed.contains(section.displayName) else { return false }
            switch section {
            case .earnings: return earningsData == nil
            case .growth: return growthData == nil
            case .revenueBreakdown: return revenueBreakdownData == nil
            case .profitPower: return profitPowerData == nil
            case .healthCheck: return healthCheckData == nil
            case .signalOfConfidence: return signalOfConfidenceData == nil
            }
        }
    }

    /// Marks one section of run `generation` settled, so its skeleton slot gives way. A
    /// superseded run marks nothing.
    private func markFinancialsSectionSettled(_ section: FinancialsSection, generation: Int) {
        guard generation == financialsGeneration else { return }
        settledFinancialsSections.insert(section)
    }

    /// One section of a Financials run that has nothing to show. `message` is the
    /// `AppError` copy for the tab's failure card; nil for a section that ANSWERED but has
    /// nothing to draw (a degraded, empty earnings build) — named in the retry notice,
    /// never offered as the card's reason.
    private struct FinancialsFailure: Sendable {
        let section: String
        let message: String?
    }

    /// `degraded` reasons that are NOT a failed company data leg. "profile" / "benchmarks"
    /// leave the company series intact (only a label or the peer line is missing);
    /// "no_metrics", "cash_flow_row" and "cash_flow_statement_missing" describe what the
    /// company has filed — a retry returns the same answer, so none of them earns a notice.
    private static let nonDataLegReasons: Set<String> = [
        "profile", "benchmarks", "no_metrics", "cash_flow_row", "cash_flow_statement_missing",
    ]

    /// The reasons in `degraded` that ARE a failed data leg (an FMP 429/5xx replaced a
    /// statement with []). Only these make an empty Growth / Profit Power / Health Check /
    /// Signal of Confidence answer an outage rather than the company's own empty record.
    private static func failedDataLegs(_ degraded: [String]?) -> [String] {
        (degraded ?? []).filter { !nonDataLegReasons.contains($0) }
    }

    /// The `degraded` reason a section answers with when its industry/sector median lookup
    /// raised (`growth_service`, `profit_power_service`, `health_check_service`).
    private static let peerLookupReason = "benchmarks"

    /// True when the build lost its PEER lookup — the cards' muted "Peer comparison
    /// temporarily unavailable." line. Independent of `failedDataLegs`: both can be true.
    private static func peerLookupFailed(_ degraded: [String]?) -> Bool {
        (degraded ?? []).contains(peerLookupReason)
    }

    /// The six Financials fetches, in their OWN group, settling `isFinancialsLoaded` the
    /// moment the six are done — independent of holders / news / analyst in the outer
    /// tab group, which used to hold the tab's skeleton up for a minute after all six
    /// had already failed fast.
    ///
    /// A run's failures are collected and published ONCE, when its six settle, so a retry
    /// keeps the tab's current notice on screen (as "Retrying…") instead of clearing it up
    /// front. Every write is fenced on the run's `generation`: a superseded run writes
    /// nothing, settles nothing.
    private func fetchFinancialSections(_ ticker: String) async {
        let generation = financialsGeneration
        let failures = await withTaskGroup(of: FinancialsFailure?.self) { group -> [FinancialsFailure] in
            // Each child marks its OWN section settled the moment it answers (fenced on the
            // run), so the tab shows each card as it lands.
            group.addTask {
                let failure = await self.fetchEarnings(ticker, generation: generation)
                await self.markFinancialsSectionSettled(.earnings, generation: generation)
                return failure
            }
            group.addTask {
                let failure = await self.fetchGrowth(ticker, generation: generation)
                await self.markFinancialsSectionSettled(.growth, generation: generation)
                return failure
            }
            group.addTask {
                let failure = await self.fetchProfitPower(ticker, generation: generation)
                await self.markFinancialsSectionSettled(.profitPower, generation: generation)
                return failure
            }
            group.addTask {
                let failure = await self.fetchRevenueBreakdown(ticker, generation: generation)
                await self.markFinancialsSectionSettled(.revenueBreakdown, generation: generation)
                return failure
            }
            group.addTask {
                let failure = await self.fetchHealthCheck(ticker, generation: generation)
                await self.markFinancialsSectionSettled(.healthCheck, generation: generation)
                return failure
            }
            group.addTask {
                let failure = await self.fetchSignalOfConfidence(ticker, generation: generation)
                await self.markFinancialsSectionSettled(.signalOfConfidence, generation: generation)
                return failure
            }
            var collected: [FinancialsFailure] = []
            for await failure in group {
                if let failure { collected.append(failure) }
            }
            return collected
        }
        guard isCurrentFinancialsRun(generation, ticker: ticker, step: "settle") else { return }
        // Named in the order the tab draws them, not the order their fetches failed.
        let order = Self.financialsSectionOrder
        let ordered = failures.sorted {
            (order.firstIndex(of: $0.section) ?? order.count) < (order.firstIndex(of: $1.section) ?? order.count)
        }
        financialsFailedSections = ordered.map(\.section)
        // This run's outcome is now each section's refresh state: failed ones (or an
        // outage-degraded answer) and only those.
        let failedParts = Set(ordered.compactMap { Self.financialsSectionParts[$0.section] })
        liveFailedParts.subtract(TickerDetailSnapshotPart.financialSections)
        liveFailedParts.formUnion(failedParts)
        // The card's reason: the first REAL failure. A degraded-but-answered section has no
        // `AppError` to offer, and an all-answered run leaves this nil ("isn't available").
        financialsError = ordered.lazy.compactMap(\.message).first
        // Each section either has data or is honestly nil. Until this flips, the tab
        // can't tell "still loading" from "backend returned nothing" — both render as
        // blank cards — so the view shows a skeleton while it's false.
        self.isFinancialsLoaded = true
    }

    /// The Financials tab's Try Again: re-runs ONLY the six Financials fetches. The six always
    /// run with the load now (never behind the overview), so this never falls back to the
    /// whole load. It keeps `settledFinancialsSections`: the cards stay on screen and the
    /// notice says "Retrying…".
    ///
    /// It used to call `loadTickerData()`, whose coalescer JOINS a load still in flight —
    /// and the six settle in their own group while holders (a cold ~30s 13F build),
    /// technical (45s + retries) and news keep that load alive. Every tap in that window
    /// returned without resetting or fetching anything and with no feedback; the load it
    /// joined had already finished its six fetches and never ran them again. Sections that
    /// loaded COMPLETE come back from the repository's 30-minute cache, so only the failed
    /// (or degraded) ones go to the network.
    func retryFinancials() async {
        guard !isRetryingFinancials else {
            print("⏳ TickerDetailVM: Financials retry for \(tickerSymbol) already in flight")
            return
        }
        // A fresh load reset the tab and is fetching the six right now — it IS the retry.
        guard isFinancialsLoaded else {
            print("⏳ TickerDetailVM: Financials for \(tickerSymbol) still loading — retry skipped")
            return
        }
        financialsGeneration &+= 1
        isRetryingFinancials = true
        defer { isRetryingFinancials = false }
        // As the holders and Analysis retries: the snapshot notice says "Refreshing." while
        // this runs, not its old "Couldn't refresh" over a Retry that does nothing. The
        // settle below writes each section's outcome again.
        liveFailedParts.subtract(TickerDetailSnapshotPart.financialSections)
        print("🔁 TickerDetailVM: retrying Financials for \(tickerSymbol) — failed: \(financialsFailedSections)")
        await fetchFinancialSections(tickerSymbol)
    }

    /// True while `generation` is still the run allowed to write. A superseded run (a newer
    /// load or retry started) is logged and dropped.
    private func isCurrentFinancialsRun(_ generation: Int, ticker: String, step: String) -> Bool {
        guard generation == financialsGeneration else {
            print("⏭️ TickerDetailVM: Financials \(step) for \(ticker) dropped — run \(generation) superseded by \(financialsGeneration)")
            return false
        }
        return true
    }

    /// A Financials fetch FAILURE (not an empty answer), mapped through `AppError` for the
    /// tab's retry UI and logged here so every section reports the same way.
    private func financialsFailure(_ section: String, ticker: String, error: Error) -> FinancialsFailure? {
        let appError = AppError.from(error)
        print("⚠️ TickerDetailVM: \(section) failed for \(ticker): \(appError.message) [\(error)]")
        // APIClient wraps cancellation into `.networkError`, so a `CancellationError` catch
        // never matches — a cancelled load is not a failure the user should be told about.
        guard !Task.isCancelled else { return nil }
        return FinancialsFailure(section: section, message: appError.message)
    }

    // Each Financials fetcher writes its section only while its run is current, and returns
    // its failure (or nil) for `fetchFinancialSections` to publish when the six settle.

    private func fetchEarnings(_ ticker: String, generation: Int) async -> FinancialsFailure? {
        let snapshotEpoch = snapshotStore.epoch
        let plan = AppActions.shared.currentEntitlementStamp
        do {
            let fetch = try await stockRepository.fetchEarnings(ticker: ticker)
            let dto = fetch.value
            guard isCurrentFinancialsRun(generation, ticker: ticker, step: "earnings") else { return nil }
            // A degraded build with no quarter at all never replaces a card painted from the
            // on-device snapshot (a real past answer, labelled with its time).
            let degradedEmpty = dto.isEmptyPayload && !(dto.degraded ?? []).isEmpty
            if !(degradedEmpty && snapshotPaintedParts[.earnings] != nil) {
                self.earningsData = dto.toDisplayModel()
            }
            print("✅ TickerDetailVM: Got earnings for \(ticker) — \(dto.epsQuarters.count) EPS quarters")
            // A 200 the server marked degraded with no quarter at all: an FMP leg failed, not
            // "this company has no history". The card says so from `EarningsData.degraded`;
            // naming it here puts the tab's Try Again beside it — the fetch "succeeded", so
            // nothing else would ever offer one. Kept on screen (its daily closes may still
            // feed the valuation chart); no `AppError` message, it is not a failed request.
            if dto.isEmptyPayload, let reasons = dto.degraded, !reasons.isEmpty {
                print("⚠️ TickerDetailVM: Earnings for \(ticker) is degraded with no quarters (\(reasons)) — offering a retry")
                return FinancialsFailure(section: "Earnings", message: nil)
            }
            markLiveLanded(.earnings)
            keepSnapshot(.earnings(dto), fetch, plan: plan, epoch: snapshotEpoch, ticker: ticker)
            return nil
        } catch {
            let failure = financialsFailure("Earnings", ticker: ticker, error: error)
            guard isCurrentFinancialsRun(generation, ticker: ticker, step: "earnings") else { return nil }
            // Leave nil on failure — do NOT substitute .sampleData (hardcoded Apple
            // figures). Placeholder data would render as THIS ticker's real financials
            // and leak into the AI chat context. An honest empty section is correct.
            // A card painted from this account's own snapshot (a real past answer, labelled
            // with its time) is kept.
            if snapshotPaintedParts[.earnings] == nil { self.earningsData = nil }
            return failure
        }
    }

    private func fetchGrowth(_ ticker: String, generation: Int) async -> FinancialsFailure? {
        let snapshotEpoch = snapshotStore.epoch
        let plan = AppActions.shared.currentEntitlementStamp
        do {
            let fetch = try await stockRepository.fetchGrowth(ticker: ticker)
            let dto = fetch.value
            guard isCurrentFinancialsRun(generation, ticker: ticker, step: "growth") else { return nil }
            let failedLegs = Self.failedDataLegs(dto.degraded)
            // A 200 that lost a DATA leg and has no series at all: an outage, not "this
            // company has no growth history". The card hides itself (no metric has data),
            // so without this the section vanished with no Try Again — the Earnings rule.
            // A card painted from the snapshot stays instead of that empty one.
            if dto.isEmptyPayload, !failedLegs.isEmpty {
                if snapshotPaintedParts[.growth] == nil {
                    self.growthData = dto.toDisplayModel()
                    self.growthIsDegraded = true
                    self.growthPeerUnavailable = Self.peerLookupFailed(dto.degraded)
                }
                print("⚠️ TickerDetailVM: Growth for \(ticker) is degraded with no series (\(failedLegs)) — offering a retry")
                return FinancialsFailure(section: "Growth", message: nil)
            }
            self.growthData = dto.toDisplayModel()
            self.growthIsDegraded = !failedLegs.isEmpty
            self.growthPeerUnavailable = Self.peerLookupFailed(dto.degraded)
            markLiveLanded(.growth)
            keepSnapshot(.growth(dto), fetch, plan: plan, epoch: snapshotEpoch, ticker: ticker)
            print("✅ TickerDetailVM: Got growth for \(ticker)")
            return nil
        } catch {
            let failure = financialsFailure("Growth", ticker: ticker, error: error)
            guard isCurrentFinancialsRun(generation, ticker: ticker, step: "growth") else { return nil }
            // No .sampleData fallback — see fetchEarnings. Fabricated growth curves
            // must never masquerade as this ticker's data or feed financialsContext.
            // A card painted from the snapshot is kept (see fetchEarnings).
            if snapshotPaintedParts[.growth] == nil {
                self.growthData = nil
                self.growthIsDegraded = false
                self.growthPeerUnavailable = false
            }
            return failure
        }
    }

    private func fetchProfitPower(_ ticker: String, generation: Int) async -> FinancialsFailure? {
        let snapshotEpoch = snapshotStore.epoch
        let plan = AppActions.shared.currentEntitlementStamp
        do {
            let fetch = try await stockRepository.fetchProfitPower(ticker: ticker)
            let dto = fetch.value
            guard isCurrentFinancialsRun(generation, ticker: ticker, step: "profit power") else { return nil }
            let failedLegs = Self.failedDataLegs(dto.degraded)
            // A 200 that lost a DATA leg and has no point in either period: an outage. The
            // only thing that card could draw is "Margin data isn't available for this
            // company" — the outage stated as a company fact — so no card (as Growth,
            // Health Check and Signal of Confidence already do for nothing to draw), and
            // the tab's notice names the section with a Try Again.
            // A card painted from the snapshot stays instead of no card.
            if dto.isEmptyPayload, !failedLegs.isEmpty {
                if snapshotPaintedParts[.profitPower] == nil {
                    self.profitPowerData = nil
                    self.profitPowerIsDegraded = true
                    self.profitPowerPeerUnavailable = Self.peerLookupFailed(dto.degraded)
                }
                print("⚠️ TickerDetailVM: Profit power for \(ticker) is degraded with no points (\(failedLegs)) — offering a retry")
                return FinancialsFailure(section: "Profit Power", message: nil)
            }
            self.profitPowerIsDegraded = !failedLegs.isEmpty
            self.profitPowerPeerUnavailable = Self.peerLookupFailed(dto.degraded)
            self.profitPowerData = dto.toDisplayModel()
            markLiveLanded(.profitPower)
            keepSnapshot(.profitPower(dto), fetch, plan: plan, epoch: snapshotEpoch, ticker: ticker)
            print("✅ TickerDetailVM: Got profit power for \(ticker)")
            return nil
        } catch {
            let failure = financialsFailure("Profit Power", ticker: ticker, error: error)
            guard isCurrentFinancialsRun(generation, ticker: ticker, step: "profit power") else { return nil }
            // No .sampleData fallback — see fetchEarnings. A snapshot card is kept.
            if snapshotPaintedParts[.profitPower] == nil {
                self.profitPowerData = nil
                self.profitPowerIsDegraded = false
                self.profitPowerPeerUnavailable = false
            }
            return failure
        }
    }

    private func fetchHealthCheck(_ ticker: String, generation: Int) async -> FinancialsFailure? {
        let snapshotEpoch = snapshotStore.epoch
        let plan = AppActions.shared.currentEntitlementStamp
        do {
            let fetch = try await stockRepository.fetchHealthCheck(ticker: ticker)
            let dto = fetch.value
            guard isCurrentFinancialsRun(generation, ticker: ticker, step: "health check") else { return nil }
            let model = dto.toDisplayModel()
            // Nothing scored BECAUSE a data leg failed (ratios, key metrics, balance sheet,
            // income): an outage, not the company's record. "no_metrics" alone is the
            // company's own empty answer and offers nothing (a retry returns the same).
            let failedLegs = Self.failedDataLegs(dto.degraded)
            let healthCheckOutage = model.totalCount == 0 && !failedLegs.isEmpty
            // Nothing SCORED is not a verdict: it rendered "[0/0] Mix" and told Cay AI
            // "Health Check: [0/0] Mix". No card instead — counted AFTER the mapper drops
            // metric types this build can't draw and leaves the not-meaningful row (ROE over
            // negative equity) out of `totalCount`, so a lone N/M row is no card either.
            // Only an OUTAGE keeps a card painted from the on-device snapshot.
            if !(healthCheckOutage && snapshotPaintedParts[.healthCheck] != nil) {
                self.healthCheckData = model.totalCount == 0 ? nil : model
                // 2026-12-21 (HC-IOS-2): a failed PROFILE read leaves the industry unknown, so
                // the build loses every "vs industry" median, the Altman Z row and the
                // financial-row gate (the server withholds the current ratio, quick ratio and
                // interest coverage rows). "profile" stays in `nonDataLegReasons`: on its own
                // it never offers a retry.
                self.healthCheckPeerUnavailable = Self.peerLookupFailed(dto.degraded) || (dto.degraded ?? []).contains("profile")
                // 2026-12-21 (FIN-STATE-1 / HC-IOS-1): a build that lost a data leg (or the
                // profile) rates only the rows it still has: "[2/2] Excellent" where the full
                // build reads "[2/7] Caution". The card and Cay AI say the rating is partial.
                self.healthCheckIsDegraded = !failedLegs.isEmpty || (dto.degraded ?? []).contains("profile")
            }
            if model.totalCount > 0 {
                markLiveLanded(.healthCheck)
                keepSnapshot(.healthCheck(dto), fetch, plan: plan, epoch: snapshotEpoch, ticker: ticker)
            } else if !healthCheckOutage {
                // The company's own empty answer is a SETTLED live answer: the snapshot card
                // leaves (no "Updated …. Refreshing." left over a card the server no longer
                // returns), and a snapshot read landing later never paints it back.
                markLiveLanded(.healthCheck)
            }
            print("✅ TickerDetailVM: Got health check for \(ticker) — \(model.metrics.count) metrics, badge \(model.ratingBadgeText)")
            if model.totalCount == 0, !failedLegs.isEmpty {
                print("⚠️ TickerDetailVM: Health check for \(ticker) is degraded with nothing scored (\(failedLegs)) — offering a retry")
                return FinancialsFailure(section: "Health Check", message: nil)
            }
            return nil
        } catch {
            let failure = financialsFailure("Health Check", ticker: ticker, error: error)
            guard isCurrentFinancialsRun(generation, ticker: ticker, step: "health check") else { return nil }
            // No .sampleData fallback — see fetchEarnings. A snapshot card is kept.
            if snapshotPaintedParts[.healthCheck] == nil {
                self.healthCheckData = nil
                self.healthCheckPeerUnavailable = false
                self.healthCheckIsDegraded = false
            }
            return failure
        }
    }

    private func fetchSignalOfConfidence(_ ticker: String, generation: Int) async -> FinancialsFailure? {
        let snapshotEpoch = snapshotStore.epoch
        let plan = AppActions.shared.currentEntitlementStamp
        do {
            let fetch = try await stockRepository.fetchSignalOfConfidence(ticker: ticker)
            let dto = fetch.value
            guard isCurrentFinancialsRun(generation, ticker: ticker, step: "signal of confidence") else { return nil }
            // No quarter at all means the summary is the server's all-zero placeholder —
            // "0.0% yield, share count unchanged", a fabricated returns-nothing verdict on
            // the card and in Cay AI's context. No card instead.
            // A FAILED cash-flow fetch ("cash_flow" in degraded) ships every quarter with
            // `cash_flow_reported: false`: a card of dashes over an all-zero "Low" summary.
            // That is an outage, not a fact about the company — no card, and a Try Again.
            let drawable = !dto.dataPoints.isEmpty && !dto.cashFlowLegFailed
            // No quarter BECAUSE a data leg failed (income, cash flow), or the cash-flow leg
            // itself failed: an outage, so the tab's notice names it with a Try Again instead
            // of the card silently vanishing. Only an outage keeps a snapshot card.
            let failedLegs = Self.failedDataLegs(dto.degraded)
            let signalOutage = dto.cashFlowLegFailed || (dto.isEmptyPayload && !failedLegs.isEmpty)
            if !(signalOutage && snapshotPaintedParts[.signalOfConfidence] != nil) {
                self.signalOfConfidenceData = (dto.dataPoints.isEmpty || dto.cashFlowLegFailed) ? nil : dto.toDisplayModel()
                // 2026-12-21 (FIN-STATE-2): the SEC check on FMP's buyback figure could not run
                // (the EDGAR circuit was open): the card still draws, but its buyback yield and
                // status are withheld and Cay AI is told they could not be checked. No retry
                // notice: the pinned no-retry rule for the other non-fatal legs is unchanged.
                self.signalOfConfidenceBuybacksUnchecked = (dto.degraded ?? []).contains("buyback_check")
            }
            if drawable {
                markLiveLanded(.signalOfConfidence)
                keepSnapshot(.signalOfConfidence(dto), fetch, plan: plan, epoch: snapshotEpoch, ticker: ticker)
            } else if !signalOutage {
                // The company's own empty answer is a SETTLED live answer: the snapshot card
                // leaves and a later snapshot read never paints it back (see fetchHealthCheck).
                markLiveLanded(.signalOfConfidence)
            }
            print("✅ TickerDetailVM: Got signal of confidence for \(ticker) — \(dto.dataPoints.count) quarters")
            if dto.cashFlowLegFailed {
                print("⚠️ TickerDetailVM: Signal of confidence for \(ticker) lost its cash-flow leg (\(dto.degraded ?? [])) — offering a retry")
                return FinancialsFailure(section: "Signal of Confidence", message: nil)
            }
            if dto.isEmptyPayload, !failedLegs.isEmpty {
                print("⚠️ TickerDetailVM: Signal of confidence for \(ticker) is degraded with no quarters (\(failedLegs)) — offering a retry")
                return FinancialsFailure(section: "Signal of Confidence", message: nil)
            }
            return nil
        } catch {
            let failure = financialsFailure("Signal of Confidence", ticker: ticker, error: error)
            guard isCurrentFinancialsRun(generation, ticker: ticker, step: "signal of confidence") else { return nil }
            // No .sampleData fallback — see fetchEarnings. A snapshot card is kept.
            if snapshotPaintedParts[.signalOfConfidence] == nil {
                self.signalOfConfidenceData = nil
                self.signalOfConfidenceBuybacksUnchecked = false
            }
            return failure
        }
    }

    /// Re-fetch the Holders tab, bypassing the repository's 24h in-memory entry.
    /// Wired to the "Try Again" button on the tab's unavailable state.
    func reloadHolders() async {
        isHoldersLoaded = false
        holdersError = nil
        liveFailedParts.remove(.holders)
        await fetchHolders(tickerSymbol, forceRefresh: true)
    }

    /// Re-fetch holders after the plan changed, keeping the current card on screen.
    ///
    /// The repository caches `HoldersResponseDTO` for `CacheTTL.fundamental` (24h), so a
    /// Free user who upgrades from the Congress stub would otherwise keep the REDACTED
    /// payload until pull-to-refresh. Unlike `reloadHolders()` this does not flip
    /// `isHoldersLoaded`, so the tab does not flash its placeholder mid-purchase.
    func refreshHoldersAfterEntitlementChange() async {
        // A holders card painted from the snapshot was kept under the OLD plan (the Congress
        // segment is plan-shaped): it leaves now, before the refetch. With no card left on
        // screen the tab goes back to its loading placeholder: left "loaded" with no data and
        // no error, it read "Ownership data isn't available for this symbol." for the whole
        // refetch (a cold 13F build), a false company fact right after a purchase.
        if snapshotPaintedParts[.holders] != nil {
            dropSnapshotPaint(.holders)
            holdersData = nil
            holdersError = nil
            isHoldersLoaded = false
        }
        // A failure keeps the card on screen (the doc above): it must never blank the tab
        // mid-purchase.
        await fetchHolders(tickerSymbol, forceRefresh: true, keepDataOnFailure: true)
    }

    /// Re-fetch the overview after the plan changed, keeping the current screen on display.
    ///
    /// The Price snapshot is tier-shaped (owner, 2026-10-25: "lock caydex fair value
    /// estimate for free accounts, it should show for Pro and Max only", enforced
    /// "Server-side"): Free gets `caydex_estimate_locked`, Pro and Max the estimate.
    /// `StockRepository` caches the overview for `CacheTTL.volatile` (120 s) under a key
    /// with no tier in it, so a user who just bought Pro from the Valuation lock kept the
    /// lock — and a downgrade kept the estimate. So: drop this ticker's client cache, then
    /// re-fetch. Unlike `refresh()` this never calls `loadTickerData()`, which flips
    /// `isLoading` (the screen's placeholder) and re-runs every tab fetch. A failure keeps
    /// what is on screen and logs; it never blanks the screen mid-purchase.
    func refreshOverviewAfterEntitlementChange() async {
        // An overview phase in flight may have sent its request BEFORE the plan changed.
        // Let it land first: answering after this refresh, its older answer would overwrite
        // the new one on screen and re-cache it for another 120 s. Only the OVERVIEW — not
        // `loadTask`, which now spans the slowest tab (up to ~90 s).
        if let inFlight = overviewTask { _ = await inFlight.value }
        guard !Task.isCancelled else { return }
        // A snapshot overview was kept under the OLD plan: it leaves now (never painted
        // under the new one).
        dropSnapshotPaint(.overview)
        // A PLAN change: every ticker's answer still in flight was requested under the old
        // plan, so the fence covers them all (a pull-to-refresh fences only its symbol).
        stockRepository.invalidate(symbol: tickerSymbol, fenceEverySymbol: true)
        // Nothing drawn yet (the first load failed and shows its error): the user's retry
        // fetches fresh now that the cache is dropped.
        guard tickerData != nil else { return }
        overviewRefreshGeneration &+= 1
        let generation = overviewRefreshGeneration
        let ticker = tickerSymbol
        let requested = selectedChartStamp
        let snapshotEpoch = snapshotStore.epoch
        let plan = AppActions.shared.currentEntitlementStamp
        let requestedAt = Date()
        do {
            let fetch = try await stockRepository.fetchStockOverview(
                ticker: ticker, range: requested.range.rawValue,
                interval: requested.interval.rawValue,
                extendedHours: requested.extendedHours
            )
            let response = fetch.value
            guard !Task.isCancelled else { return }
            // Two plan changes in a row (a purchase, then its restore): only the newest
            // answer may write — a slow older one would re-lock or re-unlock the card.
            guard generation == overviewRefreshGeneration else {
                log.debug("entitlement overview refresh for \(ticker, privacy: .public) dropped — superseded")
                return
            }
            // Read right before the apply, not before the fetch: a poll's quote can put the
            // label on screen (and stop the poll) while this request is in flight.
            let hadDelisting = delisting != nil
            await applyOverview(response, ticker: ticker, requested: requested,
                                fetchedAt: fetch.capturedAt, keepBarsOnScreen: true)
            noteLiveOverviewApplied(requestedAt: requestedAt, fetchedAt: fetch.capturedAt)
            keepSnapshot(.overview(response), fetch, plan: plan, epoch: snapshotEpoch, ticker: ticker)
            log.info("overview refreshed after an entitlement change for \(ticker, privacy: .public)")
            // `applyOverview` does not touch the poll, and only `loadTickerData()` re-arms after
            // its apply. Settle it here, both ways:
            //  - this overview is the first to carry the delisting: stop the quote loop now
            //    rather than leave it waking as a no-op for the rest of the visit;
            //  - this overview ERASED a label (the server caches a whole overview, label
            //    result included, for 120 s, while /quote works the label out on every
            //    request, so a poll's label can be newer than the cached overview): re-arm,
            //    so the next quote can put it back.
            // Never an unconditional start: that would re-arm a poll that `onDisappear` or
            // `willResignActive` stopped on purpose.
            if delisting != nil {
                stopLivePriceUpdates()
            } else if hadDelisting {
                log.info("entitlement overview for \(ticker, privacy: .public) carries no delisting — re-arming the quote poll so a quote can restore the label")
                startLivePriceUpdates()
            }
        } catch {
            // APIClient wraps cancellation into a network error, so check the task instead.
            guard !Task.isCancelled else { return }
            log.error("entitlement overview refresh failed for \(ticker, privacy: .public), keeping the screen: \(String(describing: error), privacy: .public)")
        }
    }

    /// - Parameter keepDataOnFailure: keep the card on screen when this fetch fails (the
    ///   entitlement refresh); otherwise a failure clears it and shows the Try Again.
    private func fetchHolders(_ ticker: String, forceRefresh: Bool = false,
                              keepDataOnFailure: Bool = false) async {
        holdersGeneration &+= 1
        let generation = holdersGeneration
        let snapshotEpoch = snapshotStore.epoch
        let plan = AppActions.shared.currentEntitlementStamp
        do {
            let fetch = try await stockRepository.fetchHolders(
                ticker: ticker, forceRefresh: forceRefresh
            )
            let dto = fetch.value
            // A newer holders fetch started while this one was in flight (the entitlement
            // refresh): it owns the tab now. Writing here would put back the payload fetched
            // under the OLD plan.
            guard generation == holdersGeneration else {
                print("⏭️ TickerDetailVM: holders answer for \(ticker) dropped — fetch \(generation) superseded by \(holdersGeneration)")
                return
            }
            self.holdersData = dto.toDisplayModel()
            self.holdersError = nil
            markLiveLanded(.holders)
            keepSnapshot(.holders(dto), fetch, plan: plan, epoch: snapshotEpoch, ticker: ticker)
        } catch {
            let appError = AppError.from(error)
            print("⚠️ TickerDetailVM: Holders failed for \(ticker): \(appError.message)")
            guard generation == holdersGeneration else {
                print("⏭️ TickerDetailVM: holders failure for \(ticker) dropped — fetch \(generation) superseded by \(holdersGeneration)")
                return
            }
            // APIClient wraps cancellation into `.networkError`: not a failure to show.
            guard !Task.isCancelled else { return }
            markLiveFailed(.holders)
            if keepDataOnFailure, self.holdersData != nil {
                print("⚠️ TickerDetailVM: holders refresh for \(ticker) failed — keeping the card on screen")
            } else if snapshotPaintedParts[.holders] != nil, self.holdersData != nil {
                print("⚠️ TickerDetailVM: holders for \(ticker) failed — keeping the snapshot card on screen")
            } else {
                self.holdersData = nil
                // No sample-data fallback — see fetchEarnings.
                self.holdersError = appError.message
            }
        }
        // Flip on success or failure of the CURRENT fetch: this is what lets the tab tell
        // "still loading" from "loaded and empty / failed".
        self.isHoldersLoaded = true
    }

    private func fetchRevenueBreakdown(_ ticker: String, generation: Int) async -> FinancialsFailure? {
        let snapshotEpoch = snapshotStore.epoch
        let plan = AppActions.shared.currentEntitlementStamp
        do {
            let fetch = try await stockRepository.fetchRevenueBreakdown(ticker: ticker)
            let dto = fetch.value
            guard isCurrentFinancialsRun(generation, ticker: ticker, step: "revenue breakdown") else { return nil }
            // 2026-12-21 (FIN-X-1 / FIN-STATE-3 / RB-IOS-4): the SEGMENT feed failed, so the one
            // "Total Revenue" bar is an outage, not the company's mix. A card painted from the
            // snapshot (the real split, labelled with its time) stays; otherwise the partial card
            // shows with its note. Either way the tab offers Try Again, and the part is never
            // marked landed (the repository and the snapshot refuse a degraded build anyway).
            if dto.segmentsUnavailable {
                if snapshotPaintedParts[.revenueBreakdown] == nil {
                    self.revenueBreakdownData = dto.toDisplayModel()
                }
                print("⚠️ TickerDetailVM: Revenue breakdown for \(ticker) lost its segment feed (\(dto.degraded ?? [])) — offering a retry")
                return FinancialsFailure(section: "Revenue Breakdown", message: nil)
            }
            self.revenueBreakdownData = dto.toDisplayModel()
            markLiveLanded(.revenueBreakdown)
            keepSnapshot(.revenueBreakdown(dto), fetch, plan: plan, epoch: snapshotEpoch, ticker: ticker)
            print("✅ TickerDetailVM: Got revenue breakdown for \(ticker)")
            return nil
        } catch {
            let failure = financialsFailure("Revenue Breakdown", ticker: ticker, error: error)
            guard isCurrentFinancialsRun(generation, ticker: ticker, step: "revenue breakdown") else { return nil }
            // Clear, like the five sibling fetchers. Leaving the old value in
            // place meant a failed pull-to-refresh kept this card rendering
            // stale figures while every other Financials card blanked out. A card painted
            // from the snapshot is kept: it is labelled with its time, never shown as fresh.
            if snapshotPaintedParts[.revenueBreakdown] == nil { self.revenueBreakdownData = nil }
            return failure
        }
    }

    private func fetchAnalystAnalysis(_ ticker: String) async {
        // Captured BEFORE the requests: an account change in flight voids the saves.
        let snapshotEpoch = snapshotStore.epoch
        let plan = AppActions.shared.currentEntitlementStamp
        // Fetch analyst + sentiment + technical in parallel — each updates UI as it arrives
        await withTaskGroup(of: AnalysisPayload.self) { group in
            group.addTask { [self] in
                do {
                    let fetch = try await stockRepository.fetchAnalystAnalysis(ticker: ticker)
                    let dto = fetch.value
                    print("✅ TickerDetailVM: Got analyst analysis for \(ticker) — \(dto.totalAnalysts) analysts, consensus: \(dto.consensus)")
                    await self.keepSnapshot(.analyst(dto), fetch, plan: plan, epoch: snapshotEpoch, ticker: ticker)
                    return await .ratings(dto.toDisplayModel())
                } catch {
                    print("⚠️ TickerDetailVM: Analyst analysis failed for \(ticker): \(error)")
                    return .ratings(nil)
                }
            }
            group.addTask { [self] in
                do {
                    let dto = try await stockRepository.getSentimentAnalysis(ticker: ticker)
                    print("✅ TickerDetailVM: Got sentiment for \(ticker) — mood: \(dto.moodScore)")
                    return await .sentiment(dto.toDisplayModel())
                } catch {
                    print("⚠️ TickerDetailVM: Sentiment analysis failed for \(ticker): \(error)")
                    return .sentiment(nil)
                }
            }
            group.addTask { [self] in
                do {
                    let fetch = try await stockRepository.fetchTechnicalAnalysis(ticker: ticker)
                    let dto = fetch.value
                    await self.keepSnapshot(.technical(dto), fetch, plan: plan, epoch: snapshotEpoch, ticker: ticker)
                    print("✅ TickerDetailVM: Got technical analysis for \(ticker) — gauge: \(dto.gaugeValue), daily: \(dto.dailySignal.matchingIndicators)/\(dto.dailySignal.totalIndicators), weekly: \(dto.weeklySignal.matchingIndicators)/\(dto.weeklySignal.totalIndicators)")
                    return await .technical(dto.toDisplayModel())
                } catch {
                    print("⚠️ TickerDetailVM: Technical analysis failed for \(ticker): \(error)")
                    // `AppError.from`, not a bare `.notFound` test: a 409 FMP_NOT_ENTITLED
                    // (bare CL / NG resolve to a FRED daily print with no OHLCV) arrives as
                    // `.businessError` and maps to `.featureUnavailable` — permanent, so a
                    // Try Again would promise something that can never succeed.
                    switch AppError.from(error) {
                    case .featureUnavailable, .notFound:
                        return .technicalFailed(
                            message: "Technical analysis isn\u{2019}t available for this asset.",
                            retryable: false
                        )
                    default:
                        return .technicalFailed(
                            message: "Couldn\u{2019}t load technical analysis.", retryable: true
                        )
                    }
                }
            }

            // Set each property as it arrives — UI updates progressively
            for await result in group {
                switch result {
                case .ratings(let data):
                    if let data {
                        self.analystRatingsData = data
                        markLiveLanded(.analyst)
                    } else {
                        markLiveFailed(.analyst)
                        if snapshotPaintedParts[.analyst] == nil {
                            self.analystRatingsData = nil
                        }
                    }
                    self.isAnalystLoaded = true
                case .sentiment(let data):
                    self.sentimentAnalysisData = data
                    self.isSentimentLoaded = true
                case .technical(let data):
                    self.technicalAnalysisData = data
                    self.technicalUnavailableMessage = nil
                    self.isTechnicalLoaded = true
                    if data != nil { markLiveLanded(.technical) }
                case .technicalFailed(let message, let retryable):
                    markLiveFailed(.technical)
                    // A card painted from the snapshot stays (labelled with its time).
                    if snapshotPaintedParts[.technical] == nil {
                        self.technicalAnalysisData = nil
                        self.technicalUnavailableMessage = message
                        self.technicalIsRetryable = retryable
                    }
                    self.isTechnicalLoaded = true
                }
            }
        }
    }

    // MARK: - On-device snapshot

    /// Reads this ticker's on-device snapshot once (disk only, off main) and paints every part
    /// whose live answer has not landed yet. Never awaited by the load: the live fetches have
    /// already started and replace each part as they land.
    private func startSnapshotPaint(_ ticker: String) {
        guard !hasStartedSnapshotPaint else { return }
        hasStartedSnapshotPaint = true
        let seedEpoch = snapshotStore.epoch
        let plan = AppActions.shared.currentEntitlementStamp
        Task { [weak self] in
            guard let self else { return }
            guard let snapshot = await self.snapshotStore.prepare(ticker: ticker, entitlement: plan),
                  !snapshot.isEmpty else { return }
            // The account changed while the file was read: nothing of it is painted.
            guard self.snapshotStore.epoch == seedEpoch, !Task.isCancelled else { return }
            // The PLAN changed while the file was read (a purchase, a restore, a profile
            // refresh): the entitlement refresh has already dropped the old plan's paint, so
            // the plan-shaped parts read under it are never painted now.
            var paintable = snapshot
            if AppActions.shared.currentEntitlementStamp != plan {
                paintable.overview = nil
                paintable.holders = nil
                self.log.info("snapshot: plan changed during the read — overview and holders not painted")
            }
            self.paintSnapshot(paintable)
        }
    }

    /// Paints the snapshot's parts into the slots that are still empty and whose live answer
    /// has not landed. NEVER a stale price as live:
    ///  - the overview goes to `snapshotOverview` with every quote-derived key statistic and
    ///    performance period withheld ("—"), never into `tickerData`;
    ///  - the analyst card's current price and upside are withheld;
    ///  - the five non-earnings Financials sections paint only beside a kept earnings part
    ///    whose next report day has not arrived (`financialSectionsMayPaint`), and each only
    ///    when it was kept after that part's latest report day (`financialPartMayPaint`).
    private func paintSnapshot(_ snapshot: TickerDetailSnapshot) {
        func isOpen(_ part: TickerDetailSnapshotPart) -> Bool { !liveLandedParts.contains(part) }
        var painted: [String] = []
        if let p = snapshot.overview, tickerData == nil, isOpen(.overview) {
            snapshotOverview = TickerDetailSnapshot.blankingQuoteFields(p.value.toDisplayModel())
            snapshotPaintedParts[.overview] = p.stampedAt
            painted.append("overview")
        }
        if let p = snapshot.earnings, earningsData == nil, isOpen(.earnings) {
            earningsData = p.value.toDisplayModel()
            snapshotPaintedParts[.earnings] = p.stampedAt
            painted.append("earnings")
        }
        if snapshot.financialSectionsMayPaint {
            if let p = snapshot.growth, growthData == nil, isOpen(.growth),
               snapshot.financialPartMayPaint(stampedAt: p.stampedAt) {
                growthData = p.value.toDisplayModel()
                snapshotPaintedParts[.growth] = p.stampedAt
                painted.append("growth")
            }
            if let p = snapshot.profitPower, profitPowerData == nil, isOpen(.profitPower),
               snapshot.financialPartMayPaint(stampedAt: p.stampedAt) {
                profitPowerData = p.value.toDisplayModel()
                snapshotPaintedParts[.profitPower] = p.stampedAt
                painted.append("profit_power")
            }
            // 2026-12-21 (FIN-X-1): a live segment-feed outage that answered before the snapshot
            // was read holds the one-bar card and never lands the part, so the kept real split
            // (labelled with its time) still replaces it; the tab's Try Again stays.
            if let p = snapshot.revenueBreakdown,
               revenueBreakdownData == nil || revenueBreakdownData?.segmentsUnavailable == true,
               isOpen(.revenueBreakdown),
               snapshot.financialPartMayPaint(stampedAt: p.stampedAt) {
                revenueBreakdownData = p.value.toDisplayModel()
                snapshotPaintedParts[.revenueBreakdown] = p.stampedAt
                painted.append("revenue_breakdown")
            }
            if let p = snapshot.healthCheck, healthCheckData == nil, isOpen(.healthCheck),
               snapshot.financialPartMayPaint(stampedAt: p.stampedAt) {
                let model = p.value.toDisplayModel()
                if model.totalCount > 0 {
                    healthCheckData = model
                    // 2026-12-21 (HC-IOS-5 / HC-IOS-1): a live outage that landed first left its
                    // flags behind; a kept part is complete by construction (the snapshot refuses
                    // a degraded body), so no peer or partial note sits over its rows.
                    healthCheckPeerUnavailable = false
                    healthCheckIsDegraded = false
                    snapshotPaintedParts[.healthCheck] = p.stampedAt
                    painted.append("health_check")
                }
            }
            if let p = snapshot.signalOfConfidence, signalOfConfidenceData == nil, isOpen(.signalOfConfidence),
               snapshot.financialPartMayPaint(stampedAt: p.stampedAt) {
                signalOfConfidenceData = p.value.toDisplayModel()
                // 2026-12-21 (FIN-STATE-2): as above — a kept part was checked when it was kept.
                signalOfConfidenceBuybacksUnchecked = false
                snapshotPaintedParts[.signalOfConfidence] = p.stampedAt
                painted.append("signal_of_confidence")
            }
        }
        if let p = snapshot.holders, holdersData == nil, isOpen(.holders) {
            holdersData = p.value.toDisplayModel()
            // A live failure that landed first left its error behind: the notice above the
            // card now says the refresh failed, with its retry (`liveFailedParts`).
            holdersError = nil
            snapshotPaintedParts[.holders] = p.stampedAt
            painted.append("holders")
        }
        if let p = snapshot.analyst, analystRatingsData == nil, isOpen(.analyst) {
            analystRatingsData = TickerDetailSnapshot.blankingQuoteFields(p.value.toDisplayModel())
            snapshotPaintedParts[.analyst] = p.stampedAt
            painted.append("analyst")
        }
        if let p = snapshot.technical, technicalAnalysisData == nil, isOpen(.technical) {
            technicalAnalysisData = p.value.toDisplayModel()
            // As holders: a failure that landed first is told by the tab's notice instead.
            technicalUnavailableMessage = nil
            snapshotPaintedParts[.technical] = p.stampedAt
            painted.append("technical")
        }
        if !painted.isEmpty {
            log.info("snapshot painted for \(self.tickerSymbol, privacy: .public): \(painted.joined(separator: ","), privacy: .public)")
        }
    }

    /// The LIVE answer for `part` is on screen: the snapshot copy leaves for good.
    private func markLiveLanded(_ part: TickerDetailSnapshotPart) {
        liveLandedParts.insert(part)
        liveFailedParts.remove(part)
        dropSnapshotPaint(part)
    }

    /// The server said this symbol does not exist: every part on screen from the snapshot
    /// leaves WITH its data (each tab's failure branch keeps a snapshot card on purpose, so
    /// nothing else would ever clear one), and every part counts as answered, so a snapshot
    /// read that lands after this paints nothing. A part whose live answer already landed is
    /// not in `snapshotPaintedParts` and keeps its live data.
    private func closeSnapshotForMissingSymbol() {
        for part in TickerDetailSnapshotPart.allCases where snapshotPaintedParts[part] != nil {
            switch part {
            case .overview: snapshotOverview = nil
            case .earnings: earningsData = nil
            case .growth:
                growthData = nil
                growthIsDegraded = false
                growthPeerUnavailable = false
            case .profitPower:
                profitPowerData = nil
                profitPowerIsDegraded = false
                profitPowerPeerUnavailable = false
            case .revenueBreakdown: revenueBreakdownData = nil
            case .healthCheck:
                healthCheckData = nil
                healthCheckPeerUnavailable = false
                healthCheckIsDegraded = false  // 2026-12-21 (FIN-STATE-1)
            case .signalOfConfidence: signalOfConfidenceData = nil
                signalOfConfidenceBuybacksUnchecked = false  // 2026-12-21 (FIN-STATE-2)
            case .holders: holdersData = nil
            case .analyst: analystRatingsData = nil
            case .technical: technicalAnalysisData = nil
            }
        }
        snapshotOverview = nil
        snapshotPaintedParts = [:]
        liveLandedParts.formUnion(TickerDetailSnapshotPart.allCases)
        log.info("snapshot closed for \(self.tickerSymbol, privacy: .public): the symbol was not found")
    }

    /// The live fetch for `part` settled as a failure (see `liveFailedParts`).
    private func markLiveFailed(_ part: TickerDetailSnapshotPart) {
        liveFailedParts.insert(part)
    }

    /// True when one of `parts` is on screen from the snapshot AND its live refresh failed:
    /// the tab's notice then says so, with a retry, instead of "Refreshing.".
    func snapshotRefreshFailed(_ parts: [TickerDetailSnapshotPart]) -> Bool {
        parts.contains { snapshotPaintedParts[$0] != nil && liveFailedParts.contains($0) }
    }

    /// The Analysis tab's retry after a failed refresh under a snapshot card: re-runs the
    /// analyst, sentiment and technical fetches.
    func retryAnalysisRefresh() async {
        liveFailedParts.remove(.analyst)
        liveFailedParts.remove(.technical)
        await fetchAnalystAnalysis(tickerSymbol)
    }

    /// The Financials section name (`FinancialsFailure.section`) → its snapshot part.
    private static let financialsSectionParts: [String: TickerDetailSnapshotPart] = [
        "Earnings": .earnings, "Growth": .growth, "Profit Power": .profitPower,
        "Revenue Breakdown": .revenueBreakdown, "Health Check": .healthCheck,
        "Signal of Confidence": .signalOfConfidence,
    ]

    /// The snapshot copy of `part` leaves (its data, for the overview; the label for the rest,
    /// whose slot the caller has just written or cleared).
    private func dropSnapshotPaint(_ part: TickerDetailSnapshotPart) {
        if part == .overview { snapshotOverview = nil }
        snapshotPaintedParts[part] = nil
    }

    /// "Updated 4:02 PM" for a part on screen from the snapshot, else nil.
    func snapshotLabel(_ part: TickerDetailSnapshotPart) -> String? {
        guard let stamp = snapshotPaintedParts[part] else { return nil }
        return AccountSnapshotPolicy.updatedLabel(savedAt: stamp)
    }

    /// The Financials tab's label: the OLDEST stamp among its sections on screen from the
    /// snapshot, else nil.
    var financialsSnapshotLabel: String? {
        let stamps = TickerDetailSnapshotPart.financialSections.compactMap { snapshotPaintedParts[$0] }
        guard let oldest = stamps.min() else { return nil }
        return AccountSnapshotPolicy.updatedLabel(savedAt: oldest)
    }

    /// The Analysis tab's label (analyst, technical), else nil.
    var analysisSnapshotLabel: String? {
        let stamps = [TickerDetailSnapshotPart.analyst, .technical].compactMap { snapshotPaintedParts[$0] }
        guard let oldest = stamps.min() else { return nil }
        return AccountSnapshotPolicy.updatedLabel(savedAt: oldest)
    }

    /// Hands one live answer (and its exact bytes) to the snapshot store. The store refuses
    /// a cache hit (no bytes), a stale epoch, an unknown plan for a plan-shaped part, and
    /// every answer its persist rules refuse (incomplete overview, degraded holders, …).
    private func keepSnapshot<T>(
        _ capture: TickerDetailSnapshotCapture, _ fetch: RepositoryFetch<T>,
        plan: String?, epoch: Int, ticker: String
    ) {
        snapshotStore.save(
            capture, body: fetch.body, capturedAt: fetch.capturedAt,
            entitlement: plan, ticker: ticker, epoch: epoch
        )
    }

    /// Re-runs ONLY the technical arm after a failure (the ratings and sentiment arms are
    /// untouched), mirroring IndexDetailViewModel.retryTechnicalAnalysis.
    func retryTechnicalAnalysis() async {
        isTechnicalLoaded = false
        technicalUnavailableMessage = nil
        do {
            let dto = try await stockRepository.getTechnicalAnalysis(ticker: tickerSymbol)
            technicalAnalysisData = dto.toDisplayModel()
            markLiveLanded(.technical)
        } catch {
            print("⚠️ TickerDetailVM: Technical analysis retry failed for \(tickerSymbol): \(error)")
            markLiveFailed(.technical)
            // A card painted from the snapshot stays (labelled, with the failed-refresh notice).
            guard snapshotPaintedParts[.technical] == nil else {
                isTechnicalLoaded = true
                return
            }
            technicalAnalysisData = nil
            switch AppError.from(error) {
            case .featureUnavailable, .notFound:
                technicalUnavailableMessage = "Technical analysis isn\u{2019}t available for this asset."
                technicalIsRetryable = false
            default:
                technicalUnavailableMessage = "Couldn\u{2019}t load technical analysis."
                technicalIsRetryable = true
            }
        }
        isTechnicalLoaded = true
    }

    func fetchTechnicalAnalysisDetail() {
        guard technicalAnalysisDetailData == nil, !isTechnicalDetailLoading else { return }
        isTechnicalDetailLoading = true

        Task { [weak self] in
            guard let self = self else { return }
            do {
                let dto = try await self.stockRepository.getTechnicalAnalysisDetail(ticker: self.tickerSymbol)
                self.technicalAnalysisDetailData = dto.toDisplayModel()
                print("✅ TickerDetailVM: Got technical analysis detail for \(self.tickerSymbol)")
            } catch {
                print("⚠️ TickerDetailVM: Technical analysis detail failed for \(self.tickerSymbol): \(error)")
                // Do NOT fabricate: sampleData shows Apple's pivots / support-resistance
                // / fibonacci as THIS ticker's actionable price levels (financial
                // misinformation). Leave nil; the sheet shows an honest unavailable state.
                self.technicalAnalysisDetailData = nil
            }
            self.isTechnicalDetailLoading = false
        }
    }

    func loadMoreNews() {
        guard !isLoadingMoreNews, hasMoreNews else { return }
        switch newsPager.requestNextPage() {
        case .none:
            return
        case .fetch(let offset, let generation):
            // Every loaded row is on screen: the next page comes from the server.
            Task { await fetchMoreNews(offset: offset, generation: generation) }
        case .revealed:
            isLoadingMoreNews = true
            // Released once the new rows have laid out, NOT when their summaries arrive: the
            // sentinel fires only when it appears, so a refusal while the AI batch ran (up to
            // two attempts) left the list looking finished. Released at once, the sentinel
            // re-appearing during layout would reveal every remaining page in one tick. The
            // sentinel is re-armed with the release, so one still on screen asks again.
            Task {
                try? await Task.sleep(nanoseconds: 300_000_000)
                isLoadingMoreNews = false
                newsPager.rearmSentinel()
            }
            // A run already in flight returns at once here and takes this page next.
            Task { await enrichVisibleArticles() }
        }
    }

    /// The News tab's retry row: asks again for the deeper page that failed.
    func retryMoreNews() {
        guard newsPager.loadMoreFailure != nil else { return }
        loadMoreNews()
    }

    /// One deeper server page, folded into the feed; its rows are then enriched like any
    /// revealed page. A failure stays on the tab as a retry row (`NewsFeedPager.apply`).
    private func fetchMoreNews(offset: Int, generation: Int) async {
        let ticker = tickerSymbol
        let outcome = await NewsFeedPager.fetchPage(screen: "Ticker", symbol: ticker, offset: offset) {
            try await stockRepository.getStockNews(
                ticker: ticker, limit: NewsFeedPager.serverPageSize, offset: offset
            )
        }
        let applied = newsPager.apply(outcome, offset: offset, generation: generation) {
            mapApiToUiArticle($0)
        }
        guard applied, case .page = outcome else { return }
        await enrichVisibleArticles()
    }

    /// Attempt enrichment with one retry on failure (3s delay between attempts)
    /// Returns the server's ANSWER (the last attempt's rows), or nil when the last attempt
    /// threw: only an answered batch is settled, from that answer (`NewsFeedPager.settleEnrichBatch`).
    private func attemptEnrichment(ticker: String, articleIds: [String], maxAttempts: Int = 2) async -> [StockNewsArticle]? {
        let sent = Set(articleIds)
        var answer: [StockNewsArticle]?
        for attempt in 1...maxAttempts {
            // The retry is a request too: none once the screen is gone (`screenDisappeared`).
            guard attempt == 1 || isScreenVisible else { break }
            do {
                let enrichResponse = try await stockRepository.enrichStockNews(
                    ticker: ticker,
                    articleIds: articleIds
                )
                answer = enrichResponse.articles
                mergeEnrichment(enrichResponse.articles)

                // Only rows THIS answer summarised, among those sent: a sent row a first-page
                // merge marked while the batch was out says nothing about the answer.
                let enrichedCount = NewsFeedPager.summarisedIds(in: enrichResponse.articles, sent: sent).count
                if enrichedCount > 0 {
                    print("✅ TickerDetailVM: Attempt \(attempt) enriched \(enrichedCount) articles")
                    return answer
                } else if attempt < maxAttempts {
                    print("⚠️ TickerDetailVM: Attempt \(attempt) returned 0 enriched, retrying in 3s...")
                    try await Task.sleep(nanoseconds: 3_000_000_000)
                } else {
                    print("⚠️ TickerDetailVM: Enrichment returned 0 enriched after \(maxAttempts) attempts")
                }
            } catch {
                answer = nil
                if attempt < maxAttempts {
                    print("⚠️ TickerDetailVM: Enrichment attempt \(attempt) failed: \(error), retrying...")
                    try? await Task.sleep(nanoseconds: 3_000_000_000)
                } else {
                    print("⚠️ TickerDetailVM: Enrichment failed after \(maxAttempts) attempts: \(error)")
                }
            }
        }
        return answer
    }

    /// Called when the News tab becomes visible. Enriches the visible batch if
    /// the news list has already loaded; if it hasn't, `fetchStockNews` enriches
    /// on completion (it checks `selectedTab == .news`). One of the two always
    /// covers it, and the `isEnrichingNews` guard keeps them from doubling up.
    func newsTabAppeared() {
        Task { await enrichVisibleArticles() }
    }

    /// The screen is on screen (first shown, an article's full-screen cover closed, a pushed
    /// screen popped): enrichment may send again, and on the News tab the run the
    /// disappearance stopped starts over from the rows still unsummarised.
    func screenAppeared() {
        isScreenVisible = true
        guard selectedTab == .news else { return }
        Task { await enrichVisibleArticles() }
    }

    /// The screen left (popped or dismissed, or covered by an article, which fires this too):
    /// a running enrichment run sends no further batch or retry (`enrichVisibleArticles`).
    func screenDisappeared() {
        isScreenVisible = false
    }

    private func enrichVisibleArticles() async {
        // Re-entrancy guard: the tab-appear trigger, a just-completed fetch and a load-more
        // can race; without this two of them would send the same ids.
        guard !isEnrichingNews else {
            enrichAskedDuringRun = true
            return
        }
        isEnrichingNews = true
        defer { isEnrichingNews = false }

        // One pass per batch: a page the reader scrolled to while a batch was running is
        // picked up by the next pass (its own request returned at the guard above). An id is
        // sent once per run, or a row the model cannot enrich would loop on paid calls.
        var attempted: Set<String> = []
        while !Task.isCancelled {
            // Never once the screen is gone: a backlog (a fast fling through deep pages) kept
            // sending paid batches after a pop. `screenAppeared` starts a run again on return.
            // Later passes only while the News tab is still open.
            guard isScreenVisible, attempted.isEmpty || selectedTab == .news else { break }
            // At most `maxEnrichIds` per request (the routes refuse more than 50, the whole
            // batch); only the batch SENT is marked, so the rest go in the next pass.
            // This batch takes every row revealed so far; a trigger from here on is new.
            enrichAskedDuringRun = false
            let batch = newsPager.nextEnrichBatch(excluding: attempted)
            guard !batch.isEmpty else { break }
            attempted.formUnion(batch)
            let answer = await attemptEnrichment(ticker: tickerSymbol, articleIds: batch)
            // A batch that threw, or came back with nothing summarised, ends the run: the
            // next reveal asks again, instead of every remaining batch failing the same way.
            guard let answer,
                  newsPager.settleEnrichBatch(batch, answer: answer, screen: "Ticker", symbol: tickerSymbol)
            else {
                // A trigger that came while this batch was out (rows the reader just
                // revealed) returned at the guard above: take them now, once, instead of
                // leaving them bare until a trigger that may never come (review #7).
                // `attempted` keeps this run's rows out of the next batch.
                guard enrichAskedDuringRun else { break }
                continue
            }
        }
    }

    /// Only rows the backend actually enriched are marked processed; the rest stay
    /// retryable (`NewsFeedPager.mergeEnrichment`, shared by the five News tabs).
    private func mergeEnrichment(_ enrichedArticles: [StockNewsArticle]) {
        let actuallyEnriched = newsPager.mergeEnrichment(enrichedArticles)
        print("📰 TickerDetailVM: Merged \(actuallyEnriched)/\(enrichedArticles.count) truly enriched articles")
    }

    private func mapApiToUiArticle(_ article: StockNewsArticle) -> TickerNewsArticle? {
        // Drop rows with an unparseable/absent date instead of stamping them
        // `Date()` (now) — that floated stale news to the top as "Just now" and
        // diverged from the Updates screen, which drops such rows.
        guard let published = article.publishedAt.flatMap({ parseDate($0) }) else {
            return nil
        }
        // Drop a title-less row, exactly as the Updates feed does
        // (NewsArticle.init? guards `!headline.isEmpty`). The same shared cache
        // row would otherwise render as a blank card here but be omitted on
        // Updates — a cross-screen parity break.
        guard !article.title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        else { return nil }

        return TickerNewsArticle(
            apiId: article.id,
            headline: article.title,
            source: NewsSource(
                name: article.source ?? "Unknown",
                iconName: nil,
                logoURL: article.sourceLogoUrl.flatMap { URL(string: $0) }
            ),
            sentiment: mapSentiment(article.sentiment),
            publishedAt: published,
            thumbnailName: nil,
            imageURL: article.imageUrl.flatMap { URL(string: $0) },
            relatedTickers: article.relatedTickers ?? [],
            // Only real AI bullets drive the expanded takeaways — no raw-summary
            // pseudo-bullet, so an un-enriched article is flat on BOTH screens
            // until enrichment lands (parity with the Updates feed).
            summaryBullets: article.summaryBullets ?? [],
            articleURL: article.url.flatMap { URL(string: $0) },
            aiProcessed: article.aiProcessed ?? false,
            relatedTickerTypes: NewsTickerChip.routableTypes(article.relatedTickerTypes)
        )
    }

    /// nil ⇒ no badge (un-enriched / unknown). Matches `NewsSentiment(backend:)`
    /// used on the Updates side so the same row renders the same badge (or none).
    private func mapSentiment(_ sentiment: String?) -> NewsSentiment? {
        NewsSentiment(backend: sentiment)
    }

    private func parseDate(_ dateString: String) -> Date? {
        // Try ISO 8601 first (e.g. "2026-03-08T12:06:00+00:00")
        let isoFormatter = ISO8601DateFormatter()
        isoFormatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = isoFormatter.date(from: dateString) { return date }
        isoFormatter.formatOptions = [.withInternetDateTime]
        if let date = isoFormatter.date(from: dateString) { return date }

        // Try "yyyy-MM-dd HH:mm:ss" (FMP raw format): New York wall-clock time, as the backend's
        // `market_hours.to_utc_instant` reads it. Read as UTC, such a headline was 4-5 hours off.
        let dateFormatter = DateFormatter()
        dateFormatter.locale = Locale(identifier: "en_US_POSIX")
        dateFormatter.timeZone = TimeZone(identifier: "America/New_York")
        dateFormatter.dateFormat = "yyyy-MM-dd HH:mm:ss"
        if let date = dateFormatter.date(from: dateString) { return date }

        // Try "yyyy-MM-dd" only: a bare day has no clock, so it is read at the phone's own
        // midnight, the zone `TickerNewsArticle.timeAgo` prints it in. At UTC midnight it
        // printed the day before on every phone west of UTC.
        dateFormatter.timeZone = TimeZone.current
        dateFormatter.dateFormat = "yyyy-MM-dd"
        return dateFormatter.date(from: dateString)
    }

    /// Pull-to-refresh. Must AWAIT the load: `loadTickerData()` is synchronous
    /// and fire-and-forget, so this used to return before any network work
    /// started — the spinner vanished instantly and each extra pull stacked
    /// another full load, with the six Financials sections racing to write the
    /// same @Published properties in no defined order.
    func refresh() async {
        // Drop this ticker's CLIENT-side cache first, or the gesture does no network
        // work at all: chart-events are cached for 24h against a process-lifetime
        // singleton, and the six Financials cards and analyst/sentiment/technical for
        // 30 minutes. Pull-to-refresh looked like it worked (the spinner ran, the
        // task awaited) and changed nothing. Backend caches still absorb the upstream
        // cost — this only bypasses the on-device copy.
        stockRepository.invalidate(symbol: tickerSymbol)
        // Pull-to-refresh: this first page replaces the feed. Every other load (the screen's
        // `.task` again after an article closes or a pushed screen pops) keeps the reader's place.
        newsPager.startOverOnNextFirstPage()
        // `loadTickerData()` JOINS a load still in flight (the same condition as its own
        // coalescer), and that load's news may have landed already (~1 s, while its slower
        // tabs run on for up to ~45 s): nothing would then load the first page this pull
        // asked for, and the mark would wait for the next re-appear to throw away the deep
        // pages the reader paged in since. Load the news here instead, unless a news load is
        // still in flight (`isNewsLoading`, until its first page is placed): that page takes the
        // mark, and a second request would double it.
        let joinsLoad = loadTask.map { !$0.isCancelled } ?? false
        // A pull that joins a load in flight re-fetches the overview too (the cache entry was
        // just dropped): joining alone re-requested nothing for the header or Key Statistics.
        refreshWantsOverview = true
        loadTickerData()
        if joinsLoad, !isNewsLoading {
            await fetchStockNews(tickerSymbol)
        }
        await loadTask?.value
        // The overview phase runs apart from `loadTask` (and may be a retry the coalescer
        // just started): the spinner waits for it too.
        _ = await overviewTask?.value
    }

    func toggleFavorite() {
        print("⭐ TickerDetailVM: toggleFavorite called — isFavorite was \(isFavorite)")
        // The user's intent now outranks any watchlist snapshot already in flight.
        favoriteToggleGeneration &+= 1
        let wasInWatchlist = isFavorite
        isFavorite.toggle() // optimistic UI update
        print("⭐ TickerDetailVM: isFavorite is now \(isFavorite)")

        Task { @MainActor in
            do {
                if wasInWatchlist {
                    try await APIClient.shared.request(
                        endpoint: .removeFromWatchlist(stockId: tickerSymbol)
                    )
                    print("✅ TickerDetailVM: Removed \(tickerSymbol) from watchlist")
                } else {
                    try await APIClient.shared.request(
                        endpoint: .addToWatchlist(stockId: tickerSymbol, assetType: "stock")
                    )
                    Analytics.shared.track(.watchlistAdded, ["ticker": .string(tickerSymbol)])
                    print("✅ TickerDetailVM: Added \(tickerSymbol) to watchlist")
                }

                // The server holds the change now — tell Tracking, Home and Updates.
                // Posted here, AFTER the request returned, and never on the optimistic flip
                // above: the receivers refetch, and a refetch keyed to the flip can overtake
                // the write and read the pre-toggle state (see
                // `PortfolioStore.watchlistDidChangeNotification`).
                PortfolioStore.announceWatchlistChange(
                    ticker: tickerSymbol, assetType: "stock",
                    added: !wasInWatchlist, source: .detailStar
                )
            } catch {
                // Revert AND tell the user. The revert was always right; the silence was the
                // bug — in a release build a star that fills in and empties again is
                // indistinguishable from the app deciding the tap never happened.
                isFavorite = wasInWatchlist
                AppActions.shared.reportMutationFailure(
                    error,
                    action: wasInWatchlist
                        ? "remove \(self.tickerSymbol) from your watchlist"
                        : "add \(self.tickerSymbol) to your watchlist",
                    signInFeature: "save this stock"
                )
            }
        }
    }

    private func checkWatchlistStatus() async {
        let generation = favoriteToggleGeneration
        do {
            let watchlist: [WatchlistItemDTO] = try await APIClient.shared.request(
                endpoint: .getWatchlist,
                responseType: [WatchlistItemDTO].self
            )
            // Discard a snapshot that raced with a tap: it may predate the user's write
            // and would revert their star with no error shown. A snapshot issued AFTER
            // the tap already reflects it, so it is applied normally.
            guard generation == self.favoriteToggleGeneration else {
                print("⏭️ TickerDetailVM: Watchlist snapshot discarded — user toggled during the fetch")
                return
            }
            self.isFavorite = watchlist.contains { $0.ticker.uppercased() == tickerSymbol.uppercased() }
            print("✅ TickerDetailVM: Watchlist check — \(tickerSymbol) isFavorite=\(isFavorite)")
        } catch {
            print("⚠️ TickerDetailVM: Watchlist check failed: \(error)")
            // Leave isFavorite as default false
        }
    }

    /// Lightweight DTO for decoding watchlist items (only need ticker field)
    private struct WatchlistItemDTO: Codable {
        let ticker: String
    }

    func handleWebsiteTap() {
        // The address the Website row SHOWS: the live model's (the overview, or its fallback,
        // whose profile is `stockDetail`'s), else the on-device snapshot's while that paints
        // the tab — the tap used to read only the live model, so on a snapshot paint it did
        // nothing at all. `profileLinkURL` refuses a placeholder ("N/A" opened https://N/A)
        // and an empty or host-less string.
        let shown = tickerData?.companyProfile.website ?? snapshotOverview?.companyProfile.website
        guard let url = profileLinkURL(shown) else {
            log.warning("website tap for \(self.tickerSymbol, privacy: .public): no usable address (\(shown ?? "none", privacy: .public)) — nothing opened")
            return
        }
        openExternal(url, into: &browserLink)
    }

    func handleRelatedTickerTap(_ ticker: RelatedTicker) {
        pendingTickerNavigation = ticker.symbol
    }

    func handleNewsArticleTap(_ article: TickerNewsArticle) {
        guard let url = article.articleURL else { return }
        openExternal(url, into: &browserLink)
    }

    func handleNewsExternalLink(_ article: TickerNewsArticle) {
        guard let url = article.articleURL else { return }
        openExternal(url, into: &browserLink)
    }

    /// A news card's related-ticker chip: where it goes, with the class the server gave it
    /// (an ETF chip used to open the equity screen). nil for this screen's own symbol. The
    /// screen pushes the answer; `pendingTickerNavigation` would drop the class.
    func handleNewsTickerTap(_ ticker: String) -> SearchSelection? {
        newsPager.tickerSelection(for: ticker, screenSymbol: tickerSymbol, assetType: .stock)
    }

    /// A suggestion chip FILLS the Ask bar (the bar already did, and focused it) and never sends:
    /// the user asks with return or the send arrow (owner 2026-12-21). An accidental tap on a
    /// chip therefore never costs a credit.
    func handleSuggestionTap(_ suggestion: TickerAISuggestion) {
        aiInputText = suggestion.text
    }

    func handleAISend() {
        guard !aiInputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        let query = aiInputText
        aiInputText = ""
        // No console line with the question: what a user asks is theirs, and a release build's
        // `print` lands in the device log.
        pendingAIQuery = query
    }

    /// Build context string from signal of confidence data for AI chat enrichment
    var signalOfConfidenceContext: String? {
        guard let data = signalOfConfidenceData else { return nil }
        var parts: [String] = []
        // 2026-12-21 (FIN-STATE-2): FMP's buyback figure could not be checked against the
        // filing (it can be employee tax withholding): no total or buyback yield, and the
        // chat tool's own words. The dividend yield needs no buyback figure, so it stays.
        let buybacksUnchecked = signalOfConfidenceBuybacksUnchecked
        if buybacksUnchecked, data.summary.yieldsKnown {
            parts.append("Dividend Yield: \(String(format: "%.1f", data.summary.dividendYield))%.")
        } else {
            parts.append(data.summary.formattedSummary)
        }
        if buybacksUnchecked {
            parts.append(Self.buybacksUncheckedContextLine)
        }
        // `shareCountDescription` says "not reported" when `shareCountChangeKnown` is false
        // (fewer than two measured share counts) — the 0.0 placeholder is never narrated as
        // "Share count unchanged".
        parts.append(data.summary.shareCountDescription)
        // The card's chart dates the change; as bare text it read as a trailing year.
        if data.summary.shareCountChangeKnown, let window = Self.shareCountChangeWindow(data) {
            parts.append("The share count change is measured from \(window.from) to \(window.to).")
        }
        // From the SUMMARY, unconditionally: `dividendInfo` is nil for every non-payer
        // (AMZN, NFLX, BRK-B), so reading the verdict from it dropped the buyback status
        // for exactly the biggest repurchasers. The summary already falls back to the
        // dividend block for an older backend.
        //
        // Unknown yields (2026-12-20): `formattedSummary` already says so, and no status graded
        // from them is narrated. Dilution is graded from the share count alone, so it stands.
        guard data.summary.yieldsKnown else {
            if data.summary.buybackStatus.isDiluting {
                parts.append("Buyback Status: \(data.summary.buybackStatus.rawValue)")
            }
            return parts.joined(separator: " ")
        }
        // 2026-12-21 (FIN-STATE-2): an unchecked buyback figure grades no status from its
        // yield; dilution rests on the share count alone, so it still stands.
        if !buybacksUnchecked || data.summary.buybackStatus.isDiluting {
            parts.append("Buyback Status: \(data.summary.buybackStatus.rawValue)")
        }
        if let info = data.dividendInfo {
            parts.append("Dividend Status: \(info.status.rawValue)")
            // The card's own label, named by the window the average really spans ("Avg
            // Dividend Yield (2Y)" for "8Q"; window-neutral for an older payload). This line
            // used to tell Cay AI "5Y Avg Yield" over at most two years of data.
            parts.append("\(info.averageYieldLabel): \(info.formattedYield)")
        }
        return parts.joined(separator: " ")
    }

    /// 2026-12-21 (FIN-STATE-2): what Cay AI is told when FMP's buyback figure could not be
    /// checked against the company's filing — the chat tool's own words for the same build
    /// (`chat_financials_tool.py`, `buyback_unchecked`).
    private static let buybacksUncheckedContextLine =
        "Buybacks: could not be checked against the company's filing in this build - do not state a buyback figure or a buyback yield, and never treat buybacks as zero."

    /// 2026-12-21 (SOC-IOS-6): the quarters the share-count change spans. The server's own
    /// window first (`share_count_change_from` / `_to`): its newest displayed count can be a
    /// chart-only EPS estimate the change never reached. An older payload falls back to the
    /// REPORTED counts on the chart, never an estimated one. nil when neither is known.
    private static func shareCountChangeWindow(_ data: SignalOfConfidenceSectionData) -> (from: String, to: String)? {
        let from = data.summary.shareCountChangeFrom?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let to = data.summary.shareCountChangeTo?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if !from.isEmpty, !to.isEmpty { return (from, to) }
        let counted = data.dataPoints.filter { ($0.sharesOutstanding ?? 0) > 0 && !$0.sharesEstimated }
        guard let first = counted.first, let last = counted.last else { return nil }
        return (first.period, last.period)
    }

    func updateChartRange(_ range: ChartTimeRange) {
        selectedChartRange = range
        // Chart data fetching is handled by the Combine $selectedChartRange observer
    }

    // MARK: - Chart Data Fetching

    /// Fetches the bars for `range` and the CURRENT interval / extended-hours flag. Shared by
    /// the range / interval / extended-hours sinks, the overview's catch-up refetch, the
    /// fallback load and the 30 s chart refresh.
    /// `reportFailure: false` is the first-paint follow-up after core: a failed or empty
    /// answer is only logged, because the full overview still in flight owns the chart's
    /// error state (it writes this range's bars or reports the failure itself).
    private func fetchChartData(_ ticker: String, range: ChartTimeRange, reportFailure: Bool = true) async {
        let rangeString = range.rawValue  // e.g. "3M", "1Y", "1D"
        chartRequestGen += 1
        let gen = chartRequestGen
        // What these bars are FOR, captured before the await: the stamps describe the
        // request, never the pill at landing time.
        let requestedInterval = chartSettings.selectedInterval
        let intervalString = requestedInterval.rawValue
        let useExtendedHours = chartSettings.showExtendedHours && chartSettings.selectedInterval.isIntraday
        let requested = ChartBarsStamp(range: range, interval: requestedInterval, extendedHours: useExtendedHours)
        let requestedAt = Date()
        inFlightChartFetch = (requested, gen)
        defer { if inFlightChartFetch?.gen == gen { inFlightChartFetch = nil } }
        // A failed selection is on screen and the pills just moved on: re-render, so
        // `chartPlaceholder` turns from the error into the shimmer. The interval and the
        // session live in the nested `chartSettings`, whose changes do not re-render the
        // screen on their own (a range tap does, through `selectedChartRange`).
        if chartLoadFailed, requested != lastChartStamp { objectWillChange.send() }
        log.debug("fetching chart for \(ticker, privacy: .public) range=\(rangeString, privacy: .public) interval=\(intervalString, privacy: .public) ext=\(useExtendedHours)")
        do {
            let chartResponse = try await stockRepository.getStockChart(ticker: ticker, range: rangeString, interval: intervalString, extendedHours: useExtendedHours)
            // Drop a stale chart response so rapid range/interval switching can't
            // apply a chart for a no-longer-selected range (last-write-wins).
            guard gen == self.chartRequestGen else { return }
            let pricePoints = chartResponse.prices
            log.debug("got \(pricePoints.count) chart bars for \(ticker, privacy: .public) range=\(rangeString, privacy: .public)")
            guard !pricePoints.isEmpty else {
                guard reportFailure else {
                    log.warning("advisory chart read (first paint or today's-candle re-read) for \(ticker, privacy: .public) range=\(rangeString, privacy: .public) came back empty — keeping the overview's bars")
                    return
                }
                // An empty answer is not a failed load: the canvas says "No chart data".
                chartFetchFailed(requested, ticker: ticker, reason: "no bars", failed: false)
                return
            }
            writeChartBars(pricePoints, stamp: requested, failed: false)
            noteChartFetched(at: requestedAt)
        } catch {
            // A superseded request's failure says nothing about the bars a newer one wrote.
            guard gen == self.chartRequestGen else {
                log.debug("superseded chart fetch for \(ticker, privacy: .public) range=\(rangeString, privacy: .public) failed: \(String(describing: error), privacy: .public)")
                return
            }
            // APIClient wraps cancellation into `.networkError`: a cancelled timer tick is
            // not a failed load.
            guard !Task.isCancelled else { return }
            guard reportFailure else {
                log.warning("advisory chart read (first paint or today's-candle re-read) for \(ticker, privacy: .public) range=\(rangeString, privacy: .public) failed — keeping the overview's bars: \(String(describing: error), privacy: .public)")
                return
            }
            chartFetchFailed(requested, ticker: ticker, reason: String(describing: error), failed: true)
        }
    }

    /// A chart fetch for `requested` failed (`failed`) or came back empty.
    ///
    /// When the bars on screen are ALREADY for `requested` (a 30 s tick, a pull-to-refresh,
    /// 1D→1W→1D before the 1W bars landed) they stay: a blip is no reason to blank a good
    /// chart. When they are for ANOTHER range / interval / session — the user just switched
    /// — they must not stay under the new pill: the chart is emptied and stamped with the
    /// request, and `chartPlaceholder` says why. Judged on the stamp rather than on who
    /// asked, so a timer tick that superseded the user's own fetch is held to the same rule.
    private func chartFetchFailed(_ requested: ChartBarsStamp, ticker: String, reason: String, failed: Bool) {
        let what = "\(requested.range.rawValue)/\(requested.interval.rawValue) ext=\(requested.extendedHours)"
        let shownBars = tickerData?.chartPricePoints ?? coreData?.chartPricePoints ?? []
        if lastChartStamp == requested, !shownBars.isEmpty {
            log.warning("chart fetch for \(ticker, privacy: .public) \(what, privacy: .public) failed (\(reason, privacy: .public)) — keeping the bars on screen")
            return
        }
        let shown = lastChartStamp.map { "\($0.range.rawValue)/\($0.interval.rawValue)" } ?? "no"
        log.error("chart fetch for \(ticker, privacy: .public) \(what, privacy: .public) failed (\(reason, privacy: .public)) — clearing \(shown, privacy: .public) bars from under the new selection")
        writeChartBars([], stamp: requested, failed: failed)
    }

    /// Puts `bars` on whichever model the screen draws its chart from (the full one, else the
    /// fast core) and records the write. Neither model yet → nothing draws them; dropped.
    private func writeChartBars(_ bars: [StockPricePoint], stamp: ChartBarsStamp, failed: Bool) {
        // A same-stamp refresh that changed nothing (a quiet 30 s tick): no write, so no
        // screen re-render and no series rebuild. The loader already holds these exact bars.
        if stamp == lastChartStamp, failed == chartLoadFailed,
           (tickerData?.chartPricePoints ?? coreData?.chartPricePoints) == bars {
            return
        }
        if var currentData = self.tickerData {
            currentData.chartPricePoints = bars
            self.tickerData = currentData
        } else if var core = self.coreData {
            // Still on the fast-core placeholder (full overview not in yet):
            // keep its chart in sync with the selected range pill so a range
            // change during this window isn't silently dropped.
            core.chartPricePoints = bars
            self.coreData = core
        } else {
            return
        }
        recordChartWrite(bars, stamp: stamp, failed: failed)
    }

    /// EVERY write of the chart bars ends here: the stamps the chart maps them by, the
    /// history loader's contiguous store, and `chartDataVersion` — bumped only when the
    /// stamp differs from the previous write's, or when bars arrive for a stamp whose last
    /// write had none (core carries no daily bars, so a remembered 3M opens on an EMPTY
    /// 3M write and then the full overview's 3M bars: the chart committed its window over
    /// zero bars, and without the bump it kept that 10-bar minimum instead of the range's
    /// default window).
    private func recordChartWrite(_ bars: [StockPricePoint], stamp: ChartBarsStamp, failed: Bool = false) {
        if chartDataRange != stamp.range { chartDataRange = stamp.range }
        if chartDataInterval != stamp.interval { chartDataInterval = stamp.interval }
        if chartLoadFailed != failed { chartLoadFailed = failed }
        chartHistory.absorb(bars, symbol: tickerSymbol, range: stamp.range, interval: stamp.interval, extendedHours: stamp.extendedHours)
        let firstBarsForStamp = !bars.isEmpty && !lastChartWriteHadBars
        lastChartWriteHadBars = !bars.isEmpty
        guard stamp != lastChartStamp || firstBarsForStamp else { return }
        lastChartStamp = stamp
        chartDataVersion += 1
    }

    /// The (range, interval, extended hours) the pills ask for right now.
    private var selectedChartStamp: ChartBarsStamp {
        let currentExtended = self.chartSettings.showExtendedHours && self.chartSettings.selectedInterval.isIntraday
        return ChartBarsStamp(range: selectedChartRange, interval: chartSettings.selectedInterval, extendedHours: currentExtended)
    }

    /// What the chart frame shows while it has NO bars (`TickerChartView` draws it only then).
    /// - A fetch for the selection on the pills failed: say so, instead of keeping the
    ///   previous range's bars under the new pill.
    /// - That failure is for an earlier selection: the pills have moved on and every pill
    ///   change fetches, so the current request is on its way — a shimmer, not a stale error.
    /// - Otherwise: the fast core carries bars on 1D/1W only, and the screen can OPEN on a
    ///   remembered 3M+ — so the frame would sit empty for the 2–5 s until the full overview
    ///   lands. Gated on `isLoading` so a failed load never leaves a shimmer that cannot
    ///   resolve (nil → the canvas's own "No chart data").
    var chartPlaceholder: ChartPlaceholder? {
        if chartLoadFailed {
            return lastChartStamp == selectedChartStamp ? ChartPlaceholder.note("Couldn't load this range") : .loading
        }
        return isLoading ? .loading : nil
    }

    /// The chart is panning toward its left floor (or the user tapped Retry on its marker).
    func loadOlderChartBars(userInitiated: Bool) {
        chartHistory.requestOlder(force: userInitiated)
    }

    /// The 1D chart's dashed baseline: the previous session's close. Neither stock payload
    /// carries a `previous_close`, but both carry the quote's price and day change, and the
    /// quote's change IS price − previous close — the same derivation the ETF / index /
    /// crypto models use (`chartPreviousClose`). nil when the change is unknown (the 0.0
    /// placeholder would put the baseline ON the price). The model the header shows decides
    /// (full, else core — never a stale core under the full model), then the fallback
    /// path's quote. `stockQuote` alone used to feed this, and it is set only on the
    /// overview-failed fallback, so the baseline fell back to the first bar every time.
    var chartPreviousClose: Double? {
        func derived(price: Double, change: Double) -> Double? {
            let close = price - change
            return close.isFinite && close > 0 ? close : nil
        }
        // Pre-market on the Extended Hours view, the 1D window is the NEW day's pre-09:30 bars
        // while the quote still describes the last session (price = its close, change = its
        // move), so price − change is the close from two sessions back. That day's reference
        // is the last close, which is the quote's price itself (stock-chart-3).
        if chartShowsOnlyTodaysPreMarket {
            let price = tickerData?.currentPrice ?? coreData?.currentPrice ?? 0
            if price.isFinite && price > 0 { return price }
        }
        if let data = tickerData {
            if data.changeKnown, let close = derived(price: data.currentPrice, change: data.priceChange) {
                return close
            }
        } else if let core = coreData, core.changeKnown,
                  let close = derived(price: core.currentPrice, change: core.priceChange) {
            return close
        }
        return stockQuote?.previousClose
    }

    /// The header still holds a pre-open quote, and the intraday bars on screen end on TODAY
    /// (New York) with every bar of today before 09:30: the 1D chart is drawing a session the
    /// quote has not reached yet. Pre-market that is always so. From 09:30 it lasts until a
    /// quote read AFTER the open lands (`headerPriceAsOf`, already lowered by the server's
    /// quote-cache slack): the clock alone switched the baseline at 09:30:00 back to the close
    /// from two sessions back for up to a poll and a cache (fix-pass review of stock-chart-3).
    /// Never at night: the 1D chart then still draws the previous session.
    private var chartShowsOnlyTodaysPreMarket: Bool {
        switch MarketHoursUtil.liveSessionStatus() {
        case .preMarket?:
            break
        case .open?:
            guard let asOf = headerPriceAsOf else { return false }
            // A trading day's own session day starts at its 09:30 open (`numbersSessionDay`).
            let readSession: String = MarketHoursUtil.etDayKey(at: MarketHoursUtil.numbersSessionDay(at: asOf))
            guard readSession != MarketHoursUtil.etDayKey() else { return false }
        default:
            return false
        }
        guard (chartDataInterval ?? chartSettings.selectedInterval).isIntraday else { return false }
        let bars: [StockPricePoint] = tickerData?.chartPricePoints ?? coreData?.chartPricePoints ?? []
        let today: String = MarketHoursUtil.etDayKey()
        guard let newest = bars.last, newest.date.hasPrefix(today) else { return false }
        for bar in bars.reversed() {
            guard bar.date.hasPrefix(today) else { break }
            guard let minute = Self.etMinuteOfDay(bar.date),
                  minute < MarketHoursUtil.regularOpenMinuteOfDay else { return false }
        }
        return true
    }

    /// "yyyy-MM-dd HH:mm[:ss]" (an ET wall-clock stamp) → minutes since midnight; nil for a
    /// date-only or malformed stamp.
    nonisolated static func etMinuteOfDay(_ stamp: String) -> Int? {
        let parts = stamp.split(separator: " ")
        guard parts.count == 2 else { return nil }
        let clock = parts[1].split(separator: ":")
        guard clock.count >= 2, let hour = Int(clock[0]), let minute = Int(clock[1]),
              (0..<24).contains(hour), (0..<60).contains(minute) else { return nil }
        return hour * 60 + minute
    }

    /// The confirmed delisting the screen shows, or nil. The model the header shows decides —
    /// the full one once it has landed, else the fast core — exactly as `chartPreviousClose`
    /// does. Never an OR of the two: the core is not rewritten once the full model exists, so
    /// a stale core would keep the label through every refresh.
    var delisting: DelistedListing? {
        if let data = tickerData { return data.delisting }
        return coreData?.delisting
    }

    // MARK: - Build TickerDetailData from API

    private func buildTickerDetailData() -> TickerDetailData {
        // The first source with a finite, positive price, and the change from THAT source
        // (`fallbackHeaderSource`). `runOverviewPhase` builds only when one exists, so the
        // `?? 0` below is never drawn.
        let header = Self.fallbackHeaderSource(quote: stockQuote, detail: stockDetail)
        let price = header?.price ?? 0
        let rawChange = header?.change
        let rawChangePercent = header?.changePercent
        let change = rawChange ?? 0
        let changePercent = rawChangePercent ?? 0
        // Same `*_known` rule as the overview payload: neither source carried a change →
        // the 0 above is a placeholder, and the header must say "—", not "+0.00 (+0.00%)".
        let changeKnown = rawChange != nil || rawChangePercent != nil
        let companyName = stockDetail?.companyName ?? tickerSymbol

        print("🔧 buildTickerDetailData: symbol=\(tickerSymbol), companyName=\(companyName), price=\(price), change=\(change)")

        // Build key statistics from real data
        let keyStats = buildKeyStatistics()
        let keyStatsGroups = buildKeyStatisticsGroups()

        // Build sector/industry from API data
        let sectorIndustry = SectorIndustryInfo(
            sector: stockDetail?.sector ?? "N/A",
            industry: stockDetail?.industry ?? "N/A",
            sectorPerformance: 0.0,   // Not available on this path — and SAID so below
            industryRank: "--",       // Not available from current API
            sectorPerformanceKnown: false
        )

        // Build company profile from API data
        let hq: String = {
            if let city = stockDetail?.city, let state = stockDetail?.state {
                return "\(city), \(state)"
            }
            return stockDetail?.country ?? "N/A"
        }()
        let companyProfile = CompanyProfile(
            description: stockDetail?.description ?? "No description available.",
            ceo: stockDetail?.ceo ?? "N/A",
            founded: stockDetail?.ipoDate ?? "N/A",
            employees: stockDetail?.fullTimeEmployees ?? 0,
            headquarters: hq,
            website: stockDetail?.website ?? "N/A",
            sector: stockDetail?.sector ?? "N/A",
            industry: stockDetail?.industry ?? "N/A",
            sectorPerformance: 0.0,
            sectorPerformanceKnown: false
        )

        // Determine market status based on current time
        let marketStatus = determineMarketStatus()

        // Keep the bars already on screen — the previous full model's, else the fast core's
        // (whose stamp `lastChartStamp` already records) — otherwise empty (fetched
        // separately). Starting from [] blanked a chart core had already painted.
        let existingChart = self.tickerData?.chartPricePoints ?? self.coreData?.chartPricePoints ?? []

        return TickerDetailData(
            symbol: tickerSymbol,
            companyName: companyName,
            currentPrice: price,
            priceChange: change,
            priceChangePercent: changePercent,
            changeKnown: changeKnown,
            marketStatus: marketStatus,
            chartPricePoints: existingChart,
            keyStatistics: keyStats,
            keyStatisticsGroups: keyStatsGroups,
            performancePeriods: [],   // Honest empty — never seed .sampleData (fabricated
            snapshots: [],            // data would render as THIS ticker's real figures on
            sectorIndustry: sectorIndustry,
            companyProfile: companyProfile,
            relatedTickers: [],       // the /overview-failed fallback path). Sections hide when empty.
            benchmarkSummary: nil,                              // No API backing yet
            // `GET /stocks/{t}` and `/quote` carry the listing keys too, so the overview-failed
            // path still labels a delisted listing. The fast core is the last resort: it was
            // painted before this build, and is never re-applied once this model exists.
            delisting: stockDetail?.delisting ?? stockQuote?.delisting ?? coreData?.delisting
        )
    }

    // MARK: - Build Key Statistics

    private func buildKeyStatistics() -> [KeyStatistic] {
        var stats: [KeyStatistic] = []

        // Open
        if let open = stockQuote?.open {
            stats.append(KeyStatistic(label: "Open", value: String(format: "%.2f", open)))
        } else {
            stats.append(KeyStatistic(label: "Open", value: "--"))
        }

        // Previous Close
        if let prevClose = stockQuote?.previousClose {
            stats.append(KeyStatistic(label: "Previous Close", value: String(format: "%.2f", prevClose)))
        } else {
            stats.append(KeyStatistic(label: "Previous Close", value: "--"))
        }

        // Day High
        if let high = stockQuote?.high {
            stats.append(KeyStatistic(label: "Day High", value: String(format: "%.2f", high)))
        } else {
            stats.append(KeyStatistic(label: "Day High", value: "--"))
        }

        // Day Low
        if let low = stockQuote?.low {
            stats.append(KeyStatistic(label: "Day Low", value: String(format: "%.2f", low)))
        } else {
            stats.append(KeyStatistic(label: "Day Low", value: "--"))
        }

        // Volume
        if let volume = stockQuote?.volume ?? stockDetail?.volume {
            stats.append(KeyStatistic(label: "Volume", value: formatLargeNumber(volume)))
        } else {
            stats.append(KeyStatistic(label: "Volume", value: "--"))
        }

        // Avg Volume
        if let avgVol = stockDetail?.avgVolume {
            stats.append(KeyStatistic(label: "Avg. Volume (3M)", value: formatLargeNumber(avgVol)))
        } else {
            stats.append(KeyStatistic(label: "Avg. Volume (3M)", value: "--"))
        }

        // Market Cap
        if let marketCap = stockDetail?.marketCap {
            stats.append(KeyStatistic(label: "Market Cap", value: formatMarketCap(marketCap)))
        } else {
            stats.append(KeyStatistic(label: "Market Cap", value: "--"))
        }

        // 52-Week High
        if let high52 = stockDetail?.high52Week {
            stats.append(KeyStatistic(label: "52-Week High", value: String(format: "%.2f", high52)))
        } else {
            stats.append(KeyStatistic(label: "52-Week High", value: "--"))
        }

        // 52-Week Low
        if let low52 = stockDetail?.low52Week {
            stats.append(KeyStatistic(label: "52-Week Low", value: String(format: "%.2f", low52)))
        } else {
            stats.append(KeyStatistic(label: "52-Week Low", value: "--"))
        }

        // P/E from quote
        if let pe = stockQuote?.pe, pe > 0 {
            stats.append(KeyStatistic(label: "P/E (TTM)", value: String(format: "%.2f", pe)))
        } else {
            stats.append(KeyStatistic(label: "P/E (TTM)", value: "--"))
        }

        // EPS from quote
        if let eps = stockQuote?.eps {
            stats.append(KeyStatistic(label: "EPS (TTM)", value: String(format: "%.2f", eps)))
        } else {
            stats.append(KeyStatistic(label: "EPS (TTM)", value: "--"))
        }

        // Beta from profile
        if let beta = stockDetail?.beta {
            stats.append(KeyStatistic(label: "Beta", value: String(format: "%.2f", beta)))
        } else {
            stats.append(KeyStatistic(label: "Beta", value: "--"))
        }

        // Dividend from profile
        if let lastDiv = stockDetail?.lastDiv, lastDiv > 0, let price = stockQuote?.price ?? stockDetail?.price, price > 0 {
            // FMP lastDiv is already annualized
            let divYield = (lastDiv / price) * 100
            stats.append(KeyStatistic(label: "Dividends", value: String(format: "%.2f (%.2f%%)", lastDiv, divYield)))
        } else {
            stats.append(KeyStatistic(label: "Dividends", value: "--"))
        }

        return stats
    }

    // MARK: - Build Key Statistics Groups

    private func buildKeyStatisticsGroups() -> [KeyStatisticsGroup] {
        // Column 1: Price & Volume (quote primary, profile fallback)
        let priceVolumeStats: [KeyStatistic] = [
            KeyStatistic(
                label: "Open",
                value: stockQuote?.open != nil ? String(format: "%.2f", stockQuote!.open!) : "--"
            ),
            KeyStatistic(
                label: "Previous Close",
                value: stockQuote?.previousClose != nil ? String(format: "%.2f", stockQuote!.previousClose!) : "--"
            ),
            KeyStatistic(
                label: "Volume",
                value: {
                    if let vol = stockQuote?.volume ?? stockDetail?.volume {
                        return formatLargeNumber(vol)
                    }
                    return "--"
                }()
            ),
            KeyStatistic(
                label: "Avg. Volume (3M)",
                value: {
                    if let avgVol = stockQuote?.avgVolume ?? stockDetail?.avgVolume {
                        return formatLargeNumber(avgVol)
                    }
                    return "--"
                }()
            ),
            KeyStatistic(
                label: "Market Cap",
                value: {
                    if let cap = stockDetail?.marketCap ?? stockQuote?.marketCap {
                        return formatMarketCap(cap)
                    }
                    return "--"
                }()
            )
        ]

        // Column 2: Day Range & 52-Week
        let rangeStats: [KeyStatistic] = [
            KeyStatistic(
                label: "Day High",
                value: stockQuote?.high != nil ? String(format: "%.2f", stockQuote!.high!) : "--"
            ),
            KeyStatistic(
                label: "Day Low",
                value: stockQuote?.low != nil ? String(format: "%.2f", stockQuote!.low!) : "--"
            ),
            KeyStatistic(
                label: "52-Week High",
                value: {
                    if let h = stockDetail?.high52Week ?? stockQuote?.yearHigh {
                        return String(format: "%.2f", h)
                    }
                    return "--"
                }()
            ),
            KeyStatistic(
                label: "52-Week Low",
                value: {
                    if let l = stockDetail?.low52Week ?? stockQuote?.yearLow {
                        return String(format: "%.2f", l)
                    }
                    return "--"
                }()
            ),
            KeyStatistic(
                label: "52-Week % Range",
                value: {
                    let h = stockDetail?.high52Week ?? stockQuote?.yearHigh
                    let l = stockDetail?.low52Week ?? stockQuote?.yearLow
                    if let high = h, let low = l, low > 0 {
                        let pctRange = ((high - low) / low) * 100
                        return String(format: "%.2f%%", pctRange)
                    }
                    return "--"
                }()
            )
        ]

        // Column 3: Valuation (quote + profile)
        let peValue: String = {
            if let pe = stockQuote?.pe, pe > 0 { return String(format: "%.2f", pe) }
            return "--"
        }()
        let epsValue: String = {
            if let eps = stockQuote?.eps { return String(format: "%.2f", eps) }
            return "--"
        }()
        let betaValue: String = {
            if let beta = stockDetail?.beta { return String(format: "%.2f", beta) }
            return "--"
        }()
        let divValue: String = {
            if let lastDiv = stockDetail?.lastDiv, lastDiv > 0,
               let price = stockQuote?.price ?? stockDetail?.price, price > 0 {
                // FMP lastDiv is already annualized
                let divYield = (lastDiv / price) * 100
                return String(format: "%.2f (%.2f%%)", lastDiv, divYield)
            }
            return "--"
        }()
        let peFwdValue: String = {
            if let peFwd = stockDetail?.peForward, peFwd > 0 { return String(format: "%.2f", peFwd) }
            return "--"
        }()
        let valuationStats: [KeyStatistic] = [
            KeyStatistic(label: "P/E (TTM)", value: peValue),
            KeyStatistic(label: "P/E (FWD)", value: peFwdValue),
            KeyStatistic(label: "EPS (TTM)", value: epsValue),
            KeyStatistic(label: "Dividends", value: divValue),
            KeyStatistic(label: "Beta", value: betaValue)
        ]

        // Column 4: Shares & Ownership
        let sharesValue: String = {
            if let shares = stockQuote?.sharesOutstanding { return formatLargeNumber(shares) }
            return "--"
        }()
        // These three ownership fields arrive ALREADY percent-scaled (0–100) from
        // GET /stocks/{ticker}: short_percent_float = spf*100, percent_insiders =
        // 100 − freeFloat (freeFloat is 0–100, verified live: AAPL 99.83), and
        // percent_institutional = ownershipPercent (verified live: AAPL 63.49). The
        // old `value < 1 ? value*100 : value` heuristic assumed a FRACTION and thus
        // 100x-inflated every sub-1% value — AAPL's 0.17% insiders rendered as 17%,
        // a 0.83% short float as 83%. Format the percent directly, no scaling.
        let shortFloatValue: String = {
            if let sp = stockDetail?.shortPercentFloat {
                return String(format: "%.2f%%", sp)
            }
            return "N/A"
        }()
        let floatValue: String = {
            if let f = stockDetail?.floatShares { return formatLargeNumber(f) }
            return "--"
        }()
        let insiderValue: String = {
            if let ins = stockDetail?.percentInsiders {
                return String(format: "%.2f%%", ins)
            }
            return "--"
        }()
        let instValue: String = {
            if let inst = stockDetail?.percentInstitutional {
                return String(format: "%.2f%%", inst)
            }
            return "--"
        }()
        let ownershipStats: [KeyStatistic] = [
            KeyStatistic(label: "Short % of Float", value: shortFloatValue),
            KeyStatistic(label: "Shares Outstanding", value: sharesValue),
            KeyStatistic(label: "Float", value: floatValue),
            KeyStatistic(label: "% Held by Insiders", value: insiderValue),
            KeyStatistic(label: "% Held Inst.", value: instValue)
        ]

        return [
            KeyStatisticsGroup(statistics: priceVolumeStats),
            KeyStatisticsGroup(statistics: rangeStats),
            KeyStatisticsGroup(statistics: valuationStats),
            KeyStatisticsGroup(statistics: ownershipStats)
        ]
    }

    // MARK: - Market Status

    /// The badge for the fallback model (no `/overview`, so no server `market_status`), by the
    /// server's own rule (`market_status_fields`): the session from `MarketHoursUtil`, holidays
    /// and 13:00 half-days included, else the LAST REAL CLOSE with its own clock and label.
    ///
    /// This was a weekday-and-hour copy that knew neither holidays nor half-days, and stamped
    /// every close as `now`, "4:00 PM EST": a Saturday close that never happened, 4:00 PM for a
    /// 13:00 bell, and EST while New York was on EDT.
    private func determineMarketStatus() -> MarketStatus {
        let now = Date()
        if let session = MarketHoursUtil.liveSessionStatus(at: now) {
            return session
        }
        // The last real close, its bell and its label: the same line the response mappings
        // fall back to.
        return MarketStatus.lastRegularClosed(before: now)
    }

    // MARK: - Number Formatting Helpers

    private func formatLargeNumber(_ value: Double) -> String {
        if value >= 1_000_000_000 {
            return String(format: "%.2fB", value / 1_000_000_000)
        } else if value >= 1_000_000 {
            return String(format: "%.2fM", value / 1_000_000)
        } else if value >= 1_000 {
            return String(format: "%.1fK", value / 1_000)
        }
        return String(format: "%.0f", value)
    }

    private func formatMarketCap(_ value: Double) -> String {
        if value >= 1_000_000_000_000 {
            return String(format: "$%.2fT", value / 1_000_000_000_000)
        } else if value >= 1_000_000_000 {
            return String(format: "$%.2fB", value / 1_000_000_000)
        } else if value >= 1_000_000 {
            return String(format: "$%.2fM", value / 1_000_000)
        }
        return String(format: "$%.0f", value)
    }

    // MARK: - Analysis Tab Handlers

    func handleAnalystRatingsMore() {
        print("Analyst ratings more options for \(tickerSymbol)")
    }

    func handleSentimentMore() {
        print("Sentiment analysis more options for \(tickerSymbol)")
    }

    func handleTechnicalDetail() {
        print("Technical analysis detail for \(tickerSymbol)")
    }

    // MARK: - Financials Tab Handlers

    func handleEarningsDetail() {
        print("Earnings detail for \(tickerSymbol)")
    }

    func handleGrowthDetail() {
        print("Growth detail for \(tickerSymbol)")
    }

    func handleProfitPowerDetail() {
        print("Profit power detail for \(tickerSymbol)")
    }

    func handleSignalOfConfidenceDetail() {
        print("Signal of confidence detail for \(tickerSymbol)")
    }

    func handleRevenueBreakdownDetail() {
        print("Revenue breakdown detail for \(tickerSymbol)")
    }

    func handleHealthCheckDetail() {
        print("Health check detail for \(tickerSymbol)")
    }

    // MARK: - Computed Properties (prefer live API data over sample data)

    var formattedPrice: String {
        // Prefer tickerData (from overview endpoint), then fallback to separate API data
        if let data = tickerData, data.currentPrice > 0 {
            return data.formattedPrice
        }
        if let price = stockQuote?.price ?? stockDetail?.price {
            return String(format: "$%.2f", price)
        }
        return "--"
    }

    var formattedChange: String {
        if let data = tickerData {
            return data.formattedChange
        }
        if let change = stockQuote?.change ?? stockDetail?.change {
            let sign = change >= 0 ? "+" : ""
            return "\(sign)\(String(format: "%.2f", change))"
        }
        return "--"
    }

    var formattedChangePercent: String {
        if let data = tickerData {
            return data.formattedChangePercent
        }
        if let percent = stockQuote?.changePercent {
            let sign = percent >= 0 ? "+" : ""
            return "(\(sign)\(String(format: "%.2f", percent))%)"
        }
        return "--"
    }

    var isPositive: Bool {
        if let data = tickerData {
            return data.isPositive
        }
        if let change = stockQuote?.change ?? stockDetail?.change {
            return change >= 0
        }
        return true
    }

    var chartData: [Double] {
        tickerData?.chartData ?? []
    }

    var chartPricePoints: [StockPricePoint] {
        tickerData?.chartPricePoints ?? []
    }

    /// The Overview's valuation ("Price") snapshot, re-used by the Analysis tab's
    /// Valuation Meter so both tabs show ONE rating. nil until the overview lands.
    var valuationSnapshot: SnapshotItem? {
        tickerData?.snapshots.first { $0.category == .price }
    }

    /// Whether `aiSuggestions` is falling through to the generic default set.
    ///
    /// The four tab-specific sets below are hand-written for what that tab shows and are
    /// better targeted than a general rotation, so the daily rotation applies only when
    /// this is true. Kept beside the switch it describes so the two cannot drift.
    var usesDefaultSuggestions: Bool {
        switch selectedTab {
        case .financials, .analysis, .news, .holders:
            return false
        default:
            return true
        }
    }

    var aiSuggestions: [TickerAISuggestion] {
        switch selectedTab {
        case .financials:
            return [
                TickerAISuggestion(text: "Break down the revenue"),
                TickerAISuggestion(text: "Is margin improving?"),
                TickerAISuggestion(text: "How healthy is the balance sheet?"),
                TickerAISuggestion(text: "Is revenue growing?")
            ]
        case .analysis:
            // Every chip must be answerable from data the STOCK chat actually holds:
            // the sentiment tool, the technical readings in `analysisContext`, and the
            // key-stats / valuation lines in the base context. The old set asked for
            // grades, price targets and upgrades — endpoints outside the FMP licence —
            // so three of four chips invited a question Cay AI is told to refuse
            // (TestFlight, build 1.0 (8)).
            return [
                TickerAISuggestion(text: "What's the market mood?"),
                TickerAISuggestion(text: "Is it overbought or oversold?"),
                TickerAISuggestion(text: "Is it fairly valued?"),
                TickerAISuggestion(text: "Technical outlook?")
            ]
        case .news:
            return [
                TickerAISuggestion(text: "Summarize recent news"),
                TickerAISuggestion(text: "Any catalysts ahead?"),
                TickerAISuggestion(text: "What's the sentiment?"),
                TickerAISuggestion(text: "Key risks?")
            ]
        case .holders:
            return [
                TickerAISuggestion(text: "Who are the top holders?"),
                TickerAISuggestion(text: "Any insider buying recently?"),
                TickerAISuggestion(text: "Hedge funds vs institutions?"),
                TickerAISuggestion(text: "Smart money sentiment?")
            ]
        default:
            return TickerAISuggestion.defaultSuggestions
        }
    }

    // MARK: - AI Context Builders

    /// Core stock facts — always included regardless of tab
    private var baseStockContext: String? {
        guard let td = tickerData else { return nil }
        var lines: [String] = []
        lines.append("Stock: \(td.symbol) (\(td.companyName))")
        // A delisted listing's price is its LAST CLOSE: say so, so the assistant never reads
        // it as a live quote.
        if let delisting = td.delisting {
            lines.append(contentsOf: delisting.aiContextLines(lastClose: td.formattedPrice))
        } else {
            lines.append("Price: \(td.formattedPrice) \(td.formattedChange) \(td.formattedChangePercent)")
        }

        // Key Statistics — include ALL stats grouped for AI context
        if !td.keyStatisticsGroups.isEmpty {
            lines.append("Key Statistics:")
            for group in td.keyStatisticsGroups {
                let groupStr = group.statistics.map { "\($0.label): \($0.value)" }.joined(separator: " | ")
                lines.append("  \(groupStr)")
            }
        } else if !td.keyStatistics.isEmpty {
            let statsSummary = td.keyStatistics.map { "\($0.label): \($0.value)" }.joined(separator: " | ")
            lines.append("Key Statistics: \(statsSummary)")
        }

        lines.append("Sector: \(td.sectorIndustry.sector) > \(td.sectorIndustry.industry)")

        // Performance periods
        if !td.performancePeriods.isEmpty {
            let perfStr = td.performancePeriods.map { p in
                let sign = p.changePercent >= 0 ? "+" : ""
                return "\(p.label): \(sign)\(String(format: "%.1f", p.changePercent))%"
            }.joined(separator: ", ")
            lines.append("Performance: \(perfStr)")
        }

        return lines.joined(separator: "\n")
    }

    /// Overview tab context — snapshots and benchmark
    private var overviewContext: String? {
        guard let td = tickerData else { return nil }
        var parts: [String] = []

        // Snapshot ratings
        for snap in td.snapshots {
            // `displayName`, as the card shows it: an industry median is "industry avg" here
            // too, or Cay AI would call it a sector's beside a card that does not.
            let metricsStr = snap.metrics.map { "\($0.displayName): \($0.value)" }.joined(separator: ", ")
            parts.append("\(snap.category.rawValue): \(snap.rating.displayName) (\(metricsStr))")
            // No Caydex estimate line here: the Overview no longer draws it (owner,
            // 2026-10-25: "remove 'caydex fair value estimate' at the snapshots"), so the
            // turn is told only what its cards show. `analysisContext` still quotes it.
        }

        // Benchmark comparison
        if let bench = td.benchmarkSummary {
            let sign = bench.avgAnnualReturn >= 0 ? "+" : ""
            let window = [bench.windowLabel, bench.sinceDate.map { "since \($0)" }]
                .compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: ", ")
            // Price-only CAGR (split-adjusted closes, no dividends) — worded like the card
            // ("Average annual price change", 2026-12-21), so Cay AI never calls it a return.
            var line = "Avg Annual Price Change, excl. dividends\(window.isEmpty ? "" : " (\(window))"): "
                + "\(sign)\(String(format: "%.1f", bench.avgAnnualReturn))%"
            // `spBenchmark` is a placeholder 0.0 when the benchmark could not be measured.
            if bench.benchmarkAvailable {
                line += " vs \(bench.benchmarkName): \(String(format: "%.1f", bench.spBenchmark))%"
            } else {
                line += " (\(bench.benchmarkName) comparison not available)"
            }
            parts.append(line)
        }

        // Signal of confidence if available
        if let soc = signalOfConfidenceContext {
            parts.append(soc)
        }

        return parts.isEmpty ? nil : parts.joined(separator: ". ")
    }

    /// The Caydex Fair Value Estimate as ONE chat-context line, in the states the Analysis
    /// tab's Valuation card (`ValuationMeterSection`) draws: the estimate with its range and
    /// gap, the refusal with its reason, "temporarily unavailable" (`caydexEstimateUnavailable`:
    /// an input was briefly down, NOT a refusal), or nil when the snapshot carries none.
    /// Quoted exactly as the card shows it — the chat must quote it, never compute its own
    /// (spec hard rule 3). nil too when the snapshot is LOCKED (a plan without the estimate,
    /// owner 2026-10-25: "it should show for Pro and Max only"): the card shows a lock there,
    /// so the turn is not told a number the card withholds. Used by `analysisContext` only
    /// since the Overview's compact row was removed the same day.
    private func caydexEstimateContextLine(for snapshot: SnapshotItem) -> String? {
        guard !snapshot.caydexEstimateLocked else { return nil }
        if let estimate = snapshot.caydexEstimate {
            switch estimate.state {
            case .estimate:
                var line = "\(CaydexFairValue.title) (a DCF model estimate — not a price target, not a recommendation)"
                if let v = estimate.formattedValue { line += ": \(v)" }
                if let range = estimate.formattedRange { line += ", \(range.lowercased())" }
                if let gap = estimate.formattedGap(versus: tickerData?.currentPrice) { line += ". \(gap)" }
                return line
            case .refused(let reason):
                return "\(CaydexFairValue.title): none — \(reason)"
            }
        }
        if snapshot.caydexEstimateUnavailable {
            return "\(CaydexFairValue.title): temporarily unavailable — it could not be computed right now (not a refusal), and the app will try again shortly"
        }
        return nil
    }

    /// Analysis tab context — technicals (with the indicator readings when loaded) and
    /// analyst ratings only while licensed.
    private var analysisContext: String? {
        var parts: [String] = []

        // `groundingLines`, not the fields — it returns nil unless the analyst data is both
        // licensed and actually covers this ticker. Spelling the fields out here is what put
        // "HOLD, 0 analysts, $0 target" into a paid turn's context; see the accessor's own note.
        if let analystLines = analystRatingsData?.groundingLines {
            parts.append(contentsOf: analystLines)
        }

        if let ta = technicalAnalysisData {
            parts.append("Technical: Daily \(ta.dailySignal.signal.rawValue) (\(ta.dailySignal.matchingIndicators) of \(ta.dailySignal.totalIndicators) indicators), Weekly \(ta.weeklySignal.signal.rawValue), Overall \(ta.overallSignal.rawValue)")
        }

        // The indicator READINGS — RSI(14), MACD, Stochastic, the moving-average levels —
        // so "Is it overbought or oversold?" is answered from numbers, not from a signal
        // word. Prefetched when the Analysis tab appears; a null value is omitted rather
        // than grounded as 0.
        if let detail = technicalAnalysisDetailData {
            let readings = detail.oscillators.compactMap { osc -> String? in
                guard let v = osc.value else { return nil }
                return "\(osc.name) \(String(format: "%.2f", v)) (\(osc.signal.rawValue))"
            }
            if !readings.isEmpty {
                parts.append("Daily oscillators: " + readings.joined(separator: ", "))
            }
            let mas = detail.movingAverages.compactMap { ma -> String? in
                guard let v = ma.value else { return nil }
                return "\(ma.name) \(String(format: "%.2f", v)) (\(ma.signal.rawValue))"
            }
            if !mas.isEmpty {
                parts.append("Daily moving averages: " + mas.joined(separator: ", "))
            }
        }

        // Valuation — the multiples-vs-sector rating the Valuation Meter shows and, when
        // FMP has a model, the DCF value with its gap to the live price, labelled as a
        // model so "Is it fairly valued?" is answered with the same caveats the card shows.
        if let snapshot = valuationSnapshot {
            // Only measured values: an unavailable rating (0) and "—" / "N/A" multiples
            // would otherwise ground the model on placeholder glyphs.
            // `displayName` + "peers": each multiple names its own median's group ("industry
            // avg" / "sector avg"), and the rating spans both, so the line says neither.
            let multiples = snapshot.metrics
                .filter { !["—", "N/A", "--", ""].contains($0.value) }
                .map { "\($0.displayName): \($0.value)" }
            if snapshot.rating != .unavailable || !multiples.isEmpty {
                var line = snapshot.rating != .unavailable
                    ? "Valuation vs peers: \(ValuationMeter.label(for: snapshot.rating))"
                    : "Valuation vs peers: rating unavailable"
                if !multiples.isEmpty {
                    line += " (" + multiples.joined(separator: "; ") + ")"
                }
                parts.append(line)
            }
            // Same precedence as the Valuation card: the Caydex estimate (or its refusal)
            // REPLACES FMP's DCF row; FMP's DCF only without one; the "temporarily
            // unavailable" line only when neither is there (it follows the dcf arm).
            if snapshot.caydexEstimate != nil, let estimateLine = caydexEstimateContextLine(for: snapshot) {
                parts.append(estimateLine)
            } else if let dcf = snapshot.dcf {
                switch dcf.status {
                case .ok:
                    var dcfLine = "DCF model value (a third-party discounted-cash-flow model, an intrinsic-value estimate — not a price target)"
                    if let v = dcf.formattedValue { dcfLine += ": \(v)" }
                    if let gap = dcf.formattedGap(versus: tickerData?.currentPrice) { dcfLine += ", \(gap)" }
                    if dcf.needsCaveat(versus: tickerData?.currentPrice) {
                        dcfLine += " — the model extrapolates past free cash flow, so fast growers trade far above it"
                    }
                    parts.append(dcfLine)
                case .negativeCashFlow:
                    parts.append("DCF model value: none — negative free cash flow")
                case .unavailable:
                    break
                }
            } else if let estimateLine = caydexEstimateContextLine(for: snapshot) {
                parts.append(estimateLine)
            }
        }

        return parts.isEmpty ? nil : parts.joined(separator: ". ")
    }

    /// "2023" → "FY2023"; any other label ("Q1 '24", "TTM") passes through unchanged.
    static func fiscalPeriodLabel(_ period: String) -> String {
        let trimmed = period.trimmingCharacters(in: .whitespaces)
        guard !trimmed.isEmpty else { return "latest fiscal year" }
        return trimmed.allSatisfy(\.isNumber) ? "FY\(trimmed)" : trimmed
    }

    /// "Revenue growth, year over year: FY2025 -3.0%, latest quarter Q3 '26 +11.6%".
    /// Each figure names its own period: unlabelled, a year-old fiscal year read as "recent"
    /// beside a newer quarter. A "not meaningful" (nil) figure is left out; nil with neither.
    private static func growthContextLine(
        _ name: String, annual: [GrowthDataPoint], quarterly: [GrowthDataPoint]
    ) -> String? {
        func reading(_ point: GrowthDataPoint?, lead: String) -> String? {
            guard let point, let yoy = point.yoyChangePercent, yoy.isFinite,
                  !point.period.trimmingCharacters(in: .whitespaces).isEmpty else { return nil }
            return "\(lead)\(fiscalPeriodLabel(point.period)) \(String(format: "%+.1f%%", yoy))"
        }
        let readings = [
            reading(annual.last, lead: ""),
            reading(quarterly.last, lead: "latest quarter "),
        ].compactMap { $0 }
        return readings.isEmpty ? nil : "\(name) growth, year over year: \(readings.joined(separator: ", "))"
    }

    /// Financials tab context — growth, margins, health check, earnings
    private var financialsContext: String? {
        var parts: [String] = []

        // Growth data — skip a metric whose latest YoY is "not meaningful" (nil)
        // rather than grounding the AI on a fabricated 0%.
        if let gd = growthData {
            let lines: [String?] = [
                Self.growthContextLine("Revenue", annual: gd.revenueAnnual, quarterly: gd.revenueQuarterly),
                Self.growthContextLine("EPS", annual: gd.epsAnnual, quarterly: gd.epsQuarterly),
                Self.growthContextLine("FCF", annual: gd.freeCashFlowAnnual, quarterly: gd.freeCashFlowQuarterly),
            ]
            parts.append(contentsOf: lines.compactMap { $0 })
        }

        // Profit margins — omit a margin the company doesn't report (a bank has
        // no gross profit) rather than grounding the AI on a fabricated 0%.
        //
        // Always NAMED by fiscal year. `annualData.last` is the latest fiscal year the
        // backend sent, and a year whose revenue was zero or missing now arrives with nil
        // margins instead of being dropped — so an unlabelled line let Cay AI present an
        // older year's 20% margin as "current".
        if let pp = profitPowerData, let latest = pp.annualData.last {
            let periodLabel = Self.fiscalPeriodLabel(latest.period)
            let margins: [(String, Double?)] = [
                ("Gross", latest.grossMargin),
                ("Operating", latest.operatingMargin),
                ("Net", latest.netMargin),
                ("FCF", latest.fcfMargin),
            ]
            let reported = margins.compactMap { name, value -> String? in
                guard let value else { return nil }
                return "\(name): \(String(format: "%.1f", value))%"
            }
            if !reported.isEmpty {
                parts.append("Margins (\(periodLabel)) — \(reported.joined(separator: ", "))")
            } else {
                // Said, not omitted: silence let the model fall back on an older year.
                parts.append("Margins (\(periodLabel)): not available")
            }
            // The peer value is the median for the SAME period as `latest` (since 2026-10-07
            // each period shows its own peer cell, and a period not yet fully reported carries
            // none). It is never labelled with the company's fiscal year: "Industry Avg Net
            // Margin (FY2026)" read as a full-year 2026 peer figure. Worded exactly as the
            // backend's grounding line (`chat_service._format_profit_summary`), at the level the
            // ANNUAL series actually draws.
            if let peerNet = latest.sectorAverageNetMargin, peerNet.isFinite {
                parts.append("\(pp.peerWord(for: .annual)) peer-group median net margin \(String(format: "%.1f", peerNet))% (peers' median for the same period)")
            }
        }

        // Revenue mix — the Financials tab renders "How TICKER Makes Money" and
        // its first AI suggestion chip is "Break down the revenue", but this
        // context never included the data to answer that.
        // Same denominator as the card's legend (`revenueBasis` = reported revenue), and the
        // eliminations line when the stack is gross — otherwise Cay AI would tell an INTC
        // reader "Client Computing 46%" while the card beside it says 61%.
        // 2026-12-21 (FIN-X-1 / RB-IOS-4): a build whose SEGMENT feed failed draws one "Total
        // Revenue" bar; it is never told to Cay AI as "Total Revenue 100%", the company's mix.
        if let rb = revenueBreakdownData, rb.segmentsUnavailable {
            parts.append(RevenueBreakdownData.segmentsUnavailableContextLine)
        } else if let rb = revenueBreakdownData, rb.revenueBasis > 0 {
            var lines = rb.revenueSources
                .prefix(6)
                .map { "\($0.name) \(String(format: "%.0f", $0.percentage(of: rb.revenueBasis)))%" }
            if let elim = rb.eliminationsLegendItem {
                lines.append("\(elim.name) \(String(format: "%.0f", elim.percentage(of: rb.revenueBasis)))% (segments sell to each other; revenue is net of this)")
            }
            let mix = lines.joined(separator: ", ")
            if !mix.isEmpty {
                parts.append("Revenue mix (FY\(rb.fiscalYear)): \(mix)")
            }
        }

        // Shareholder returns — the Signal of Confidence card lives on THIS tab,
        // but its context was only ever attached to the Overview tab.
        if let soc = signalOfConfidenceContext {
            parts.append(soc)
        }

        // Health check
        if let hc = healthCheckData {
            // 2026-12-21 (FIN-STATE-1 / HC-IOS-1): a build that lost a data leg or its profile
            // rates only the rows it still has, so the badge is never quoted as the full score.
            if healthCheckIsDegraded {
                parts.append("Health Check: \(hc.ratingBadgeText) (partial: some metrics are temporarily unavailable; the rating covers only the metrics listed, not the full score)")
            } else {
                parts.append("Health Check: \(hc.ratingBadgeText)")
            }
            let metricsSummary = hc.metrics.map { m in
                // A not-meaningful row (ROE over negative or zero equity) is neutral only so it
                // stays out of the score; "Mixed" would tell Cay AI it was judged.
                if m.isNotMeaningful {
                    return Self.notMeaningfulContextLine(m)
                }
                let statusLabel: String
                switch m.status {
                case .positive: statusLabel = "Pass"
                case .neutral: statusLabel = "Mixed"
                case .negative: statusLabel = "Fail"
                }
                return "\(m.type.rawValue): \(statusLabel)"
            }.joined(separator: ", ")
            parts.append("Metrics: \(metricsSummary)")
        }

        // Earnings beat/miss streak — counted over quarters that HAD an analyst estimate.
        // A `.noEstimate` quarter is neither a beat, a miss nor in line; leaving it in the
        // denominator ("2 beats, 1 misses in last 20 quarters") implied 17 exact matches
        // that never happened.
        if let ed = earningsData {
            // A build that lost the earnings feed, the estimates or the income leg pairs no
            // quarter with its consensus, so every one falls to `.noEstimate` — and "20
            // reported quarters had no analyst estimate" told Cay AI that AAPL has no
            // analyst coverage. Say the record is unknown instead. A "prices"-only gap
            // feeds just the price history and leaves the record intact.
            let recordIsPartial = ed.degraded.contains { $0 != "prices" }
            if recordIsPartial {
                parts.append("Earnings data is partial right now (an upstream data source failed); analyst-estimate coverage and the beat/miss record are not known")
            } else {
                let reported = ed.epsQuarters.filter { $0.actualValue != nil }
                let withEstimate = reported.filter { $0.result != .noEstimate }
                let beats = withEstimate.filter { $0.result == .beat }.count
                let misses = withEstimate.filter { $0.result == .missed }.count
                let inLine = withEstimate.filter { $0.result == .matched }.count
                if !withEstimate.isEmpty {
                    parts.append("Earnings: \(beats) beats, \(misses) misses, \(inLine) in line, of the last \(withEstimate.count) reported quarters with an analyst estimate")
                }
                let uncovered = reported.count - withEstimate.count
                if uncovered > 0 {
                    parts.append(uncovered == 1
                        ? "1 reported quarter had no analyst estimate"
                        : "\(uncovered) reported quarters had no analyst estimate")
                }
            }
            if let next = ed.nextEarningsDate {
                parts.append("Next Earnings: \(Self.nextEarningsContextDay(next.date)) (\(next.statusText))")
            }
        }

        return parts.isEmpty ? nil : parts.joined(separator: ". ")
    }

    /// 2026-12-21 (HC-IOS-4): "Return on Equity: not meaningful (shareholder equity is reported
    /// as zero); not scored" — the reason from the row's own insight ("Not meaningful:
    /// shareholder equity is negative."), never "negative equity" for a zero-equity row. A row
    /// with no reason gets none invented.
    private static func notMeaningfulContextLine(_ m: HealthCheckMetric) -> String {
        var reason = m.insightText.trimmingCharacters(in: .whitespacesAndNewlines)
        let prefix = "Not meaningful:"
        if reason.hasPrefix(prefix) { reason = String(reason.dropFirst(prefix.count)) }
        reason = reason.trimmingCharacters(in: CharacterSet(charactersIn: ".").union(.whitespacesAndNewlines))
        return reason.isEmpty
            ? "\(m.type.rawValue): not meaningful; not scored"
            : "\(m.type.rawValue): not meaningful (\(reason)); not scored"
    }

    /// 2026-12-21 (EARN-IOS-2): the Next Earnings day for Cay AI in the Gregorian calendar with
    /// English month names, whatever the phone's calendar or language (`dateStyle` on a
    /// Buddhist-calendar phone told it a year 543 ahead). The device zone, as the card's own date.
    private static func nextEarningsContextDay(_ date: Date) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.calendar = Calendar(identifier: .gregorian)
        f.timeZone = .autoupdatingCurrent
        f.dateFormat = "MMM d, yyyy"
        return f.string(from: date)
    }

    /// News tab context — recent headlines
    private var newsContext: String? {
        let recent = newsArticles.prefix(3)
        guard !recent.isEmpty else { return nil }
        var parts: [String] = []
        parts.append("Recent Headlines:")
        for article in recent {
            // sentiment is nil until AI-enriched — omit the tag rather than
            // asserting a verdict no model produced.
            if let s = article.sentiment {
                parts.append("- [\(s.displayName)] \(article.headline)")
            } else {
                parts.append("- \(article.headline)")
            }
        }
        return parts.joined(separator: "\n")
    }

    /// Holders tab context — ownership + smart money flows
    var holdersContext: String? {
        guard let data = holdersData else { return nil }
        var parts: [String] = []

        // Ownership breakdown
        let bd = data.shareholderBreakdown
        parts.append("Ownership: Insiders \(bd.formattedInsiders), Institutions \(bd.formattedInstitutions), Public \(bd.formattedPublicOther)")
        if let topHolder = bd.top10Owners.institutions.first {
            parts.append("Top holder: \(topHolder.name) (\(topHolder.formattedPercent))")
        }

        // Insider activity summary
        let summary = data.recentActivities.insiderActivities.summary
        if summary.numBuyers > 0 || summary.numSellers > 0 {
            parts.append("Insider activity (\(summary.periodDescription)): \(summary.buyersLabel), \(summary.sellersLabel)")
        }

        // Smart money flow summaries.
        //
        // The window label MUST come from `periodDescription`, not a hardcoded
        // "12M": the Institutions series spans 8 quarters ("2-Year"), so telling
        // Cay AI it was a 12-month flow made the model state a 2-year figure as
        // a one-year one. `formattedNetFlow` is already unit-aware (shares for
        // Insider/Institutions, dollars for Congress).
        //
        // A ZERO net flow is genuinely neutral — not "Bullish". `isPositive` is
        // `net >= 0`, so a flat/no-activity series was being asserted as bullish.
        func flowLine(_ label: String, _ s: SmartMoneyFlowSummary) -> String {
            // Tone from `verdictValue` — the number the badge actually PRINTS — not
            // from `totalNetFlow`. For the Insider tab those differ by design: the bars
            // are share-denominated while the verdict is dollar-denominated, so keying
            // the tone off the share figure would tell Cay AI "Bullish" beside a printed
            // net SELL in dollars.
            let tone = s.verdictValue == 0
                ? "Neutral"
                : (s.isPositive ? "Bullish" : "Bearish")
            return "\(label) \(s.periodDescription) Net Flow: \(s.formattedNetFlow) (\(tone))"
        }

        parts.append(flowLine("Insider", data.insiderData.summary))
        // `hedgeFundsData` = FMP 13F institutional ownership; UI label "Institutions".
        parts.append(flowLine("Institutional", data.hedgeFundsData.summary))
        // Congress is Pro/Max: on Free the server withheld the series, and narrating the
        // zeroed summary would tell Cay AI "$0 (Neutral)" as if it were measured.
        if !data.isCongressLocked {
            parts.append(flowLine("Congress", data.congressData.summary))
        }

        return parts.joined(separator: ". ")
    }

    /// Build context string for the current tab to inject into AI chat
    var contextForCurrentTab: String? {
        var sections: [String] = []

        if let base = baseStockContext {
            sections.append(base)
        }

        switch selectedTab {
        case .overview:
            if let ctx = overviewContext { sections.append(ctx) }
        case .analysis:
            if let ctx = analysisContext { sections.append(ctx) }
        case .financials:
            if let ctx = financialsContext { sections.append(ctx) }
        case .news:
            if let ctx = newsContext { sections.append(ctx) }
        case .holders:
            if let ctx = holdersContext { sections.append(ctx) }
        }

        // Parts this tab's context read from the on-device snapshot are an OLD answer: the
        // turn is told so, with their time, so it never quotes them as current.
        if let note = snapshotContextNote(for: selectedTab) {
            sections.append(note)
        }

        sections.append("User is viewing the \(selectedTab.rawValue) tab.")

        return sections.isEmpty ? nil : sections.joined(separator: "\n\n")
    }

    /// The parts each tab's context reads that a snapshot can paint.
    private static func snapshotContextParts(for tab: TickerDetailTab) -> [TickerDetailSnapshotPart] {
        switch tab {
        case .overview: return [.signalOfConfidence]
        case .analysis: return [.analyst, .technical]
        case .financials: return TickerDetailSnapshotPart.financialSections
        case .holders: return [.holders]
        case .news: return []
        }
    }

    private static func snapshotContextName(_ part: TickerDetailSnapshotPart) -> String {
        switch part {
        case .overview: return "Overview"
        case .earnings: return "Earnings"
        case .growth: return "Growth"
        case .profitPower: return "Profit Power"
        case .revenueBreakdown: return "Revenue Breakdown"
        case .healthCheck: return "Health Check"
        case .signalOfConfidence: return "Signal of Confidence"
        case .holders: return "Holders"
        case .analyst: return "Analyst ratings"
        case .technical: return "Technical signals"
        }
    }

    /// One line naming the tab's parts painted from the on-device snapshot and how old the
    /// oldest is, or nil when every part the context reads is live.
    private func snapshotContextNote(for tab: TickerDetailTab) -> String? {
        // The Overview's context (Signal of Confidence included) is built only beside the
        // LIVE overview (`overviewContext` needs `tickerData`).
        if tab == .overview, tickerData == nil { return nil }
        let parts = Self.snapshotContextParts(for: tab).filter { snapshotPaintedParts[$0] != nil }
        guard let oldest = parts.compactMap({ snapshotPaintedParts[$0] }).min() else { return nil }
        let names = parts.map(Self.snapshotContextName).joined(separator: ", ")
        let label = AccountSnapshotPolicy.updatedLabel(savedAt: oldest)
        return "Not live: \(names) above come from this device's last load of the screen (\(label)), not a fresh answer. If you quote them, say how old they are."
    }
}

// MARK: - The header after the bell, the session's Key Statistics, the fallback's price
//
// Overview deep check 2026-12-21. Kept in one extension, apart from the chart and news code.

extension TickerDetailViewModel {

    /// The official closing print reaches the quote a few minutes after the bell (the closing
    /// auction). Until a read made this long after the last regular close lands, the header is
    /// not known to hold that close (`catchUpHeaderAfterBell`).
    static let closeSettleSeconds: TimeInterval = 300
    /// The server's quote cache (`price_service._QUOTE_TTL`, 30 s) in front of a `maxAge: 0`
    /// quote read: its price may be that much older than the request.
    static let headerReadSlackQuoteSeconds: TimeInterval = 30
    /// The client cache (`CacheTTL.volatile`, 120 s) plus the server's own (120 s) in front of an
    /// overview read, or of the fallback's cached quote / profile reads.
    static let headerReadSlackCachedSeconds: TimeInterval = 240

    // MARK: Live overview bookkeeping

    /// A live overview is on screen (`applyOverview`, from the load or the plan-change refresh):
    /// a later failed refresh keeps it, and its Key Statistics date from this answer. Its price
    /// does too, unless `applyOverview` kept a newer header (the poll's, read after this cached
    /// answer was: the same `fetchedAt < headerPriceAsOf` test it makes) — lowering the stamp
    /// then would let the next re-open within the cache TTL step the price back.
    private func noteLiveOverviewApplied(requestedAt: Date, fetchedAt: Date) {
        tickerDataIsLiveOverview = true
        let earliest: Date = min(requestedAt, fetchedAt)
        let asOf: Date = earliest.addingTimeInterval(-Self.headerReadSlackCachedSeconds)
        keyStatisticsAsOf = asOf
        if let shownAsOf = headerPriceAsOf, fetchedAt < shownAsOf {
            return
        }
        headerPriceAsOf = asOf
    }

    // MARK: The header after the bell

    /// Outside the active window (the poll loop's `!isMarketActive()` branch, so also on the
    /// first tick after `didBecomeActive`). The 15 s poll sleeps there, so nothing else moved
    /// the header past the bell: on a half-day it stopped at 13:00 on a pre-auction print under
    /// "Market Open"; a screen brought back on Saturday kept Friday 15:30's price and badge; one
    /// loaded Monday night and reopened Tuesday night kept Monday's close.
    ///
    /// Until the header holds a price read at least `closeSettleSeconds` after the last regular
    /// close (`headerPriceAsOf`), one quote read a minute (this loop's period) brings it that
    /// close. The badge then names the close: a live status (no session is on) always, an older
    /// day's close only beside the price that goes with the newer one. A failed read is logged and
    /// retried on the next tick. A no-op, with no request, once the header holds the close.
    private func catchUpHeaderAfterBell() async {
        guard delisting == nil, let shown = tickerData else { return }
        let startedAt: Date = Date()
        // The loop's check and this one straddle 04:00: a session is on, the poll owns the header.
        guard MarketHoursUtil.liveSessionStatus(at: startedAt) == nil else { return }
        let close: Date = MarketHoursUtil.lastRegularClose(before: startedAt)
        let needsRead: Bool = Self.headerNeedsCloseRead(priceAsOf: headerPriceAsOf, close: close)
        let badgeIsStale: Bool = Self.badgeNeedsClose(shown.marketStatus, close: close)
        guard needsRead || badgeIsStale else { return }

        var quoteRead: StockQuote?
        if needsRead {
            do {
                let quote = try await stockRepository.getStockQuote(ticker: tickerSymbol, maxAge: 0)
                if let delisted = quote.delisting {
                    applyDelistingFromPoll(delisted)
                    return
                }
                if Self.finitePositive(quote.price) != nil {
                    quoteRead = quote
                } else {
                    log.warning("after-bell quote for \(self.tickerSymbol, privacy: .public) carried no usable price (\(String(describing: quote.price), privacy: .public)) — retrying next minute")
                }
            } catch {
                guard !Task.isCancelled, !AppError.from(error).isCancellation else { return }
                log.error("after-bell quote failed for \(self.tickerSymbol, privacy: .public): \(String(describing: error), privacy: .public) — retrying next minute")
            }
        }

        // After the await: what is on screen now (an overview may have landed meanwhile).
        guard !Task.isCancelled, let current = tickerData, current.delisting == nil else { return }
        var data = current
        if let quote = quoteRead, let price = Self.finitePositive(quote.price) {
            let priceMoved: Bool = price != current.currentPrice
            data.currentPrice = price
            let change: Double? = Self.finiteOrNil(quote.change)
            let changePercent: Double? = Self.finiteOrNil(quote.changePercent)
            if let change {
                data.priceChange = change
            }
            if let changePercent {
                data.priceChangePercent = changePercent
            }
            if change != nil || changePercent != nil {
                data.changeKnown = true
            } else if priceMoved {
                // A change measured to the OLD price must not stand beside the close: "—".
                data.changeKnown = false
            }
            headerPriceAsOf = startedAt.addingTimeInterval(-Self.headerReadSlackQuoteSeconds)
        }
        let liveBadge: Bool = Self.isLiveStatus(data.marketStatus)
        if Self.badgeNeedsClose(data.marketStatus, close: close), liveBadge || quoteRead != nil {
            data.marketStatus = MarketStatus.lastRegularClosed(before: startedAt)
        }
        guard Self.pollChangesWhatIsShown(from: current, to: data) else { return }
        tickerData = data
        log.info("after-bell catch-up for \(self.tickerSymbol, privacy: .public): price \(data.currentPrice), badge \(data.marketStatus.displayText, privacy: .public)")
    }

    /// The header does not yet hold the regular close at `close`: no read of it landed at least
    /// `closeSettleSeconds` after that bell. nil (never read) needs one.
    static func headerNeedsCloseRead(priceAsOf: Date?, close: Date) -> Bool {
        guard let asOf = priceAsOf else { return true }
        let settled: Date = close.addingTimeInterval(closeSettleSeconds)
        return asOf < settled
    }

    /// `status` does not name the regular close at `close` (or a later one): a live status the
    /// last tick left (open / pre-market / after-hours), or an older day's close. A minute of
    /// tolerance absorbs a server close stamp a few seconds off this clock's.
    static func badgeNeedsClose(_ status: MarketStatus, close: Date) -> Bool {
        if case .closed(let date, _, _) = status {
            let earliest: Date = close.addingTimeInterval(-60)
            return date < earliest
        }
        return true
    }

    /// A session status (open, pre-market, after-hours), as opposed to a closed one.
    static func isLiveStatus(_ status: MarketStatus) -> Bool {
        if case .closed = status { return false }
        return true
    }

    // MARK: The fallback's price

    /// The overview-failed fallback's header: the first source with a finite, POSITIVE price —
    /// the quote, then the profile — and the day change from THAT source only (a change from the
    /// other one is measured to a different price). nil when neither has one: FMP prices a halted
    /// or delisted listing at 0, and the fallback then refuses (the failure card) rather than
    /// paint "$0.00 ▲ +0.00 (+0.00%)" in green as this company's quote.
    static func fallbackHeaderSource(
        quote: StockQuote?, detail: StockDetail?
    ) -> (price: Double, change: Double?, changePercent: Double?)? {
        if let price = finitePositive(quote?.price) {
            return (price, finiteOrNil(quote?.change), finiteOrNil(quote?.changePercent))
        }
        if let price = finitePositive(detail?.price) {
            return (price, finiteOrNil(detail?.change), finiteOrNil(detail?.changePercent))
        }
        return nil
    }

    static func finitePositive(_ value: Double?) -> Double? {
        guard let value, value.isFinite, value > 0 else { return nil }
        return value
    }

    static func finiteOrNil(_ value: Double?) -> Double? {
        guard let value, value.isFinite else { return nil }
        return value
    }

    // MARK: The session's Key Statistics

    /// The poll's tick on the Key Statistics, or nil when nothing on them changes. "Day High" /
    /// "Day Low" widen to the polled price (and to the quote's own high / low, when it sends
    /// them); "Volume" takes the quote's volume once it has grown (the overview reads the same
    /// profile volume); "Open" is filled from the quote's own open only where the overview had a
    /// dash. Only while the regular session the statistics were fetched in is still open
    /// (`statisticsAsOf`, already a conservative bound): a pre-market load carries the LAST
    /// session's figures, and widening those with today's price would mix two sessions. A dash
    /// otherwise stays a dash — a single price is never shown as the day's range — and a value
    /// that cannot be read back is left as it is.
    static func patchingSessionKeyStatistics(
        _ data: TickerDetailData, quote: StockQuote, price: Double, statisticsAsOf: Date?, now: Date
    ) -> TickerDetailData? {
        guard finitePositive(price) != nil, let asOf = statisticsAsOf else { return nil }
        guard MarketHoursUtil.isRegularSessionOpen(at: now) else { return nil }
        guard MarketHoursUtil.isRegularSessionOpen(at: asOf) else { return nil }
        let sessionNow: Date = MarketHoursUtil.lastRegularClose(before: now)
        let sessionOfStatistics: Date = MarketHoursUtil.lastRegularClose(before: asOf)
        guard sessionNow == sessionOfStatistics else { return nil }

        let grouped: [KeyStatistic] = data.keyStatisticsGroups.flatMap { $0.statistics }
        let all: [KeyStatistic] = data.keyStatistics + grouped
        func shown(_ label: String) -> String? { all.first(where: { $0.label == label })?.value }

        var updates: [String: String] = [:]
        if let value = filledOpen(shown: shown("Open"), quoteOpen: quote.open) {
            updates["Open"] = value
        }
        if let value = widenedHigh(shown: shown("Day High"), price: price, quoteHigh: quote.high) {
            updates["Day High"] = value
        }
        if let value = widenedLow(shown: shown("Day Low"), price: price, quoteLow: quote.low) {
            updates["Day Low"] = value
        }
        if let value = grownVolume(shown: shown("Volume"), quoteVolume: quote.volume) {
            updates["Volume"] = value
        }
        guard !updates.isEmpty else { return nil }

        func patched(_ stat: KeyStatistic) -> KeyStatistic {
            guard let value = updates[stat.label], value != stat.value else { return stat }
            return KeyStatistic(label: stat.label, value: value,
                                isHighlighted: stat.isHighlighted, colorState: stat.colorState)
        }
        let flat: [KeyStatistic] = data.keyStatistics.map(patched)
        var groups: [KeyStatisticsGroup] = []
        for group in data.keyStatisticsGroups {
            let touched: Bool = group.statistics.contains { updates[$0.label] != nil }
            groups.append(touched ? KeyStatisticsGroup(statistics: group.statistics.map(patched)) : group)
        }
        return TickerDetailData(
            symbol: data.symbol,
            companyName: data.companyName,
            currentPrice: data.currentPrice,
            priceChange: data.priceChange,
            priceChangePercent: data.priceChangePercent,
            changeKnown: data.changeKnown,
            marketStatus: data.marketStatus,
            chartPricePoints: data.chartPricePoints,
            keyStatistics: flat,
            keyStatisticsGroups: groups,
            performancePeriods: data.performancePeriods,
            snapshots: data.snapshots,
            sectorIndustry: data.sectorIndustry,
            companyProfile: data.companyProfile,
            relatedTickers: data.relatedTickers,
            benchmarkSummary: data.benchmarkSummary,
            delisting: data.delisting
        )
    }

    /// "Open" from the quote's own open, only where the overview had none. nil = unchanged.
    static func filledOpen(shown: String?, quoteOpen: Double?) -> String? {
        guard let shown, keyStatPrice(shown) == nil, let open = finitePositive(quoteOpen) else { return nil }
        let value: String = String(format: "%.2f", open)
        return value == shown ? nil : value
    }

    /// "Day High" widened to the price (and the quote's own high). nil = unchanged; a dash stays.
    static func widenedHigh(shown: String?, price: Double, quoteHigh: Double?) -> String? {
        guard let shown, let shownHigh = keyStatPrice(shown) else { return nil }
        var high: Double = max(shownHigh, price)
        if let quoted = finitePositive(quoteHigh) {
            high = max(high, quoted)
        }
        let value: String = String(format: "%.2f", high)
        return value == shown ? nil : value
    }

    /// "Day Low" widened to the price (and the quote's own low). nil = unchanged; a dash stays.
    static func widenedLow(shown: String?, price: Double, quoteLow: Double?) -> String? {
        guard let shown, let shownLow = keyStatPrice(shown) else { return nil }
        var low: Double = min(shownLow, price)
        if let quoted = finitePositive(quoteLow) {
            low = min(low, quoted)
        }
        let value: String = String(format: "%.2f", low)
        return value == shown ? nil : value
    }

    /// "Volume" from the quote's, once it is larger than the one shown (a session's volume only
    /// grows; a smaller one is a lagging read). nil = unchanged; a dash stays.
    static func grownVolume(shown: String?, quoteVolume: Double?) -> String? {
        guard let shown, let shownVolume = keyStatVolume(shown),
              let volume = finitePositive(quoteVolume), volume > shownVolume else { return nil }
        let value: String = formatKeyStatVolume(volume)
        return value == shown ? nil : value
    }

    /// A Key Statistics price as the overview writes it ("101.50"), else nil ("—", "--", text).
    static func keyStatPrice(_ text: String) -> Double? {
        let cleaned: String = text.replacingOccurrences(of: ",", with: "")
            .replacingOccurrences(of: "$", with: "")
            .trimmingCharacters(in: .whitespaces)
        return finitePositive(Double(cleaned))
    }

    /// A Key Statistics volume as the overview writes it ("12.34M", "512.3K", "940"), else nil.
    static func keyStatVolume(_ text: String) -> Double? {
        var cleaned: String = text.replacingOccurrences(of: ",", with: "")
            .trimmingCharacters(in: .whitespaces)
        var scale: Double = 1
        if cleaned.hasSuffix("B") {
            scale = 1_000_000_000
        } else if cleaned.hasSuffix("M") {
            scale = 1_000_000
        } else if cleaned.hasSuffix("K") {
            scale = 1_000
        }
        if scale > 1 { cleaned.removeLast() }
        guard let number = finitePositive(Double(cleaned)) else { return nil }
        return number * scale
    }

    /// The overview's own volume format (backend `_fmt_large`): "1.23B", "12.34M", "512.3K", "940".
    static func formatKeyStatVolume(_ value: Double) -> String {
        if value >= 1_000_000_000 { return String(format: "%.2fB", value / 1_000_000_000) }
        if value >= 1_000_000 { return String(format: "%.2fM", value / 1_000_000) }
        if value >= 1_000 { return String(format: "%.1fK", value / 1_000) }
        return String(format: "%.0f", value)
    }
}
