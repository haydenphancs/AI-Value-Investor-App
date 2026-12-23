//
//  CryptoDetailViewModel.swift
//  ios
//
//  ViewModel for the Crypto Detail screen
//  Fetches real data from FastAPI backend → FMP + Gemini AI
//
//  Chart bars come from three requests that land in any order — the full detail (first
//  load, pull-to-refresh), the bars-only `GET /crypto/{symbol}/chart` (first load, range /
//  interval tap, the 30 s tick) — and older bars from `GET /crypto/{symbol}/chart/history`
//  (via ChartHistoryLoader, as the user pans left).
//

import Foundation
import SwiftUI
import Combine
import os

@MainActor
class CryptoDetailViewModel: ObservableObject {
    // MARK: - Published Properties

    @Published var cryptoData: CryptoDetailData?
    /// Fast-core first paint. Populated by `/crypto/{symbol}/core`, which answers from
    /// the two-tier-cached CoinGecko fundamentals alone, and rendered by the header gate
    /// as `cryptoData ?? coreData`.
    ///
    /// Crypto's core carries NO chart: its history is a single 15-year FMP pull made
    /// inside the full build, so there is no cached section to serve bars from. The
    /// header (name, price, 24h move) paints immediately and the chart follows.
    ///
    /// Written ONLY while `cryptoData` is still nil (see `loadCore`), so a slow core
    /// response can never overwrite the full model.
    @Published var coreData: CryptoCoreData?

    /// What the header + chart render: the full model when it has landed, the fast-core
    /// slice until then.
    ///
    /// Written as an `if let` rather than `cryptoData ?? coreData` on purpose — the two
    /// sides are different concrete types and only share the protocol, so the coalescing
    /// form depends on contextual coercion that is easy to break by accident.
    var headerData: (any CryptoHeaderRenderable)? {
        if let cryptoData { return cryptoData }
        return coreData
    }
    /// The News tab's feed and its server paging (`NewsFeedPager`, shared by the five tabs).
    @Published private(set) var newsPager = NewsFeedPager()
    /// The rows on screen.
    var newsArticles: [TickerNewsArticle] { newsPager.visible }
    /// TRUE from the start: `loadCryptoData` fetches the news with everything else, so the
    /// tab's first frame (a deep link straight to News) is its loading state, never a false
    /// "No News Available". Every path of `fetchCryptoNews` ends it.
    @Published var isNewsLoading: Bool = true
    /// Why the news could not be loaded (routed through `AppError`). With no article on screen
    /// the tab shows it with a retry instead of "No News Available"; a load that answers clears it.
    @Published private(set) var newsError: String?
    /// More rows in memory, or another server page to ask for.
    var hasMoreNews: Bool { newsPager.hasMore }
    @Published var fearGreedData: CryptoFearGreedData?
    @Published var isFearGreedLoading: Bool = false
    @Published var sentimentAnalysisData: SentimentAnalysisData?
    @Published var isSentimentLoading: Bool = false
    @Published var technicalAnalysisData: TechnicalAnalysisData?
    /// False until the technical request has RETURNED — success or failure. The view used
    /// to pass a literal `true`, so the Analysis tab showed no card and no shimmer while
    /// the request was in flight and stayed blank forever on failure.
    @Published var isTechnicalLoaded: Bool = false
    /// Set only when the fetch failed. Mirrors `IndexDetailViewModel`: a blank tab reads as
    /// a broken app, not as absent data, and offered no way back.
    @Published var technicalUnavailableMessage: String?
    @Published var technicalIsRetryable: Bool = false
    @Published var technicalAnalysisDetailData: TechnicalAnalysisDetailData?
    @Published var isTechnicalDetailLoading: Bool = false
    @Published var isLoading: Bool = false
    @Published var errorMessage: String?
    @Published var selectedTab: CryptoDetailTab = .overview
    @Published var selectedChartRange: ChartTimeRange = .oneDay
    @Published var isFavorite: Bool = false
    @Published var aiInputText: String = ""
    @Published var pendingAIQuery: String?
    /// Where a tap wants to navigate, WITH the asset type.
    ///
    /// This was a bare `String?` and the screen hardcoded its own asset type for every
    /// value, so a related-ticker chip on a NEWS card — which carries US-listed EQUITY
    /// symbols, put there by the shared enrichment prompt — opened the wrong screen
    /// entirely: tapping "NVDA" on the BTC screen pushed CryptoDetailView("NVDA").
    /// Carrying the type with the symbol makes that unrepresentable.
    @Published var pendingTickerNavigation: SearchSelection?

    /// External link to show in the in-app browser. Set via `openExternal(_:into:)`
    /// and presented by the Screen's `.inAppBrowser(link:)` — a ViewModel cannot
    /// present a view itself.
    @Published var browserLink: BrowserLink?

    // Analysis tab toggles (Fear & Greed 1D/7D/30D, 6M/1Y, 24H/7D) are NOT here: they are
    // device preferences held in `@AppStorage` by `CryptoDetailView`. A per-ViewModel copy
    // reset them on every pushed coin and relaunch — do not re-add one, or seed one from
    // UserDefaults at init.
    @Published var chartSettings = ChartSettings()
    /// The ONE place this screen names its asset class: the screen passes it to
    /// `TickerChartView`, and init resolves the remembered range/interval against it.
    let chartAssetContext: ChartAssetContext = .crypto
    /// Bumped ONLY when the bars in hand belong to a different (range, interval) than the
    /// previous write — a user range or interval change — or the chart goes from no bars to
    /// some. Never on a 30 s tick, the core→full swap or pull-to-refresh: the chart keeps the
    /// user's pan across those and resets to the range's default window only on a bump. It
    /// used to bump on EVERY write, so a panned chart snapped back on every tick (24/7 here).
    @Published var chartDataVersion: Int = 0
    /// The range / interval the bars in hand were REQUESTED for — captured before the await,
    /// never the pill at landing time. The pill flips on the tap and the bars arrive later;
    /// the chart maps the bars by these, and veils itself while they differ from the pill.
    @Published var chartDataRange: ChartTimeRange?
    @Published var chartDataInterval: ChartInterval?
    /// The bars for the current selection are on their way (first load, a range or interval
    /// tap). The screen shimmers an EMPTY chart frame only while this holds, so a load that
    /// ends without bars never leaves a shimmer that cannot resolve.
    @Published private(set) var isChartLoading: Bool = false
    /// The last range / interval tap (or the first load) failed or came back with no bars.
    /// The chart then says so in its own frame instead of drawing the previous range's bars
    /// under the new pill.
    @Published private(set) var chartLoadFailed: Bool = false
    /// Older bars for the chart, paged in as the user pans left. Fed at every write of the
    /// chart bars (`didWriteChartBars`) so its store stays contiguous with them.
    let chartHistory: ChartHistoryLoader

    // MARK: - Private Properties

    private let cryptoSymbol: String
    private let apiClient = APIClient.shared
    private let stockRepository: StockRepository = .shared
    private var chartRefreshTask: Task<Void, Never>?
    /// When an intraday tick last asked `/core` for the rolling 24 h anchor
    /// (`refreshedRollingAnchor`), success or not.
    private var rollingAnchorReadAt: Date?
    /// How often an intraday tick re-reads the anchor: the backend refreshes a coin's 24 h
    /// change about every five minutes, so a faster read buys nothing.
    private static let rollingAnchorMaxAge: TimeInterval = 120
    private var cancellables = Set<AnyCancellable>()
    /// Monotonic token for full-detail fetches (initial load / refresh). Each fetch captures
    /// the current value before awaiting and only applies its result if still current — so
    /// a slow out-of-order response can't clobber a newer one. A range tap no longer bumps
    /// it: a tap fetches the bars alone, and bumping here would drop the first load's full
    /// model and leave the tabs on a skeleton. The BARS are ordered by `chartRequestSeq`.
    private var detailRequestGen = 0
    /// Chart-bar ordering. Every request that carries bars takes a number when it is SENT;
    /// its bars are painted only while no later-sent request's bars are on screen and no
    /// range / interval tap was sent after it (`acceptsChartBars`). So the full detail can
    /// never put an older range's bars back under the chart, and a tick that began before a
    /// tap never paints over the tap's range.
    private var chartRequestSeq = 0
    /// The request whose bars are on screen (0 = none yet).
    private var chartBarsSeq = 0
    /// The latest SELECTION: a range / interval tap, or the first load.
    private var selectionChartSeq = 0
    /// The bars on screen. Always equal to the shown model's `chartPricePoints`, so a model
    /// that lands later (core, full) is handed these rather than older ones of its own.
    private var chartBars: [StockPricePoint] = []
    /// What the last write of the chart bars was fetched for. Crypto has no extended session,
    /// so (range, interval) is the whole data stamp; `hasBars` is there because the chart
    /// commits a window for an EMPTY write, and bars landing under that same stamp would open
    /// on its 10-bar minimum instead of the range's default window.
    private struct ChartBarsStamp: Equatable {
        let range: ChartTimeRange
        let interval: ChartInterval
        let hasBars: Bool
    }
    private var lastChartStamp: ChartBarsStamp?
    private let log = Logger(subsystem: "com.caydex.ios", category: "CryptoDetailViewModel")
    /// True while the range sink assigns the range's default interval, so the
    /// interval sink doesn't ALSO reload (one range change would otherwise fire two
    /// identical getCryptoChart calls when the range crosses an interval boundary).
    private var suppressIntervalReload = false

    // News pagination
    /// Serialises news enrichment (tab-appear vs fetch/load-more completion).
    private var isEnrichingNews = false
    /// A trigger (a reveal, a page, the tab appearing) returned at `enrichVisibleArticles`'s
    /// guard while a run was out: the run takes its rows before it stops (review #7).
    private var enrichAskedDuringRun = false
    /// The screen is on screen (`screenAppeared` / `screenDisappeared`, from the view's
    /// appear / disappear). An enrichment run sends a batch only while it is: the run is an
    /// unstructured task holding this view model, so nothing else stops it after a pop.
    private var isScreenVisible = false
    /// Re-entrancy guard for `loadMoreNews` — the zero-height load-more sentinel
    /// re-fires the instant more rows render, so without this it cascades every
    /// remaining page in one tick (TickerDetail has the same guard).
    private var isLoadingMoreNews = false

    // MARK: - Initialization

    /// `initialTab` seeds the screen for a notification deep link — a price move's "Read the
    /// news" that fell back here because the coin is not one of the user's Updates chips
    /// (`UpdatesTickerFocus.fallback`). Defaults to Overview, so every other caller is unchanged.
    init(cryptoSymbol: String, initialTab: CryptoDetailTab = .overview) {
        // Normalise to the BARE coin symbol exactly once, here. Callers disagree
        // about the form — the search router and notification routes pass "BTC",
        // Home's Market Pulse passes the FMP pair form "BTCUSD" — and every
        // `"\(cryptoSymbol)USD"` site below then built "BTCUSDUSD", a symbol that
        // does not exist. See `CryptoSymbol`.
        self.cryptoSymbol = CryptoSymbol.bare(cryptoSymbol)
        // No repository is injected into this view model (it reads `StockRepository.shared`
        // throughout), so the loader takes the same default.
        self.chartHistory = ChartHistoryLoader(asset: .crypto)
        self.selectedTab = initialTab

        // Open on the user's last range and that range's interval, resolved for CRYPTO:
        // a 5Y/ALL picked elsewhere opens 2Y (the CoinGecko cap), and a stock's 1D = 1 min
        // opens on the 5-minute bars, the only 1D granularity the source has. Done BEFORE
        // the `.dropFirst()`-ed sinks, so it fires nothing. Read-only — neither coercion is
        // ever stored over the preference.
        let restored = ChartSelectionMemory.restoredSelection(in: chartAssetContext, screenDefault: selectedChartRange)
        selectedChartRange = restored.range
        chartSettings.selectedInterval = restored.interval

        $selectedChartRange
            .dropFirst()
            .removeDuplicates()
            .sink { [weak self] range in
                guard let self = self else { return }
                // Assigning the interval fires the interval sink SYNCHRONOUSLY;
                // suppress its reload so a range change drives exactly one fetch.
                self.suppressIntervalReload = true
                self.chartSettings.selectedInterval = ChartSelectionMemory.rememberedInterval(for: range, in: self.chartAssetContext)
                self.suppressIntervalReload = false
                Task { await self.fetchChartForRange() }
            }
            .store(in: &cancellables)

        // Observe interval changes and re-fetch chart data (manual interval picker)
        chartSettings.$selectedInterval
            .dropFirst()
            .removeDuplicates()
            .sink { [weak self] _ in
                guard let self = self else { return }
                guard !self.suppressIntervalReload else { return }
                Task { await self.fetchChartForRange() }
            }
            .store(in: &cancellables)

        // The screen reads `chartHistory.state` through this view model, so the loader's
        // changes must re-publish here — an older page landing has to redraw the chart.
        chartHistory.objectWillChange
            .sink { [weak self] _ in self?.objectWillChange.send() }
            .store(in: &cancellables)
    }

    // MARK: - Data Loading

    func loadCryptoData() {
        isLoading = true
        errorMessage = nil

        detailRequestGen += 1
        let gen = detailRequestGen
        // Captured NOW: both requests below carry bars, stamped with what was asked for —
        // never with a pill the user changes while they are in flight.
        let range = selectedChartRange
        let interval = chartSettings.selectedInterval
        // The full detail is numbered first, the bars-only route second: when both land, the
        // later-sent one's bars win, and the first load counts as a selection, so anything
        // sent before it (a previous visit's tick) can no longer paint.
        let detailSeq = nextChartSeq()
        let chartSeq = nextChartSeq()
        selectionChartSeq = detailSeq
        if chartLoadFailed { chartLoadFailed = false }
        isChartLoading = true

        Task { [weak self] in
            guard let self = self else { return }

            // Prefetch: Fire sentiment API call immediately so it warms the cache
            // while the main crypto detail loads. fetchCryptoAnalysis will hit the cache.
            Task { [weak self] in
                guard let self else { return }
                _ = try? await self.stockRepository.getCryptoSentiment(symbol: self.cryptoSymbol)
            }

            // One-time setup that must run even if a concurrent range change supersedes
            // the detail response below. These don't depend on the detail snapshot, and
            // gating them on the generation guard meant a fast range tap during the
            // initial load permanently dropped live price (crypto is 24/7!), the
            // chart-refresh timer, News, Analysis, and the watchlist star until a manual
            // refresh. Only the cryptoData paint stays gen-guarded (mirrors Commodity VM).
            self.startLivePriceUpdates()
            self.startChartRefreshTimer()
            // Fast core, the bars-only chart and the full detail below, ALL in parallel:
            // whichever lands first paints. This used to `await` core before even SENDING
            // the full detail, and core never carries bars, so the chart waited for two
            // round trips in a row. Core is deliberately NOT gen-guarded on its own —
            // `loadCore` drops itself the moment `cryptoData` exists, which is the stronger
            // check here (a superseded load still leaves cryptoData nil).
            async let coreTask: () = self.loadCore()
            async let chartTask: () = self.loadChartBars(
                range: range, interval: interval, seq: chartSeq, reportsFailure: false
            )
            async let newsTask: () = self.fetchCryptoNews()
            async let analysisTask: () = self.fetchCryptoAnalysis()
            async let watchlistTask: () = self.checkWatchlistStatus()

            let symbol = self.cryptoSymbol
            let shape = "\(range.rawValue)/\(interval.rawValue)"
            do {
                self.log.debug("loading \(symbol, privacy: .public) \(shape, privacy: .public)")

                let response = try await self.apiClient.request(
                    endpoint: .getCryptoDetail(
                        symbol: symbol,
                        range: range.rawValue,
                        interval: interval.rawValue
                    ),
                    responseType: CryptoDetailResponse.self
                )

                // Only paint the detail snapshot if it's still the latest — a newer
                // load/refresh may have superseded it. The setup above already ran
                // regardless of supersession. Its BARS are ordered separately
                // (`applyFullModel`), so a range tap during the load keeps its own bars.
                if gen == self.detailRequestGen {
                    let barCount = response.chartData.count
                    self.log.debug("loaded \(symbol, privacy: .public) \(shape, privacy: .public): \(barCount) chart bars")

                    // Map API response → UI models
                    self.applyFullModel(response, range: range, interval: interval, seq: detailSeq)
                    self.isLoading = false
                    self.errorMessage = nil
                }
            } catch {
                // Only surface the error if this load is still the latest.
                if gen == self.detailRequestGen {
                    let reason = String(describing: error)
                    self.log.error("detail load failed for \(symbol, privacy: .public) \(shape, privacy: .public): \(reason, privacy: .public)")
                    self.handleLoadError(error)
                }
            }

            // Both requests that carry bars have answered: settle the chart frame.
            _ = await (coreTask, chartTask)
            self.settleFirstChartLoad(range: range, interval: interval, seq: detailSeq)

            // Await the independent setup tasks so they aren't cancelled early.
            _ = await (newsTask, analysisTask, watchlistTask)
        }
    }

    func refresh() async {
        // Drop this asset's CLIENT-side cache first — otherwise the gesture does no
        // network work for anything served by StockRepository (news 60s, analyst /
        // sentiment / technical 30 min, ETF profile + holdings-risk + dividends 24h
        // against a process-lifetime singleton). Backend caches still absorb the
        // upstream cost; this only bypasses the on-device copy.
        // Crypto is cached under BOTH spellings: bare by the news/sentiment calls,
        // the FMP pair by anything chart-related.
        StockRepository.shared.invalidate(
            symbol: cryptoSymbol, aliases: [CryptoSymbol.pair(cryptoSymbol)]
        )
        isLoading = true
        errorMessage = nil
        detailRequestGen += 1
        let gen = detailRequestGen
        // Captured before the await: these stamp the bars that land. Same stamp as the bars
        // on screen, so the refreshed bars merge in place (no version bump): the chart keeps
        // the user's pan and the older history it already paged in.
        let range = selectedChartRange
        let interval = chartSettings.selectedInterval
        let seq = nextChartSeq()
        let symbol = cryptoSymbol

        do {
            log.debug("refreshing \(symbol, privacy: .public)")
            let response = try await apiClient.request(
                endpoint: .getCryptoDetail(
                    symbol: symbol,
                    range: range.rawValue,
                    interval: interval.rawValue
                ),
                responseType: CryptoDetailResponse.self
            )
            guard gen == self.detailRequestGen else { return }
            self.applyFullModel(response, range: range, interval: interval, seq: seq)
            self.isLoading = false

            // Refresh news + analysis data (includes TA gauge)
            self.technicalAnalysisDetailData = nil  // reset so detail refetches
            // BOTH, together. Clearing only the message left every branch of the Analysis
            // tab false (no data, loaded, no message) for the whole news+analysis refresh:
            // the Technical card vanished with no shimmer instead of showing one.
            self.technicalUnavailableMessage = nil
            self.isTechnicalLoaded = false
            // Pull-to-refresh: this first page replaces the feed. Every other load (the screen's
            // `.task` again after an article closes or a pushed screen pops) keeps the reader's place.
            newsPager.startOverOnNextFirstPage()
            await fetchCryptoNews()
            await fetchCryptoAnalysis()
        } catch {
            let reason = String(describing: error)
            log.error("refresh failed for \(symbol, privacy: .public): \(reason, privacy: .public)")
            // Gen-guard the failure the same way the success path is (line above):
            // a superseded refresh (a newer load / refresh started mid-refresh) must not
            // stamp a false error banner over the newer request's correct data. A range
            // tap no longer supersedes it: a tap fetches the bars alone.
            guard gen == self.detailRequestGen else { return }
            handleLoadError(error)
        }
    }

    /// Fetch the fast-core slice in parallel with the full detail and paint it the
    /// moment it lands.
    ///
    /// Crypto is the least affected of the four screens (1.27s cold against index's
    /// 5.63s) because its Gemini snapshots have always been generated in the background —
    /// but its header still waited on a 15-year history pull it does not need.
    ///
    /// `try?` on purpose: core is an accelerator, so a core failure must be invisible;
    /// the full response is already in flight and owns the error path.
    private func loadCore() async {
        guard let core = try? await StockRepository.shared.getCryptoCore(
            symbol: cryptoSymbol,
            range: selectedChartRange.rawValue,
            interval: chartSettings.selectedInterval.rawValue
        ) else { return }
        // The race guard: a core response landing after the full one must be dropped, or
        // the screen would step backwards from the complete model to the header-only one.
        guard cryptoData == nil else { return }
        // Core carries no bars. If the bars-only route already answered, the slice shows
        // its bars: what is on screen is always `chartBars`, already absorbed and stamped.
        var slice = core.toCoreData()
        slice.chartPricePoints = chartBars
        coreData = slice
    }

    // MARK: - Chart Range Change

    func updateChartRange(_ range: ChartTimeRange) {
        selectedChartRange = range
    }

    /// Called by the Combine observers when the range or the interval changes: the bars
    /// alone, from `/crypto/{symbol}/chart`. The header keeps the model it has — a range
    /// changes the bars, not the price. This used to re-download the whole uncached detail
    /// (fundamentals, snapshots, benchmark) for every pill tap.
    private func fetchChartForRange() async {
        let range = selectedChartRange
        let interval = chartSettings.selectedInterval
        let seq = nextChartSeq()
        selectionChartSeq = seq
        if chartLoadFailed { chartLoadFailed = false }
        isChartLoading = true
        await loadChartBars(range: range, interval: interval, seq: seq, reportsFailure: true)
    }

    /// The chart panned toward the oldest bar in hand, or the user tapped Retry
    /// (`userInitiated`, which skips the loader's post-failure back-off).
    func loadOlderChartBars(userInitiated: Bool) {
        chartHistory.requestOlder(force: userInitiated)
    }

    // MARK: - Chart Bars Bookkeeping

    private func nextChartSeq() -> Int {
        chartRequestSeq += 1
        return chartRequestSeq
    }

    /// May the bars of request `seq` replace the bars on screen? Only when nothing sent
    /// after it has painted, and no range / interval tap was sent after it.
    private func acceptsChartBars(seq: Int) -> Bool {
        seq > chartBarsSeq && seq >= selectionChartSeq
    }

    /// The bars-only route: the first load's parallel bars and every range / interval tap.
    ///
    /// `reportsFailure` is false on the first load, whose full detail is still in flight and
    /// owns the error path (`settleFirstChartLoad` settles the frame once both answered).
    private func loadChartBars(range: ChartTimeRange, interval: ChartInterval, seq: Int, reportsFailure: Bool) async {
        let symbol = cryptoSymbol
        let shape = "\(range.rawValue)/\(interval.rawValue)"
        do {
            let response = try await stockRepository.getCryptoChart(
                symbol: symbol,
                range: range.rawValue,
                interval: interval.rawValue
            )
            let bars = response.prices
            guard !bars.isEmpty else {
                log.warning("chart for \(symbol, privacy: .public) \(shape, privacy: .public) came back with no bars")
                if reportsFailure { showChartUnavailable(range: range, interval: interval, seq: seq) }
                return
            }
            // Superseded: a later request's bars are already on screen, or a later tap owns
            // the chart. Dropped, so rapid switching can't clobber a newer range.
            guard acceptsChartBars(seq: seq) else { return }
            paintChartBars(bars, range: range, interval: interval, seq: seq)
            log.debug("chart for \(symbol, privacy: .public) \(shape, privacy: .public): \(bars.count) bars")
        } catch {
            guard !Task.isCancelled else { return }
            // Classified for the log; the frame shows one fixed, honest note either way.
            let kind = String(describing: AppError.from(error))
            let reason = String(describing: error)
            log.error("chart for \(symbol, privacy: .public) \(shape, privacy: .public) failed (\(kind, privacy: .public)): \(reason, privacy: .public)")
            if reportsFailure { showChartUnavailable(range: range, interval: interval, seq: seq) }
        }
    }

    /// A range / interval tap failed or came back empty. Never leave the previous range's
    /// bars under the new pill: clear them, stamped with what was asked for, and say so.
    private func showChartUnavailable(range: ChartTimeRange, interval: ChartInterval, seq: Int) {
        // A later tap owns the chart now.
        guard seq == selectionChartSeq else { return }
        if isChartLoading { isChartLoading = false }
        // A tick sent after this tap may already have painted this selection's bars.
        guard acceptsChartBars(seq: seq) else { return }
        // The bars on screen already ARE this selection's (the user tapped away and back
        // before the other range answered): they are not stale, so they stay — clearing
        // them would trade a correct chart for the "Chart unavailable" note. Same rule as
        // the ETF VM's `clearChartAfterFailedRequest`.
        if let shown = lastChartStamp, shown.range == range, shown.interval == interval, shown.hasBars {
            return
        }
        paintChartBars([], range: range, interval: interval, seq: seq)
        chartLoadFailed = true
    }

    /// Both first-load requests that carry bars have answered. If neither painted any for
    /// the requested range / interval (both failed, or both came back empty), the frame says
    /// so instead of shimmering forever.
    private func settleFirstChartLoad(range: ChartTimeRange, interval: ChartInterval, seq: Int) {
        // A range tap since the load owns the chart's state.
        guard selectionChartSeq == seq else { return }
        if isChartLoading { isChartLoading = false }
        if let shown = lastChartStamp, shown.range == range, shown.interval == interval {
            // This selection's bars — or its empty answer — are what is on screen.
            if !shown.hasBars, !chartLoadFailed { chartLoadFailed = true }
            return
        }
        // Nothing for this selection landed, yet bars of ANOTHER one may still be on screen:
        // a reload (the screen reappearing) after a range tap whose answer it superseded.
        // Never leave them under the pill — clear them, stamped with what was asked for.
        if acceptsChartBars(seq: seq) { paintChartBars([], range: range, interval: interval, seq: seq) }
        if !chartLoadFailed { chartLoadFailed = true }
    }

    /// The full model landed (first load, pull-to-refresh). Its bars are painted only when
    /// they are the newest for the current selection; otherwise the model is handed the bars
    /// already on screen, so the full response can never put an older range's bars — or
    /// older bars of the same range — back under the chart. An empty payload never wipes bars.
    private func applyFullModel(_ response: CryptoDetailResponse, range: ChartTimeRange, interval: ChartInterval, seq: Int) {
        var model = response.toModel()
        let bars = model.chartPricePoints
        let paints = acceptsChartBars(seq: seq) && (!bars.isEmpty || chartBars.isEmpty)
        if !paints { model.chartPricePoints = chartBars }
        cryptoData = model
        if paints { didWriteChartBars(bars, range: range, interval: interval, seq: seq) }
    }

    /// Writes bars into whichever model the header gate shows (the full one, else core),
    /// then the bookkeeping. Before either has landed the bars wait in `chartBars`, and the
    /// model that lands first is handed them.
    private func paintChartBars(_ bars: [StockPricePoint], range: ChartTimeRange, interval: ChartInterval, seq: Int) {
        if cryptoData != nil {
            cryptoData?.chartPricePoints = bars
        } else if coreData != nil {
            coreData?.chartPricePoints = bars
        }
        didWriteChartBars(bars, range: range, interval: interval, seq: seq)
    }

    /// Bookkeeping for EVERY write of the chart bars — the full detail, the bars-only route
    /// and the 30 s tick — with what those bars were REQUESTED for. Call it in the same
    /// main-actor turn as the write into the model, so the chart never sees new bars with
    /// the previous stamp or history.
    private func didWriteChartBars(_ bars: [StockPricePoint], range: ChartTimeRange, interval: ChartInterval, seq: Int) {
        chartBars = bars
        chartBarsSeq = seq
        if chartDataRange != range { chartDataRange = range }
        if chartDataInterval != interval { chartDataInterval = interval }
        // Crypto has no pre/after-hours session, and the crypto routes take the bare symbol.
        chartHistory.absorb(bars, symbol: cryptoSymbol, range: range, interval: interval, extendedHours: false)
        if !bars.isEmpty {
            if isChartLoading { isChartLoading = false }
            if chartLoadFailed { chartLoadFailed = false }
        }
        let stamp = ChartBarsStamp(range: range, interval: interval, hasBars: !bars.isEmpty)
        guard stamp != lastChartStamp else { return }
        lastChartStamp = stamp
        chartDataVersion += 1
    }

    // MARK: - Error Handling

    private func handleLoadError(_ error: Error) {
        self.isLoading = false

        if let apiError = error as? APIError {
            switch apiError {
            case .networkError:
                self.errorMessage = "Unable to connect. Check your internet connection."
                print("   🌐 Network error — is the backend running at 127.0.0.1:8000?")
            case .serverError(let code):
                self.errorMessage = "Server error (\(code)). Please try again."
                print("   🖥️ Server returned HTTP \(code)")
            case .notFound:
                self.errorMessage = "Crypto data not found for \(cryptoSymbol)."
                print("   🔍 404 — symbol may not be supported")
            case .decodingError(let decodingError):
                self.errorMessage = "Failed to parse crypto data."
                print("   🧩 Decoding error: \(decodingError)")
            case .rateLimited:
                self.errorMessage = "High demand right now — please try again in a moment."
            case .businessError(_, let message):
                // Backend typed error (e.g. FMP_RATE_LIMITED / FMP_UNAVAILABLE) —
                // surface its actionable user_message instead of a generic string.
                self.errorMessage = message
            default:
                self.errorMessage = "Something went wrong. Please try again."
                print("   ⚠️ API error: \(apiError)")
            }
        } else {
            self.errorMessage = "Unexpected error. Please try again."
            print("   ⚠️ Unexpected: \(error.localizedDescription)")
        }

        // Do NOT substitute another asset's data (previously sampleEthereum) —
        // showing Ethereum's price / ATH / snapshots on a *different* coin's
        // screen is financial misinformation. If a prior load succeeded, keep that
        // real data (a transient refresh failure shouldn't blank a good screen);
        // otherwise stay in the honest skeleton/empty state. The header still shows
        // the real symbol and pull-to-refresh retries; errorMessage drives any banner.
        //
        // NOTE: news is fetched on a SEPARATE, independent path (fetchCryptoNews);
        // do NOT clear newsArticles here — a detail-only failure would otherwise
        // discard headlines the news call already loaded successfully.
    }

    // MARK: - User Actions

    /// Bumped on every star tap. `checkWatchlistStatus()` captures it before its GET and
    /// re-checks it after, so a snapshot that was already in flight when the user tapped
    /// is discarded instead of reverting them. TickerDetailViewModel had this guard; all
    /// four sibling screens shipped without it, so a slow watchlist GET landing after the
    /// tap silently un-starred the asset with no error and no trace.
    ///
    /// A generation counter, NOT a sticky Bool: `checkWatchlistStatus()` re-runs from each
    /// screen's error-state Retry, and a sticky flag would pin the local value forever and
    /// ignore a genuine change made on another device.
    private var favoriteToggleGeneration: Int = 0

    func toggleFavorite() {
        // The user's intent now outranks any watchlist snapshot already in flight.
        favoriteToggleGeneration &+= 1
        let wasInWatchlist = isFavorite
        isFavorite.toggle()

        Task { @MainActor in
            do {
                if wasInWatchlist {
                    // The COIN is stored as the pair (`BTCUSD`, migration 160); say so, or
                    // the backend's raw-first lookup removes a same-ticker ETF/REIT row.
                    try await apiClient.request(
                        endpoint: .removeFromWatchlist(
                            stockId: CryptoSymbol.pair(cryptoSymbol), assetType: "crypto"
                        )
                    )
                    print("✅ [CryptoDetailVM] Removed \(cryptoSymbol) from watchlist")
                } else {
                    try await apiClient.request(
                        endpoint: .addToWatchlist(stockId: cryptoSymbol, assetType: "crypto")
                    )
                    print("✅ [CryptoDetailVM] Added \(cryptoSymbol) to watchlist")
                }

                // The server holds the change now — tell Tracking, Home and Updates —
                // with the STORED spelling (the pair: migration 160), which is what the feed
                // rows carry; a bare `BTC` names the Grayscale ETF, not the coin.
                // Posted here, AFTER the request returned, and never on the optimistic flip
                // above: the receivers refetch, and a refetch keyed to the flip can overtake
                // the write and read the pre-toggle state (see
                // `PortfolioStore.watchlistDidChangeNotification`).
                PortfolioStore.announceWatchlistChange(
                    ticker: CryptoSymbol.pair(cryptoSymbol), assetType: "crypto",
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
                        ? "remove \(self.cryptoSymbol) from your watchlist"
                        : "add \(self.cryptoSymbol) to your watchlist",
                    signInFeature: "save this coin"
                )
            }
        }
    }

    private func checkWatchlistStatus() async {
        let generation = favoriteToggleGeneration
        do {
            let watchlist: [WatchlistItemDTO] = try await apiClient.request(
                endpoint: .getWatchlist,
                responseType: [WatchlistItemDTO].self
            )
            // Discard a snapshot that raced with a tap: it may predate the user's write
            // and would revert their star with no error shown.
            guard generation == self.favoriteToggleGeneration else {
                print("⏭️ [CryptoDetailVM] Watchlist snapshot discarded — user toggled during the fetch")
                return
            }
            // The coin's row is the PAIR form (`BTCUSD`) since migration 160; `cryptoSymbol`
            // is always bare here. Comparing bare-to-stored never matched, so a saved coin
            // rendered an empty star and every tap re-added it (409). Match the pair
            // EXACTLY — a bare `BTC` row is the Grayscale ETF, not this screen's asset.
            let stored = CryptoSymbol.pair(cryptoSymbol)
            self.isFavorite = watchlist.contains { $0.ticker.uppercased() == stored }
        } catch {
            print("⚠️ [CryptoDetailVM] Watchlist check failed: \(error)")
        }
    }

    private struct WatchlistItemDTO: Codable {
        let ticker: String
    }

    func handleWebsiteTap() {
        // `profileLinkURL`: a coin with no homepage sends website "", which used to open a
        // bare "https://".
        let website = cryptoData?.cryptoProfile.website
        guard let url = profileLinkURL(website) else {
            log.warning("crypto \(self.cryptoSymbol, privacy: .public) website tap has no usable link (raw: \(website ?? "nil", privacy: .public))")
            return
        }
        openExternal(url, into: &browserLink)
    }

    func handleWhitepaperTap() {
        // `profileLinkURL`: a coin outside the curated profiles gets CoinGecko's full URL
        // ("https://…"), which the old blind prefix turned into "https://https://…" — host
        // "https", so the paper never opened. Rows cached with a scheme still open.
        let whitepaper = cryptoData?.cryptoProfile.whitepaper
        guard let url = profileLinkURL(whitepaper) else {
            log.warning("crypto \(self.cryptoSymbol, privacy: .public) whitepaper tap has no usable link (raw: \(whitepaper ?? "nil", privacy: .public))")
            return
        }
        openExternal(url, into: &browserLink)
    }

    func handleRelatedCryptoTap(_ ticker: RelatedTicker) {
        pendingTickerNavigation = SearchSelection(symbol: ticker.symbol, type: "crypto")
    }

    func handleNewsArticleTap(_ article: TickerNewsArticle) {
        guard let url = article.articleURL else { return }
        openExternal(url, into: &browserLink)
    }

    func handleNewsExternalLink(_ article: TickerNewsArticle) {
        guard let url = article.articleURL else { return }
        openExternal(url, into: &browserLink)
    }

    func handleNewsTickerTap(_ ticker: String) {
        // The class the server gave the chip (another coin opens the coin screen), "stock"
        // when it gave none; this coin's own chip (`BTC` or `BTCUSD`) goes nowhere.
        guard let selection = newsPager.tickerSelection(
            for: ticker, screenSymbol: cryptoSymbol, assetType: .crypto
        ) else { return }
        pendingTickerNavigation = selection
    }

    /// A suggestion chip FILLS the Ask bar and never sends (owner 2026-12-21); see
    /// `TickerDetailViewModel.handleSuggestionTap`. It is no longer a dead control: the bar
    /// focuses its field, so the keyboard opens with the question ready to send.
    func handleSuggestionTap(_ suggestion: CryptoAISuggestion) {
        aiInputText = suggestion.text
    }

    func handleAISend() {
        guard !aiInputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        pendingAIQuery = aiInputText
        aiInputText = ""
    }

    // MARK: - Live Price

    /// Was `connectLivePrice()`. FMP 402s every `…USD` crypto pair and excludes streaming
    /// from the Order Form, so the socket could never have carried a crypto tick. The 30s
    /// chart-refresh timer is the whole mechanism.
    func startLivePriceUpdates() {
        startChartRefreshTimer()
    }

    func stopLivePriceUpdates() {
        stopChartRefreshTimer()
    }

    // MARK: - Chart Refresh Timer

    private func startChartRefreshTimer() {
        chartRefreshTask?.cancel()
        chartRefreshTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 30_000_000_000) // 30 seconds
                guard !Task.isCancelled else { break }
                guard let self = self else { break }

                // Crypto is 24/7 — no market-hours check. An intraday interval refreshes
                // the chart (and derives the header from its last candle); a DAILY range
                // used to `continue` here, so a coin the user had switched to 1M/3M sat
                // frozen at its load-time price for the rest of the visit (F16-6). The
                // header is refreshed from /core on those ranges instead — at the
                // backend's ~5-minute fundamentals cadence, which beats never.
                await self.refreshLiveSlice(includeChart: self.chartSettings.selectedInterval.isIntraday)
            }
        }
    }

    /// One timer tick: the chart + header on an intraday interval, the header alone on a
    /// daily range.
    private func refreshLiveSlice(includeChart: Bool) async {
        if includeChart {
            await refreshChartOnly()
        } else {
            await refreshHeaderOnly()
        }
    }

    /// Header-only refresh for a daily range: `/core` is the cheap quote read, and its
    /// `priceChange` is the 24 h change the backend computed — never the chart-anchor
    /// arithmetic `refreshChartOnly` does, which against an hourly-cached daily close
    /// would drift the 24 h change. Observe-only: the gen is read, never bumped.
    private func refreshHeaderOnly() async {
        let gen = detailRequestGen
        guard let core = try? await StockRepository.shared.getCryptoCore(
            symbol: cryptoSymbol,
            range: selectedChartRange.rawValue,
            interval: chartSettings.selectedInterval.rawValue
        ) else { return }
        guard gen == self.detailRequestGen else { return }
        guard var data = self.cryptoData, core.currentPrice > 0 else { return }
        data.currentPrice = core.currentPrice
        data.priceChange = core.priceChange
        data.priceChangePercent = core.priceChangePercent
        data.changeKnown = core.changeKnown ?? true
        self.cryptoData = data
    }

    private func stopChartRefreshTimer() {
        chartRefreshTask?.cancel()
        chartRefreshTask = nil
    }

    /// The price 24 h before the backend's latest read (`/core`'s price − its 24 h change),
    /// at most every `rollingAnchorMaxAge`; nil when not due, unknown or unreadable — the
    /// caller then keeps the anchor in hand. Never puts `/core`'s price on screen: the
    /// chart's last candle is newer.
    private func refreshedRollingAnchor(range: ChartTimeRange, interval: ChartInterval) async -> Double? {
        if let at = rollingAnchorReadAt, Date().timeIntervalSince(at) < Self.rollingAnchorMaxAge { return nil }
        rollingAnchorReadAt = Date()
        do {
            let core = try await stockRepository.getCryptoCore(
                symbol: cryptoSymbol, range: range.rawValue, interval: interval.rawValue
            )
            guard core.changeKnown != false, core.currentPrice.isFinite, core.currentPrice > 0 else { return nil }
            let anchor = core.currentPrice - core.priceChange
            return anchor.isFinite && anchor > 0 ? anchor : nil
        } catch {
            guard !Task.isCancelled else { return nil }
            log.warning("24 h anchor read failed for \(self.cryptoSymbol, privacy: .public) — keeping the one in hand: \(String(describing: error), privacy: .public)")
            return nil
        }
    }

    /// Lightweight chart-only refresh on an intraday interval — the same bars-only route
    /// (`/crypto/{symbol}/chart`, under the repository's 25 s chart TTL) the range tap uses,
    /// so every payload the history loader absorbs comes from ONE series builder. It used to
    /// poll `/stocks/{pair}/chart`, a second builder for the same coin.
    private func refreshChartOnly() async {
        // Capture the load generation AND a chart sequence number, so a load / refresh or a
        // range tap during the await invalidates this background refresh (last-write-wins).
        // Do NOT bump the gen, and never make this a selection — this is a timer refresh;
        // without the check a stale 1D refresh could clobber a chart the user just switched
        // to 1Y (and, being non-intraday, never self-correct).
        let gen = detailRequestGen
        let range = selectedChartRange
        let interval = chartSettings.selectedInterval
        let seq = nextChartSeq()
        let symbol = cryptoSymbol
        do {
            let chartResponse = try await stockRepository.getCryptoChart(
                symbol: symbol,
                range: range.rawValue,
                interval: interval.rawValue
            )
            guard gen == self.detailRequestGen else { return }
            let pricePoints = chartResponse.prices
            // The 24 h change is ROLLING: its anchor (the price 24 h ago) moves with the
            // clock. Re-read from `/core` every couple of minutes; nil keeps the one in hand.
            let freshAnchor: Double? = pricePoints.isEmpty ? nil
                : await refreshedRollingAnchor(range: range, interval: interval)
            guard gen == self.detailRequestGen else { return }
            // An empty tick never wipes the bars on screen; a superseded one never paints.
            if !pricePoints.isEmpty, acceptsChartBars(seq: seq), var data = self.cryptoData {
                data.chartPricePoints = pricePoints
                // Update current price from the latest candle AND keep priceChange /
                // priceChangePercent consistent with it. They drive the header %/change
                // and the chart's dashed baseline (previousClose = currentPrice -
                // priceChange); updating currentPrice alone desynced the header and
                // shifted the baseline off the true prior close.
                if let lastClose = pricePoints.last?.close, lastClose.isFinite, lastClose > 0 {
                    // The anchor fixed at LOAD time drifted the longer the screen stayed open:
                    // six hours later the header measured against the price 30 h back
                    // (2026-12-21 deep check, FLOW-4). Without a known change there is no
                    // anchor at all: the price moves, the "—" stays.
                    let anchor: Double? = freshAnchor
                        ?? (data.changeKnown ? data.currentPrice - data.priceChange : nil)
                    data.currentPrice = lastClose
                    if let anchor, anchor.isFinite, anchor > 0 {
                        data.priceChange = lastClose - anchor
                        data.priceChangePercent = (data.priceChange / anchor) * 100
                        data.changeKnown = true
                    }
                }
                self.cryptoData = data
                // Same stamp as the bars on screen → a tail merge, no version bump: a chart
                // the user panned or pinched stays where they left it.
                self.didWriteChartBars(pricePoints, range: range, interval: interval, seq: seq)
            }
        } catch {
            // Leaving the screen cancels the timer mid-request: not a failure worth an error.
            guard !Task.isCancelled else { return }
            let reason = String(describing: error)
            log.error("chart tick failed for \(symbol, privacy: .public): \(reason, privacy: .public)")
        }
    }

    // MARK: - Analysis Tab Handlers

    func handleSentimentMore() {
        print("Sentiment analysis more options for \(cryptoSymbol)")
    }

    func handleTechnicalDetail() {
        print("Technical analysis detail for \(cryptoSymbol)")
    }

    func fetchTechnicalAnalysisDetail() {
        guard technicalAnalysisDetailData == nil, !isTechnicalDetailLoading else { return }
        isTechnicalDetailLoading = true

        Task { [weak self] in
            guard let self = self else { return }
            do {
                let dto = try await self.apiClient.request(
                    endpoint: .getCryptoTechnicalAnalysisDetail(symbol: self.cryptoSymbol),
                    responseType: TechnicalAnalysisDetailDTO.self
                )
                self.technicalAnalysisDetailData = dto.toDisplayModel()
                print("✅ [CryptoDetail] Got technical analysis detail for \(self.cryptoSymbol)")
            } catch {
                print("⚠️ [CryptoDetail] Technical analysis detail failed: \(error)")
                // Do NOT fabricate Apple's pivots/levels for this coin (misinformation).
                self.technicalAnalysisDetailData = nil
            }
            self.isTechnicalDetailLoading = false
        }
    }

    // MARK: - Computed Properties

    var formattedPrice: String {
        cryptoData?.formattedPrice ?? "--"
    }

    var formattedChange: String {
        cryptoData?.formattedChange ?? "--"
    }

    var formattedChangePercent: String {
        cryptoData?.formattedChangePercent ?? "--"
    }

    var isPositive: Bool {
        cryptoData?.isPositive ?? true
    }

    var chartData: [Double] {
        cryptoData?.chartData ?? []
    }

    var chartPricePoints: [StockPricePoint] {
        cryptoData?.chartPricePoints ?? []
    }

    var aiSuggestions: [CryptoAISuggestion] {
        CryptoAISuggestion.defaultSuggestions
    }

    // MARK: - News (Cache-Aside + Enrichment)

    private func fetchCryptoNews() async {
        self.isNewsLoading = true
        do {
            let response = try await stockRepository.getCryptoNews(
                symbol: cryptoSymbol, limit: NewsFeedPager.serverPageSize
            )
            let apiNews = response.articles
            let cached = response.cached ?? false
            print("📰 [CryptoDetail] Got \(apiNews.count) news articles for \(cryptoSymbol) (cached: \(cached))")

            // Drop unrenderable rows (no parseable date) instead of stamping
            // them "now" — parity with the Updates screen for the same feed.
            // Shown immediately with raw data; deeper pages come from the server.
            self.newsPager.takeFirstPage(response) { mapApiToUiArticle($0) }
            self.newsError = nil
            self.isNewsLoading = false

            // Enrich ONLY if the News tab is what's being viewed — see
            // TickerDetailViewModel.fetchStockNews for why (expensive `flash`
            // spend was firing on every open). `newsTabAppeared()` covers the
            // case where news lands before the user switches to the tab.
            if selectedTab == .news {
                await enrichVisibleArticles()
            }
        } catch {
            print("⚠️ [CryptoDetail] Failed to fetch news for \(cryptoSymbol): \(error)")
            // A cancelled fetch (the caller went away) changes nothing on screen. APIClient can
            // wrap it into `.networkError`, so both forms are checked.
            let failure = AppError.from(error)
            guard !Task.isCancelled, !failure.isCancellation else {
                self.isNewsLoading = false
                return
            }
            // Articles already on screen stay (a failed refresh).
            self.newsError = failure.message
        }
        self.isNewsLoading = false
    }

    /// The News tab's Try Again (shown only with no article on screen).
    func retryNews() async {
        guard !isNewsLoading else { return }
        await fetchCryptoNews()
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
        let symbol = cryptoSymbol
        let outcome = await NewsFeedPager.fetchPage(screen: "Crypto", symbol: symbol, offset: offset) {
            try await stockRepository.getCryptoNews(
                symbol: symbol, limit: NewsFeedPager.serverPageSize, offset: offset
            )
        }
        let applied = newsPager.apply(outcome, offset: offset, generation: generation) {
            mapApiToUiArticle($0)
        }
        guard applied, case .page = outcome else { return }
        await enrichVisibleArticles()
    }

    /// Returns the server's ANSWER (the last attempt's rows), or nil when the last attempt
    /// threw: only an answered batch is settled, from that answer (`NewsFeedPager.settleEnrichBatch`).
    private func attemptEnrichment(symbol: String, articleIds: [String], maxAttempts: Int = 2) async -> [StockNewsArticle]? {
        let sent = Set(articleIds)
        var answer: [StockNewsArticle]?
        for attempt in 1...maxAttempts {
            // The retry is a request too: none once the screen is gone (`screenDisappeared`).
            guard attempt == 1 || isScreenVisible else { break }
            do {
                let enrichResponse = try await stockRepository.enrichCryptoNews(
                    symbol: symbol,
                    articleIds: articleIds
                )
                answer = enrichResponse.articles
                mergeEnrichment(enrichResponse.articles)

                // Only rows THIS answer summarised, among those sent: a sent row a first-page
                // merge marked while the batch was out says nothing about the answer.
                let enrichedCount = NewsFeedPager.summarisedIds(in: enrichResponse.articles, sent: sent).count
                if enrichedCount > 0 {
                    print("✅ [CryptoDetail] Attempt \(attempt) enriched \(enrichedCount) articles")
                    return answer
                } else if attempt < maxAttempts {
                    print("⚠️ [CryptoDetail] Attempt \(attempt) returned 0 enriched, retrying in 3s...")
                    try await Task.sleep(nanoseconds: 3_000_000_000)
                } else {
                    print("⚠️ [CryptoDetail] Enrichment returned 0 enriched after \(maxAttempts) attempts")
                }
            } catch {
                answer = nil
                if attempt < maxAttempts {
                    print("⚠️ [CryptoDetail] Enrichment attempt \(attempt) failed: \(error), retrying...")
                    try? await Task.sleep(nanoseconds: 3_000_000_000)
                } else {
                    print("⚠️ [CryptoDetail] Enrichment failed after \(maxAttempts) attempts: \(error)")
                }
            }
        }
        return answer
    }

    /// Called when the News tab becomes visible — defers AI enrichment to when
    /// news is actually read. See TickerDetailViewModel.newsTabAppeared.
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
            let answer = await attemptEnrichment(symbol: cryptoSymbol, articleIds: batch)
            // A batch that threw, or came back with nothing summarised, ends the run: the
            // next reveal asks again, instead of every remaining batch failing the same way.
            guard let answer,
                  newsPager.settleEnrichBatch(batch, answer: answer, screen: "Crypto", symbol: cryptoSymbol)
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
        print("📰 [CryptoDetail] Merged \(actuallyEnriched)/\(enrichedArticles.count) truly enriched articles")
    }

    // MARK: - News Helpers

    private func mapApiToUiArticle(_ article: StockNewsArticle) -> TickerNewsArticle? {
        // Drop rows with an unparseable/absent date instead of stamping "now" —
        // parity with the Updates screen.
        guard let published = article.publishedAt.flatMap({ parseDate($0) }) else {
            return nil
        }
        // Drop a title-less row, exactly as the Updates feed does — the same
        // shared cache row must not render as a blank card here while Updates
        // omits it.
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
            // Only real AI bullets — no raw-summary pseudo-bullet (parity with Updates).
            summaryBullets: article.summaryBullets ?? [],
            articleURL: article.url.flatMap { URL(string: $0) },
            aiProcessed: article.aiProcessed ?? false,
            relatedTickerTypes: NewsTickerChip.routableTypes(article.relatedTickerTypes)
        )
    }

    /// nil ⇒ no badge until AI-enriched. Matches `NewsSentiment(backend:)` used
    /// on the Updates side so the same row renders identically.
    private func mapSentiment(_ sentiment: String?) -> NewsSentiment? {
        NewsSentiment(backend: sentiment)
    }

    private func parseDate(_ dateString: String) -> Date? {
        let isoFormatter = ISO8601DateFormatter()
        isoFormatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = isoFormatter.date(from: dateString) { return date }
        isoFormatter.formatOptions = [.withInternetDateTime]
        if let date = isoFormatter.date(from: dateString) { return date }

        // FMP's zone-less "yyyy-MM-dd HH:mm:ss" is New York wall-clock time (the backend's
        // `market_hours.to_utc_instant`, verified live), crypto news included: it is FMP's
        // news feed. Read as UTC it was 4-5 hours off.
        let dateFormatter = DateFormatter()
        dateFormatter.locale = Locale(identifier: "en_US_POSIX")
        dateFormatter.timeZone = TimeZone(identifier: "America/New_York")
        dateFormatter.dateFormat = "yyyy-MM-dd HH:mm:ss"
        if let date = dateFormatter.date(from: dateString) { return date }

        // A bare day: the phone's own midnight, the zone `TickerNewsArticle.timeAgo` prints in.
        dateFormatter.timeZone = TimeZone.current
        dateFormatter.dateFormat = "yyyy-MM-dd"
        return dateFormatter.date(from: dateString)
    }

    // MARK: - Analysis Data (Fear & Greed + Sentiment)

    private func fetchCryptoAnalysis() async {
        self.isFearGreedLoading = true
        self.isSentimentLoading = true

        // Fetch Fear & Greed, Sentiment, and Technical Analysis in parallel
        async let fearGreedTask: () = fetchFearGreed()
        async let sentimentTask: () = fetchSentiment()
        async let technicalTask: () = fetchCryptoTechnicalAnalysis()
        _ = await (fearGreedTask, sentimentTask, technicalTask)
    }

    private func fetchFearGreed() async {
        do {
            let dto = try await stockRepository.getCryptoFearGreed()
            self.fearGreedData = dto.toDisplayModel()
            print("✅ [CryptoDetail] Got Fear & Greed Index: \(dto.value) (\(dto.classification))")
        } catch {
            print("⚠️ [CryptoDetail] Fear & Greed failed: \(error)")
        }
        self.isFearGreedLoading = false
    }

    private func fetchSentiment() async {
        do {
            let dto = try await stockRepository.getCryptoSentiment(symbol: cryptoSymbol)
            self.sentimentAnalysisData = dto.toDisplayModel()
            print("✅ [CryptoDetail] Got sentiment for \(cryptoSymbol): mood \(dto.moodScore)")
        } catch {
            print("⚠️ [CryptoDetail] Sentiment failed for \(cryptoSymbol): \(error)")
        }
        self.isSentimentLoading = false
    }

    private func fetchCryptoTechnicalAnalysis() async {
        do {
            let dto = try await apiClient.request(
                endpoint: .getCryptoTechnicalAnalysis(symbol: cryptoSymbol),
                responseType: TechnicalAnalysisDTO.self
            )
            self.technicalAnalysisData = dto.toDisplayModel()
            self.isTechnicalLoaded = true
            self.technicalUnavailableMessage = nil
            print("✅ [CryptoDetail] Got technical analysis for \(cryptoSymbol) — gauge: \(dto.gaugeValue)")
        } catch {
            print("⚠️ [CryptoDetail] Technical analysis failed for \(cryptoSymbol): \(error)")
            // No sampleData fallback (a fabricated gauge is financial misinformation and
            // leaks into Cay AI context). Loaded-with-nothing, and say why — the same split
            // as IndexDetailViewModel: a 404 is permanent for the asset, anything else
            // is worth a Try Again.
            self.technicalAnalysisData = nil
            self.isTechnicalLoaded = true
            // Routed through `AppError.from` (ios-swiftui.md), like CommodityDetailViewModel.
            // A 409 `FMP_NOT_ENTITLED` (a FRED-backed asset has no OHLCV to compute on)
            // arrives as `.businessError`, NOT `.notFound`, and maps to `.featureUnavailable`
            // — permanent. The `.notFound`-only test showed a Try Again that could never
            // succeed.
            switch AppError.from(error) {
            case .featureUnavailable, .notFound:
                self.technicalUnavailableMessage =
                    "Technical analysis isn\u{2019}t available for this asset."
                self.technicalIsRetryable = false
            default:
                self.technicalUnavailableMessage = "Couldn\u{2019}t load technical analysis."
                self.technicalIsRetryable = true
            }
        }
    }

    func retryTechnicalAnalysis() async {
        isTechnicalLoaded = false
        technicalUnavailableMessage = nil
        await fetchCryptoTechnicalAnalysis()
    }

    // MARK: - Contextual Chat Context

    /// News tab context — recent headlines with sentiment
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

    /// Analysis tab context — the technical signal, worded as on the index and commodity
    /// screens (the server reads this line by its "TECHNICAL:" head).
    private var analysisContext: String? {
        guard let tech = technicalAnalysisData else { return nil }
        return "TECHNICAL: Signal=\(tech.overallSignal.rawValue), Gauge=\(tech.gaugeValue)"
    }

    /// Build context string for the current tab to inject into AI chat
    var contextForCurrentTab: String? {
        var sections: [String] = []

        // Base crypto context
        if let data = cryptoData {
            var base: [String] = []
            base.append("\(data.name) (\(data.symbol))")
            base.append("Price: \(data.formattedPrice) \(data.formattedChange) (\(data.formattedChangePercent))")
            if let profile = Optional(data.cryptoProfile), !profile.description.isEmpty {
                base.append("About: \(profile.description.prefix(200))")
            }
            sections.append(base.joined(separator: ". "))
        }

        switch selectedTab {
        case .overview:
            break
        case .news:
            if let ctx = newsContext { sections.append(ctx) }
        case .analysis:
            if let ctx = analysisContext { sections.append(ctx) }
        }

        sections.append("User is viewing the \(selectedTab.rawValue) tab.")

        return sections.isEmpty ? nil : sections.joined(separator: "\n\n")
    }
}
