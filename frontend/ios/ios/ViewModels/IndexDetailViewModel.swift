//
//  IndexDetailViewModel.swift
//  ios
//
//  ViewModel for the Index Detail screen
//
//  Fetches aggregated index data from GET /api/v1/indices/{symbol}.
//  Falls back to local sample data when the backend is unreachable.
//
//  Chart: range / interval changes and the 30 s live tick use the light
//  GET /api/v1/indices/{symbol}/quote slice; older bars are paged in from
//  GET /api/v1/indices/{symbol}/chart/history (via ChartHistoryLoader) as the user pans left.
//  Until the full detail has landed, a 3M+ open and every range / interval change also ask
//  the bars-only GET /api/v1/indices/{symbol}/chart (`loadChartBarsOnly`), which answers in
//  ~0.1-0.7 s against the full build's 2-5 s cold.
//

import Foundation
import SwiftUI
import Combine
import os

@MainActor
class IndexDetailViewModel: ObservableObject {
    // MARK: - Published Properties

    @Published var indexData: IndexDetailData?
    /// Fast-core first paint. Populated by `/indices/{symbol}/core`, which answers in
    /// ~0.3s from the cheap cached sections, and rendered by the header/chart gate as
    /// `indexData ?? coreData`.
    ///
    /// Written ONLY while `indexData` is still nil (see `loadCore`, and `loadChartBarsOnly`,
    /// which paints a range's bars on it), so a slow core response can never overwrite the
    /// full model. Mirrors `TickerDetailViewModel`.
    @Published var coreData: IndexCoreData?

    /// What the header + chart render: the full model when it has landed, the fast-core
    /// slice until then.
    ///
    /// Written as an `if let` rather than `indexData ?? coreData` on purpose — the two
    /// sides are different concrete types and only share the protocol, so the coalescing
    /// form depends on contextual coercion that is easy to break by accident.
    var headerData: (any IndexHeaderRenderable)? {
        if let indexData { return indexData }
        return coreData
    }
    /// The News tab's feed and its server paging (`NewsFeedPager`, shared by the five tabs).
    @Published private(set) var newsPager = NewsFeedPager()
    /// The rows on screen.
    var newsArticles: [TickerNewsArticle] { newsPager.visible }
    @Published var technicalAnalysisData: TechnicalAnalysisData?
    @Published var technicalAnalysisDetailData: TechnicalAnalysisDetailData?
    @Published var isTechnicalDetailLoading: Bool = false
    @Published var isLoading: Bool = false
    @Published var errorMessage: String?
    /// The failure behind `errorMessage` was the connection (no network, a timeout): the
    /// banner shows the offline glyph only then, not beside a rate limit or a decode failure.
    @Published private(set) var errorIsOffline: Bool = false
    @Published var selectedTab: IndexDetailTab = .overview
    @Published var selectedChartRange: ChartTimeRange = .threeMonths
    @Published var isFavorite: Bool = false
    @Published var aiInputText: String = ""
    @Published var pendingAIQuery: String?
    @Published var pendingTickerNavigation: String?

    /// External link to show in the in-app browser. Set via `openExternal(_:into:)`
    /// and presented by the Screen's `.inAppBrowser(link:)` — a ViewModel cannot
    /// present a view itself.
    @Published var browserLink: BrowserLink?

    // Analysis tab state
    @Published var isTechnicalLoaded: Bool = false
    /// Why the Analysis tab has no data, when it has none. Nil while loading or on
    /// success. The tab used to render literally NOTHING on failure — an empty tab is
    /// indistinguishable from a broken app, and `isTechnicalLoaded` was set to true on
    /// the failure path, making the state terminal for the life of the screen.
    @Published var technicalUnavailableMessage: String?
    /// False when the asset genuinely has no price history (the backend 404s), so a
    /// "Try Again" button would promise something that can never succeed.
    @Published var technicalIsRetryable: Bool = false
    @Published var chartSettings = ChartSettings()
    /// The ONE place this screen names its asset class: the screen passes it to
    /// `TickerChartView`, and init resolves the remembered range/interval against it.
    let chartAssetContext: ChartAssetContext = .index
    /// Bumped ONLY when the bars in hand belong to a different stamp than the previous
    /// write's (`didWriteChartBars`) — a user range or interval change. Never on the 30 s
    /// tick, the core→full swap or pull-to-refresh: the chart keeps the user's pan across
    /// those and resets to the range's default window only on a bump. It used to bump on
    /// EVERY write, so a panned or pinched 1D/1W chart snapped back every 30 s.
    @Published var chartDataVersion: Int = 0
    @Published var chartEventDates: ChartEventDates?
    /// The range / interval the bars in hand were REQUESTED for — captured before the
    /// await, never the pill at landing time. The pill flips on the tap and the bars arrive
    /// later; the chart maps the bars by these, and veils itself while they differ.
    @Published var chartDataRange: ChartTimeRange?
    @Published var chartDataInterval: ChartInterval?
    /// The user's last range / interval change failed or came back with no bars. Its own
    /// answer is then shown (an empty chart with a note), never the PREVIOUS range's bars
    /// under the new pill. Cleared by the next write that carries bars.
    @Published private(set) var chartLoadFailed = false
    /// Older bars for the chart, paged in as the user pans left. Fed every write of the
    /// chart bars (`didWriteChartBars`) so its store stays contiguous with them.
    let chartHistory: ChartHistoryLoader

    // News pagination
    /// TRUE from the start: `loadIndexData` fetches the news with everything else, so the
    /// tab's first frame (a deep link straight to News) is its loading state, never a false
    /// "No News Available". Every path of `fetchIndexNews` ends it.
    @Published var isNewsLoading: Bool = true
    /// Why the news could not be loaded (routed through `AppError`). With no article on screen
    /// the tab shows it with a retry instead of "No News Available"; a load that answers clears it.
    @Published private(set) var newsError: String?
    /// More rows in memory, or another server page to ask for.
    var hasMoreNews: Bool { newsPager.hasMore }
    /// Serialises news enrichment (tab-appear vs fetch/load-more completion).
    private var isEnrichingNews = false
    /// A trigger (a reveal, a page, the tab appearing) returned at `enrichVisibleArticles`'s
    /// guard while a run was out: the run takes its rows before it stops (review #7).
    private var enrichAskedDuringRun = false
    /// The screen is on screen (`screenAppeared` / `screenDisappeared`, from the view's
    /// appear / disappear). An enrichment run sends a batch only while it is: the run is an
    /// unstructured task holding this view model, so nothing else stops it after a pop.
    private var isScreenVisible = false
    /// Re-entrancy guard for `loadMoreNews` (see TickerDetail) — the zero-height
    /// sentinel re-fires the instant more rows render.
    private var isLoadingMoreNews = false

    // MARK: - Private Properties

    private let indexSymbol: String
    private var cancellables = Set<AnyCancellable>()
    private var chartRefreshTask: Task<Void, Never>?
    /// The OLDEST moment the header on screen can describe: when the request that last brought
    /// it up to date (a live slice merged into `indexData`, or the full detail) was made, less
    /// every cache that may sit in front of its answer. `settleAfterBell` compares it to the
    /// bell, so it must never claim a newer read than the answer can be.
    private var headerFetchedAt: Date?
    /// The last catch-up `settleAfterBell` asked for, so a failing read is retried every
    /// `afterBellRetrySeconds` rather than on every 30 s tick all weekend.
    private var afterBellAttemptAt: Date?
    /// How long after the bell the official close is taken as settled (a regular day polls
    /// on past 16:00 into after-hours, so this only binds on a half-day and after a
    /// background).
    private static let afterBellSettleSeconds: TimeInterval = 120
    private static let afterBellRetrySeconds: TimeInterval = 120
    /// `StockRepository` serves the light slice from a copy up to this old (`CacheTTL.chart`).
    /// The full detail has no client copy (`APIClient` directly).
    private static let sliceClientCacheSeconds: TimeInterval = 25
    /// How much older than its request the SERVER's answer can be. Both routes project one
    /// assembled build cached 45 s (`index_service._QUOTE_TTL`), whose quote leg is cached 45 s
    /// more, read from the shared price service's 30 s single quote (`price_service._QUOTE_TTL`).
    /// The build's market status is set when it is assembled, so a read just past 20:00 can
    /// still say "After Hours", and one just past a half-day bell still hold a pre-bell level.
    private static let serverReadSlackSeconds: TimeInterval = 45 + 45 + 30
    /// Monotonic token for the requests that write the chart. fetchIndexDetail (the whole
    /// snapshot) and loadChartData (the light slice's bars + header) each capture it
    /// before awaiting and only apply their result if still current, so a slow earlier
    /// response can't clobber a newer range's chart. The 30 s tick only OBSERVES it.
    private var chartRequestToken = 0
    /// Monotonic generation for the bars-only fetches (`loadChartBarsOnly`): the first paint
    /// of a 3M+ open, and each range / interval change made before the full detail landed.
    /// The CALLER bumps it, synchronously, before anything awaits, and an answer is written
    /// only while it is still current — so a newer tap's answer always wins, even when an
    /// older one lands after it.
    ///
    /// Its own counter, not `chartRequestToken`: advancing that token would discard the
    /// in-flight full detail (and nothing would then ever set `indexData`), and merely
    /// observing it would drop a good answer whenever pull-to-refresh re-requests the detail.
    private var chartBarsOnlyGeneration = 0
    /// True while the range sink is assigning the range's default interval, so the
    /// interval sink doesn't ALSO reload (a single range change would otherwise fire
    /// two identical fetches when the range crosses an interval boundary).
    private var suppressIntervalReload = false

    /// What the last write of the chart bars was fetched for. An index has no extended
    /// session, so (range, interval) is the request; `hasBars` is part of the stamp because
    /// an EMPTY write (a fast core without bars, a failed range change) leaves no window
    /// worth keeping — the first bars after it must open on the range's default window, not
    /// on one committed against zero bars. `chartDataVersion` moves only when it changes.
    private struct ChartBarsStamp: Equatable {
        let range: ChartTimeRange
        let interval: ChartInterval
        let hasBars: Bool
    }
    private var lastChartStamp: ChartBarsStamp?
    private let log = Logger(subsystem: "com.caydex.ios", category: "IndexDetailViewModel")
    /// The pre-market / after-hours print and the last session's after-hours bars of the
    /// instrument this screen SHOWS (owner, 2026-12-08): the header's second line and the 1D
    /// chart's gray tail. See `TickerDetailViewModel.extendedHours`.
    @Published private(set) var extendedHours: ExtendedHoursSnapshot?
    /// Owns the `/extended-hours` reads and their cadence; republished as `extendedHours`.
    private let extendedHoursFeed: ExtendedHoursFeed

    // MARK: - Initialization

    init(indexSymbol: String) {
        self.indexSymbol = indexSymbol
        // No repository is injected into this view model (it reads `StockRepository.shared`
        // throughout), so the loader takes the same default.
        self.chartHistory = ChartHistoryLoader(asset: .indices)
        self.extendedHoursFeed = ExtendedHoursFeed(asset: .indices, symbol: indexSymbol)

        // Seed the range AND interval as a resolved pair BEFORE the sinks are wired — the
        // user's remembered range and that range's interval, resolved for an index (a 2Y
        // picked on crypto opens 1Y; the index routes 400 "2Y"), else 3M + its default.
        //
        // The interval must never be left at `ChartSettings.selectedInterval`'s `.fiveMin`:
        // every cold open used to request `?range=3M&interval=5min` — a pair the picker cannot
        // produce (`ChartTimeRange.allowedIntervals` excludes it), so the backend silently
        // fell back to `daily` and cached the response under a key no later request would
        // ever reuse. It also made `selectedInterval.isIntraday` true on a daily chart, which
        // un-gated the 30-second refresh timer.
        //
        // Assigning here fires nothing: both sinks are registered below and drop their first
        // value at subscribe time. Read-only — a fallback is never stored over the preference.
        let restored = ChartSelectionMemory.restoredSelection(in: chartAssetContext, screenDefault: selectedChartRange)
        selectedChartRange = restored.range
        chartSettings.selectedInterval = restored.interval

        // Observe chart range changes and reload chart data
        $selectedChartRange
            .dropFirst()
            .removeDuplicates()
            .sink { [weak self] newRange in
                guard let self = self else { return }
                // Setting the interval fires the interval sink SYNCHRONOUSLY; suppress
                // its reload so the range change drives exactly one fetch (not two when
                // the new range crosses an interval boundary, e.g. 3M→5Y daily→weekly).
                self.suppressIntervalReload = true
                self.chartSettings.selectedInterval = ChartSelectionMemory.rememberedInterval(for: newRange, in: self.chartAssetContext)
                self.suppressIntervalReload = false
                self.extendedHoursFeed.setInterval(ExtendedHoursFeed.tailInterval(
                    range: newRange, interval: self.chartSettings.selectedInterval))

                // The timer runs on EVERY range. It used to be stopped here whenever the
                // new range was not intraday — which permanently killed the 30-second
                // LEVEL refresh the moment the user tapped 3M, with nothing to restart it
                // short of going back to 1D. That directly contradicts the timer's own
                // body, which already decides per tick whether to include chart bars and
                // carries the note "The level header refreshes either way — the old
                // `isIntraday` guard froze it entirely on a daily chart". Half of that fix
                // landed; this is the other half.
                self.startChartRefreshTimer()

                Task {
                    await self.loadChartData(range: newRange)
                }
            }
            .store(in: &cancellables)

        // Observe interval changes and re-fetch chart data (manual interval picker)
        chartSettings.$selectedInterval
            .dropFirst()
            .removeDuplicates()
            .sink { [weak self] interval in
                guard let self = self else { return }
                // Skip the reload the range sink already owns (see suppress flag).
                guard !self.suppressIntervalReload else { return }
                // `interval` is the NEW value (the sink fires before the property is set).
                self.extendedHoursFeed.setInterval(ExtendedHoursFeed.tailInterval(
                    range: self.selectedChartRange, interval: interval))
                Task {
                    await self.loadChartData(range: self.selectedChartRange)
                }
            }
            .store(in: &cancellables)

        // The screen reads `chartHistory.state` through this view model, so a page landing
        // (or its loading / failed marker) must redraw the screen too.
        chartHistory.objectWillChange
            .sink { [weak self] _ in self?.objectWillChange.send() }
            .store(in: &cancellables)

        extendedHoursFeed.onChange = { [weak self] snapshot in
            self?.extendedHours = snapshot
        }
    }

    /// The tail's interval for the chart on screen (5 minutes off 1D).
    private var extendedHoursInterval: String {
        ExtendedHoursFeed.tailInterval(range: selectedChartRange, interval: chartSettings.selectedInterval)
    }

    // MARK: - Public Methods

    func loadIndexData() {
        isLoading = true
        errorMessage = nil
        // In parallel with the first read, so the after-hours line paints with the header.
        extendedHoursFeed.resume(interval: extendedHoursInterval)

        Task { [weak self] in
            guard let self = self else { return }
            // One-time setup that must NOT be gated on the detail request token: a
            // range change during the initial fetch supersedes it, and the stale
            // response then skipped this, leaving the index with no 30s refresh until a
            // manual refresh. Independent of the response, so start it here. The timer
            // self-gates on market hours, so this is a no-op when closed.
            self.startLivePriceUpdates()
            self.startChartRefreshTimer()
            // Fast core, in parallel with the full detail: whichever lands first paints.
            async let coreTask: () = self.loadCore()
            async let fetchTask: () = self.fetchIndexDetail()
            async let newsTask: () = self.fetchIndexNews()
            async let watchlistTask: () = self.checkWatchlistStatus()
            async let technicalTask: () = self.fetchTechnicalAnalysis()
            _ = await (coreTask, fetchTask, newsTask, watchlistTask, technicalTask)
        }
    }

    func refresh() async {
        errorMessage = nil
        // Drop this asset's CLIENT-side cache first — otherwise the gesture does no
        // network work for anything served by StockRepository (news 60s, analyst /
        // sentiment / technical 30 min, ETF profile + holdings-risk + dividends 24h
        // against a process-lifetime singleton). Backend caches still absorb the
        // upstream cost; this only bypasses the on-device copy.
        StockRepository.shared.invalidate(symbol: indexSymbol)
        await fetchIndexDetail()
        // The News tab too, as on the other detail screens: after a failed load a pull must be
        // able to clear its failure card.
        // Pull-to-refresh: this first page replaces the feed. Every other load (the screen's
        // `.task` again after an article closes or a pushed screen pops) keeps the reader's place.
        newsPager.startOverOnNextFirstPage()
        await fetchIndexNews()
        // Pull-to-refresh must also retry the Analysis tab. Its failure path sets
        // `isTechnicalLoaded = true` with nil data, which is TERMINAL — without this
        // line one failed fetch left the tab blank for the entire life of the screen
        // and there was no gesture anywhere in the app that could recover it.
        await retryTechnicalAnalysis()
    }

    /// Re-run the technical fetch after a failure. Safe to call repeatedly.
    func retryTechnicalAnalysis() async {
        isTechnicalLoaded = false
        technicalUnavailableMessage = nil
        await fetchTechnicalAnalysis()
    }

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
        isFavorite.toggle() // optimistic UI update

        Task { @MainActor in
            do {
                if wasInWatchlist {
                    try await APIClient.shared.request(
                        endpoint: .removeFromWatchlist(stockId: indexSymbol)
                    )
                    print("✅ [IndexDetailVM] Removed \(indexSymbol) from watchlist")
                } else {
                    try await APIClient.shared.request(
                        endpoint: .addToWatchlist(stockId: indexSymbol, assetType: "index")
                    )
                    print("✅ [IndexDetailVM] Added \(indexSymbol) to watchlist")
                }

                // The server holds the change now — tell Tracking, Home and Updates.
                // Posted here, AFTER the request returned, and never on the optimistic flip
                // above: the receivers refetch, and a refetch keyed to the flip can overtake
                // the write and read the pre-toggle state (see
                // `PortfolioStore.watchlistDidChangeNotification`).
                PortfolioStore.announceWatchlistChange(
                    ticker: indexSymbol, assetType: "index",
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
                        ? "remove \(self.indexSymbol) from your watchlist"
                        : "add \(self.indexSymbol) to your watchlist",
                    signInFeature: "save this index"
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
            // and would revert their star with no error shown.
            guard generation == self.favoriteToggleGeneration else {
                print("⏭️ [IndexDetailVM] Watchlist snapshot discarded — user toggled during the fetch")
                return
            }
            self.isFavorite = watchlist.contains { $0.ticker.uppercased() == indexSymbol.uppercased() }
        } catch {
            print("⚠️ [IndexDetailVM] Watchlist check failed: \(error)")
        }
    }

    private struct WatchlistItemDTO: Codable {
        let ticker: String
    }

    func handleWebsiteTap() {
        // `profileLinkURL`: an index outside the curated profiles has website "", which
        // used to open a bare "https://"; a full URL used to become "https://https://…".
        let website = indexData?.indexProfile.website
        guard let url = profileLinkURL(website) else {
            log.warning("index \(self.indexSymbol, privacy: .public) website tap has no usable link (raw: \(website ?? "nil", privacy: .public))")
            return
        }
        openExternal(url, into: &browserLink)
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
    /// (an ETF chip used to open the equity screen). nil for this index's own symbol. The
    /// screen pushes the answer; `pendingTickerNavigation` would drop the class.
    func handleNewsTickerTap(_ ticker: String) -> SearchSelection? {
        newsPager.tickerSelection(for: ticker, screenSymbol: indexSymbol, assetType: .index)
    }

    /// A suggestion chip FILLS the Ask bar and never sends (owner 2026-12-21); see
    /// `TickerDetailViewModel.handleSuggestionTap`.
    func handleSuggestionTap(_ suggestion: IndexAISuggestion) {
        aiInputText = suggestion.text
    }

    func handleAISend() {
        guard !aiInputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        let query = aiInputText
        aiInputText = ""
        pendingAIQuery = query
    }

    func updateChartRange(_ range: ChartTimeRange) {
        selectedChartRange = range
    }

    /// The chart has panned to within a screen of its left floor (or the user tapped Retry
    /// on the "Couldn't load older prices" marker): page in the next older bars.
    func loadOlderChartBars(userInitiated: Bool) {
        chartHistory.requestOlder(force: userInitiated)
    }

    // MARK: - Live Price

    /// Was `connectLivePrice()`. Its comment claimed "the stream is public for these
    /// symbols" — untrue since the account-only wall, and moot now: FMP excludes streaming
    /// from the Order Form, `_TICKER_RE` never accepted a `^` symbol anyway, and the socket
    /// answered 401. The 30s live-slice timer is the whole mechanism.
    func startLivePriceUpdates() {
        startChartRefreshTimer()
        extendedHoursFeed.resume(interval: extendedHoursInterval)
    }

    func stopLivePriceUpdates() {
        stopChartRefreshTimer()
        extendedHoursFeed.stop()
    }

    // MARK: - Chart Refresh Timer

    private func startChartRefreshTimer() {
        chartRefreshTask?.cancel()
        chartRefreshTask = Task { [weak self] in
            // Armed outside the active window (a foreground on Saturday): catch the header
            // up now rather than a tick later. No-op when it is current or not loaded yet.
            if !MarketHoursUtil.isMarketActive() { await self?.settleAfterBell() }
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 30_000_000_000) // 30 seconds
                guard !Task.isCancelled else { break }
                guard let self = self else { break }

                // Outside the active window the tick only catches up past the bell, once
                // (see `settleAfterBell`); it used to do nothing at all there.
                if !MarketHoursUtil.isMarketActive() { await self.settleAfterBell() }
                guard MarketHoursUtil.isMarketActive() else { continue }

                // The LIGHT slice, not the whole detail payload. Bars only when the chart
                // is intraday: on a daily chart a 30-second refresh cannot move a candle.
                // The level header refreshes either way — the old `isIntraday` guard froze
                // it entirely on a daily chart.
                await self.refreshLiveSlice(
                    includeChart: self.chartSettings.selectedInterval.isIntraday
                )
            }
        }
    }

    /// The one catch-up the refresh makes while the clock is OUTSIDE the active window.
    ///
    /// The 30 s timer refreshes only while `MarketHoursUtil.isMarketActive()`, so once the
    /// window shut nothing moved the header again: on a half-day it stopped AT the 13:00 bell
    /// (a pre-close level under "Market Open"), a screen left open past 20:00 said "After
    /// Hours" all night, and a phone unlocked on Saturday kept Friday afternoon's level under
    /// a live badge until Monday. One light slice once the last bell has settled carries the
    /// close and the server's closed status (`merged(into:)` heals the badge). It runs only
    /// while the header on screen predates that settled bell or was fetched inside the active
    /// window, so it stops once a read lands that is surely past both; a failed read is
    /// retried every `afterBellRetrySeconds`. The stamp is the OLDEST the answer can be
    /// (`headerFetchedAt`), so a read whose server build may predate 20:00 or the settled bell
    /// is followed by one more, `afterBellRetrySeconds` later: two or three light reads per
    /// close, then nothing until the next one.
    private func settleAfterBell(now: Date = Date()) async {
        guard indexData != nil else { return }
        let fetchedAt = headerFetchedAt ?? .distantPast
        let settled = MarketHoursUtil.lastRegularClose(before: now)
            .addingTimeInterval(Self.afterBellSettleSeconds)
        guard now >= settled,
              fetchedAt < settled || MarketHoursUtil.isMarketActive(at: fetchedAt) else { return }
        if let tried = afterBellAttemptAt, now.timeIntervalSince(tried) < Self.afterBellRetrySeconds {
            return
        }
        afterBellAttemptAt = now
        log.info("index \(self.indexSymbol, privacy: .public): header predates the settled bell — one catch-up slice")
        await refreshLiveSlice(includeChart: chartSettings.selectedInterval.isIntraday)
    }

    private func stopChartRefreshTimer() {
        chartRefreshTask?.cancel()
        chartRefreshTask = nil
    }

    // MARK: - News Pagination

    func loadMoreNews() {
        guard !isLoadingMoreNews, !isNewsLoading, hasMoreNews else { return }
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
        let symbol = indexSymbol
        let outcome = await NewsFeedPager.fetchPage(screen: "Index", symbol: symbol, offset: offset) {
            try await APIClient.shared.request(
                endpoint: .getIndexNews(
                    symbol: symbol, limit: NewsFeedPager.serverPageSize, offset: offset
                ),
                responseType: TickerNewsFeedResponse.self
            )
        }
        let applied = newsPager.apply(outcome, offset: offset, generation: generation) {
            mapApiToUiArticle($0)
        }
        guard applied, case .page = outcome else { return }
        await enrichVisibleArticles()
    }

    // MARK: - Technical Analysis

    private func fetchTechnicalAnalysis() async {
        do {
            let dto = try await APIClient.shared.request(
                endpoint: .getTechnicalAnalysis(ticker: indexSymbol),
                responseType: TechnicalAnalysisDTO.self
            )
            self.technicalAnalysisData = dto.toDisplayModel()
            self.isTechnicalLoaded = true
            self.technicalUnavailableMessage = nil
            print("✅ [IndexDetailVM] Got technical analysis for \(indexSymbol) — gauge: \(dto.gaugeValue)")
        } catch {
            print("⚠️ [IndexDetailVM] Technical analysis failed: \(error)")
            // Do NOT fabricate a BUY gauge from sampleData — a hardcoded "Buy" signal
            // on a failed fetch is financial misinformation and leaks into Cay AI
            // context. Leave nil; the Analysis section renders its honest empty state.
            self.technicalAnalysisData = nil
            self.isTechnicalLoaded = true
            // Distinguish "this asset has no history" (permanent — the service raises a
            // 404 for a ticker with no OHLCV) from "the fetch failed" (retryable). The
            // tab previously rendered nothing at all for BOTH, so a transient blip
            // looked identical to an unsupported asset and neither offered a way back.
            if case APIError.notFound = error {
                self.technicalUnavailableMessage =
                    "Technical analysis isn\u{2019}t available for this asset."
                self.technicalIsRetryable = false
            } else {
                self.technicalUnavailableMessage = "Couldn\u{2019}t load technical analysis."
                self.technicalIsRetryable = true
            }
        }
    }

    func fetchTechnicalAnalysisDetail() {
        guard technicalAnalysisDetailData == nil, !isTechnicalDetailLoading else { return }
        isTechnicalDetailLoading = true

        Task { [weak self] in
            guard let self = self else { return }
            do {
                let dto = try await APIClient.shared.request(
                    endpoint: .getTechnicalAnalysisDetail(ticker: self.indexSymbol),
                    responseType: TechnicalAnalysisDetailDTO.self
                )
                self.technicalAnalysisDetailData = dto.toDisplayModel()
                print("✅ [IndexDetailVM] Got technical analysis detail for \(self.indexSymbol)")
            } catch {
                print("⚠️ [IndexDetailVM] Technical analysis detail failed: \(error)")
                // Do NOT fabricate Apple's pivots/levels for this index (misinformation).
                self.technicalAnalysisDetailData = nil
            }
            self.isTechnicalDetailLoading = false
        }
    }

    // MARK: - Computed Properties

    var formattedPrice: String {
        indexData?.formattedPrice ?? "--"
    }

    var formattedChange: String {
        indexData?.formattedChange ?? "--"
    }

    var formattedChangePercent: String {
        indexData?.formattedChangePercent ?? "--"
    }

    var isPositive: Bool {
        indexData?.isPositive ?? true
    }

    var chartData: [Double] {
        indexData?.chartData ?? []
    }

    var chartPricePoints: [StockPricePoint] {
        indexData?.chartPricePoints ?? []
    }

    var aiSuggestions: [IndexAISuggestion] {
        IndexAISuggestion.defaultSuggestions
    }

    // MARK: - Network

    /// Fetch the fast-core slice in parallel with the full detail and paint it the moment
    /// it lands.
    ///
    /// Why: the whole screen used to sit behind ONE aggregated response — `^GSPC`
    /// measured 5.63s cold against 0.14s warm — which is the "very slow at first time
    /// open it" TestFlight report this fixes. The stock screen never had that problem
    /// despite the slowest full build of the lot, because it paints a core slice first.
    ///
    /// `try?` on purpose: core is an accelerator, so a core failure must be invisible —
    /// the full response is already in flight and owns the error path. It also
    /// deliberately does NOT touch `errorMessage` or bump `chartRequestToken`, both of
    /// which belong to the full fetch. Its bars-only follow-up (a 3M+ open) keeps the same
    /// discipline: a failure there is logged, never shown.
    private func loadCore() async {
        // Captured BEFORE the await: the stamp is what these bars were fetched for, even
        // if the pill moves while they are in flight.
        let requestedRange = selectedChartRange
        let requestedInterval = chartSettings.selectedInterval
        guard let core = try? await StockRepository.shared.getIndexCore(
            symbol: indexSymbol,
            range: requestedRange.rawValue,
            interval: requestedInterval.rawValue
        ) else { return }
        // The race guard. A core response landing AFTER the full one must be dropped, or
        // the screen would visibly step backwards from the complete model to the
        // header-only one.
        guard indexData == nil else { return }
        let slice = core.toCoreData()
        coreData = slice
        didWriteChartBars(slice.chartPricePoints, range: requestedRange, interval: requestedInterval)
        // Core carries bars for 1D/1W only (the server's `fast_only` never pulls the daily
        // history for it), so a screen opening on a remembered 3M+ sat on the placeholder
        // until the full detail landed (2-5 s cold). The bars-only route answers in
        // ~0.1-0.7 s. Only while the pills still ask for core's own request: a change made
        // since then fetches its own bars (`loadChartData`). Awaited AFTER core's write, so
        // the two can never land out of order. An empty core on 1D/1W asks too, mirroring
        // the stock screen: one cheap call, and it recovers a cold intraday blip.
        if slice.chartPricePoints.isEmpty,
           selectedChartRange == requestedRange,
           chartSettings.selectedInterval == requestedInterval {
            chartBarsOnlyGeneration += 1
            let generation = chartBarsOnlyGeneration
            await loadChartBarsOnly(range: requestedRange, interval: requestedInterval, generation: generation)
        }
    }

    private func fetchIndexDetail() async {
        let startTime = CFAbsoluteTimeGetCurrent()
        // Captured BEFORE the await: the stamp is what these bars were fetched for, even
        // if the pill moves while they are in flight (see `chartDataRange`).
        let requestedRange = selectedChartRange
        let requestedInterval = chartSettings.selectedInterval
        let symbol = indexSymbol
        // Before the await: the answer is no older than this, less the caches in front of it.
        let requestedAt = Date()
        chartRequestToken += 1
        let token = chartRequestToken
        let endpoint = APIEndpoint.getIndexDetail(symbol: symbol, range: requestedRange.rawValue, interval: requestedInterval.rawValue)

        log.debug("index detail fetch \(symbol, privacy: .public) range \(requestedRange.rawValue, privacy: .public) interval \(requestedInterval.rawValue, privacy: .public)")

        do {
            let response = try await APIClient.shared.request(
                endpoint: endpoint,
                responseType: IndexDetailResponse.self
            )
            let elapsed = String(format: "%.2f", CFAbsoluteTimeGetCurrent() - startTime)

            // Map DTOs → display models — but only if this is still the latest
            // request; a newer range change may have already painted fresher data,
            // and this (slower, earlier) response must not clobber it. The SAME
            // token gates errorMessage + streaming so a stale success can't clear a
            // newer request's error banner or start streaming on a superseded load.
            if token == self.chartRequestToken {
                self.errorMessage = nil
                let model = response.toDisplayModel()
                self.indexData = model
                // Straight from the API (no client cache on this route), but the server's
                // build can be up to `serverReadSlackSeconds` older than the request.
                self.headerFetchedAt = requestedAt.addingTimeInterval(-Self.serverReadSlackSeconds)
                // The core→full swap and pull-to-refresh land here under the SAME stamp,
                // so the chart keeps the user's window and the loader its older bars.
                didWriteChartBars(model.chartPricePoints, range: requestedRange, interval: requestedInterval)
                // NOTE: live-price connect + refresh timer are started once in
                // loadIndexData (independent of this request token), so a range change
                // that supersedes this fetch can't leave the index unstreamed.

                let snap = model.snapshotsData
                let pe = snap.valuation.peDisplay
                let level = snap.valuation.level?.rawValue ?? "unknown"
                let sectors = snap.sectorPerformance.sectors.count
                let macro = snap.macroForecast.indicators.count
                log.debug("index detail \(symbol, privacy: .public) snapshots: P/E \(pe, privacy: .public), level \(level, privacy: .public), \(sectors) sectors, \(macro) macro indicators")
            }

            // News and technical analysis are fetched via separate concurrent tasks

            self.isLoading = false

            let constituents = response.indexProfile.numberOfConstituents
            log.debug("index detail \(symbol, privacy: .public) loaded in \(elapsed, privacy: .public)s: price \(response.currentPrice), change \(response.priceChange) (\(response.priceChangePercent)%), \(response.chartData.count) chart points, \(constituents) constituents")

        } catch {
            let elapsed = String(format: "%.2f", CFAbsoluteTimeGetCurrent() - startTime)
            log.error("index detail fetch failed for \(symbol, privacy: .public) range \(requestedRange.rawValue, privacy: .public) after \(elapsed, privacy: .public)s: \(String(describing: error), privacy: .public)")

            // Don't let a STALE request's failure clobber data a newer range fetch
            // already painted (or is about to) — only surface the error/fallback if
            // this is still the latest request.
            if token == self.chartRequestToken {
                // APIClient wraps a cancellation into APIError.networkError, so `catch is
                // CancellationError` never matches: a cancelled load is not a failure to show.
                guard !Task.isCancelled else {
                    self.isLoading = false
                    return
                }
                // The typed backend error, never one fixed string: a rate limit, an expired
                // session or a decode failure all used to say "Pull to refresh" under the
                // offline glyph.
                let appError = AppError.from(error)
                self.errorMessage = appError.message
                switch appError {
                case .noConnection, .timeout:
                    self.errorIsOffline = true
                default:
                    self.errorIsOffline = false
                }
                loadFallbackData()
                // A range / interval change made before the full detail first landed is
                // re-requested here (see `loadChartData`). When THAT fails, the fast-core
                // bars still on screen belong to the PREVIOUS range: show this request's
                // answer (no bars, a note) under the new pill, never the old range's bars
                // behind an "awaiting" veil that nothing would ever lift.
                if indexData == nil, var core = coreData,
                   chartDataRange != requestedRange || chartDataInterval != requestedInterval {
                    core.chartPricePoints = []
                    coreData = core
                    didWriteChartBars([], range: requestedRange, interval: requestedInterval)
                    chartLoadFailed = true
                }
            }
            self.isLoading = false
        }
    }

    /// Light refresh: merge the volatile slice into `indexData` IN PLACE.
    ///
    /// Replaces a `loadChartData` call that re-requested the entire detail payload —
    /// including `snapshotsData`, a deep graph of AI-written valuation, sector and macro
    /// stories — and then did `self.indexData = response.toDisplayModel()`, a wholesale
    /// replacement that erased every WebSocket tick since the last refresh on a 30-second
    /// sawtooth.
    ///
    /// The socket WINS over the REST snapshot: a tick is now, a snapshot is up to 45s old.
    private func refreshLiveSlice(includeChart: Bool) async {
        // OBSERVE the token, never advance it. This runs from the 30-second timer only;
        // advancing it here discarded an in-flight USER range fetch (cold range = 0.5–5 s
        // of FMP history) whenever a tick landed mid-flight — and since the tick passes
        // `includeChart: false` on a daily range it fetched no bars either, so the chart
        // stayed on the OLD range under the NEW pill with nothing left to retry. Same
        // discipline as `CryptoDetailViewModel.refreshChartOnly`. A tick that lands after
        // a newer user fetch still drops itself (the token moved).
        let token = chartRequestToken
        // Captured BEFORE the await, together: the stamp of any bars this tick writes.
        let range = selectedChartRange
        let interval = chartSettings.selectedInterval
        let symbol = indexSymbol
        // Before the await: the answer is no older than this, less the caches in front of it.
        let requestedAt = Date()
        do {
            let light = try await StockRepository.shared.getIndexQuote(
                symbol: symbol,
                range: includeChart ? range.rawValue : nil,
                interval: includeChart ? interval.rawValue : nil
            )
            // Drop a stale response so rapid range switching can't clobber a newer range.
            guard token == self.chartRequestToken, let current = self.indexData else { return }

            let merged = light.merged(into: current, includeChart: includeChart)
            self.indexData = merged
            // As old as the answer may be: the repository's 25 s copy of a server build up to
            // `serverReadSlackSeconds` old. Stamped "now", a read at 20:00:10 answered by a
            // 19:59:30 build ("After Hours") counted as caught up, and the badge kept it all
            // night; this way the catch-up reads once more after `afterBellRetrySeconds`.
            self.headerFetchedAt = requestedAt.addingTimeInterval(
                -(Self.sliceClientCacheSeconds + Self.serverReadSlackSeconds)
            )
            // A tick that carried bars is a TAIL MERGE under the same stamp: no version bump,
            // so a window the user panned or pinched stays put, and the loader keeps the
            // older bars before it. An empty answer kept the previous bars (`merged`), so
            // it wrote none.
            if includeChart, !light.chartData.isEmpty {
                didWriteChartBars(merged.chartPricePoints, range: range, interval: interval)
            }
        } catch {
            // Handled and degraded: the next tick tries again, the screen keeps what it has.
            log.warning("index live slice refresh failed for \(symbol, privacy: .public): \(String(describing: error), privacy: .public)")
        }
    }

    /// Reload only the chart when the user changes time range (or interval).
    ///
    /// The LIGHT slice (`getIndexQuote(symbol:range:interval:)`, cached in StockRepository),
    /// not the whole detail. This used to re-request `getIndexDetail` — no client cache, the
    /// AI snapshot graph included — and replace the entire model, so every tap paid the full
    /// build's latency plus a main-thread `toDisplayModel()` of all of it. Only the bars and
    /// the header move with a range; every other section is range-independent and stays.
    private func loadChartData(range: ChartTimeRange) async {
        // A range/interval tap before the full detail has landed (the core chart is
        // interactive first): there is no model to merge a slice into, so re-request the
        // full payload for the new range instead. Bumping the token here and then finding
        // no model would discard the in-flight full response, and nothing would ever set
        // `indexData` — the Overview tab would shimmer for the life of the screen.
        //
        // The bars-only route runs ALONGSIDE that re-request: it answers in ~0.1-0.7 s
        // against the full build's 2-5 s cold, so the new range's chart is painted on the
        // core model as soon as it answers instead of waiting under an "awaiting" veil. The
        // full detail still owns the error UI, and replaces the core model when it lands
        // under the same stamp, so the chart keeps the window the user is on.
        //
        // The PILL, not `range`: `fetchIndexDetail` reads the pill too, and this Task may
        // run after a newer tap moved it — the two requests stay one pair. The generation
        // is bumped HERE, before either await (an `async let` initializer runs later, in its
        // child task, possibly after a newer tap's bump).
        guard indexData != nil else {
            let barsRange = selectedChartRange
            let barsInterval = chartSettings.selectedInterval
            chartBarsOnlyGeneration += 1
            let generation = chartBarsOnlyGeneration
            async let barsOnly: () = self.loadChartBarsOnly(range: barsRange, interval: barsInterval, generation: generation)
            await fetchIndexDetail()
            // Explicit: an `async let` left un-awaited is CANCELLED at scope exit.
            _ = await barsOnly
            return
        }
        let startTime = CFAbsoluteTimeGetCurrent()
        // Captured BEFORE the await (see `chartDataRange`). The range sink assigns the
        // range's interval synchronously before it starts this Task, so this is the pair.
        let interval = chartSettings.selectedInterval
        let symbol = indexSymbol
        log.debug("index chart reload \(symbol, privacy: .public) range \(range.rawValue, privacy: .public) interval \(interval.rawValue, privacy: .public)")
        chartRequestToken += 1
        let token = chartRequestToken

        do {
            let light = try await StockRepository.shared.getIndexQuote(
                symbol: symbol,
                range: range.rawValue,
                interval: interval.rawValue
            )

            let elapsed = String(format: "%.2f", CFAbsoluteTimeGetCurrent() - startTime)

            // Drop a stale response so a slow earlier range can't overwrite the chart
            // the user has since switched to (last-write-wins).
            guard token == self.chartRequestToken, let current = self.indexData else { return }

            // The slice's own fields (header, key stats, bars) through the same merge as the
            // 30 s tick, with ONE difference: the new range's OWN answer replaces the bars
            // even when it is empty. `merged` keeps the previous bars on an empty answer
            // (right for a tick), which drew the old range under the new pill.
            var data = light.merged(into: current, includeChart: true)
            // ...unless the bars on screen are ALREADY this range's (1Y → 3M → 1Y before the
            // 3M bars landed): an empty answer is no reason to blank a good chart, as the
            // other four detail screens rule (2026-12-21 deep check, FLOW-5).
            let showsThisRange = showsBars(range: range, interval: interval)
            if light.chartData.isEmpty && !showsThisRange { data.chartPricePoints = [] }
            let bars = data.chartPricePoints
            self.indexData = data
            didWriteChartBars(bars, range: range, interval: interval)

            if bars.isEmpty {
                chartLoadFailed = true
                log.warning("index chart reload for \(symbol, privacy: .public) range \(range.rawValue, privacy: .public) interval \(interval.rawValue, privacy: .public) returned no bars")
            } else {
                log.debug("index chart reloaded in \(elapsed, privacy: .public)s: \(bars.count) bars")
            }

        } catch {
            // `AppError.from` is the one classification of a failure; the user sees the
            // screen's own fixed note, never the backend's string.
            let reason = AppError.from(error).message
            log.error("index chart reload failed for \(symbol, privacy: .public) range \(range.rawValue, privacy: .public) interval \(interval.rawValue, privacy: .public): \(String(describing: error), privacy: .public) (\(reason, privacy: .public))")
            guard token == self.chartRequestToken, var data = self.indexData else { return }
            // The bars on screen are already this range's (tapped away and back before the
            // other range landed): the failure leaves them, as on the other detail screens.
            if showsBars(range: range, interval: interval) {
                log.warning("index chart reload for \(symbol, privacy: .public) failed — keeping this range's bars on screen")
                return
            }
            // The failure IS this range's answer: show it under the new pill instead of the
            // previous range's bars (which also left the chart veiled as "awaiting" forever).
            data.chartPricePoints = []
            self.indexData = data
            didWriteChartBars([], range: range, interval: interval)
            chartLoadFailed = true
        }
    }

    /// One range's bars ALONE (`GET /indices/{symbol}/chart` — the same builder and bars as
    /// the detail's `chart_data`), painted on the fast-core model while the full detail is
    /// still in flight. Two callers: `loadCore` (a 3M+ open, which core carries no bars for)
    /// and `loadChartData` (a range / interval change before the full detail landed).
    ///
    /// Either way the full detail is ALSO in flight: it owns the chart once it lands and the
    /// error path throughout. So this never writes `errorMessage`, never touches
    /// `chartRequestToken`, and a failure is logged, never shown — the user still gets the
    /// full detail's answer (its bars, or its "chart unavailable" note) moments later.
    ///
    /// `generation` is bumped by the CALLER, synchronously (see `chartBarsOnlyGeneration`).
    /// The answer is written only while ALL of these hold, re-checked after the await:
    ///  - it is the newest bars-only request (a newer tap's answer always wins);
    ///  - the full model has not landed (it then owns the chart, and the core model this
    ///    would paint on is no longer on screen);
    ///  - the pills still ask for this range + interval (never another range's bars under
    ///    the current pill);
    ///  - the core model is on screen (there is nothing else to paint bars on — the chart
    ///    and its pills render only once core or the full model is in hand);
    ///  - it carries bars (an empty answer leaves the chart to the full detail, which owns
    ///    the "no bars" note).
    private func loadChartBarsOnly(range: ChartTimeRange, interval: ChartInterval, generation: Int) async {
        let startTime = CFAbsoluteTimeGetCurrent()
        let symbol = indexSymbol
        do {
            let chart = try await StockRepository.shared.getAssetChart(
                asset: .indices,
                symbol: symbol,
                range: range.rawValue,
                interval: interval.rawValue
            )
            let elapsed = String(format: "%.2f", CFAbsoluteTimeGetCurrent() - startTime)
            let bars = chart.prices
            guard !bars.isEmpty else {
                log.warning("index bars-only chart for \(symbol, privacy: .public) range \(range.rawValue, privacy: .public) interval \(interval.rawValue, privacy: .public) returned no bars after \(elapsed, privacy: .public)s — left to the full detail")
                return
            }
            guard generation == chartBarsOnlyGeneration,
                  indexData == nil,
                  selectedChartRange == range,
                  chartSettings.selectedInterval == interval,
                  var core = coreData else {
                log.debug("index bars-only chart for \(symbol, privacy: .public) range \(range.rawValue, privacy: .public) interval \(interval.rawValue, privacy: .public) dropped after \(elapsed, privacy: .public)s — superseded")
                return
            }
            core.chartPricePoints = bars
            coreData = core
            didWriteChartBars(bars, range: range, interval: interval)
            log.debug("index bars-only chart for \(symbol, privacy: .public) range \(range.rawValue, privacy: .public) interval \(interval.rawValue, privacy: .public) painted in \(elapsed, privacy: .public)s: \(bars.count) bars")
        } catch {
            // Handled and degraded: the full detail is still coming and owns the error UI.
            let elapsed = String(format: "%.2f", CFAbsoluteTimeGetCurrent() - startTime)
            log.warning("index bars-only chart failed for \(symbol, privacy: .public) range \(range.rawValue, privacy: .public) interval \(interval.rawValue, privacy: .public) after \(elapsed, privacy: .public)s: \(String(describing: type(of: error)), privacy: .public): \(String(describing: error), privacy: .public)")
        }
    }

    // MARK: - Chart Writes

    /// The bookkeeping after EVERY write of the chart bars — core, the bars-only route, full
    /// detail, range or interval change, 30 s tick. `range` / `interval` are what the bars
    /// were REQUESTED for (captured before the await), never the pill at landing time.
    /// The bars on screen were written for (`range`, `interval`) and there are some.
    private func showsBars(range: ChartTimeRange, interval: ChartInterval) -> Bool {
        lastChartStamp == ChartBarsStamp(range: range, interval: interval, hasBars: true)
            && !(indexData?.chartPricePoints.isEmpty ?? true)
    }

    private func didWriteChartBars(_ bars: [StockPricePoint], range: ChartTimeRange, interval: ChartInterval) {
        if chartDataRange != range { chartDataRange = range }
        if chartDataInterval != interval { chartDataInterval = interval }
        // The backend's chart routes take the index symbol (`^GSPC`) and map it to its
        // proxy, so the loader pages by the same symbol. An index has no extended session.
        chartHistory.absorb(bars, symbol: indexSymbol, range: range, interval: interval, extendedHours: false)
        if !bars.isEmpty, chartLoadFailed { chartLoadFailed = false }
        let stamp = ChartBarsStamp(range: range, interval: interval, hasBars: !bars.isEmpty)
        if stamp != lastChartStamp {
            lastChartStamp = stamp
            chartDataVersion += 1
        }
    }

    // MARK: - News Fetching & Enrichment

    private func fetchIndexNews() async {
        self.isNewsLoading = true
        print("📡 [IndexDetailVM] fetchIndexNews() CALLED for \(indexSymbol) — requesting GET /indices/\(indexSymbol)/news")
        do {
            let response = try await APIClient.shared.request(
                endpoint: .getIndexNews(symbol: indexSymbol, limit: NewsFeedPager.serverPageSize),
                responseType: TickerNewsFeedResponse.self
            )
            let cached = response.cached ?? false
            print("✅ [IndexDetailVM] Got \(response.articles.count) news articles for \(indexSymbol) (cached: \(cached))")

            // Convert API articles to UI models, dropping unrenderable rows
            // (no parseable date) — parity with the Updates screen. Shown
            // immediately with raw data; deeper pages come from the server.
            self.newsPager.takeFirstPage(response) { mapApiToUiArticle($0) }
            self.newsError = nil
            self.isNewsLoading = false

            // Enrich ONLY the VISIBLE batch, and ONLY if the News tab is being
            // viewed. This used to enrich ALL ~50 articles on every index open —
            // the most wasteful of the detail screens. See
            // TickerDetailViewModel.fetchStockNews.
            if selectedTab == .news {
                await enrichVisibleArticles()
            }
        } catch {
            print("❌ [IndexDetailVM] Failed to fetch news for \(indexSymbol): \(error)")
            if let apiError = error as? APIError {
                print("   🔍 API Error: \(apiError)")
            }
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
        await fetchIndexNews()
    }

    /// Returns the server's ANSWER (the last attempt's rows), or nil when the last attempt
    /// threw: only an answered batch is settled, from that answer (`NewsFeedPager.settleEnrichBatch`).
    private func attemptEnrichment(articleIds: [String], maxAttempts: Int = 2) async -> [StockNewsArticle]? {
        let sent = Set(articleIds)
        var answer: [StockNewsArticle]?
        for attempt in 1...maxAttempts {
            // The retry is a request too: none once the screen is gone (`screenDisappeared`).
            guard attempt == 1 || isScreenVisible else { break }
            do {
                let enrichResponse = try await APIClient.shared.request(
                    endpoint: .enrichIndexNews(symbol: indexSymbol, articleIds: articleIds),
                    responseType: EnrichStockNewsResponse.self
                )
                answer = enrichResponse.articles
                mergeEnrichment(enrichResponse.articles)

                // Only rows THIS answer summarised, among those sent: a sent row a first-page
                // merge marked while the batch was out says nothing about the answer.
                let enrichedCount = NewsFeedPager.summarisedIds(in: enrichResponse.articles, sent: sent).count
                if enrichedCount > 0 {
                    print("✅ [IndexDetailVM] Attempt \(attempt) enriched \(enrichedCount) articles")
                    return answer
                } else if attempt < maxAttempts {
                    print("⚠️ [IndexDetailVM] Attempt \(attempt) returned 0 enriched, retrying in 3s...")
                    try await Task.sleep(nanoseconds: 3_000_000_000)
                } else {
                    print("⚠️ [IndexDetailVM] Enrichment returned 0 enriched after \(maxAttempts) attempts")
                }
            } catch {
                answer = nil
                if attempt < maxAttempts {
                    print("⚠️ [IndexDetailVM] Enrichment attempt \(attempt) failed: \(error), retrying...")
                    try? await Task.sleep(nanoseconds: 3_000_000_000)
                } else {
                    print("⚠️ [IndexDetailVM] Enrichment failed after \(maxAttempts) attempts: \(error)")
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
            let answer = await attemptEnrichment(articleIds: batch)
            // A batch that threw, or came back with nothing summarised, ends the run: the
            // next reveal asks again, instead of every remaining batch failing the same way.
            guard let answer,
                  newsPager.settleEnrichBatch(batch, answer: answer, screen: "Index", symbol: indexSymbol)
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
        print("📰 [IndexDetailVM] Merged \(actuallyEnriched)/\(enrichedArticles.count) enriched articles")
    }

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

    /// nil ⇒ no badge until AI-enriched (parity with Updates via NewsSentiment(backend:)).
    private func mapSentiment(_ sentiment: String?) -> NewsSentiment? {
        NewsSentiment(backend: sentiment)
    }

    private func parseDate(_ dateString: String) -> Date? {
        let isoFormatter = ISO8601DateFormatter()
        isoFormatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = isoFormatter.date(from: dateString) { return date }

        isoFormatter.formatOptions = [.withInternetDateTime]
        if let date = isoFormatter.date(from: dateString) { return date }

        let fallback = DateFormatter()
        fallback.dateFormat = "yyyy-MM-dd HH:mm:ss"
        fallback.locale = Locale(identifier: "en_US_POSIX")
        // New York, never UTC or the device zone: FMP's space-form timestamp is New York
        // wall-clock time (the backend's `market_hours.to_utc_instant`, verified live), and
        // every news parser reads it so, so one shared row shows one time on every screen.
        fallback.timeZone = TimeZone(identifier: "America/New_York")
        return fallback.date(from: dateString)
    }

    // MARK: - Fallback

    private func loadFallbackData() {
        // Never paint S&P 500 sample figures onto a *different* index (e.g. Dow,
        // Nasdaq): showing ^GSPC's level / P/E / sectors under ^IXIC is a wrong-index
        // masquerade (and leaks into Cay AI context). Stay in the honest empty state —
        // errorMessage drives the banner + pull-to-refresh. Mirrors the Crypto VM.
        // Technical analysis is fetched separately (see fetchTechnicalAnalysis).
        print("🔄 [IndexDetailVM] Index load failed — honest empty state (no sample seed)")
    }

    // MARK: - AI Context Builders

    /// Contextual information injected into "Ask Cay AI" chat sessions.
    var contextForCurrentTab: String? {
        var sections: [String] = []

        if let base = baseIndexContext {
            sections.append(base)
        }

        switch selectedTab {
        case .overview:
            if let ctx = overviewContext { sections.append(ctx) }
        case .news:
            if let ctx = newsContext { sections.append(ctx) }
        case .analysis:
            if let ctx = analysisContext { sections.append(ctx) }
        }

        sections.append("User is viewing the \(selectedTab.rawValue) tab of the index detail screen.")

        return sections.isEmpty ? nil : sections.joined(separator: "\n\n")
    }

    /// The index this screen's fund tracks; `indexName` is the FUND's name.
    private var trackedIndexName: String {
        switch indexSymbol.uppercased() {
        case "^GSPC": return "S&P 500"
        case "^IXIC": return "Nasdaq Composite"
        case "^DJI": return "Dow Jones Industrial Average"
        default: return indexSymbol
        }
    }

    /// The screen is served by a fund, so its price must not be read as the index's level in
    /// points ("the index trades at 727.39").
    private var baseIndexContext: String? {
        guard let data = indexData else { return nil }
        return """
        INDEX CONTEXT:
        Index: \(trackedIndexName) (\(data.symbol))
        Shown through a fund that tracks it: \(data.indexName)
        Fund share price: \(data.formattedPrice)
        Fund day change: \(data.formattedChange) \(data.formattedChangePercent)
        Every price and return here is the fund's. The index's own level in points is not shown.
        Constituents: \(data.indexProfile.numberOfConstituents)
        Weighting: \(data.indexProfile.weightingMethodology)
        Fund sponsor: \(data.indexProfile.indexProvider)
        """
    }

    private var overviewContext: String? {
        guard let data = indexData else { return nil }
        let snap = data.snapshotsData

        var parts: [String] = []

        // Key stats summary
        let allStats = data.keyStatisticsGroups.flatMap { $0.statistics }
        let statsText = allStats.map { "\($0.label): \($0.value)" }.joined(separator: ", ")
        parts.append("KEY STATISTICS: \(statsText)")

        // Valuation
        // Broken into locals deliberately: `val.level` is Optional now (it is nil when the
        // backend could not compute the P/E), and inlining `??` into the long `+` chain made
        // the expression too complex for the type-checker to solve in reasonable time.
        //
        // The chat context must NOT say "Level=Bargain" off a 0 sentinel — this text is fed
        // to the model as fact, so an unknown has to read as unknown here too.
        let val = snap.valuation
        let valLevel: String = val.level?.rawValue ?? "unavailable"
        let valPE: String = val.peKnown && val.peRatio > 0
            ? String(format: "%.1fx", val.peRatio) : "unavailable"
        let valFwd: String = val.peKnown && val.forwardPE > 0
            ? String(format: "%.1fx", val.forwardPE) : "unavailable"
        let valYield: String = val.earningsYield > 0
            ? String(format: "%.2f%%", val.earningsYield) : "unavailable"
        // The P/E is ONE US-market composite, the same on every index, and the average is
        // that same composite's own (2026-10-21) — the model must not read it as this index's.
        let valAvg: String = val.historicalAvgKnown && val.historicalAvgPE > 0
            ? String(format: "%.0fx", val.historicalAvgPE) : "unavailable"
        let valBasis: String = "US market composite (average of the sector median P/Es, "
            + "the same on every index, not this index's own P/E)"
        parts.append(
            "VALUATION — \(valBasis): P/E(TTM)=\(valPE), Forward P/E=\(valFwd), "
            + "Earnings Yield=\(valYield), Level=\(valLevel), "
            + "Composite's own \(val.historicalPeriod) avg P/E=\(valAvg)"
        )

        // ALL sector performance (not just top 5)
        let allSectors = snap.sectorPerformance.sectors
            .map { "\($0.sector): \($0.formattedChange)" }
            .joined(separator: ", ")
        parts.append("SECTOR PERFORMANCE (\(snap.sectorPerformance.advancingSectors) advancing, \(snap.sectorPerformance.decliningSectors) declining): \(allSectors)")

        // Macro forecast indicators
        let macroText = snap.macroForecast.indicators
            .map { "\($0.title) [\($0.signal.rawValue)]" }
            .joined(separator: ", ")
        if !macroText.isEmpty { parts.append("ECONOMIC OUTLOOK: \(macroText)") }

        // Performance periods
        let perfText = data.performancePeriods
            .map { "\($0.label): \(String(format: "%+.2f", $0.changePercent))%" }
            .joined(separator: ", ")
        parts.append("PERFORMANCE (the fund's returns): \(perfText)")

        return parts.joined(separator: "\n")
    }

    private var newsContext: String? {
        guard !newsArticles.isEmpty else { return nil }
        let headlines = newsArticles.prefix(5)
            .map { a in
                // sentiment is nil until AI-enriched — omit the tag then.
                a.sentiment.map { "- \(a.headline) [\($0.rawValue)]" } ?? "- \(a.headline)"
            }
            .joined(separator: "\n")
        return "RECENT NEWS:\n\(headlines)"
    }

    private var analysisContext: String? {
        guard let tech = technicalAnalysisData else { return nil }
        return "TECHNICAL: Signal=\(tech.overallSignal.rawValue), Gauge=\(tech.gaugeValue)"
    }
}
