//
//  CommodityDetailViewModel.swift
//  ios
//
//  ViewModel for the Commodity Detail screen.
//  Fetches real data from:
//    GET  /api/v1/commodities/{symbol}?range=3M&interval=daily
//    GET  /api/v1/commodities/{symbol}/news?limit=50[&offset=N]  (deeper pages: NewsFeedPager)
//    POST /api/v1/commodities/{symbol}/news/enrich
//    GET  /api/v1/stocks/{fmpSymbol}/technical-analysis
//    GET  /api/v1/stocks/{fmpSymbol}/technical-analysis/detail
//    GET  /api/v1/commodities/{symbol}/chart/history  (older bars, via ChartHistoryLoader)
//    GET  /api/v1/commodities/{symbol}/chart?range=&interval=  (one range's bars alone,
//         only until the full detail lands — see `paintBarsOnlyChart`)
//

import Foundation
import SwiftUI
import Combine
import os

@MainActor
class CommodityDetailViewModel: ObservableObject {
    // MARK: - Published Properties

    @Published var commodityData: CommodityDetailData?
    /// Fast-core first paint. Populated by `/commodities/{symbol}/core`, which answers in
    /// ~0.3s from the cheap cached sections, and rendered by the header/chart gate as
    /// `commodityData ?? coreData`.
    ///
    /// Written ONLY while `commodityData` is still nil (see `loadCore`), so a slow core
    /// response can never overwrite the full model. Mirrors `TickerDetailViewModel`.
    @Published var coreData: CommodityCoreData?

    /// What the header + chart render: the full model when it has landed, the fast-core
    /// slice until then.
    ///
    /// Written as an `if let` rather than `commodityData ?? coreData` on purpose — the two
    /// sides are different concrete types and only share the protocol, so the coalescing
    /// form depends on contextual coercion that is easy to break by accident.
    var headerData: (any CommodityHeaderRenderable)? {
        if let commodityData { return commodityData }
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
    @Published var selectedTab: CommodityDetailTab = .overview
    @Published var selectedChartRange: ChartTimeRange = .threeMonths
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
    @Published var chartSettings = ChartSettings()
    /// The ONE place this screen names its asset class: the screen passes it to
    /// `TickerChartView`, and init resolves the remembered range/interval against it.
    let chartAssetContext: ChartAssetContext = .commodity
    /// Bumped ONLY when the bars in hand belong to a different (range, interval) than the
    /// previous write — a user range or interval change. Never on a timer tick, the
    /// core→full swap or pull-to-refresh: the chart keeps the user's pan across those and
    /// resets to the range's default window only on a bump. It used to bump on EVERY write,
    /// so a panned or pinched chart snapped back every 30 s during market hours.
    @Published var chartDataVersion: Int = 0
    /// The range / interval the bars in hand were REQUESTED for — captured before the
    /// await, never the pill at landing time. The pill flips on the tap and the bars arrive
    /// later; the chart maps the bars by these, and veils itself while they differ.
    @Published var chartDataRange: ChartTimeRange?
    @Published var chartDataInterval: ChartInterval?
    /// True when the user's range / interval change FAILED: its bars are cleared rather than
    /// leaving the previous selection's under the new pill (where the chart would sit veiled,
    /// awaiting bars that never come), and the screen says so on a daily range. Reset when
    /// the user picks again, and by any write that carries bars.
    @Published private(set) var chartLoadFailed = false
    /// Older bars for the chart, paged in as the user pans left. Fed every write of the
    /// chart bars (`didWriteChartBars`) so its store stays contiguous with them.
    let chartHistory: ChartHistoryLoader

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

    // News state
    /// TRUE from the start: `loadCommodityData` fetches the news with everything else, so the
    /// tab's first frame (a deep link straight to News) is its loading state, never a false
    /// "No News Available". Every path of `fetchCommodityNews` ends it.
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

    let commoditySymbol: String
    private let apiClient = APIClient.shared
    private var cancellables = Set<AnyCancellable>()
    /// Mirrors IndexDetailViewModel. The commodity screen previously had NO live price
    /// path at all — `chartRefreshTask` below was declared and never assigned, so the
    /// quote was frozen for the entire life of the screen while the field implied a
    /// refresh that never ran. The 30s timer is what fixed that, and with the FMP
    /// WebSocket gone it is the whole mechanism.
    private var chartRefreshTask: Task<Void, Never>?
    /// The OLDEST moment the header on screen can describe: when the request that last brought
    /// it up to date (a live slice merged into `commodityData`, or the full detail) was made,
    /// less every cache that may sit in front of its answer. `settleAfterBell` compares it to
    /// the bell, so it must never claim a newer read than the answer can be.
    private var headerFetchedAt: Date?
    /// The last catch-up `settleAfterBell` asked for, so a failing read is retried every
    /// `afterBellRetrySeconds` rather than on every 30 s tick all weekend.
    private var afterBellAttemptAt: Date?
    /// How long after the bell the close is taken as settled (a regular day polls on past
    /// 16:00 into after-hours, so this only binds on a half-day and after a background).
    private static let afterBellSettleSeconds: TimeInterval = 120
    private static let afterBellRetrySeconds: TimeInterval = 120
    /// `StockRepository` serves the full detail from a copy up to this old (`CacheTTL.volatile`).
    private static let detailClientCacheSeconds: TimeInterval = 120
    /// `StockRepository` serves the light slice from a copy up to this old (`CacheTTL.chart`).
    private static let sliceClientCacheSeconds: TimeInterval = 25
    /// How much older than its request the SERVER's answer can be. Both routes project one
    /// assembled build cached 45 s (`commodity_service._QUOTE_TTL`), whose quote leg is cached
    /// 45 s more, read from the shared price service's 30 s single quote
    /// (`price_service._QUOTE_TTL`). The build's market status is set when it is assembled, so
    /// a read just past 20:00 can still say "After-Hours", and one just past a half-day bell
    /// still hold a pre-bell price.
    private static let serverReadSlackSeconds: TimeInterval = 45 + 45 + 30
    /// When the full detail last landed. The repository answers it from that copy until
    /// `detailClientCacheSeconds` later, so a re-appear before then takes the light slice.
    private var fullDetailLandedAt: Date?
    /// Monotonic token for detail/chart fetches. Each captures the value before
    /// awaiting and only applies its result if still current — so a slow
    /// out-of-order response can't clobber a newer one during rapid range switching.
    private var detailRequestGen = 0
    /// The same kind of token for `paintBarsOnlyChart`, kept apart from `detailRequestGen` on
    /// purpose: the bars-only fetch runs ALONGSIDE a full fetch, so bumping that one would
    /// discard the full response it is only meant to get ahead of. Bumped on every bars-only
    /// request, so a newer pick's answer always wins — even over an older answer for the same
    /// range (tap 6M → 1Y → 6M while the first 6M answer is still in flight).
    private var barsOnlyChartGeneration = 0
    /// True while the range sink assigns the range's default interval, so the
    /// interval sink doesn't ALSO reload (one range change would otherwise fire two
    /// identical fetches when the range crosses an interval boundary).
    private var suppressIntervalReload = false

    /// What the last write of the chart bars was fetched for. A commodity has no extended
    /// session, so (range, interval) is the request; `hasBars` is part of the stamp because
    /// an EMPTY write (a cold fast core carries no daily bars, a failed range change) commits
    /// a window against zero bars — the first bars after it must open on the range's default
    /// window, not on the 10-bar minimum that empty window clamps to. `chartDataVersion`
    /// moves only when the stamp changes.
    private struct ChartBarsStamp: Equatable {
        let range: ChartTimeRange
        let interval: ChartInterval
        let hasBars: Bool
    }
    private var lastChartStamp: ChartBarsStamp?
    private let log = Logger(subsystem: "com.caydex.ios", category: "CommodityDetailViewModel")
    /// The pre-market / after-hours print and the last session's after-hours bars of the
    /// instrument this screen SHOWS (owner, 2026-12-08): the header's second line and the 1D
    /// chart's gray tail. See `TickerDetailViewModel.extendedHours`.
    @Published private(set) var extendedHours: ExtendedHoursSnapshot?
    /// Owns the `/extended-hours` reads and their cadence; republished as `extendedHours`.
    private let extendedHoursFeed: ExtendedHoursFeed

    // MARK: - Initialization

    init(commoditySymbol: String) {
        self.commoditySymbol = commoditySymbol
        // No repository is injected into this view model (it reads `StockRepository.shared`
        // throughout), so the loader takes the same default.
        self.chartHistory = ChartHistoryLoader(asset: .commodities)
        self.extendedHoursFeed = ExtendedHoursFeed(asset: .commodities, symbol: commoditySymbol)

        // Seed the range AND interval as a resolved pair BEFORE the `.dropFirst()`-ed sinks
        // (so it fires nothing): the user's remembered range and that range's interval,
        // resolved for a commodity (a 2Y picked on crypto opens 1Y), else 3M + its default.
        //
        // This screen used to seed NO interval at all — the only fix the ETF and index
        // screens had and this one lacked. Every cold open requested
        // `?range=3M&interval=5min` (the backend quietly served daily), and because 5min is
        // intraday the 30-second timer pulled bars on a daily chart and bumped
        // `chartDataVersion`, resetting pinch-zoom every 30 s during market hours.
        // Read-only — a fallback is never stored over the preference.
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
                self.extendedHoursFeed.setInterval(ExtendedHoursFeed.tailInterval(
                    range: range, interval: self.chartSettings.selectedInterval))
                Task { await self.refreshLiveSlice(includeChart: true, userInitiated: true) }
            }
            .store(in: &cancellables)

        chartSettings.$selectedInterval
            .dropFirst()
            .removeDuplicates()
            .sink { [weak self] interval in
                guard let self = self else { return }
                guard !self.suppressIntervalReload else { return }
                // `interval` is the NEW value (the sink fires before the property is set).
                self.extendedHoursFeed.setInterval(ExtendedHoursFeed.tailInterval(
                    range: self.selectedChartRange, interval: interval))
                Task { await self.refreshLiveSlice(includeChart: true, userInitiated: true) }
            }
            .store(in: &cancellables)

        // The screen reads `chartHistory.state` through this view model, so the loader's
        // changes must re-publish here — an older page landing has to redraw the chart.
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

    // MARK: - Data Loading

    func loadCommodityData() {
        // The screen's `.task` runs this again every time it re-appears (a pushed related
        // asset pops, an article closes). With the full model already on screen the header is
        // brought up to date without stepping it back (`refreshHeaderOnReappear`); the news,
        // the Analysis tab and the star still refresh as before.
        let hasFullModel = commodityData != nil
        if !hasFullModel {
            isLoading = true
            errorMessage = nil
        }
        // In parallel with the first read, so the after-hours line paints with the header.
        extendedHoursFeed.resume(interval: extendedHoursInterval)

        Task { [weak self] in
            guard let self = self else { return }
            // One-time setup, deliberately NOT gated on the detail request token: a
            // range change during the initial fetch supersedes it, and a stale response
            // would then skip this and leave the screen with no 30s refresh. The timer
            // self-gates, so this is cheap when the market for this symbol is shut.
            self.startLivePriceUpdates()
            if hasFullModel {
                async let sliceTask: () = self.refreshHeaderOnReappear()
                async let newsTask: () = self.fetchCommodityNews()
                async let technicalTask: () = self.fetchTechnicalAnalysis()
                async let watchlistTask: () = self.checkWatchlistStatus()
                _ = await (sliceTask, newsTask, technicalTask, watchlistTask)
                return
            }
            // Fast core, in parallel with the full detail: whichever lands first paints.
            async let coreTask: () = self.loadCore()
            async let detailTask: () = self.fetchCommodityDetail()
            async let newsTask: () = self.fetchCommodityNews()
            async let technicalTask: () = self.fetchTechnicalAnalysis()
            async let watchlistTask: () = self.checkWatchlistStatus()
            _ = await (coreTask, detailTask, newsTask, technicalTask, watchlistTask)
        }
    }

    /// The re-appear's header read, with the full model already on screen.
    ///
    /// While the repository still holds the full detail (`detailClientCacheSeconds` after it
    /// landed), re-reading it answers that copy, and assigning it wholesale stepped the header,
    /// key stats and chart tail BACK from the newer 30 s slice: the light slice merges in place
    /// instead. Once that copy has expired the full detail is re-read, as before: the slice
    /// carries no bars on a daily chart and no performance or benchmark, so a screen popped
    /// back to the next afternoon would otherwise keep yesterday's last daily candle.
    private func refreshHeaderOnReappear() async {
        if let landed = fullDetailLandedAt,
           Date().timeIntervalSince(landed) < Self.detailClientCacheSeconds {
            await refreshLiveSlice(
                includeChart: chartSettings.selectedInterval.isIntraday,
                userInitiated: false
            )
        } else {
            await fetchCommodityDetail()
        }
    }

    func refresh() async {
        errorMessage = nil
        // Drop this asset's CLIENT-side cache first — otherwise the gesture does no
        // network work for anything served by StockRepository (news 60s, analyst /
        // sentiment / technical 30 min, ETF profile + holdings-risk + dividends 24h
        // against a process-lifetime singleton). Backend caches still absorb the
        // upstream cost; this only bypasses the on-device copy.
        // Both spellings: Home's Market Pulse pushes "GCUSD" while a search selection can
        // push the bare root, and `invalidate` matches whole `_`-separated key components.
        StockRepository.shared.invalidate(
            symbol: commoditySymbol,
            aliases: [commoditySymbol.uppercased().hasSuffix("USD")
                        ? String(commoditySymbol.dropLast(3))
                        : commoditySymbol + "USD"]
        )
        await fetchCommodityDetail()
        // Pull-to-refresh: this first page replaces the feed. Every other load (the screen's
        // `.task` again after an article closes or a pushed screen pops) keeps the reader's place.
        newsPager.startOverOnNextFirstPage()
        await fetchCommodityNews()
        // See IndexDetailViewModel.refresh — the technical failure path is terminal, so
        // refresh is the only thing that can un-stick a blank Analysis tab.
        await retryTechnicalAnalysis()
    }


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
    /// deliberately does NOT touch `errorMessage` or bump any request token, both of
    /// which belong to the full fetch.
    ///
    /// When core answers a daily-or-coarser range with NO bars (a cold section — see the
    /// comment at the call), it follows up with the bars-only route for that same selection
    /// (`paintBarsOnlyChart`), so a screen opening on a remembered 3M+ range draws its chart
    /// in well under a second instead of waiting for the full detail.
    private func loadCore() async {
        // Captured BEFORE the await: the bars are stamped with what was asked for. A range
        // tap while core is in flight must not label these bars with the new pill.
        let range = selectedChartRange
        let interval = chartSettings.selectedInterval
        guard let core = try? await StockRepository.shared.getCommodityCore(
            symbol: commoditySymbol,
            range: range.rawValue,
            interval: interval.rawValue
        ) else { return }
        // The race guard. A core response landing AFTER the full one must be dropped, or
        // the screen would visibly step backwards from the complete model to the
        // header-only one.
        guard commodityData == nil else { return }
        var slice = core.toCoreData()
        // The pill moved while core was in flight AND the newer pick already answered the
        // chart (its full fetch failed and cleared the bars — `noteChartRequestFailed`):
        // this older range's bars would sit veiled under the new pill for good. Paint the
        // header only, keeping the chart as that answer left it.
        let pillMoved = range != selectedChartRange || interval != chartSettings.selectedInterval
        if pillMoved, lastChartStamp != nil {
            slice.chartPricePoints = coreData?.chartPricePoints ?? []
            coreData = slice
            return
        }
        coreData = slice
        didWriteChartBars(slice.chartPricePoints, range: range, interval: interval)
        // A cold core answers a DAILY-or-coarser selection with no bars: `fast_only` serves
        // those only from Tier-2 and never pulls the daily history to build them. That left a
        // screen opening on a remembered 3M/6M/1Y/5Y/ALL on the chart placeholder until the
        // full detail landed (2-5 s cold), while the bars-only route answers in ~0.1-0.7 s.
        // Not on 1D/1W: core fetched those intraday bars itself, so an empty answer there is
        // what the bars-only route would say too (FRED has no intraday; a failed fetch is []).
        // Not when the pill already moved: the pick that moved it fetches its own bars
        // (`refreshLiveSlice`). The full model cannot have landed here — there is no await
        // between the race guard above and this line — and the helper re-checks after its own.
        if slice.chartPricePoints.isEmpty, !interval.isIntraday, !pillMoved {
            await paintBarsOnlyChart(range: range, interval: interval)
        }
    }

    // MARK: - Bars-Only Chart

    /// Fetch ONE selection's bars from the bars-only route (`GET /commodities/{symbol}/chart`)
    /// and paint them on the fast-core model, while the full detail is still on its way.
    ///
    /// Why: the full detail is 2-5 s cold, and until it lands the chart had nothing to draw for
    /// a daily-or-coarser range — on first paint (core skips those bars when cold) and after a
    /// range tap (which re-requests the full detail, so it waited just as long). The route runs
    /// the SAME symbol mapping and bar builder as the detail's `chart_data`, so these are the
    /// bars the full model would paint.
    ///
    /// Writes ONLY while `commodityData` is nil, and only onto `coreData`: once the full model
    /// is on screen it owns the chart, and a range tap there uses the light `/quote` slice.
    /// Every guard is re-checked after the await, because the pill, the full model and a newer
    /// request can all move under it — never another range's bars under the current pill.
    ///
    /// An EMPTY answer is written too, exactly as a user pick through the light slice writes
    /// one: it is the true answer (WTI / Henry Hub have no 1D/1W bars by design), and keeping
    /// the previous selection's bars under the new pill is the bug `refreshLiveSlice` fixed. On
    /// first paint it changes nothing — core already wrote that selection's empty answer.
    ///
    /// A failure is silent to the user — the full detail is still in flight and owns the error
    /// path (`fetchCommodityDetail` → `noteChartRequestFailed`) — but it is LOGGED: an
    /// accelerator that fails every time would otherwise look exactly like a slow backend.
    private func paintBarsOnlyChart(range: ChartTimeRange, interval: ChartInterval) async {
        // Taken FIRST, before any early return, so any older answer still in flight is
        // dropped the moment a newer pick asks.
        barsOnlyChartGeneration &+= 1
        let generation = barsOnlyChartGeneration
        guard commodityData == nil,
              selectedChartRange == range,
              chartSettings.selectedInterval == interval else { return }
        let symbol = commoditySymbol
        let shape = "\(range.rawValue)/\(interval.rawValue)"
        let startTime = CFAbsoluteTimeGetCurrent()
        do {
            let chart = try await StockRepository.shared.getAssetChart(
                asset: .commodities,
                symbol: symbol,
                range: range.rawValue,
                interval: interval.rawValue
            )
            // Drop the answer when a newer bars-only request superseded it, the full model
            // landed meanwhile (it owns the chart now), or the pills moved on (these would be
            // another selection's bars under them). `coreData` is the model on screen while the
            // full one is nil — the pills live inside the chart, so a pick cannot precede it —
            // and with no model there is nothing to paint on.
            guard generation == barsOnlyChartGeneration,
                  commodityData == nil,
                  selectedChartRange == range,
                  chartSettings.selectedInterval == interval,
                  var slice = coreData else { return }
            slice.chartPricePoints = chart.prices
            coreData = slice
            // Same turn as the write above, through the ONE bar-write funnel.
            didWriteChartBars(slice.chartPricePoints, range: range, interval: interval)
            let elapsed = String(format: "%.2f", CFAbsoluteTimeGetCurrent() - startTime)
            let barCount = chart.prices.count
            log.debug("bars-only chart painted for \(symbol, privacy: .public) \(shape, privacy: .public) in \(elapsed, privacy: .public)s, \(barCount) bars")
        } catch {
            let kind = String(describing: type(of: error))
            let reason = String(describing: error)
            log.warning("bars-only chart failed for \(symbol, privacy: .public) \(shape, privacy: .public) (\(kind, privacy: .public)): \(reason, privacy: .public) — the full detail still owns the chart")
        }
    }

    // MARK: - Chart Bars Bookkeeping

    /// Every write of the chart bars ends here — core, full (first load and pull-to-refresh),
    /// a range/interval tap and the 30-second slice — with the range and interval those bars
    /// were REQUESTED for.
    ///
    /// Call it in the same main-actor turn as the bar write, so the chart never sees new bars
    /// with the previous stamp or history.
    private func didWriteChartBars(_ bars: [StockPricePoint], range: ChartTimeRange, interval: ChartInterval) {
        if chartDataRange != range { chartDataRange = range }
        if chartDataInterval != interval { chartDataInterval = interval }
        // A commodity has no pre/after-hours session, so its bars are never extended.
        chartHistory.absorb(bars, symbol: commoditySymbol, range: range, interval: interval, extendedHours: false)
        if !bars.isEmpty, chartLoadFailed { chartLoadFailed = false }
        let stamp = ChartBarsStamp(range: range, interval: interval, hasBars: !bars.isEmpty)
        guard stamp != lastChartStamp else { return }
        lastChartStamp = stamp
        chartDataVersion += 1
    }

    /// A chart request for `range` / `interval` failed (call it only for a CURRENT request —
    /// after the gen guard). When the bars on screen belong to ANOTHER selection they must
    /// not stay under this pill: clear them and stamp the request, so the chart shows this
    /// selection's answer instead of veiling the old one forever. When they already ARE this
    /// selection's bars (a pull-to-refresh failed, the user tapped away and back) they stay.
    /// Nothing drawn yet → nothing to correct: the full fetch's error card owns that state.
    private func noteChartRequestFailed(range: ChartTimeRange, interval: ChartInterval) {
        guard let shown = lastChartStamp else { return }
        if shown.range == range, shown.interval == interval {
            if !shown.hasBars { chartLoadFailed = true }
            return
        }
        if commodityData != nil {
            commodityData?.chartPricePoints = []
        } else {
            coreData?.chartPricePoints = []
        }
        didWriteChartBars([], range: range, interval: interval)
        chartLoadFailed = true
    }

    /// The chart panned toward the oldest bar in hand, or the user tapped Retry
    /// (`userInitiated`, which skips the loader's post-failure back-off).
    func loadOlderChartBars(userInitiated: Bool) {
        chartHistory.requestOlder(force: userInitiated)
    }

    // MARK: - Detail Fetch

    private func fetchCommodityDetail() async {
        // Range AND interval captured before the await — they stamp the bars that land.
        let range = selectedChartRange
        let interval = chartSettings.selectedInterval
        let symbol = commoditySymbol
        let startTime = CFAbsoluteTimeGetCurrent()
        // Before the await: the answer is no older than this, less the caches in front of it.
        let requestedAt = Date()
        detailRequestGen += 1
        let gen = detailRequestGen

        do {
            let response = try await StockRepository.shared.getCommodityDetail(
                symbol: symbol,
                range: range.rawValue,
                interval: interval.rawValue
            )

            // Drop a stale response (a newer load/refresh/range-change superseded it).
            guard gen == self.detailRequestGen else { return }
            let elapsed = String(format: "%.1f", CFAbsoluteTimeGetCurrent() - startTime)
            let model = response.toDisplayModel()
            self.commodityData = model
            // Stamped as old as the answer may be (the repository's 120 s copy of a server
            // build up to `serverReadSlackSeconds` old), so `settleAfterBell` never mistakes a
            // pre-bell copy for a fresh read.
            self.headerFetchedAt = requestedAt.addingTimeInterval(
                -(Self.detailClientCacheSeconds + Self.serverReadSlackSeconds)
            )
            self.fullDetailLandedAt = Date()
            self.didWriteChartBars(model.chartPricePoints, range: range, interval: interval)
            self.isLoading = false
            self.errorMessage = nil

            let barCount = model.chartPricePoints.count
            let shape = "\(range.rawValue)/\(interval.rawValue)"
            log.debug("loaded \(symbol, privacy: .public) \(shape, privacy: .public) in \(elapsed, privacy: .public)s, \(barCount) chart bars")

        } catch {
            let shape = "\(range.rawValue)/\(interval.rawValue)"
            let reason = String(describing: error)
            log.error("detail load failed for \(symbol, privacy: .public) \(shape, privacy: .public): \(reason, privacy: .public)")
            // Drop a STALE failure: if a newer range fetch/refresh already superseded
            // this request (and may have painted correct data), don't stamp a false
            // error banner over it. Mirrors the success-path gen guard above.
            guard gen == self.detailRequestGen else { return }
            self.isLoading = false
            // A range tap while only the fast core was on screen lands here (see
            // `refreshLiveSlice`): core's bars are the PREVIOUS range's, so they must not
            // stay under the new pill.
            self.noteChartRequestFailed(range: range, interval: interval)

            if let apiError = error as? APIError {
                switch apiError {
                case .networkError:
                    self.errorMessage = "Unable to connect. Check your internet connection."
                case .serverError(let code):
                    self.errorMessage = "Server error (\(code)). Please try again."
                case .notFound:
                    self.errorMessage = "Commodity data not found for \(commoditySymbol)."
                case .rateLimited:
                    self.errorMessage = "High demand right now — please try again in a moment."
                case .businessError(_, let message):
                    // Backend typed error (e.g. FMP_RATE_LIMITED) — surface its
                    // actionable user_message instead of a generic string.
                    self.errorMessage = message
                default:
                    self.errorMessage = "Something went wrong. Please try again."
                }
            } else {
                self.errorMessage = "Unexpected error. Please try again."
            }

            // Do NOT substitute Gold's data (previously sampleGold) for a
            // different commodity — that's financial misinformation. Keep real
            // data if a prior load succeeded; otherwise stay in the honest
            // skeleton/empty state. errorMessage drives any banner; the header
            // shows the real symbol and pull-to-refresh retries.
        }
    }

    // MARK: - Live Price

    /// Was `connectLivePrice()`, paired with an `observeLivePrice()` Combine sink. Its
    /// comment claimed "the stream is public for these symbols" — untrue since the
    /// account-only wall, and moot now: streaming is excluded from the FMP Order Form and
    /// the socket answered 401. The 30s live-slice refresh is the whole mechanism, and it
    /// already fell back to the REST values whenever the feed did not tick.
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
                // `symbolTradesAroundTheClock` answers false for a commodity CODE since
                // Phase 4 (GLD trades the equity session; a FRED print moves once a day),
                // so this reduces to the equity-hours gate the index copy uses — the
                // ~23h futures wording that used to sit here described GCUSD, which no
                // screen shows any more. Kept as the shared predicate so crypto-shaped
                // symbols reaching this screen would still refresh overnight.
                // NO `isIntraday` gate any more. It used to skip the whole refresh on a
                // daily chart, which froze the PRICE HEADER for the life of the screen —
                // the light slice costs ~1.2 KB, so there is no reason to skip it. Bars
                // are still only requested when the chart is actually intraday, because
                // on a daily chart 30 seconds cannot move one.
                guard MarketHoursUtil.symbolTradesAroundTheClock(self.commoditySymbol)
                        || MarketHoursUtil.isMarketActive() else { continue }

                await self.refreshLiveSlice(
                    includeChart: self.chartSettings.selectedInterval.isIntraday,
                    userInitiated: false
                )
            }
        }
    }

    /// The one catch-up the refresh makes while the clock is OUTSIDE the active window.
    ///
    /// The 30 s timer refreshes a commodity code only while `MarketHoursUtil.isMarketActive()`,
    /// so once the window shut nothing moved the header again: on a half-day it stopped AT
    /// the 13:00 bell (a pre-close price under a live badge), a screen left open past 20:00
    /// kept its after-hours status all night, and a phone unlocked on Saturday kept Friday
    /// afternoon's price until Monday. One light slice once the last bell has settled carries
    /// the close and the server's closed status (`refreshLiveSlice` rewrites `marketStatus`).
    /// It runs only while the header on screen predates that settled bell or was fetched
    /// inside the active window, so it stops once a read lands that is surely past both; a
    /// failed read is retried every `afterBellRetrySeconds`. The stamp is the OLDEST the answer
    /// can be (`headerFetchedAt`), so a read whose server build may predate 20:00 or the
    /// settled bell is followed by one more, `afterBellRetrySeconds` later: two or three light
    /// reads per close, then nothing until the next one. A symbol that trades around the clock
    /// never needs it: its ticks never stop.
    private func settleAfterBell(now: Date = Date()) async {
        guard commodityData != nil,
              !MarketHoursUtil.symbolTradesAroundTheClock(commoditySymbol) else { return }
        let fetchedAt = headerFetchedAt ?? .distantPast
        let settled = MarketHoursUtil.lastRegularClose(before: now)
            .addingTimeInterval(Self.afterBellSettleSeconds)
        guard now >= settled,
              fetchedAt < settled || MarketHoursUtil.isMarketActive(at: fetchedAt) else { return }
        if let tried = afterBellAttemptAt, now.timeIntervalSince(tried) < Self.afterBellRetrySeconds {
            return
        }
        afterBellAttemptAt = now
        let symbol = commoditySymbol
        log.info("commodity \(symbol, privacy: .public): header predates the settled bell — one catch-up slice")
        await refreshLiveSlice(
            includeChart: chartSettings.selectedInterval.isIntraday,
            userInitiated: false
        )
    }

    private func stopChartRefreshTimer() {
        chartRefreshTask?.cancel()
        chartRefreshTask = nil
    }

    // MARK: - Chart Range Change

    /// Light refresh: merge the volatile slice into `commodityData` IN PLACE.
    ///
    /// Replaces a `fetchChartForRange` that, despite its name, re-requested the entire
    /// ~11.9 KB detail payload and then did `self.commodityData = response.toDisplayModel()`
    /// — a wholesale replacement. Two consequences, both fixed here:
    ///
    ///  1. Every WebSocket tick that had landed since the last refresh was ERASED, on a
    ///     30-second sawtooth, on a screen whose whole point is a live price.
    ///  2. A range tap re-fetched news, profile, related quotes, performance and the
    ///     benchmark — none of which depend on the range.
    ///
    /// The socket WINS over the REST snapshot: a tick is now, a snapshot is up to 45s old.
    /// Falling back to the REST values keeps the screen alive for symbols whose upstream
    /// feed never ticks, which is the reason this loop exists at all.
    private func refreshLiveSlice(includeChart: Bool, userInitiated: Bool) async {
        // A new pick: a failure note belongs to the selection it was about, not this one.
        if userInitiated, chartLoadFailed { chartLoadFailed = false }
        // A range/interval tap while the FULL detail is still in flight (the fast-core
        // chart is interactive before it lands): re-request the full payload for the new
        // range instead. Bumping the gen here while `commodityData` is nil discarded the
        // in-flight full response, this slice then found no model to merge into, and
        // nothing ever set `commodityData` — the Overview tab shimmered forever and the
        // chart stayed on the old range under the new pill until pull-to-refresh.
        //
        // The new selection's bars are ALSO fetched alone, alongside it: the full detail is
        // 2-5 s cold and the bars-only route ~0.1-0.7 s, so the new pill's chart appears as
        // soon as that answers instead of when the whole payload does. The full fetch still
        // owns the error path and, once it lands, the chart; `paintBarsOnlyChart` drops its
        // answer if the full model got there first or the pill moved on. Captured here, before
        // either request suspends, so both are for the same pick.
        if userInitiated, commodityData == nil {
            let pickedRange = selectedChartRange
            let pickedInterval = chartSettings.selectedInterval
            async let barsOnlyTask: () = self.paintBarsOnlyChart(range: pickedRange, interval: pickedInterval)
            await fetchCommodityDetail()
            await barsOnlyTask
            return
        }
        // A user-initiated refresh supersedes anything in flight; the 30-second timer
        // only OBSERVES the gen (see the index/ETF twins), so it can never discard an
        // in-flight user range fetch — and a tick that lands after a newer user fetch
        // still drops itself below.
        if userInitiated {
            detailRequestGen += 1
        }
        let gen = detailRequestGen
        // Range AND interval captured with the gen, before the await — they stamp any bars
        // this slice writes.
        let range = selectedChartRange
        let interval = chartSettings.selectedInterval
        // Before the await: the answer is no older than this, less the caches in front of it.
        let requestedAt = Date()
        do {
            let light = try await StockRepository.shared.getCommodityQuote(
                symbol: commoditySymbol,
                range: includeChart ? range.rawValue : nil,
                interval: includeChart ? interval.rawValue : nil
            )
            // Drop a stale response so rapid range switching can't clobber a newer range.
            guard gen == self.detailRequestGen, var data = self.commodityData else { return }

            // Straight from the fresh REST slice. These were
            // `livePriceManager.livePrice ?? light.currentPrice` — the socket override
            // was always nil, so the `??` always chose exactly this.
            data.currentPrice = light.currentPrice
            data.priceChange = light.priceChange
            data.priceChangePercent = light.priceChangePercent
            data.changeKnown = light.changeKnown ?? true
            // With its last close: a bare `CommodityMarketStatus(backend:)` stripped the close
            // line the first paint showed, 30 s after the screen opened.
            data.marketStatus = light.resolvedMarketStatus
            data.keyStatisticsGroups = light.keyStatisticsGroups.map { $0.toModel() }
            // Keep the previous list when the refresh returns none — a 60s cache miss on
            // the related quotes must not blank a populated "People Also Check" row.
            if let related = light.relatedCommodities, !related.isEmpty {
                data.relatedCommodities = related.map { $0.toModel() }
            }
            // A timer TICK keeps the previous bars on an empty answer — a transient miss must
            // not blank a populated chart. A USER range/interval change must not: those bars
            // belong to the PREVIOUS range, so keeping them drew 3M dailies under a 1D pill
            // and hid the "no intraday chart" note on WTI / Henry Hub, whose 1D/1W answer is
            // empty by design (`commodity_service`). The empty answer is the true one there.
            var wroteChartBars = false
            if includeChart, userInitiated || !light.chartData.isEmpty {
                data.chartPricePoints = light.chartData.map {
                    StockPricePoint(
                        date: $0.date, close: $0.close, open: $0.open,
                        high: $0.high, low: $0.low, volume: $0.volume
                    )
                }
                wroteChartBars = true
            }
            // performancePeriods / commodityProfile / benchmarkSummary are untouched:
            // they are range-independent and cannot change between refreshes.
            self.commodityData = data
            // As old as the answer may be: the repository's 25 s copy of a server build up to
            // `serverReadSlackSeconds` old. Stamped "now", a read at 20:00:10 answered by a
            // 19:59:30 build ("After-Hours") counted as caught up, and the badge kept it all
            // night; this way the catch-up reads once more after `afterBellRetrySeconds`.
            self.headerFetchedAt = requestedAt.addingTimeInterval(
                -(Self.sliceClientCacheSeconds + Self.serverReadSlackSeconds)
            )
            // Same turn as the write above. A timer tick on the same (range, interval)
            // absorbs without bumping `chartDataVersion`, so a panned chart stays put.
            if wroteChartBars {
                self.didWriteChartBars(data.chartPricePoints, range: range, interval: interval)
            }
        } catch {
            let symbol = commoditySymbol
            let reason = String(describing: error)
            log.error("live slice refresh failed for \(symbol, privacy: .public) (userInitiated: \(userInitiated)): \(reason, privacy: .public)")
            // A timer tick that fails keeps what is on screen. A USER range/interval change
            // that fails must not leave the previous selection's bars under the new pill.
            guard userInitiated, includeChart, gen == self.detailRequestGen else { return }
            noteChartRequestFailed(range: range, interval: interval)
        }
    }

    // MARK: - News Fetching & Enrichment

    private func fetchCommodityNews() async {
        self.isNewsLoading = true
        print("📡 [CommodityDetailVM] Fetching news for \(commoditySymbol)")

        do {
            let response = try await apiClient.request(
                endpoint: .getCommodityNews(
                    symbol: commoditySymbol, limit: NewsFeedPager.serverPageSize
                ),
                responseType: TickerNewsFeedResponse.self
            )
            print("✅ [CommodityDetailVM] Got \(response.articles.count) news articles (cached: \(response.cached ?? false))")

            // Drop unrenderable rows (no parseable date) — parity with Updates.
            // Deeper pages come from the server.
            self.newsPager.takeFirstPage(response) { mapApiToUiArticle($0) }
            self.newsError = nil
            self.isNewsLoading = false

            // Enrich ONLY the visible batch, ONLY when the News tab is viewed.
            // This used to enrich ALL articles on every commodity open. See
            // TickerDetailViewModel.fetchStockNews.
            if selectedTab == .news {
                await enrichVisibleArticles()
            }
        } catch {
            print("❌ [CommodityDetailVM] Failed to fetch news: \(error)")
            // A cancelled fetch (the caller went away) changes nothing on screen. APIClient can
            // wrap it into `.networkError`, so both forms are checked.
            let failure = AppError.from(error)
            guard !Task.isCancelled, !failure.isCancellation else {
                self.isNewsLoading = false
                return
            }
            // Articles already on screen stay (a failed refresh).
            // A commodity the app no longer covers (FMP_NOT_ENTITLED) has no feed at all: a
            // retry could never help, so the tab keeps its empty state.
            if case .featureUnavailable = failure {
                self.newsError = nil
            } else {
                self.newsError = failure.message
            }
        }
        self.isNewsLoading = false
    }

    /// The News tab's Try Again (shown only with no article on screen).
    func retryNews() async {
        guard !isNewsLoading else { return }
        await fetchCommodityNews()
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
                let enrichResponse = try await apiClient.request(
                    endpoint: .enrichCommodityNews(symbol: commoditySymbol, articleIds: articleIds),
                    responseType: EnrichStockNewsResponse.self
                )
                answer = enrichResponse.articles
                mergeEnrichment(enrichResponse.articles)

                // Only rows THIS answer summarised, among those sent: a sent row a first-page
                // merge marked while the batch was out says nothing about the answer.
                let enrichedCount = NewsFeedPager.summarisedIds(in: enrichResponse.articles, sent: sent).count
                if enrichedCount > 0 {
                    print("✅ [CommodityDetailVM] Attempt \(attempt) enriched \(enrichedCount) articles")
                    return answer
                } else if attempt < maxAttempts {
                    print("⚠️ [CommodityDetailVM] Attempt \(attempt) returned 0 enriched, retrying in 3s...")
                    try await Task.sleep(nanoseconds: 3_000_000_000)
                } else {
                    print("⚠️ [CommodityDetailVM] Enrichment returned 0 enriched after \(maxAttempts) attempts")
                }
            } catch {
                answer = nil
                if attempt < maxAttempts {
                    print("⚠️ [CommodityDetailVM] Enrichment attempt \(attempt) failed: \(error), retrying...")
                    try? await Task.sleep(nanoseconds: 3_000_000_000)
                } else {
                    print("⚠️ [CommodityDetailVM] Enrichment failed after \(maxAttempts) attempts: \(error)")
                }
            }
        }
        return answer
    }

    /// Only rows the backend actually enriched are marked processed; the rest stay
    /// retryable (`NewsFeedPager.mergeEnrichment`, shared by the five News tabs).
    private func mergeEnrichment(_ enrichedArticles: [StockNewsArticle]) {
        let actuallyEnriched = newsPager.mergeEnrichment(enrichedArticles)
        print("📰 [CommodityDetailVM] Merged \(actuallyEnriched)/\(enrichedArticles.count) enriched articles")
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
        let symbol = commoditySymbol
        let outcome = await NewsFeedPager.fetchPage(screen: "Commodity", symbol: symbol, offset: offset) {
            try await apiClient.request(
                endpoint: .getCommodityNews(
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
                  newsPager.settleEnrichBatch(batch, answer: answer, screen: "Commodity", symbol: commoditySymbol)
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

    // MARK: - Technical Analysis

    /// Re-run the technical fetch after a failure. Safe to call repeatedly.
    func retryTechnicalAnalysis() async {
        isTechnicalLoaded = false
        technicalUnavailableMessage = nil
        await fetchTechnicalAnalysis()
    }

    private func fetchTechnicalAnalysis() async {
        do {
            let dto = try await apiClient.request(
                endpoint: .getTechnicalAnalysis(ticker: commoditySymbol),
                responseType: TechnicalAnalysisDTO.self
            )
            self.technicalAnalysisData = dto.toDisplayModel()
            self.isTechnicalLoaded = true
            self.technicalUnavailableMessage = nil
            print("✅ [CommodityDetailVM] Got technical analysis — gauge: \(dto.gaugeValue)")
        } catch {
            print("⚠️ [CommodityDetailVM] Technical analysis failed: \(error)")
            // Do NOT fabricate a BUY gauge from sampleData — a hardcoded "Buy" signal
            // on a failed fetch is financial misinformation and leaks into the AI
            // context (contextForCurrentTab). Leave nil; the section stays empty.
            self.technicalAnalysisData = nil
            self.isTechnicalLoaded = true
            // Distinguish "this asset has no history" (permanent — the service raises a
            // 404 for a ticker with no OHLCV) from "the fetch failed" (retryable). The
            // tab previously rendered nothing at all for BOTH, so a transient blip
            // looked identical to an unsupported asset and neither offered a way back.
            // Routed through `AppError.from` (ios-swiftui.md). The backend answers
            // `FMP_NOT_ENTITLED` (409) for Crude/NatGas — a FRED daily print has no OHLCV
            // — and that maps to `.featureUnavailable`, which is PERMANENT: the old
            // `.notFound`-only test showed a Retry button that could never succeed.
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

    func fetchTechnicalAnalysisDetail() {
        guard technicalAnalysisDetailData == nil, !isTechnicalDetailLoading else { return }
        isTechnicalDetailLoading = true

        Task { [weak self] in
            guard let self = self else { return }
            do {
                let dto = try await self.apiClient.request(
                    endpoint: .getTechnicalAnalysisDetail(ticker: self.commoditySymbol),
                    responseType: TechnicalAnalysisDetailDTO.self
                )
                self.technicalAnalysisDetailData = dto.toDisplayModel()
                print("✅ [CommodityDetailVM] Got technical analysis detail for \(self.commoditySymbol)")
            } catch {
                print("⚠️ [CommodityDetailVM] Technical analysis detail failed: \(error)")
                // Do NOT fabricate Apple's pivots/levels for this commodity (misinformation).
                self.technicalAnalysisDetailData = nil
            }
            self.isTechnicalDetailLoading = false
        }
    }

    // MARK: - Watchlist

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
                    try await apiClient.request(
                        endpoint: .removeFromWatchlist(stockId: commoditySymbol)
                    )
                    print("✅ [CommodityDetailVM] Removed \(commoditySymbol) from watchlist")
                } else {
                    try await apiClient.request(
                        endpoint: .addToWatchlist(stockId: commoditySymbol, assetType: "commodity")
                    )
                    print("✅ [CommodityDetailVM] Added \(commoditySymbol) to watchlist")
                }

                // The server holds the change now — tell Tracking, Home and Updates.
                // Posted here, AFTER the request returned, and never on the optimistic flip
                // above: the receivers refetch, and a refetch keyed to the flip can overtake
                // the write and read the pre-toggle state (see
                // `PortfolioStore.watchlistDidChangeNotification`).
                PortfolioStore.announceWatchlistChange(
                    ticker: commoditySymbol, assetType: "commodity",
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
                        ? "remove \(self.commoditySymbol) from your watchlist"
                        : "add \(self.commoditySymbol) to your watchlist",
                    signInFeature: "save this commodity"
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
                print("⏭️ [CommodityDetailVM] Watchlist snapshot discarded — user toggled during the fetch")
                return
            }
            self.isFavorite = watchlist.contains { $0.ticker.uppercased() == commoditySymbol.uppercased() }
        } catch {
            print("⚠️ [CommodityDetailVM] Watchlist check failed: \(error)")
        }
    }

    private struct WatchlistItemDTO: Codable {
        let ticker: String
    }

    // MARK: - User Actions

    func handleRelatedCommodityTap(_ commodity: RelatedTicker) {
        pendingTickerNavigation = SearchSelection(symbol: commodity.symbol, type: "commodity")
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
        // The class the server gave the chip (an ETF chip opens the ETF screen), "stock" when
        // it gave none; this commodity's own chip (`GC` or `GCUSD`) goes nowhere.
        guard let selection = newsPager.tickerSelection(
            for: ticker, screenSymbol: commoditySymbol, assetType: .commodity
        ) else { return }
        pendingTickerNavigation = selection
    }

    /// A suggestion chip FILLS the Ask bar and never sends (owner 2026-12-21); see
    /// `TickerDetailViewModel.handleSuggestionTap`. It is no longer a dead control: the bar
    /// focuses its field, so the keyboard opens with the question ready to send.
    func handleSuggestionTap(_ suggestion: CommodityAISuggestion) {
        aiInputText = suggestion.text
    }

    func handleAISend() {
        guard !aiInputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        pendingAIQuery = aiInputText
        aiInputText = ""
    }

    // MARK: - AI Context

    var contextForCurrentTab: String? {
        guard let data = commodityData else { return nil }
        var parts: [String] = []
        parts.append("COMMODITY CONTEXT:")
        parts.append("Symbol: \(commoditySymbol)")
        parts.append("Name: \(data.name)")
        parts.append("Price: $\(String(format: "%.2f", data.currentPrice))")
        // Unknown is not flat: the percent is a 0.0 placeholder when the quote had no change.
        let change = data.changeKnown ? String(format: "%+.2f%%", data.priceChangePercent) : "not available"
        parts.append("Change: \(change)")

        let allStats = data.keyStatisticsGroups.flatMap { $0.statistics }
        if !allStats.isEmpty {
            let statsText = allStats.map { "\($0.label): \($0.value)" }.joined(separator: ", ")
            parts.append("KEY STATISTICS: \(statsText)")
        }

        let perfText = data.performancePeriods
            .map { "\($0.label): \(String(format: "%+.2f", $0.changePercent))%" }
            .joined(separator: ", ")
        if !perfText.isEmpty {
            parts.append("PERFORMANCE: \(perfText)")
        }

        switch selectedTab {
        case .overview:
            break
        case .news:
            if !newsArticles.isEmpty {
                let headlines = newsArticles.prefix(5)
                    .map { a in
                        // sentiment is nil until AI-enriched — omit the tag then.
                        a.sentiment.map { "- \(a.headline) [\($0.rawValue)]" } ?? "- \(a.headline)"
                    }
                    .joined(separator: "\n")
                parts.append("RECENT NEWS:\n\(headlines)")
            }
        case .analysis:
            if let tech = technicalAnalysisData {
                parts.append("TECHNICAL: Signal=\(tech.overallSignal.rawValue), Gauge=\(tech.gaugeValue)")
            }
        }

        parts.append("User is viewing the \(selectedTab.rawValue) tab.")
        return parts.joined(separator: "\n")
    }

    // MARK: - Computed Properties

    var formattedPrice: String {
        commodityData?.formattedPrice ?? "--"
    }

    var formattedChange: String {
        commodityData?.formattedChange ?? "--"
    }

    var formattedChangePercent: String {
        commodityData?.formattedChangePercent ?? "--"
    }

    var isPositive: Bool {
        commodityData?.isPositive ?? true
    }

    var chartData: [Double] {
        commodityData?.chartData ?? []
    }

    var chartPricePoints: [StockPricePoint] {
        commodityData?.chartPricePoints ?? []
    }

    var aiSuggestions: [CommodityAISuggestion] {
        CommodityAISuggestion.defaultSuggestions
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

    /// nil ⇒ no badge until AI-enriched (parity with Updates via NewsSentiment(backend:)).
    private func mapSentiment(_ sentiment: String?) -> NewsSentiment? {
        NewsSentiment(backend: sentiment)
    }

    private func parseDate(_ dateString: String) -> Date? {
        // Fractional seconds first, as the other news tabs parse them: the formatters below
        // reject "…13:09:00.123+00:00", which would drop the row here and show it there.
        let fractional = ISO8601DateFormatter()
        fractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = fractional.date(from: dateString) { return date }
        let formatters: [DateFormatter] = {
            // Fixed POSIX locale on every formatter, and the zone each shape really is. FMP's
            // space-separated "yyyy-MM-dd HH:mm:ss" is New York wall-clock time (the backend's
            // `market_hours.to_utc_instant`, verified live), read so by every news parser
            // (`UpdatesDateParser.fmpSpaced`, the detail tabs), so one shared cache row shows
            // one time on every screen. A bare day is read at the phone's own midnight, the
            // zone `TickerNewsArticle.timeAgo` prints it in.
            let posix = Locale(identifier: "en_US_POSIX")
            let iso = DateFormatter()
            iso.locale = posix; iso.timeZone = TimeZone(identifier: "UTC")
            iso.dateFormat = "yyyy-MM-dd'T'HH:mm:ssZ"
            let simple = DateFormatter()
            simple.locale = posix; simple.timeZone = TimeZone(identifier: "America/New_York")
            simple.dateFormat = "yyyy-MM-dd HH:mm:ss"
            let dateOnly = DateFormatter()
            dateOnly.locale = posix; dateOnly.timeZone = TimeZone.current
            dateOnly.dateFormat = "yyyy-MM-dd"
            return [iso, simple, dateOnly]
        }()
        for formatter in formatters {
            if let date = formatter.date(from: dateString) { return date }
        }
        return ISO8601DateFormatter().date(from: dateString)
    }
}
