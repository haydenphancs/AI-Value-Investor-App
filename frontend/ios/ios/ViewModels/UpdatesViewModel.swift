//
//  UpdatesViewModel.swift
//  ios
//
//  ViewModel for the Updates/News screen — MVVM Architecture
//
//  Data flow (all real, no mock data):
//    GET  /api/v1/updates/tabs            → filter pills (watchlist + Market)
//    GET  /api/v1/updates/feed?scope=…    → timeline + AI Insights card, one call
//    POST /api/v1/updates/news/enrich     → AI bullets + sentiment for visible rows
//
//  Two-phase render, mirroring TickerDetailViewModel's proven news pattern:
//  articles appear IMMEDIATELY from the cache-backed feed (shimmer ends there),
//  then AI enrichment merges in behind them. The user never waits on an LLM.
//
//  NOTE ON FABRICATION: this screen previously shipped 14 invented headlines and
//  3 invented "AI summaries" (Tesla delivery figures, Apple adoption rates) that
//  rendered as real market data. Nothing here may fall back to sample data on
//  failure — an honest empty state is the correct degraded behaviour.
//
//  INSTANT FIRST PAINT (2026-10-08). Two things put rows on the first visible frame:
//    1. The on-device snapshot (`UpdatesFeedSnapshot`, `AccountSnapshotStore`): the last LIVE
//       Market feed, first page, of THIS account, at most 96 h old. `prepareSnapshot()` reads
//       it from disk at tab mount (never a request) and seeds DISPLAY state only, labelled
//       "News · Updated <time>"; the live load replaces it in place. It is not live data:
//       it never enters `feedCache`, never latches `hasLoadedOnce`, never selects a chip and
//       is never enriched (a paid call) — and the view renders it only on the active tab.
//    2. The first open fetches the Market feed BESIDE /updates/tabs, not after it: the Market
//       scope needs nothing from /tabs.
//  The first load belongs to the ViewModel (`initialLoadTask`), so leaving the tab mid-load no
//  longer cancels it, and AI enrichment runs detached (`enrichTask`), so a load or a
//  pull-to-refresh ends when the rows paint, not after the model answers. A load that finishes
//  behind another tab starts no paid work until the tab is on screen (`deferredPostPaint`).
//
//  PULL-TO-REFRESH (2026-10-15). The refresh is owned here too (`refreshTask`), not by SwiftUI's
//  `.refreshable` task: SwiftUI cancels that task while the content changes under the spinner,
//  and the cancelled request ended the refresh with an empty list — "No recent stories" over a
//  feed with ~2,000 headlines. And a refresh of the scope on screen keeps its rows until the
//  answer replaces them (`loadFeed`'s `keepsShownRows`), so a pull never blanks the timeline.
//

import Foundation
import Combine
import OSLog

@MainActor
final class UpdatesViewModel: ObservableObject {
    // MARK: - Published Properties
    @Published var filterTabs: [NewsFilterTab] = []
    @Published var selectedTab: NewsFilterTab?
    @Published var insightSummary: NewsInsightSummary?
    @Published var newsArticles: [NewsArticle] = []
    @Published var groupedNews: [GroupedNews] = []
    /// The News filter the user SAVED — written only by the filter sheet's Apply (or Reset),
    /// restored in `init` (TestFlight 1.0 (9): "set up once and permanently keep them") and
    /// re-read from the store in `handleIdentityChange` (a session end clears it — see there).
    ///
    /// Not what the timeline applies: that is `effectiveFilterOptions`, cut down to the
    /// publishers in the loaded feed. Keep the two apart — writing the narrowed copy back here
    /// would silently delete a publisher the user picked on another ticker's feed.
    @Published var filterOptions: NewsFilterOptions = .default {
        didSet {
            // Not for the identity handler's re-read: a restore never writes the store back.
            if !isRereadingSavedFilter { filterOptions.save() }
            applyFiltersAndGroup()
            // A new footer identity: a sentiment filter put over a list already paged to its end
            // hides rows nobody scored, and the footer (`.end` → `.more`) must ask again — a
            // footer whose identity is unchanged fires `onAppear` once (`timelineFooterID`).
            pageGeneration &+= 1
        }
    }
    /// True only while `handleIdentityChange` re-reads the saved filter into `filterOptions`.
    private var isRereadingSavedFilter = false

    /// The filter the timeline, the chip and the empty-state copy actually use: the saved one,
    /// with sources this feed does not carry dropped (`NewsFilterOptions.restrictingSources`).
    /// Re-derived on every load, page and filter change, so a source drops in once a page
    /// that carries it arrives — the chip and the sheet's checkmarks always describe exactly
    /// what is narrowing the list, never a filter the user cannot see.
    var effectiveFilterOptions: NewsFilterOptions {
        filterOptions.restrictingSources(to: availableSources)
    }
    /// Starts TRUE: until the first load decides otherwise, the honest first frame is the
    /// skeleton (or the snapshot), never the empty state's "No recent stories".
    @Published var isLoading: Bool = true
    @Published var isRefreshing: Bool = false
    @Published var error: String?
    @Published var showFilterSheet: Bool = false

    /// The feed is empty because there is no account, not because the load broke. Kept as a
    /// FLAG rather than folded into `error`, for the reason the whole pass exists: the moment
    /// `AppError.signInRequired` is flattened to its `.message` the view can no longer tell
    /// "you need an account" from "the network died", and renders the wrong affordance — here,
    /// a "Try Again" button that re-fires a request `APIClient` refuses before it leaves the
    /// device, forever.
    ///
    /// ⚠️ A SNAPSHOT taken during `loadFeed`, not a live read of auth. Anything that changes
    /// the identity must re-run the load — `handleIdentityChange` does.
    @Published private(set) var requiresSignIn: Bool = false

    /// A credential is stored but not armed yet: "Reconnecting…", never the sign-in prompt
    /// (auth.md §5).
    @Published private(set) var isReconnecting: Bool = false

    // MARK: - On-device snapshot

    /// When the rows on screen were SAVED, while they are the on-device snapshot rather than a
    /// live answer. nil once any live (or in-memory cached) feed paints, and whenever the
    /// snapshot is dropped. The header reads "News · Updated <time>" while it is set.
    @Published private(set) var snapshotSavedAt: Date?
    /// A live or cached feed of THIS identity has painted. Until then a snapshot may be seeded;
    /// after it, never again (a seed would overwrite a live answer).
    @Published private(set) var hasShownFeed = false
    /// The scope whose live (or cached) feed is the one painted now — `hasShownFeed` per scope.
    /// Set beside every `hasShownFeed = true`; cleared when another scope's feed is asked for
    /// (never by a pull-to-refresh of the same scope) and on identity change. The news-tone
    /// chart waits on it (`UpdatesView.visibleTrend`): gated on the once-per-identity flag, a
    /// chip switch drew the new scope's chart over its skeleton, then pushed it down when the
    /// Insights card landed.
    @Published private(set) var shownFeedScope: String?

    /// "Updated 4:02 PM" / "Updated Sep 28, 4:02 PM" while a snapshot is on screen. One wording
    /// source for every tab (`AccountSnapshotPolicy.updatedLabel`).
    var snapshotUpdatedLabel: String? {
        snapshotSavedAt.map { AccountSnapshotPolicy.updatedLabel(savedAt: $0) }
    }

    /// The live refresh of an on-screen snapshot failed (not a refusal): keep the stories, say
    /// so beside them. The gate flags are checked HERE so the view's `body` never names them
    /// (the account-gate tests read the branch order from their first mention there), and a
    /// saved filter that hides every snapshot row gets the full error state instead.
    var showsSnapshotRefreshFailure: Bool {
        snapshotSavedAt != nil && error != nil && !requiresSignIn && !isReconnecting && !groupedNews.isEmpty
    }

    /// A pull-to-refresh of LIVE rows failed (not a refusal): `loadFeed` keeps the rows of the
    /// scope it refreshes, so they stay — and this says so beside them. Without it the spinner
    /// just stopped over the old stories with no word of why. Same gate terms as the snapshot's.
    var showsRefreshFailure: Bool {
        snapshotSavedAt == nil && error != nil && !requiresSignIn && !isReconnecting && !groupedNews.isEmpty
    }

    /// True for an Insights card that came from the snapshot. "Ask Cay AI" is withheld from it
    /// (on the card and in its detail sheet): the chat is grounded on the server's CURRENT card,
    /// which may not hold the bullet the user is reading, and the first send costs a credit.
    func isSnapshotInsight(_ summary: NewsInsightSummary) -> Bool {
        guard let seeded = snapshotInsightID else { return false }
        return summary.id == seeded
    }

    // MARK: - Active group + plan gate

    /// Name of the active group the pills came from, so the Manage sheet can title itself
    /// with the same word Home and Tracking use. Nil when the user has no active group.
    @Published private(set) var groupName: String?
    /// How many of the group's tickers the user's plan is hiding. Drives the single
    /// "+N more" upsell chip; 0 means render nothing at all.
    @Published private(set) var lockedTickerCount: Int = 0
    /// The plan that would unlock them, straight from the server so the client never
    /// carries a second copy of the tier ladder.
    @Published private(set) var tierRequiredForMoreTickers: String?
    /// Presents the plan paywall. A PLAN gate, so `PaywallView` — not the credits-driven
    /// `BuyCreditsView` route, which answers a 402 with a one-tap top-up.
    @Published var showPaywall: Bool = false

    /// Copy for the upsell chip. "Max" is the display name for the `premium` tier key.
    var lockedTickerLabel: String {
        "+\(lockedTickerCount) more"
    }

    /// The Tracking tab's "Sort By" choice — the strip's ticker order. Re-read whenever any
    /// screen saves it (`UpdatesView` listens for `HoldingsSort.didChangeNotification`).
    @Published private(set) var holdingsSort: HoldingsSort = HoldingsSort.load()

    func reloadHoldingsSort() {
        let stored = HoldingsSort.load()
        if stored != holdingsSort { holdingsSort = stored }
    }

    /// Tabs the chip strip renders — everything the plan lets the user open: the Market chip
    /// first, then the tickers in the Tracking tab's Holdings order.
    ///
    /// `filterTabs` carries the WHOLE group, locked entries included, because the
    /// Manage-Assets sheet is fed from it and managing your own watchlist is free. Only
    /// the strip filters; conflating the two is what made a Free user's sheet show one
    /// ticker out of twenty with no way to remove the rest.
    ///
    /// The order comes from `HoldingsSort.ordered`, the comparator Tracking's list uses, keyed
    /// on each chip's OWN numbers (so a Change sort reads in order across the % the chips
    /// show), its add date, and its place in the server's group order (Custom). A missing
    /// price, change, cap or date is passed as nil — unknown, sorted last — exactly as
    /// Tracking passes its placeholder rows.
    var openableTabs: [NewsFilterTab] {
        let open: [NewsFilterTab] = filterTabs.filter { !$0.isLocked }
        let market: [NewsFilterTab] = open.filter { $0.isMarketTab }
        let tickers: [NewsFilterTab] = open.filter { !$0.isMarketTab }
        // first-wins: `uniqueKeysWithValues:` would trap on a repeated scope.
        let positions: [String: Int] = Dictionary(
            filterTabs.filter { !$0.isMarketTab }.enumerated().map { ($1.scope.uppercased(), $0) },
            uniquingKeysWith: { first, _ in first })
        let ordered: [NewsFilterTab] = holdingsSort.ordered(tickers) { (tab: NewsFilterTab) -> HoldingsSort.Key in
            // Change rounded to 2 dp for the KEY only: Tracking's feed sends 2-dp values, so
            // this is what makes a near-tie settle the same way on both screens. The pill
            // still draws the unrounded value (at 1 dp).
            HoldingsSort.Key(
                ticker: tab.scope,
                price: tab.price,
                changePercent: tab.changePercent.map { ($0 * 100).rounded() / 100 },
                marketCap: tab.marketCap,
                addedAt: tab.addedAt,
                position: positions[tab.scope.uppercased()]
            )
        }
        return market + ordered
    }

    /// Every ticker in the group, locked or not — the Manage-Assets sheet's source, and
    /// the set the add-duplicate guard has to test against.
    var manageableTickers: [NewsFilterTab] {
        filterTabs.filter { !$0.isMarketTab }
    }

    /// Whether an upgrade would actually reveal anything. `lockedTickerCount > 0` alone is
    /// NOT the test: a top-tier subscriber whose group exceeds the ceiling has a positive
    /// locked count and `tier_required == nil`, and showing them a lock chip opens a
    /// paywall whose only tappable option is a DOWNGRADE.
    var showsUpgradeChip: Bool {
        lockedTickerCount > 0 && tierRequiredForMoreTickers != nil
    }

    /// Distinct source names present in the loaded feed — drives the filter
    /// sheet, instead of a hardcoded list that may match nothing.
    @Published private(set) var availableSources: [String] = []

    // MARK: - Private state

    /// Unfiltered articles for the selected scope.
    private var allNewsArticles: [NewsArticle] = []
    /// Per-scope cache so switching back to a tab is instant.
    /// Pagination state travels WITH the cached articles. Restoring the rows
    /// without the offset would make the next "load more" on a revisited tab
    /// re-request page 0 (duplicate rows) or skip ahead (a hole in the
    /// timeline), depending on which stale counter survived.
    private var feedCache: [String: (
        articles: [NewsArticle],
        insight: NewsInsightSummary?,
        offset: Int,
        hasMore: Bool
    )] = [:]

    private let apiClient: APIClient
    /// This account's on-device snapshot. Always `UpdatesFeedSnapshotStore.shared`, assigned
    /// once in `init`; memory-only in the DEBUG screenshot mode (the store's own init).
    private let snapshotStore: UpdatesFeedSnapshotStore
    /// The store epoch the snapshot on screen was seeded under. A seed whose epoch has moved
    /// (another owner bound, a session end, Clear Cache) is dropped at the next prepare —
    /// the first identity resolution of a launch fires no `handleIdentityChange`.
    private var seededEpoch: Int?
    /// When the snapshot was put on screen, for the snapshot → live log line only.
    private var seededAt: Date?
    /// The id of the Insights card built from the snapshot (see `isSnapshotInsight`).
    private var snapshotInsightID: UUID?
    private var hasLoadedOnce = false
    /// The first load, owned HERE rather than by the view's `.task`: a tab-away cancels only
    /// the view's wait, never the request on the wire, and the next activation joins it.
    /// Cancelled only by `handleIdentityChange`.
    private var initialLoadTask: Task<Void, Never>?
    /// Which `initialLoadTask` is current, so a finished task never clears a newer one.
    private var initialLoadID: UUID?
    /// The feed load the latest `selectTab` started, with its scope, so the first load can
    /// wait for it (`joinSelectionLoad`). A Market widget tap selects Market (`focusMarket`)
    /// BEFORE the tab's first load runs, so that selection's load can claim `inFlightScope`
    /// first and `loadInitialData`'s own `loadFeed` is skipped as a duplicate. The first load
    /// then ended on /tabs alone and latched `hasLoadedOnce` with the feed still on the wire,
    /// so a feed that failed afterwards was never retried on the next activation.
    private var selectionLoad: (scope: String, task: Task<Void, Never>)?
    /// The pull-to-refresh, owned HERE for the same reason as `initialLoadTask`: SwiftUI cancels
    /// a `.refreshable` action's task while the content changes under the spinner, and that must
    /// cancel only the view's wait, never the request. A second pull (or "Try Again") joins it.
    /// Cancelled only by `handleIdentityChange`.
    private var refreshTask: Task<Void, Never>?
    /// Which `refreshTask` is current, so a finished task never clears a newer one.
    private var refreshTaskID: UUID?
    /// The post-paint AI enrichment of the visible rows. Detached so a load (and a
    /// pull-to-refresh) ends when the rows paint, not when the model answers. Cancelled on a
    /// scope change and on an identity change; the merge keeps its own scope + token check.
    private var enrichTask: Task<Void, Never>?
    /// Bumped by every identity change. /updates/tabs answers carry no load token, so a late
    /// one that left under the previous identity is dropped on this instead.
    private var identityGeneration = 0
    /// The chips came from a live /updates/tabs answer for this identity. Until then the strip
    /// holds at most the Market fallback chip, which a failed /tabs may replace.
    private var tabsAreLive = false
    /// The chip that was selected when the identity changed. A same-account session heal
    /// clears the selection with everything else; this lets `loadTabs` select it again.
    private var pendingScope: String?
    /// The snapshot store's epoch when the selected scope's feed load started, i.e. which
    /// account made the selection. The store bumps its epoch on every sign-out, account switch
    /// and purge, so `handleIdentityChange` keeps the chip only while this still matches — the
    /// ended session's chip never decides the next account's first screen (auth.md §7).
    private var selectionEpoch: Int?
    /// Post-paint work (the paid enrichment, the Insights re-poll) of a load that finished while
    /// the tab was HIDDEN — the first load now outlives a tab-away. Started by
    /// `setTabActive(true)` if that load is still the one on screen; never for a hidden tab.
    private var deferredPostPaint: (scope: String, token: UUID, pollInsight: Bool)?
    /// Guards against a stale in-flight response overwriting a newer tab's data.
    private var loadToken = UUID()
    /// Scope whose feed request is currently in flight, for duplicate-request dedup.
    private var inFlightScope: String?
    private var refreshPollTask: Task<Void, Never>?

    nonisolated private static let log = Logger(subsystem: "com.phan.caydex", category: "updates")

    private let feedLimit = 50
    /// The deepest `offset` `/updates/feed` accepts (`Query(ge=0, le=500)` in
    /// `endpoints/updates.py`; pinned to it by `tests/test_ios_updates_paging_guards.py`). A
    /// deeper page is a 422 that no Retry can fix: the page at 500 says has_more=false, but an
    /// aged refresh's full page 0 says true, and re-arming on it asked for offset 550 behind a
    /// Retry that failed forever. Every `hasMorePages` re-arm goes through `pageMayFollow`.
    private let maxFeedOffset = 500

    /// Whether another page may be ASKED for once `offset` rows were requested: the server says
    /// one may exist AND `offset` is one the route accepts (`maxFeedOffset`). The one gate on
    /// every `hasMorePages` assignment that is not a plain `false`.
    private func pageMayFollow(_ serverSaysMore: Bool?, after offset: Int) -> Bool {
        serverSaysMore == true && offset <= maxFeedOffset
    }

    // MARK: - Pagination

    /// Whether the backend says another page MAY exist for the current scope (2026-12-21: the
    /// server reads older history from its provider on demand, so a short page can still say
    /// true, and a deeper page can come back empty with false — that is the end). Defaults false
    /// so a backend that predates pagination never triggers a fetch loop. Published for the
    /// timeline footer (`timelineFooter`).
    @Published private(set) var hasMorePages = false
    /// Guards against the scroll trigger firing repeatedly while a page is in
    /// flight. `onAppear` fires per row, so the last few rows would otherwise
    /// each launch their own request for the same offset. Published: the footer's spinner.
    @Published private(set) var isLoadingMore = false
    /// Rows already requested. Kept separate from `allNewsArticles.count`, which
    /// shrinks when the backend drops unrenderable rows — paging off the
    /// rendered count would then re-request the ones that were dropped forever.
    private var loadedOffset = 0

    /// Why the last page did not land. A page that failed used to be only `print()`ed, with
    /// nothing on screen: a reader parked at the end of a short list (every row already on
    /// screen, so no row's `onAppear` could fire again) just saw the list stop. Cleared when a
    /// page starts and on every load / identity change.
    enum LoadMoreFailure: Equatable {
        /// A network or server failure: the footer offers Retry.
        case retryable
        /// Refused for want of an armed session (it is restoring): no Retry — the request
        /// would be refused again before it left. `sessionDidHeal()` asks again.
        case signInRequired
    }
    @Published private(set) var loadMoreFailure: LoadMoreFailure?
    /// Automatic paging stopped after `maxFruitlessAutoPages` pages in a row that added no
    /// visible row (a filter hides them, or they repeat rows already on screen). Each page
    /// may now cost the server a provider read, so the walk is bounded; the footer offers
    /// "Load older stories" instead. A page that shows a row, Retry, or a new load re-arms it.
    @Published private(set) var pagingPaused = false
    /// Bumped once per paging run that finished a round, when a run is dropped because an aged
    /// refresh restarted the list, and when a cached paint puts a list back: the footer's
    /// identity, so it is removed and inserted again and its `onAppear` fires once more while
    /// it is still on screen (a page that added no row above it leaves it in place, and an
    /// `onAppear` fires once).
    @Published private(set) var pageGeneration = 0
    /// Consecutive rounds that added no visible row (see `pagingPaused`). Under a sentiment
    /// filter a page is judged only after its hidden rows were scored (`scoreUnratedRows`).
    private var fruitlessAutoPages = 0
    private let maxFruitlessAutoPages = 3
    /// Pages one trigger may fetch back to back while they add fewer than `prefetchThreshold`
    /// visible rows: a page that adds no row leaves no new row whose `onAppear` could ask for
    /// the next one. Never under a sentiment filter: there a run is ONE round, since every
    /// round may pay for its scoring.
    private let maxChainedPages = 3
    /// Paid scoring batches (`enrichBatchSize` rows each) one round may send under a sentiment
    /// filter: 3 × 20 covers a whole page (`feedLimit`), so a page is judged on what it holds.
    private let maxScoringBatchesPerRound = 3
    /// The page run in flight (`startPaging`). Its own task, so no caller — the scroll pass,
    /// the footer, Retry — waits on it. Cancelled on every load and identity change.
    private var pagingTask: Task<Void, Never>?

    /// What the timeline's last row shows (`UpdatesView.timelineFooterRow`).
    enum TimelineFooter: Equatable {
        /// No footer: no live feed of the selected scope on screen (skeleton, snapshot, account
        /// gate, error), or an unfiltered empty list.
        case hidden
        /// A page (or a page-0 reload over the rows) is on the wire.
        case loading
        /// Another page may exist and nothing is in flight: the footer coming on screen asks.
        case more
        /// Automatic paging is paused (`pagingPaused`); the footer offers to go on.
        /// `unratedRemain`: a sentiment filter hides rows that have no sentiment yet
        /// (`unratedHiddenRows`), so the footer must not say that nothing matched.
        case paused(unratedRemain: Bool)
        /// The last page failed; `canRetry` is false for a refusal while the session restores.
        case failed(canRetry: Bool)
        /// Every row is a placeholder (`feedRowsArePlaceholders`): page 0 came back degraded —
        /// the read-only page of provider rows (has_more=false), or a cold fetch whose cache
        /// write failed (`temp_` rows, which may still say has_more=true). Not the end of the
        /// feed: Retry reloads page 0 (`refresh()`), never a deeper page — `startPaging` refuses
        /// one, since an offset counted over placeholder rows maps to no row of the server's feed.
        case firstPageUnavailable
        /// The server said there is no older page.
        case end
    }

    /// The feed on screen holds rows and every one is a server placeholder
    /// (`NewsArticle.isServerPlaceholder`): a degraded page 0 (the read-only page of provider
    /// rows, `raw_0`…, or a cold page whose cache write failed, `temp_0`…). Defined POSITIVELY:
    /// the Store-screenshot fixture's `sample_` rows are not enrichable either, yet they are a
    /// healthy page and end on "No older stories". DERIVED from the rows, never stored: a tab
    /// revisit restores these rows from `feedCache`, and must offer the retry again.
    private var feedRowsArePlaceholders: Bool {
        !allNewsArticles.isEmpty && allNewsArticles.allSatisfy { $0.isServerPlaceholder }
    }

    var timelineFooter: TimelineFooter {
        // Live rows of the selected scope only: never under a snapshot (its rows are not a
        // page of anything), the account gate, or a load of another scope.
        guard snapshotSavedAt == nil, !requiresSignIn, !isReconnecting,
              let shown = shownFeedScope, shown == selectedTab?.scope else { return .hidden }
        // The walk goes on while a page may follow OR, under a sentiment filter, rows wait for a
        // score — the end of the feed included (a short page 0 says has_more=false). Never "No
        // older stories" or the empty state's "No stories match" over rows nobody scored.
        let walkGoesOn = hasMorePages || hiddenRowsAwaitScore
        if groupedNews.isEmpty {
            // An unfiltered empty list has nothing older to page to (the empty state says so);
            // a FILTERED one may — matches can sit on the next page, or in rows not scored yet.
            // A degraded page 0 a filter hides entirely still offers its retry.
            guard hasActiveFeedFilter, walkGoesOn || isLoadingMore || loadMoreFailure != nil || feedRowsArePlaceholders
            else { return .hidden }
        }
        if isLoading || isLoadingMore { return .loading }
        if let failure = loadMoreFailure { return .failed(canRetry: failure == .retryable) }
        // A degraded page 0 says has_more=false too: never "No older stories" over it.
        if feedRowsArePlaceholders { return .firstPageUnavailable }
        if walkGoesOn {
            guard pagingPaused else { return .more }
            return .paused(unratedRemain: !unratedHiddenRows(unsentOnly: false).isEmpty)
        }
        return groupedNews.isEmpty ? .hidden : .end
    }

    /// The footer's identity (`.id`): a new page run, a page-0 load (a pull) ending, or paging
    /// re-armed without a run (an aged refresh's page 0 said has_more again) removes and inserts
    /// it, so its `onAppear` asks again while it stays on screen. A row whose identity is
    /// unchanged fires `onAppear` once — and on a short list every row is on screen — so `.more`
    /// with no new identity was a spinner that never stopped, with nothing in flight.
    var timelineFooterID: String { "\(pageGeneration).\(isLoading ? 1 : 0).\(hasMorePages ? 1 : 0)" }

    // MARK: - Enrichment

    /// Max un-enriched rows sent per background batch. Targets the reader's
    /// VISIBLE window (see `enrichVisibleWindow`), not the top of the list, so it
    /// is safe to be larger than before — every id is a row on/near the screen.
    /// The backend caps a request at 50.
    private let enrichBatchSize = 20
    /// How far AHEAD of the row that just appeared to reach for un-enriched rows,
    /// so summaries are ready a little before the reader scrolls onto them.
    private let enrichLookahead = 25
    /// Serialises the BACKGROUND window enrichment. `onAppear` fires per row, and
    /// without this the same un-enriched ids would be sent by overlapping batches.
    /// The on-TAP path (`summarizeArticle`) is intentionally NOT gated by this —
    /// a tap is high-intent and must respond immediately.
    private var isEnriching = false
    /// The scroll pass's window enrichment (`startWindowEnrichment`), in its own task so the
    /// pass never holds the next page behind a paid POST. Cancelled with `enrichTask` on every
    /// load and identity change.
    private var windowEnrichTask: Task<Void, Never>?
    /// Ids this load already sent while they were HIDDEN by a sentiment filter (see
    /// `enrichmentWindowIDs`). A degraded enrichment is not merged, so without this the same
    /// hidden rows would be paid for again on every pass. Cleared on every load.
    private var hiddenEnrichAttempts: Set<String> = []
    /// Per row, this load: how many window passes the server ANSWERED without a summary for it
    /// (sent, and carried back with ai_processed false and no bullets, or left out of the answer
    /// — `EnrichOutcome.merged`'s `bare`). A batch that threw or was dropped takes no strike.
    /// Cleared with `hiddenEnrichAttempts`, never kept in `feedCache`.
    private var windowEnrichStrikes: [String: Int] = [:]
    /// Rows out of the window passes, each with the time that ends: declined at
    /// `windowEnrichStrikesToDecline` strikes (`windowEnrichDeclineSeconds`), or cooling down
    /// after a first strike (`windowEnrichCooldownSeconds`). Not sent again by a window pass of this load until then
    /// (`enrichmentWindowIDs`, both branches). A row the server holds is answered bare at once
    /// with no model call, so without this every scroll pass re-sent it. A tap
    /// (`summarizeArticle`) is intent and stays ungated. Cleared with `hiddenEnrichAttempts`,
    /// never kept in `feedCache`.
    private var windowEnrichDeclined: [String: Date] = [:]
    /// Strikes before a row is declined: two separate passes, as `NewsFeedPager`'s
    /// `enrichStrikesToDecline` (the server's own `_UNENRICHABLE_AFTER_FAILURES`).
    private let windowEnrichStrikesToDecline = 2
    /// How long a declined row stays out of the window passes. The server holds a refused row
    /// for hours, so asking again every few minutes costs one cheap bare answer; a row struck
    /// while the model was briefly down is summarised again once it is back.
    private let windowEnrichDeclineSeconds: TimeInterval = 300
    /// How long a row sits out after its FIRST strike: longer than the server's 30 s model quota
    /// circuit, so one outage burst of sub-second passes can never give a row its second strike
    /// (review #7). Every first strike, not only one from an answer that summarised nothing
    /// (review #8): during an outage the server still answers the rows it summarised earlier,
    /// so "something came back summarised" says nothing about the model. A held row still
    /// reaches its decline, one minute later; a cooling row is not sent, so this adds no call.
    private let windowEnrichCooldownSeconds: TimeInterval = 60
    /// The phone's day (`Calendar.current`) the section titles were last computed on: TODAY /
    /// YESTERDAY are fixed into `groupedNews` at grouping time (`regroupIfLocalDayChanged`).
    private var groupedLocalDay: Date?
    /// Rows from the end at which scrolling triggers the next page.
    private let prefetchThreshold = 5
    /// Debounce for scroll-driven work. `onAppear` fires in bursts — fast scroll,
    /// and again on every re-layout after an enrichment merge or a paginated
    /// append. Firing enrichment + pagination on EVERY callback spawned a storm of
    /// main-actor tasks, each running an O(n) regroup, which pegged the main thread
    /// (a UI FREEZE, worst on a cached feed whose pages return instantly). We
    /// coalesce a burst into ONE deferred pass keyed on the latest visible row.
    private var appearWorkTask: Task<Void, Never>?
    private var lastAppearedIndex = 0

    /// Articles the reader tapped that are being summarised on demand. Drives the
    /// per-card spinner. Per-article dedup so a double-tap fires one call.
    @Published var summarizingIDs: Set<String> = []

    // MARK: - News-tone trend (GET /updates/sentiment-trend)

    /// The chart under the Insights card, for the SELECTED scope: its 90-day answer cut to
    /// `trendWindow`. nil hides it — not loaded yet, failed, or signed out. Never a placeholder
    /// series: a fabricated trend line on a finance screen is exactly what this screen was
    /// rebuilt to stop showing.
    @Published private(set) var sentimentTrend: SentimentTrend?
    /// The window the toggle shows. Always drawn from `trendSource`, so a switch redraws at
    /// once — no request, no spinner, no previous window's numbers (TestFlight 1.0 (11)).
    @Published private(set) var trendWindow: SentimentTrendWindow = .month
    /// The SELECTED scope's newest 90-day answer (`SentimentTrendWindow.widest`): the one
    /// series every window is cut from. Kept apart from the TTL'd cache below, so a window
    /// switch never waits on the network even when that entry has gone stale — the request a
    /// stale entry starts only refreshes what is already on screen.
    private var trendSource: SentimentTrend?
    /// The 90-day answer per scope. Short-lived: the backend's own memory tier is 5 minutes and
    /// a new day's bar appears as articles are scored. A "building" answer is never cached.
    private var trendCache: [String: (fetchedAt: Date, trend: SentimentTrend)] = [:]
    private var trendTask: Task<Void, Never>?
    private let trendCacheTTL: TimeInterval = 300
    /// False until the user taps the toggle. Until then the window is chosen per scope from
    /// its history — 7D while it has under a week, else 30D. Either way the request is the
    /// 90-day answer, and every window is a free cut of it.
    ///
    /// A tap is SAVED on this device (`SentimentTrendWindow.savedPickKey`) and restored as a
    /// pick by `restoreTrendWindowPreference()` — in `init` and again on identity change — so
    /// the choice now outlives the session (TestFlight 1.0 (9): "set up once and permanently
    /// keep them"). With nothing saved, auto mode is unchanged.
    private var userPickedWindow = false
    /// Re-checks a scope whose 90-day history is still being built, backing off, until it is
    /// ready or the delays run out. Cancelled on scope change, identity change and deinit.
    private var trendPollTask: Task<Void, Never>?
    private var trendPollAttempt = 0
    private let trendPollDelays: [UInt64] = [30, 45, 60, 90, 120, 180, 300]
    /// True once the re-checks ran out while the history was still building (the backend can
    /// hold a scope for hours when its daily budget is spent). The card then stops spinning
    /// and says "still building" instead of promising "a minute or two" indefinitely.
    @Published private(set) var trendPollExhausted = false
    /// Scopes whose re-checks ran out while still building. "Stalled" belongs to the SCOPE,
    /// not to one visit: a tab return, a chip switch or the pull the stalled card asks for
    /// restart the re-checks (and should), but must not bring back "a minute or two".
    /// Cleared by an answer that is no longer building, and on identity change.
    private var stalledScopes: Set<String> = []
    /// Whether the Updates tab is on screen. Re-checks pause while it is not.
    private var isTabActive = false
    /// The ET day (`SentimentTrendDayParser.etTodayKey()`) each `feedCache` entry's page 0 came
    /// off the network (pre-commit review 2026-11-13). A web-only Insights card is shown only on
    /// the ET day it was written, so `loadFeed` never serves a cached scope from another day —
    /// the app left open on this tab across ET midnight included — and `reloadFeedIfDayRolledOver`
    /// reloads the one on screen. Written ONLY by `loadFeed`'s network success: a page, an
    /// enrichment or an insight re-poll keeps the entry's day, and an entry written back with no
    /// day (a late writer after a drop) is never served from memory.
    private var feedCacheDay: [String: String] = [:]
    /// When each scope's page 0 last came off the network. `feedCache` has no TTL and nothing
    /// re-asks on the same ET day, so an answer older than `feedMaxAge` is checked again on a
    /// return to the app, the tab or the chip (`refreshFeedIfAged`). Written only by a network
    /// page-0 answer; the insight re-poll does not count (it leaves the stories as they were).
    private var feedFetchedAt: [String: Date] = [:]
    private let feedMaxAge: TimeInterval = 15 * 60
    private var agedRefreshTask: Task<Void, Never>?
    /// The feed on screen is older than `feedMaxAge` and the server has not answered since.
    /// "up to date" was its claim at fetch time, so the Insights footer drops it.
    @Published private(set) var feedCheckIsDue = false
    /// The ET day of the feed ON SCREEN: set when a network answer paints (the day its request
    /// was sent) or a cached entry paints (that entry's day), cleared when the rows are cleared.
    /// Only a network success moves it forward, so a failed day-rollover reload still reads as
    /// the old day and the next foreground retries (`reloadFeedIfDayRolledOver`).
    /// Readable so the sources sheet can record the day its card was shown on
    /// (`UpdatesView.presentPendingChat`); never written outside this class.
    private(set) var shownFeedDay: String?

    // MARK: - Initialization

    init(apiClient: APIClient = .shared) {
        self.apiClient = apiClient
        self.snapshotStore = UpdatesFeedSnapshotStore.shared
        // The saved News filter, through the wrapper so `didSet` neither re-saves it nor
        // regroups an empty feed. Applied when the first feed load calls `applyFiltersAndGroup`.
        _filterOptions = Published(initialValue: NewsFilterOptions.loadSaved())
        restoreTrendWindowPreference()
        // Deliberately NO load here. `UpdatesView` is instantiated once at app
        // launch for all five tabs (see ContentView), so loading in init would
        // fire network calls for a screen the user may never open. The view
        // calls `loadIfNeeded()` when the tab first becomes active.
        // No snapshot seed either: the store has not read its file yet (that is
        // `prepareSnapshot()`, from the view's `.task`, after Home has painted).
    }

    /// Adopt the device's saved news-tone window as the user's pick, or auto mode when none is
    /// saved. READ-only: nothing here writes the store, so a garbage value falls back to auto
    /// without being "repaired" over.
    private func restoreTrendWindowPreference() {
        let saved = SentimentTrendWindow.savedPick()
        userPickedWindow = saved != nil
        trendWindow = saved ?? .month
    }

    deinit {
        refreshPollTask?.cancel(); appearWorkTask?.cancel(); agedRefreshTask?.cancel()
        trendTask?.cancel(); trendPollTask?.cancel()
        enrichTask?.cancel(); initialLoadTask?.cancel(); refreshTask?.cancel()
        windowEnrichTask?.cancel(); pagingTask?.cancel()
    }

    // MARK: - Snapshot lifecycle

    /// Read this account's snapshot from disk (once per binding; never a request) and paint it
    /// if nothing live is on screen yet. Called from the view's `.task(id: isActiveTab)` on BOTH
    /// the hidden and the active run, and from `handleIdentityChange` after its clears.
    func prepareSnapshot() async {
        expireSnapshotIfStale()
        await snapshotStore.prepare(apiClient: apiClient)
        dropSeedIfEpochMoved()
        seedFromSnapshot()
    }

    /// Put the snapshot on screen — DISPLAY state only. Never `feedCache` (its cached branch
    /// skips the network, so the live load would never run), never the pagination state, the
    /// load latch, the token or the in-flight scope, never the selection (its `.onChange` would
    /// fetch for a hidden tab), never the plan state, and never a task.
    private func seedFromSnapshot() {
        guard !hasShownFeed, allNewsArticles.isEmpty, snapshotSavedAt == nil,
              !requiresSignIn, !isReconnecting,
              (selectedTab?.scope ?? pendingScope ?? UpdatesScope.market) == UpdatesScope.market,
              let snapshot = snapshotStore.snapshotForDisplay() else { return }
        let feed = snapshot.payload.feed
        let articles = dedupedByApiID((feed.articles ?? []).compactMap { NewsArticle(dto: $0) })
        guard !articles.isEmpty else { return }
        allNewsArticles = articles
        let card = Self.snapshotInsight(feed.insight)
        insightSummary = card
        snapshotInsightID = card?.id
        // The Market chip only — the snapshot keeps no /tabs body (a stale `is_locked` could
        // open a feed the plan now locks). The live /tabs answer replaces it.
        if filterTabs.isEmpty && !tabsAreLive {
            filterTabs = [Self.marketTabFallback]
        }
        snapshotSavedAt = snapshot.savedAt
        seededEpoch = snapshotStore.epoch
        seededAt = Date()
        applyFiltersAndGroup()
        let ageSeconds = Self.wholeSeconds(Date().timeIntervalSince(snapshot.savedAt))
        let rowCount = articles.count
        let hasCard = card != nil
        Self.log.info("updates: snapshot painted — \(ageSeconds, privacy: .public) s old, \(rowCount, privacy: .public) stories, insight card: \(hasCard, privacy: .public)")
    }

    /// The snapshot's Insights card, or nil. A card whose `generated_at` does not parse would
    /// read "Updated just now" on a days-old summary, so it is dropped; the rest are forced
    /// stale ("· checking for updates") because "· up to date" was the server's claim at save
    /// time, not now.
    private static func snapshotInsight(_ dto: AIInsightCardDTO?) -> NewsInsightSummary? {
        guard let dto, UpdatesDateParser.parse(dto.generatedAt) != nil,
              var card = NewsInsightSummary(dto: dto) else { return nil }
        card.isStale = true
        card.isRefreshing = false
        return card
    }

    /// Take the snapshot off screen. A no-op while live rows are showing.
    private func dropSnapshot() {
        guard snapshotSavedAt != nil else { return }
        snapshotSavedAt = nil
        seededEpoch = nil
        seededAt = nil
        allNewsArticles = []
        insightSummary = nil
        applyFiltersAndGroup()
    }

    /// Take the LIVE rows a pull-to-refresh kept on screen (`loadFeed`'s `keepsShownRows`) off
    /// it — the refusal's counterpart of `dropSnapshot()`: no stories under the account gate.
    private func dropShownRows() {
        allNewsArticles = []
        insightSummary = nil
        shownFeedDay = nil
        applyFiltersAndGroup()
    }

    /// The store changed hands (or was purged) since the seed: what is on screen may be another
    /// account's, so it goes before anything is re-seeded.
    private func dropSeedIfEpochMoved() {
        guard snapshotSavedAt != nil, let seeded = seededEpoch, seeded != snapshotStore.epoch else { return }
        Self.log.info("updates: snapshot dropped — the account snapshot store changed since it was painted")
        dropSnapshot()
    }

    /// Drop an on-screen snapshot that has aged past the 96 h display window (the app sat in
    /// the background, or every live load failed). A no-op for live rows.
    func expireSnapshotIfStale(now: Date = Date()) {
        guard let savedAt = snapshotSavedAt,
              !AccountSnapshotPolicy.isDisplayable(savedAt: savedAt, now: now) else { return }
        Self.log.info("updates: snapshot dropped — past its display window")
        dropSnapshot()
    }

    /// Log values only: whole seconds / milliseconds, clamped so a wild clock cannot trap.
    nonisolated private static func wholeSeconds(_ interval: TimeInterval) -> Int {
        guard interval.isFinite else { return 0 }
        return Int(max(min(interval, 31_536_000), -31_536_000))
    }

    nonisolated private static func wholeMillis(since start: Date) -> Int {
        let millis = Date().timeIntervalSince(start) * 1000
        guard millis.isFinite, millis > 0 else { return 0 }
        return Int(min(millis, 86_400_000))
    }

    // MARK: - Lifecycle

    /// Called when the Updates tab becomes visible. Idempotent, and JOINS a first load already
    /// running instead of starting another.
    func loadIfNeeded() async {
        expireSnapshotIfStale()
        guard !hasLoadedOnce else { return }
        if let running = initialLoadTask {
            await running.value
            return
        }
        let id = UUID()
        initialLoadID = id
        // Owned by the ViewModel: the view's `.task` is cancelled when the tab switches away,
        // and that must not cancel the request on the wire (the return visit used to pay
        // /tabs + /feed again). So `Task.isCancelled` inside here is true ONLY for an identity
        // change, which cancels this task itself.
        let task = Task { [weak self] in
            guard let self else { return }
            await self.loadInitialData()
            await self.joinSelectionLoad()
            // Latch on a genuine LIVE completion — including a legitimately empty scope — but
            // never on an identity cancellation, an error, or a snapshot still on screen (its
            // live load failed, so the next activation must try again).
            if !Task.isCancelled, self.error == nil, self.snapshotSavedAt == nil {
                self.hasLoadedOnce = true
            }
            if self.initialLoadID == id {
                self.initialLoadTask = nil
                self.initialLoadID = nil
            }
        }
        initialLoadTask = task
        await task.value
    }

    private func loadInitialData() async {
        let generation = identityGeneration
        isLoading = true
        error = nil
        let effectiveScope = selectedTab?.scope ?? pendingScope ?? UpdatesScope.market
        if effectiveScope == UpdatesScope.market {
            // The Market feed needs nothing from /tabs, so both leave together. All three lines
            // run in ONE main-actor turn: `loadFeed` claims `inFlightScope` before its first
            // suspension, so the `.onChange(of: selectedTab)` → `selectTab` this assignment
            // triggers finds the load in flight and skips. When /tabs lands it re-selects an
            // EQUAL-scope tab, which fires no `.onChange`.
            let market = selectedTab ?? filterTabs.first(where: { $0.isMarketTab }) ?? Self.marketTabFallback
            selectedTab = market
            async let tabs: Void = loadTabs()
            await loadFeed(for: market, force: false)
            await tabs
        } else {
            // A ticker scope is never fetched before /tabs confirms it: /updates/feed has no
            // server-side plan gate, only /tabs says which tickers this plan may open.
            await loadTabs()
            if let tab = selectedTab {
                await loadFeed(for: tab, force: false)
            }
        }
        // Not over another load that owns the skeleton now (a chip tap, a refresh), and not
        // after an identity change (its handler set `isLoading = true` for the next identity).
        if generation == identityGeneration, inFlightScope == nil {
            isLoading = false
        }
    }

    /// Pull-to-refresh, and every "Try Again". JOINS a refresh already running instead of
    /// starting another. The work runs in `refreshTask`, owned by the ViewModel: awaited straight
    /// from `.refreshable`, it ran in SwiftUI's task, which SwiftUI cancels — the requests then
    /// failed as "cancelled" and the refresh ended on an empty list.
    func refresh() async {
        if let running = refreshTask {
            await running.value
            return
        }
        let id = UUID()
        refreshTaskID = id
        let task = Task { [weak self] in
            guard let self else { return }
            await self.performRefresh()
            if self.refreshTaskID == id {
                self.refreshTask = nil
                self.refreshTaskID = nil
            }
        }
        refreshTask = task
        await task.value
    }

    private func performRefresh() async {
        isRefreshing = true
        error = nil
        // Drop the per-scope cache so pull-to-refresh actually re-fetches.
        feedCache.removeAll()
        trendCache.removeAll()
        await loadTabs()
        if let tab = selectedTab {
            await loadFeed(for: tab, force: true)
        }
        isRefreshing = false
    }

    /// Re-read the tab strip because the ACTIVE GROUP changed on another tab.
    ///
    /// Distinct from `refresh()` on purpose: that one is pull-to-refresh and shows the
    /// spinner, which would be a lie here — the user is not on this screen. It re-reads
    /// tabs and re-selects, but keeps the per-scope article cache, since the ARTICLES for
    /// a scope are unaffected by which group it belongs to. Only membership changed.
    /// The signed-in identity changed — the feed and its per-scope caches belong to the
    /// previous one.
    ///
    /// Must reset `hasLoadedOnce`. It is the hardest latch of the four tab ViewModels: it is
    /// set on the first successful load and never cleared, and this screen is opacity-mounted,
    /// so `loadIfNeeded()` early-returns for the ENTIRE process. Without this reset, signing in
    /// left guest-era news and insight scopes on screen until the app was killed.
    func handleIdentityChange(isActiveTab: Bool) async {
        // CLEAR FIRST, UNCONDITIONALLY — before the `isActiveTab` gate below. The reload is
        // deferred for a hidden tab, but the previous account's data must not survive in this
        // ViewModel waiting to be rendered (.claude/rules/auth.md §7).
        hasLoadedOnce = false
        // Cleared with it, ABOVE the gate: a latched "sign in" from a load that raced session
        // restore is exactly what this reload exists to heal.
        requiresSignIn = false
        isReconnecting = false
        // The news-tone chart belongs to the previous identity's feed too.
        trendTask?.cancel()
        trendTask = nil
        trendPollTask?.cancel()
        trendPollTask = nil
        trendCache.removeAll()
        trendSource = nil
        sentimentTrend = nil
        // Back to the DEVICE's saved window (or auto mode when there is none). The pick is a
        // display preference of this phone, not the previous account's data, so it carries
        // over — only the in-memory chart state above is the old identity's.
        restoreTrendWindowPreference()
        trendPollAttempt = 0
        trendPollExhausted = false
        stalledScopes.removeAll()

        // The feed itself, the chips, the plan state and every in-flight load belong to the
        // previous identity too — all cleared HERE, above the gate, so a hidden tab holds none
        // of them (with a snapshot store that would be a cross-account leak, not untidy state).
        //
        // The selected chip first: a same-account session heal clears the selection with the
        // rest, and `loadTabs` selects it again from this (re-checked against the new answer).
        // Only for the SAME account: AppState bumps the store's epoch before it publishes a
        // sign-out or an account switch, so a moved epoch drops the stash — the ended session's
        // chip must not pick the next account's first feed. The stash wins over the selection:
        // while it is set no live /tabs has answered, so the selection can only be the Market
        // fallback a refused /tabs picked during the restoring window, never the user's choice.
        pendingScope = selectionEpoch == snapshotStore.epoch ? (pendingScope ?? selectedTab?.scope) : nil
        // Fences every answer of the previous identity: the bumped generation drops a late
        // /tabs, the new token drops every feed, page, enrich and insight re-poll answer, and
        // `inFlightScope` is cleared by hand because the old load's `defer` no longer can.
        identityGeneration &+= 1
        initialLoadTask?.cancel()
        initialLoadTask = nil
        initialLoadID = nil
        selectionLoad = nil
        refreshTask?.cancel()
        refreshTask = nil
        refreshTaskID = nil
        loadToken = UUID()
        inFlightScope = nil
        enrichTask?.cancel()
        enrichTask = nil
        windowEnrichTask?.cancel()
        windowEnrichTask = nil
        pagingTask?.cancel()
        pagingTask = nil
        deferredPostPaint = nil
        refreshPollTask?.cancel()
        refreshPollTask = nil
        agedRefreshTask?.cancel()
        agedRefreshTask = nil
        feedFetchedAt.removeAll()
        feedCheckIsDue = false
        appearWorkTask?.cancel()
        appearWorkTask = nil
        isEnriching = false
        hiddenEnrichAttempts.removeAll()
        windowEnrichStrikes.removeAll()
        windowEnrichDeclined.removeAll()
        summarizingIDs.removeAll()
        feedCache.removeAll()
        feedCacheDay.removeAll()
        shownFeedDay = nil
        allNewsArticles = []
        newsArticles = []
        groupedNews = []
        insightSummary = nil
        loadedOffset = 0
        hasMorePages = false
        isLoadingMore = false
        resetPagingProgress()
        // `selectedTab = nil` is the one selection reset that fires no load (its `.onChange`
        // ignores nil); selecting Market here would fetch for a HIDDEN tab.
        filterTabs = []
        selectedTab = nil
        tabsAreLive = false
        groupName = nil
        lockedTickerCount = 0
        tierRequiredForMoreTickers = nil
        snapshotSavedAt = nil
        seededEpoch = nil
        seededAt = nil
        snapshotInsightID = nil
        hasShownFeed = false
        shownFeedScope = nil
        error = nil
        // The next identity's first frame is its skeleton (or its snapshot), never "No recent
        // stories" from a cleared list.
        isLoading = true

        // The News filter is NOT a device preference like the window: a filter on a device-global
        // key would open the next account's feed already narrowed (auth.md §7), so
        // `AppState.discardDataForEndedSession()` removes it from the store when a session ends.
        // Re-reading the store drops it from this long-lived ViewModel too. A RE-READ, never a
        // reset to `.default`: a transient-restore heal of the SAME account also lands here, and
        // a reset would erase that user's filter. The flag keeps the re-read from saving.
        isRereadingSavedFilter = true
        filterOptions = NewsFilterOptions.loadSaved()
        isRereadingSavedFilter = false

        // Then the NEW identity's own snapshot, above the gate too, so a hidden tab is ready.
        // AppState re-binds or clears the store before it publishes the identity change, so a
        // different account finds nothing here and a same-account heal repaints its own.
        await prepareSnapshot()

        // Fetch only if the user is actually looking at this tab. Clearing above nils the
        // freshness stamp, so `.task(id: isActiveTab)` re-loads on the next activation.
        guard isActiveTab else { return }
        // The same first load as a first open (parallel Market start, the success-only latch);
        // the cache was cleared above, so nothing of the previous identity is served from it.
        await loadIfNeeded()
    }

    /// A watchlist row was added or removed elsewhere. Only when this tab has already
    /// loaded — `loadIfNeeded` fetches fresh on the first activation, and the chips are not
    /// worth a tabs+feed fetch for a tab nobody has opened.
    func reloadForWatchlistChange() async {
        guard hasLoadedOnce else { return }
        await reloadForActiveGroupChange()
    }

    func reloadForActiveGroupChange() async {
        await loadTabs()
        // `loadTabs` re-points `selectedTab` at a scope the new group actually contains
        // (falling back to Market), so the feed below can never be the old group's.
        if let tab = selectedTab {
            await loadFeed(for: tab, force: false)
        }
    }

    func selectTab(_ tab: NewsFilterTab, fresh: Bool = false) {
        selectedTab = tab
        selectionLoad = (tab.scope, Task { await loadFeed(for: tab, force: false, fresh: fresh) })
    }

    /// Waits for the selection's feed load while a load of the selected scope is still in
    /// flight, so the first load latches on THAT feed's outcome (see `selectionLoad`). In the
    /// usual order the first load's own `loadFeed` claimed the scope and the selection's was
    /// skipped, so by now nothing is in flight and this returns at once. Ownership is judged by
    /// scope, not by load token: a pull-to-refresh that takes the same scope over during the
    /// first load is not followed, so the latch can still run with that refresh on the wire
    /// (as it did before this join existed; the refresh's own Try Again covers its failure).
    private func joinSelectionLoad() async {
        guard let running = selectionLoad, running.scope == inFlightScope,
              running.scope == selectedTab?.scope
        else { return }
        await running.task.value
    }

    /// The Market chip — a Market widget tap (`caydex://updates/market`, owner 2026-10-22).
    ///
    /// The stash first: while `pendingScope` is set (a session heal, before a live /tabs) it
    /// OUTRANKS the selection — `loadTabs` re-selects from `selectedTab?.scope ?? pendingScope`
    /// and `handleIdentityChange` keeps the stash over the selection — so a stash left on a
    /// ticker chip would carry the user straight back off Market. Then the selection, through
    /// the view's `.onChange(of: selectedTab)` → `selectTab` → `loadFeed`, the path a chip tap
    /// takes; already on Market, nothing reloads. Before any /tabs answer this is the same
    /// seeded Market chip `loadTabs` falls back to, which /tabs then keeps (an equal scope).
    /// Before the tab's FIRST load, that selection's load may claim the scope ahead of the
    /// first load's own; the first load then joins it (`selectionLoad`) rather than latching
    /// on /tabs alone.
    func focusMarket() {
        if pendingScope != nil {
            pendingScope = UpdatesScope.market
        }
        let market = filterTabs.first(where: { $0.isMarketTab }) ?? Self.marketTabFallback
        guard selectedTab?.scope != market.scope else { return }
        selectedTab = market
    }

    /// What a widget ticker focus (`focusTicker`) did.
    enum TickerFocusOutcome: Equatable {
        /// The ticker's chip is selected (or already was).
        case focused
        /// Not one of the user's chips at all (or locked with no plan left to buy): the caller
        /// falls back to the ticker's detail screen.
        case notAChip
        /// One of the user's chips, but the PLAN locks it and an upgrade would reveal it: the
        /// caller opens the Updates upgrade sheet, the one the "+N more" chip opens (owner,
        /// 2026-11-27: a Free account lands on Updates, locked, rather than on the ticker).
        case locked
        /// The user moved on while the chips were loading — picked another chip, tapped the
        /// widget again, or the load outlasted `tickerFocusPatience`. Do NOTHING: neither the
        /// chip nor the fallback may land over what the user did meanwhile.
        case dropped
    }

    /// The longest a widget focus may wait for the first chip load and still act. A focus that
    /// lands later than this would move the screen seconds after the tap, over whatever the user
    /// has done since, so it is dropped instead (the user is already on Updates).
    static let tickerFocusPatience: Duration = .seconds(6)

    /// Bumped by every `focusTicker`, so an older focus still waiting never lands after a newer one.
    private var tickerFocusGeneration = 0

    /// One ticker's chip — a card-backed Holdings widget tap (`caydex://updates/<SYMBOL>`,
    /// 2026-11-12) or a price move's "Read the news" (2026-11-27), where that ticker's Insights
    /// card and its sources are. A chip the plan LOCKS answers `.locked` (the caller opens the
    /// upgrade sheet), not `.notAChip`. The log lines say "widget focus" for both doors.
    ///
    /// Waits for the tab's first load (`loadIfNeeded` joins one in flight), because a cold launch
    /// from the widget delivers the tap before /tabs has answered — but the result is DROPPED when
    /// the wait outlasted `tickerFocusPatience`, a newer focus arrived meanwhile, or the selected
    /// chip changed under it (by scope, as `loadTabs` keeps it, so the load's own re-selection of
    /// the same chip is not a change). Only LIVE chips count: the seeded Market fallback says
    /// nothing about the user's tickers, so a failed /tabs falls back rather than guessing. The
    /// selection then loads through the view's `.onChange(of: selectedTab)` → `selectTab`, the
    /// path a chip tap takes, as `focusMarket`.
    func focusTicker(_ symbol: String) async -> TickerFocusOutcome {
        tickerFocusGeneration &+= 1
        let generation = tickerFocusGeneration
        let scopeBefore = selectedTab?.scope ?? pendingScope
        let clock = ContinuousClock()
        let started = clock.now
        await loadIfNeeded()
        let wanted = symbol.uppercased()
        guard generation == tickerFocusGeneration else {
            Self.log.info("updates: widget focus \(wanted, privacy: .public) superseded by a newer one — dropped")
            return .dropped
        }
        let waited = clock.now - started
        guard waited <= Self.tickerFocusPatience else {
            Self.log.info("updates: widget focus \(wanted, privacy: .public) waited \(String(describing: waited), privacy: .public) for the chips — dropped")
            return .dropped
        }
        if let scopeBefore, (selectedTab?.scope ?? pendingScope) != scopeBefore {
            Self.log.info("updates: widget focus \(wanted, privacy: .public) dropped — the chip changed while the chips loaded")
            return .dropped
        }
        // A LOCKED chip of a live list, with a plan that would reveal it (`showsUpgradeChip`,
        // so a top-tier account over its ceiling is never shown a sheet offering only a
        // downgrade): the upgrade sheet, never the ticker screen. The selection is not moved —
        // nothing the plan hides is ever selected.
        if tabsAreLive, showsUpgradeChip,
           filterTabs.contains(where: { !$0.isMarketTab && $0.isLocked && $0.scope.uppercased() == wanted }),
           !openableTabs.contains(where: { !$0.isMarketTab && $0.scope.uppercased() == wanted }) {
            Self.log.info("updates: widget focus \(wanted, privacy: .public) is a locked chip — opening the upgrade sheet")
            return .locked
        }
        guard tabsAreLive,
              let tab = openableTabs.first(where: { !$0.isMarketTab && $0.scope.uppercased() == wanted })
        else {
            Self.log.info("updates: widget focus \(wanted, privacy: .public) is not an openable chip (live tabs: \(self.tabsAreLive, privacy: .public)) — falling back to its detail")
            return .notAChip
        }
        if pendingScope != nil {
            pendingScope = tab.scope
        }
        // ALWAYS a fresh feed (pre-commit review 2026-11-13): the widget row exists because the
        // ticker's Insights card backs its cause, and that card may have been written after this
        // scope was cached (JOBY opened at 10:30 with no card; a web-only card at 13:00; the
        // widget tap at 13:30). `feedCache` has no TTL, so the selection path below would paint
        // the old feed with no card and no sources. Drop the scope's entry first: with no entry,
        // `loadFeed` goes to the network. When the chip is already selected,
        // `.onChange(of: selectedTab)` will not fire, so `selectTab` (the one place a selection
        // load starts) runs the load here.
        feedCache.removeValue(forKey: tab.scope)
        feedCacheDay.removeValue(forKey: tab.scope)
        if selectedTab?.scope == tab.scope {
            Self.log.info("updates: widget focus \(wanted, privacy: .public) is the open chip — reloading its feed")
            selectTab(tab, fresh: true)
            return .focused
        }
        selectedTab = tab
        return .focused
    }

    /// A `.locked` focus's upgrade sheet (`PaywallView(context: .updatesTickers)`), or nothing
    /// when the user is no longer on the Updates tab with nothing on top (`stillHere`, decided by
    /// the view from live state). Dropped, not deferred: a sheet SwiftUI queued behind another
    /// presentation would appear long after the tap, over whatever the user went to.
    func openPaywallForLockedFocus(_ symbol: String, stillHere: Bool) {
        guard stillHere else {
            Self.log.info("updates: locked focus \(symbol.uppercased(), privacy: .public) — the user left Updates or opened something meanwhile; upgrade sheet dropped")
            return
        }
        showPaywall = true
    }

    func openFilterOptions() {
        showFilterSheet = true
    }

    // MARK: - Watchlist writes (Manage Assets sheet)

    /// Add a ticker to the real watchlist, then refresh the pills. Previously
    /// this only appended a local row, so the tab vanished on next launch.
    ///
    /// `assetType` is the search result's wire class and is REQUIRED, not defaulted:
    /// `POST /watchlist` resolves an undeclared bare coin symbol toward the coin by
    /// design (`canonical_stored_symbol("LTC", nil)` → "LTCUSD"), so sending nil for the
    /// equity the user tapped stored LTC Properties as Litecoin, Banco de Chile (BCH) as
    /// Bitcoin Cash, Atomera (ATOM) as Cosmos, Interlink (LINK) as Chainlink and Emeren
    /// (SOL) as Solana — the strip and Tracking then showed the coin, and the REIT they
    /// chose was tracked nowhere.
    func addTicker(_ symbol: String, assetType: String?) async {
        let ticker = symbol.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard !ticker.isEmpty else { return }
        guard !filterTabs.contains(where: { $0.scope == ticker }) else {
            print("⏭️ UpdatesVM: \(ticker) already in tabs")
            return
        }
        let wireClass = (assetType ?? "").trimmingCharacters(in: .whitespaces).lowercased()
        // The STORED spelling, which is also the chip's scope: a coin is stored as the pair.
        let stored = wireClass == "crypto" ? CryptoSymbol.pair(ticker) : ticker
        let generation = identityGeneration
        do {
            let added = try await apiClient.request(
                endpoint: .addToWatchlist(stockId: ticker, assetType: assetType),
                responseType: WatchlistAddResponseDTO.self
            )
            print("✅ UpdatesVM: Added \(ticker) to watchlist")
            // The chips are the active portfolio's: outside it the ticker shows up nowhere.
            if added.inActiveGroup == false {
                AppActions.shared.reportMutationFailure(
                    APIError.unknown(message: "Please try again."), action: "add \(ticker) to this portfolio"
                )
            }
        } catch {
            print("⚠️ UpdatesVM: Failed to add \(ticker): \(type(of: error)): \(error)")
            // Saved, and only the answer was lost? The portfolio tells. Unread, this kept saying no
            // while every retry was refused as "already in your watchlist".
            let saved = await activeTickers()?.contains(stored) == true
            if saved { await loadTabs() }
            guard generation == identityGeneration else { return }
            // That refusal is still said when no chip shows the ticker.
            guard saved, OnboardingViewModel.mayHaveLanded(error)
                    || filterTabs.contains(where: { $0.scope == stored }) else {
                // Never the feed's `error`: that turned a good timeline into "Couldn't load the news".
                AppActions.shared.reportMutationFailure(error, action: "add \(ticker) to your watchlist")
                return
            }
        }
        // Tracking and Home are stale otherwise (the backend also mirrored the ticker
        // into the active group). Post-confirm. This screen ignores its own source below.
        PortfolioStore.announceWatchlistChange(
            ticker: stored,
            assetType: wireClass.isEmpty ? MarketTickerType.resolve(nil, symbol: ticker).rawValue : wireClass,
            added: true, source: .updates
        )
        await loadTabs()
    }

    func removeTicker(_ symbol: String) async {
        // The tab scope IS the stored spelling (it came from the watchlist), so it is the right
        // key for Tracking's row match, and it says which asset it is.
        let ticker = symbol.uppercased()
        let assetType = MarketTickerType.resolve(nil, symbol: ticker).rawValue
        let generation = identityGeneration
        do {
            // Declared: without it a second removal of `BTC`, the fund, falls through to the
            // coin `BTCUSD` and deletes that, with its shares.
            try await apiClient.request(
                endpoint: .removeFromWatchlist(stockId: ticker, assetType: assetType)
            )
            print("✅ UpdatesVM: Removed \(ticker) from watchlist")
        } catch {
            print("⚠️ UpdatesVM: Failed to remove \(ticker): \(type(of: error)): \(error)")
            // Removed, and only the answer was lost? Then no portfolio holds it any more. The active
            // one alone proves nothing: a row here can come from another.
            let read = await PortfolioStore.shared.loadPortfolios()
            let gone = read && !PortfolioStore.shared.portfolios.contains { $0.tickers.contains(ticker) }
            guard generation == identityGeneration else { return }
            guard gone else {
                AppActions.shared.reportMutationFailure(error, action: "remove \(ticker) from your watchlist")
                return
            }
        }
        // Post-confirm; own source ignored.
        PortfolioStore.announceWatchlistChange(
            ticker: ticker, assetType: assetType, added: false, source: .updates
        )
        feedCache.removeValue(forKey: ticker)
        await loadTabs()
        // The removed tab may have been the selected one.
        if let tab = selectedTab, !filterTabs.contains(where: { $0.scope == tab.scope }) {
            selectedTab = filterTabs.first
        }
        if let tab = selectedTab { await loadFeed(for: tab, force: false) }
    }

    /// What the portfolio behind the chips holds, read live; nil when it cannot be read. The chips
    /// themselves prove nothing: they stop at thirty tickers, and are only "Market" while the
    /// database is down.
    private func activeTickers() async -> [String]? {
        guard await PortfolioStore.shared.loadPortfolios() else { return nil }
        return PortfolioStore.shared.activePortfolio?.tickers
    }

    // MARK: - Tabs

    private func loadTabs() async {
        // /tabs carries no load token, so an answer that left under the previous identity is
        // recognised by this instead (it would put that account's chips on screen).
        let generation = identityGeneration

        do {
            let response: UpdatesTabsResponse = try await apiClient.request(
                endpoint: .getUpdatesTabs,
                responseType: UpdatesTabsResponse.self
            )
            guard generation == identityGeneration else {
                print("⏭️ UpdatesVM: Discarding /updates/tabs from a previous identity")
                return
            }
            // Remember the selection by SCOPE, read NOW rather than when the request left: the
            // Market chip is tappable while /tabs is in flight (it starts beside the feed), and a
            // chip picked meanwhile must not be yanked back when this lands. `pendingScope` is
            // the chip selected before an identity change cleared the selection (a same-account
            // heal keeps it; for another account `openableTabs` re-checks it below).
            let previousScope = selectedTab?.scope ?? pendingScope
            pendingScope = nil
            let tabs = response.tabs.map { NewsFilterTab(dto: $0) }
            // Group + plan state travels with the pills, so it is applied even on the
            // empty-tabs path below — otherwise a Free user whose group is entirely
            // locked would see no chips AND no way to find out why.
            groupName = response.groupName
            lockedTickerCount = max(0, response.lockedCount)
            tierRequiredForMoreTickers = response.tierRequired
            guard !tabs.isEmpty else {
                print("⚠️ UpdatesVM: /updates/tabs returned no tabs")
                if filterTabs.isEmpty || !tabsAreLive { filterTabs = [Self.marketTabFallback] }
                selectedTab = selectedTab ?? filterTabs.first
                return
            }
            filterTabs = tabs
            tabsAreLive = true
            // Selection can only land on a tab whose feed the plan actually allows —
            // otherwise a downgrade would leave the user parked on a locked scope with no
            // chip to navigate away from.
            selectedTab = openableTabs.first { $0.scope == previousScope } ?? openableTabs.first
            print("✅ UpdatesVM: Loaded \(tabs.count) tabs (selected: \(selectedTab?.scope ?? "none"), locked: \(lockedTickerCount))")
        } catch {
            guard generation == identityGeneration else { return }
            let appError = AppError.from(error)
            // Nobody is waiting for a cancelled request; it says nothing about the chips.
            guard !appError.isCancellation else { return }
            print("⚠️ UpdatesVM: Failed to load tabs: \(appError.message)")
            // The Market feed is still usable without the watchlist pills, so
            // degrade to a single tab rather than showing an empty screen. Keyed on the
            // SELECTION and on live chips, not on an empty strip: a strip holding only the
            // seeded Market chip (no live /tabs yet) must still get a selection here, or no
            // feed load would ever start.
            if selectedTab == nil || !tabsAreLive {
                if !tabsAreLive { filterTabs = [Self.marketTabFallback] }
                selectedTab = filterTabs.first(where: { $0.isMarketTab }) ?? Self.marketTabFallback
            }
        }
    }

    private static var marketTabFallback: NewsFilterTab {
        NewsFilterTab(
            title: "Market",
            ticker: nil,
            changePercent: nil,
            isMarketTab: true,
            scope: UpdatesScope.market
        )
    }

    // MARK: - Feed

    /// `fresh` (a widget focus on the open chip, a new ET day): never served from `feedCache`,
    /// and — like a pull-to-refresh — the scope's rows stay on screen until the answer replaces
    /// them. Unlike `force` it keeps the same-scope dedup and the news-tone chart's own cache.
    private func loadFeed(for tab: NewsFilterTab, force: Bool, fresh: Bool = false) async {
        let scope = tab.scope

        // THREE outcomes, not two — decided in the `catch` below from the TYPED refusal, not
        // from a pre-flight read of `auth.status`. Every Updates endpoint is
        // `.signInRequired`, so an unarmed caller is refused by `APIClient.buildRequest`
        // before any network I/O and arrives as `AppError.signInRequired`; this ViewModel used
        // to flatten that into `error`, rendered by `errorState` as "Couldn't load the news"
        // over a **Try Again** button that can never succeed.
        //
        // Deliberately NOT an up-front `guard AppActions.shared.isSignedIn`: on every signed-in
        // cold launch the token is armed while `status` still reads `.restoring`, so that
        // guard refuses a request that would have succeeded (see `HomeDashboardViewModel`).
        // Routing the refusal through the normal path also means it goes through the
        // `loadToken` bump below — an early return before that bump let a response already on
        // the wire land afterwards and repopulate the list the gate had just cleared.

        // Dedup concurrent loads of the SAME scope. `loadTabs()` assigning
        // `selectedTab` fires the view's `.onChange` → `selectTab` → `loadFeed`,
        // which races the `loadFeed` in `loadInitialData`. The staleness token
        // below keeps the DATA correct, but without this guard the screen still
        // fires two identical requests on every cold open.
        if !force, inFlightScope == scope {
            print("⏭️ UpdatesVM: \(scope) already loading — skipping duplicate request")
            return
        }
        let token = UUID()
        loadToken = token
        inFlightScope = scope
        // Which account this selection belongs to (see `selectionEpoch`).
        selectionEpoch = snapshotStore.epoch
        // Another scope's painted feed must not open the news-tone chart's gate for this one; a
        // forced reload of the SAME scope (pull-to-refresh) keeps it, so the chart stays over its
        // own refresh. The paint below sets it to this scope.
        if shownFeedScope != scope { shownFeedScope = nil }
        // The news-tone chart loads beside the feed, never in front of it: its own task,
        // its own staleness check, and a failure only hides the chart.
        startTrendLoad(scope: scope, force: force)
        // Clear only if THIS load still owns the slot. On A→B→A, a stale A#1
        // response would otherwise clear the flag while A#2 is in flight, so the
        // dedup guard misses and A is fetched twice.
        defer { if loadToken == token { inFlightScope = nil } }
        refreshPollTask?.cancel()
        // Superseded by this load (its answer would be dropped on the token anyway).
        agedRefreshTask?.cancel()
        agedRefreshTask = nil
        // Drop any pending scroll-driven work from the OUTGOING tab — its index
        // refers to the previous feed, and the token check would discard it anyway.
        appearWorkTask?.cancel()
        appearWorkTask = nil
        // Same for the outgoing feed's detached enrichment (state hygiene: the server still
        // finishes a request it already received; the merge would be dropped on the token).
        enrichTask?.cancel()
        enrichTask = nil
        // The scroll pass's own enrichment and page run belong to the outgoing feed too.
        windowEnrichTask?.cancel()
        windowEnrichTask = nil
        pagingTask?.cancel()
        pagingTask = nil
        // Reset the enrichment throttle for the incoming tab. `isEnriching` is a
        // shared Bool; if the OUTGOING tab's enrich POST (seconds long) is still
        // in flight, the new tab's initial + debounced enrichment would both
        // early-return on `guard !isEnriching`, leaving its visible rows with no
        // sentiment/summary until a manual scroll. Any stale in-flight enrich is
        // still pinned to its own scope+token, so it can't mis-merge here.
        isEnriching = false
        hiddenEnrichAttempts.removeAll()
        windowEnrichStrikes.removeAll()
        windowEnrichDeclined.removeAll()
        // A failed or paused page of the previous load says nothing about this one.
        resetPagingProgress()
        // Clear per-card summarise spinners: `summarizingIDs` is keyed on bare
        // apiId, so a same-apiId card in the new scope would otherwise show a
        // phantom spinner.
        summarizingIDs.removeAll()

        // Never from memory: a `fresh` load, or an entry not dated today (another ET day, or
        // written back with no day by a late page/enrichment after a drop). The network answer
        // below writes the entry and its day again.
        if fresh || (feedCache[scope] != nil && feedCacheDay[scope] != SentimentTrendDayParser.etTodayKey()) {
            if feedCache.removeValue(forKey: scope) != nil, !fresh {
                Self.log.info("updates: cached \(scope, privacy: .public) is from ET day \(self.feedCacheDay[scope] ?? "none", privacy: .public) — loading it from the network")
            }
            feedCacheDay.removeValue(forKey: scope)
        }
        if !force, let cached = feedCache[scope] {
            // Clear any error left by a PREVIOUSLY-failed scope. Without this a
            // stale `error` survives onto this valid cached scope, and the view
            // renders `errorState` (error != nil && groupedNews empty) instead of
            // this scope's own content or empty state. The non-cached path below
            // already clears it; the cached path must too.
            error = nil
            // Same for the account gate: this scope has real rows to show.
            requiresSignIn = false
            isReconnecting = false
            allNewsArticles = cached.articles
            insightSummary = cached.insight
            // A cached feed is this session's live answer, never the snapshot (the snapshot
            // never enters `feedCache`), so the label goes with it.
            snapshotSavedAt = nil
            shownFeedScope = scope
            shownFeedDay = feedCacheDay[scope]
            hasShownFeed = true
            loadedOffset = cached.offset
            // Gated like every re-arm: an entry written at the offset bound never asks past it.
            hasMorePages = pageMayFollow(cached.hasMore, after: loadedOffset)
            isLoadingMore = false
            applyFiltersAndGroup()
            // Must clear: returning to a tab that was cached EMPTY would
            // otherwise leave the shimmer up forever instead of showing the
            // empty state.
            isLoading = false
            // A new footer identity: this paint cleared the pause and the failure above and
            // cancelled any page run, but `isLoading` never flipped here — a footer already on
            // screen (the same chip painted again) would sit on `.more` with nothing asking.
            pageGeneration &+= 1
            print("✅ UpdatesVM: Served \(cached.articles.count) articles for \(scope) from memory")
            // Still enrich: a cached scope whose first enrich pass failed (or was
            // cut short) would otherwise keep its sentiment badges hidden until a
            // manual pull-to-refresh. (Deferred to the next activation on a hidden tab.)
            if allNewsArticles.contains(where: { !$0.aiProcessed && $0.isEnrichable }) {
                startPostPaintWork(scope: scope, token: token, pollInsight: false)
            }
            feedCheckIsDue = false
            refreshFeedIfAged()
            return
        }

        // Clear immediately so the previous tab's news never shows under the new
        // tab's title while the request is in flight — EXCEPT two loads whose rows stay on
        // screen (no skeleton flash) until the answer replaces them in one turn below:
        //   • the Market snapshot under a Market load. The snapshot is always Market, so any
        //     other scope clears it;
        //   • a pull-to-refresh of the scope already painted. Clearing it blanked the timeline
        //     for the whole request, and a refresh that ended without an answer (cancelled)
        //     left "No recent stories" over a full feed. `shownFeedScope` was cleared above
        //     for any other scope, so a chip switch still clears.
        let keepsShownRows = (force || fresh) && shownFeedScope == scope
        if !keepsShownRows && (snapshotSavedAt == nil || scope != UpdatesScope.market) {
            snapshotSavedAt = nil
            shownFeedDay = nil
            allNewsArticles = []
            newsArticles = []
            groupedNews = []
            insightSummary = nil
        }
        isLoading = true
        error = nil
        // The paging of the rows a reload KEEPS on screen (a pull, a day-rollover or widget
        // `fresh` reload), so every exit that leaves them there without an answer gives it back.
        // Without it a failed pull left 150 rows on screen with paging off for good, and the
        // next aged merge restarted it at offset 50 — two pages of repeats under them.
        let keptPaging: (offset: Int, hasMore: Bool)? = keepsShownRows ? (loadedOffset, hasMorePages) : nil
        // Reset pagination with the feed. Carrying the previous tab's offset
        // over would make the new scope's first "load more" skip its opening
        // rows — a silent hole in the timeline.
        loadedOffset = 0
        hasMorePages = false
        isLoadingMore = false

        // Captured BEFORE the request: a store that changed hands while it was in flight
        // refuses the save, so one account's answer is never filed under the next.
        let snapshotEpoch = snapshotStore.epoch
        // The ET day this request is FOR, taken before it leaves: an answer that lands after ET
        // midnight was built on the old day and is dated so, which the next foreground reloads.
        let requestDay = SentimentTrendDayParser.etTodayKey()
        do {
            // The exact response bytes come back too: the snapshot keeps them verbatim and
            // re-decodes them through this same DTO at the next launch.
            let (response, body) = try await apiClient.requestReturningBody(
                endpoint: .getUpdatesFeed(scope: scope, limit: feedLimit),
                responseType: UpdatesFeedResponse.self
            )
            let fetchedAt = Date()
            guard loadToken == token else {
                print("⏭️ UpdatesVM: Discarding stale feed response for \(scope)")
                // The newer load owns isLoading now — do NOT clear it here, or
                // this stale completion would hide the newer load's shimmer.
                return
            }

            let dtos = response.articles ?? []
            // Dedup by non-empty `apiId` so `stableID` is unique across the feed
            // (the timeline keys `ForEach` on it). Empty-`apiId` rows are all
            // kept — each has a unique UUID fallback.
            let articles = dedupedByApiID(dtos.compactMap { NewsArticle(dto: $0) })
            let dropped = dtos.count - articles.count
            if dropped > 0 {
                // Not silent: a spike here means the backend started emitting
                // rows iOS cannot render (missing headline / unparseable date)
                // or duplicate ids in one page.
                print("⚠️ UpdatesVM: Dropped \(dropped)/\(dtos.count) unrenderable/duplicate articles for \(scope)")
            }

            // ONE turn: the snapshot rows (if any) are replaced by the live ones with no
            // skeleton between, and the rows keep their identity (`stableID` = the server id).
            allNewsArticles = articles
            insightSummary = response.insight.flatMap { NewsInsightSummary(dto: $0) }
            noteInsightForWidget(insightSummary, stamp: response.insight?.generatedAt, scope: scope)
            let replacedSnapshotSavedAt = snapshotSavedAt
            let replacedSnapshotSeededAt = seededAt
            snapshotSavedAt = nil
            seededAt = nil
            hasShownFeed = true
            shownFeedScope = scope
            applyFiltersAndGroup()
            // Page off what was REQUESTED, not what rendered: `dtos.count` may
            // exceed `articles.count` when rows are unrenderable, and paging off
            // the rendered count would re-request the dropped rows forever.
            loadedOffset = dtos.count
            hasMorePages = pageMayFollow(response.hasMore, after: loadedOffset)
            // Cache AFTER the pagination state is updated. Writing it above (with
            // the reset offset=0 / hasMore=false) meant every tab REVISIT restored
            // those dead values from cache → "load more" was permanently disabled
            // on any tab returned to (incl. Market after a single tab excursion).
            // `loadMoreIfNeeded` already writes the cache in this order.
            feedCache[scope] = (articles, insightSummary, loadedOffset, hasMorePages)
            feedCacheDay[scope] = requestDay
            shownFeedDay = requestDay
            feedFetchedAt[scope] = fetchedAt
            feedCheckIsDue = false
            isLoading = false
            requiresSignIn = false
            isReconnecting = false

            // The snapshot for the next cold launch: a LIVE Market first page with stories,
            // the bytes exactly as received, dated when they were received. The store refuses
            // it if the account changed while the request was in flight (the epoch).
            if scope == UpdatesScope.market, !articles.isEmpty {
                snapshotStore.save(
                    parts: [UpdatesFeedSnapshot.feedPart: body],
                    payload: UpdatesFeedSnapshot(feed: response),
                    savedAt: fetchedAt,
                    epoch: snapshotEpoch
                )
            }

            print("""
            ✅ UpdatesVM: Loaded \(articles.count) articles for \(scope) \
            (cached: \(response.cached ?? false), \
            insight: \(insightSummary.map { $0.isAIGenerated ? "ai" : "fallback" } ?? "none"))
            """)
            if let replacedSnapshotSavedAt, let replacedSnapshotSeededAt {
                let onScreenMillis = Self.wholeMillis(since: replacedSnapshotSeededAt)
                let snapshotAgeSeconds = Self.wholeSeconds(fetchedAt.timeIntervalSince(replacedSnapshotSavedAt))
                Self.log.info("updates: live feed replaced the snapshot after \(onScreenMillis, privacy: .public) ms on screen (snapshot was \(snapshotAgeSeconds, privacy: .public) s old)")
            }

            // Detached: this load (and a pull-to-refresh) ends HERE, when the rows paint. A load
            // that finished behind another tab waits for the next activation instead.
            startPostPaintWork(scope: scope, token: token, pollInsight: true)
        } catch is CancellationError {
            // Not a failure — show nothing. Only for THIS load: a load the identity handler
            // cancelled must not clear the next identity's skeleton.
            if loadToken != token { return }
            // The kept rows are still on screen: so is their paging.
            if let keptPaging {
                loadedOffset = keptPaging.offset
                hasMorePages = pageMayFollow(keptPaging.hasMore, after: loadedOffset)
            }
            isLoading = false
            return
        } catch {
            guard loadToken == token else { return }
            let appError = AppError.from(error)
            // A cancelled reload leaves the kept rows on screen, and their paging with them.
            if appError.isCancellation, let keptPaging {
                loadedOffset = keptPaging.offset
                hasMorePages = pageMayFollow(keptPaging.hasMore, after: loadedOffset)
            }
            if appError.isCancellation {
                // URLSession surfaces task cancellation as URLError.cancelled (often nested in
                // the API error), whose message is the literal "cancelled". Rendering that as
                // "Couldn't load the news / cancelled" blamed the network for a tab switch.
                isLoading = false
                return
            }
            // The account gate is decided HERE, from the typed refusal — see the note at the
            // top of this function for why not from `auth.status`.
            if case .signInRequired = appError {
                let reconnecting = AppActions.shared.isRestoringSession
                isReconnecting = reconnecting
                requiresSignIn = !reconnecting
                self.error = nil
                // No stored stories under the account gate (owner decision 1) — nor the live
                // rows a pull-to-refresh kept on screen.
                dropSnapshot()
                if keepsShownRows { dropShownRows() }
            } else {
                self.error = appError.message
                requiresSignIn = false
                isReconnecting = false
                // A snapshot on screen STAYS (the view says the refresh failed beside it),
                // still bounded by its display window. So do live rows a pull-to-refresh kept
                // (`showsRefreshFailure`).
                expireSnapshotIfStale()
                // ...and so does their paging (the cross-day case below drops only the card).
                // Never in the refusal branch above: it drops the rows.
                if let keptPaging {
                    loadedOffset = keptPaging.offset
                    hasMorePages = pageMayFollow(keptPaging.hasMore, after: loadedOffset)
                }
                // A failed reload of rows from an EARLIER ET day (a day-rollover reload, or a
                // pull after midnight) keeps the rows but not their Insights card (pre-commit
                // review 2026-11-13): it may be a web-only card, which the server shows only on
                // the day it was written, and the client cannot tell one apart. The scope's
                // cache entry goes with it, so no path paints that card again; `shownFeedDay`
                // keeps the old day, so the next foreground retries. A same-day failure keeps
                // its card.
                if keepsShownRows, let shownDay = shownFeedDay, shownDay != requestDay {
                    insightSummary = nil
                    feedCache.removeValue(forKey: scope)
                    feedCacheDay.removeValue(forKey: scope)
                    Self.log.info("updates: reload of \(scope, privacy: .public) from ET day \(shownDay, privacy: .public) failed — rows kept, Insights card hidden")
                }
            }
            isLoading = false
            // NO sample-data fallback. Fabricated headlines here would render as
            // real market news.
            print("⚠️ UpdatesVM: Failed to load feed for \(scope): \(appError.message)")
        }
    }

    // MARK: - News-tone trend

    /// The tab's visibility. A "Building…" re-check has no reader while the tab is hidden, so
    /// it pauses there, and coming back checks again at once with a fresh set of re-checks.
    func setTabActive(_ active: Bool) {
        guard active != isTabActive else { return }
        isTabActive = active
        if !active {
            trendPollTask?.cancel()
            trendPollTask = nil
        } else if let trend = sentimentTrend, trend.isBuildingHistory,
                  trend.scope == selectedTab?.scope {
            // Also covers a new ET day: the forced load re-cuts the chart before it fetches.
            startTrendLoad(scope: trend.scope, force: true)
        } else {
            refreshTrendIfDayRolledOver()
        }
        if active {
            reloadFeedIfDayRolledOver()
        }
        refreshFeedIfAged()     // no-op on a hidden tab
        // A load that painted while the tab was hidden starts its post-paint work now — only if
        // it is still the load on screen (a newer load, or an identity change, owns the token).
        if active, let pending = deferredPostPaint {
            deferredPostPaint = nil
            if pending.token == loadToken, pending.scope == selectedTab?.scope {
                startPostPaintWork(scope: pending.scope, token: pending.token, pollInsight: pending.pollInsight)
            }
        }
        if active {
            // TODAY / YESTERDAY were fixed when the rows were grouped, maybe on another day.
            regroupIfLocalDayChanged()
            // Rows (and the footer) built behind another tab fired their `onAppear` there, where
            // it pages nothing, and they do not appear again: a short list never paged on.
            resumePagingOnReturn()
        }
    }

    /// The ET day turned over since the chart was cut (ET midnight is 9 PM on the US west
    /// coast). Every window was cut once, ending on the day it was cut (`asOfDayKey`), and the
    /// axis ends there — so without this the card kept yesterday's window. Re-cut on the new
    /// day at once (no request), then refresh the 90-day answer, which is the old day's: its
    /// newest day was partial and today has no bar yet. Called on a tab return
    /// (`setTabActive(true)`) and on app foreground (`UpdatesView`); a hidden tab only re-cuts,
    /// and its return refreshes. Not keyed on `significantTimeChangeNotification`: that fires
    /// at LOCAL midnight, not ET.
    func refreshTrendIfDayRolledOver() {
        guard let source = trendSource, source.scope == selectedTab?.scope else { return }
        let today = SentimentTrendDayParser.etTodayKey()
        if sentimentTrend?.asOfDayKey != today { show(source) }
        guard isTabActive, source.asOfDayKey != today else { return }
        let scope = source.scope, fetchedDay = source.asOfDayKey
        Self.log.info("updates: news-tone trend \(scope, privacy: .public) is from ET day \(fetchedDay, privacy: .public) — refreshing for \(today, privacy: .public)")
        startTrendLoad(scope: scope, force: true)
    }

    /// The feed on screen came off the network on an earlier ET day (the app stayed open across
    /// ET midnight, or a day-rollover reload has not landed yet). Its Insights card may be a
    /// web-only card the server no longer shows, so "Ask Cay AI" must not open on it
    /// (`UpdatesView.openUpdatesChat` reloads first, `reloadFeedBeforeAskCay`).
    var feedIsFromEarlierETDay: Bool {
        guard let day = shownFeedDay else { return false }
        return day != SentimentTrendDayParser.etTodayKey()
    }

    /// "Ask Cay AI" was tapped on a feed from an earlier ET day (pre-commit review 2026-11-13:
    /// the tap used to start a silent reload and open nothing). Reloads through `refresh()`, the
    /// pull-to-refresh entry point: it joins a refresh already running, its forced load is never
    /// skipped as a duplicate of a load still on the wire (a day-rollover reload started on
    /// foreground may be one, and an answer to a request sent before midnight is still the old
    /// day's), and a failure shows the refresh's own failure notice. True only when the feed ON
    /// SCREEN is now a network feed of `scope`, dated today, for the same identity, on the
    /// active tab — the caller opens the chat then, and nothing otherwise.
    func reloadFeedBeforeAskCay(scope: String) async -> Bool {
        let generation = identityGeneration
        await refresh()
        return generation == identityGeneration
            && isTabActive
            && selectedTab?.scope == scope
            && shownFeedScope == scope
            && snapshotSavedAt == nil
            && shownFeedDay == SentimentTrendDayParser.etTodayKey()
    }

    /// A new ET day began since the last network feed (pre-commit review 2026-11-13). The
    /// cached feeds — and the one on screen — hold the old day's Insights cards, and a web-only
    /// card is shown only on the day it was written: left alone, a suspended app showed day D's
    /// "24h" card on D+1 while Ask Cay AI, grounded on the server's view, called it off screen.
    /// Every cached scope is dropped; the selected one is reloaded at once on the active tab (a
    /// hidden tab reloads on its return, `setTabActive(true)`). Called on app foreground
    /// (`UpdatesView`) and on a tab return. No-op before the first network feed.
    func reloadFeedIfDayRolledOver() {
        // The feed ON SCREEN is the selected scope's cache entry (a network or cached paint); a
        // scope with no dated entry (nothing loaded yet, a failed load, the Market snapshot,
        // which expires on its own) has nothing to reload. A hidden tab waits for its return.
        guard isTabActive, let tab = selectedTab, let shownDay = shownFeedDay else { return }
        let today = SentimentTrendDayParser.etTodayKey()
        guard shownDay != today else { return }
        feedCache.removeAll()
        feedCacheDay.removeAll()
        // The superseded load's post-paint work would only be cancelled by the reload.
        deferredPostPaint = nil
        Self.log.info("updates: feed is from ET day \(shownDay, privacy: .public) — reloading \(tab.scope, privacy: .public) for \(today, privacy: .public)")
        // Through `selectTab`, the one place a selection load starts.
        selectTab(tab, fresh: true)
    }

    // MARK: - Same-day refresh

    /// The reader came back to a feed fetched more than `feedMaxAge` ago on the same ET day: a
    /// morning card said "up to date" all afternoon. The rows stay and page 0 is asked again in
    /// the background. Called on app foreground (`UpdatesView`), on a tab return and after a
    /// cached paint; a new ET day is `reloadFeedIfDayRolledOver`'s.
    func refreshFeedIfAged() {
        guard isTabActive, !isLoading, agedRefreshTask == nil, snapshotSavedAt == nil,
              let scope = selectedTab?.scope, shownFeedScope == scope, !feedIsFromEarlierETDay,
              let fetchedAt = feedFetchedAt[scope],
              Date().timeIntervalSince(fetchedAt) > feedMaxAge
        else { return }
        feedCheckIsDue = true
        let token = loadToken
        agedRefreshTask = Task { [weak self] in
            await self?.refreshAgedFeed(scope: scope, token: token)
        }
    }

    /// Quiet on failure: the rows are still valid, the footer has stopped claiming "up to
    /// date", and the next return tries again.
    private func refreshAgedFeed(scope: String, token: UUID) async {
        // A newer load cancelled this task and may own the slot already.
        defer { if loadToken == token { agedRefreshTask = nil } }
        do {
            let response: UpdatesFeedResponse = try await apiClient.request(
                endpoint: .getUpdatesFeed(scope: scope, limit: feedLimit),
                responseType: UpdatesFeedResponse.self
            )
            // `feedIsFromEarlierETDay`: ET midnight passed on the way, and the day rule reloads.
            guard loadToken == token, selectedTab?.scope == scope, !feedIsFromEarlierETDay else { return }
            // Rows the merge added may be hidden and unscored (a sentiment filter over a list
            // that had ended): the footer then turns `.end` → `.more` with its identity
            // unchanged, and its `onAppear` never asks — a spinner forever. A new identity makes
            // a footer on screen ask once (`timelineFooterDidAppear`); an off-screen one pays
            // nothing until the reader reaches it. Never a page or a scoring batch from here.
            if mergeNewestPage(response) { pageGeneration &+= 1 }
            let card: NewsInsightSummary? = response.insight.flatMap { NewsInsightSummary(dto: $0) }
            applyInsight(card)
            noteInsightForWidget(card, stamp: response.insight?.generatedAt, scope: scope)
            feedCache[scope] = (allNewsArticles, insightSummary, loadedOffset, hasMorePages)
            feedFetchedAt[scope] = Date()
            feedCheckIsDue = false
            error = nil          // an earlier failed pull no longer describes these rows
            // A fallback card gets its two re-checks again: a real one may be on its way.
            scheduleInsightPollIfNeeded(scope: scope, token: token)
            Self.log.info("updates: aged feed \(scope, privacy: .public) refreshed in place")
        } catch {
            let appError = AppError.from(error)
            guard !appError.isCancellation else { return }
            Self.log.warning("updates: aged feed \(scope, privacy: .public) refresh failed: \(appError.message, privacy: .public)")
        }
    }

    /// Merge page 0's new stories into the ones on screen, keeping the pages already read. The
    /// offset stays: the server's rows moved down by the new ones, so the next page repeats a
    /// few (dropped by id) and never skips one. A page that shares no story with the list
    /// leaves a gap no append can fill, so it replaces the list. Returns whether the rows
    /// changed (stories prepended, or the list replaced): the caller gives the footer a new
    /// identity then (`refreshAgedFeed`).
    private func mergeNewestPage(_ response: UpdatesFeedResponse) -> Bool {
        // EVERY exit regroups, the ones that merge nothing included: TODAY / YESTERDAY are fixed
        // at grouping time, and on a quiet chip this check (on a foreground, the day after) was
        // the only regroup — it returned before it, so yesterday's stories stayed under TODAY.
        defer { applyFiltersAndGroup() }
        let dtos = response.articles ?? []
        let page: [NewsArticle] = dedupedByApiID(dtos.compactMap { NewsArticle(dto: $0) })
        // Real server ids only: a degraded page's placeholders (`raw_0`) match any other's.
        guard page.contains(where: { $0.isEnrichable }) else { return false }
        let known: Set<String> = Set(allNewsArticles.filter { $0.isEnrichable }.map { $0.apiId })
        let overlaps: Bool = page.contains(where: { known.contains($0.apiId) })
        if loadedOffset == 0 {
            // Paging was reset with rows still on screen (a failed reload now gives it back,
            // `loadFeed`'s `keptPaging`, so this is the fallback): start again, but never BELOW
            // the rows on screen — offset 50 under 150 rows made the next two pages repeats.
            // The rendered count can only under-count the server rows (unrenderable rows are
            // dropped), so a few rows may repeat (dropped by id); none is skipped. Past the
            // route's offset bound (500+ rows on screen) that is the end (`pageMayFollow`).
            loadedOffset = max(dtos.count, allNewsArticles.count)
            hasMorePages = pageMayFollow(response.hasMore, after: loadedOffset)
        }
        if overlaps {
            // The cache also grows at its OLD end (the Analysis tab stores two weeks of a thinly
            // covered ticker), so a list that had ended may page on again — never past the
            // route's offset bound: a full page 0 always says has_more, and re-arming a list
            // that ended AT the bound asked for offset 550, a 422 behind a Retry that never
            // works. A re-arm changes the footer's identity (`timelineFooterID`), so a footer on
            // screen asks for the page.
            if response.hasMore == true { hasMorePages = pageMayFollow(response.hasMore, after: loadedOffset) }
            let fresh: [NewsArticle] = page.filter { $0.isEnrichable && !known.contains($0.apiId) }
            guard !fresh.isEmpty else { return false }
            // Newest first, like the server: a back-filled story is older than the rows on
            // screen, and enrichment is paid for from the top of this list.
            let merged: [NewsArticle] = fresh + allNewsArticles
            allNewsArticles = merged.sorted { $0.publishedAt > $1.publishedAt }
            return true
        } else {
            allNewsArticles = page
            loadedOffset = dtos.count
            hasMorePages = pageMayFollow(response.hasMore, after: loadedOffset)
            // The list restarted, as a page-0 load does: the old list's paused walk or failed
            // page says nothing about this one, and would hold its footer (and the automatic
            // ask the bumped footer makes) on `.paused` / `.failed`. Never in the overlap branch
            // above: a prepend continues the same walk.
            resetPagingProgress()
            return true
        }
    }

    /// The same card again keeps its identity (a new `id` is a remove + insert on screen) and
    /// only takes the server's fresh claims about it.
    private func applyInsight(_ card: NewsInsightSummary?) {
        if let fresh = card, var shown = insightSummary,
           shown.headline == fresh.headline, shown.bulletPoints == fresh.bulletPoints,
           shown.updatedAt == fresh.updatedAt, shown.summaryType == fresh.summaryType,
           shown.isAIGenerated == fresh.isAIGenerated {
            shown.isStale = fresh.isStale
            shown.isRefreshing = fresh.isRefreshing
            shown.newerStories = fresh.newerStories
            insightSummary = shown
        } else {
            insightSummary = card
        }
    }

    func setTrendWindow(_ window: SentimentTrendWindow) {
        // A tap on the window already shown is a no-op only once it is the user's own pick. In
        // auto mode it is still a choice: unrecorded, the next scope or a relaunch auto-picks
        // another window — the "it changed back" of TestFlight 1.0 (9).
        guard window != trendWindow || !userPickedWindow else { return }
        // The user's choice wins on every scope, and is saved so it survives a relaunch. Saved
        // HERE only — the auto pick in `show` and the failure snap-back in `loadTrend` assign
        // `trendWindow` too, and storing either would overwrite the user's real choice.
        userPickedWindow = true
        trendWindow = window
        window.saveAsPick()
        guard let scope = selectedTab?.scope else { return }
        // Redraws at once from the scope's 90-day answer (`startTrendLoad` → `show`); a
        // request goes out only when that answer is stale, and only to refresh it.
        startTrendLoad(scope: scope, force: false)
    }

    /// `fromPoll` keeps the building re-check counter running; every other caller restarts it.
    private func startTrendLoad(scope: String, force: Bool, fromPoll: Bool = false) {
        trendTask?.cancel()
        trendPollTask?.cancel()
        trendPollTask = nil
        if !fromPoll {
            trendPollAttempt = 0
            trendPollExhausted = stalledScopes.contains(scope)
        }
        let isNewScope = sentimentTrend?.scope != scope
        // Auto mode opens a NEW scope on 30D; the answer then decides whether to show 7D.
        if !userPickedWindow && isNewScope { trendWindow = .month }
        // A cached answer from before ET midnight is the old day's window (no bar for today).
        if !force, let hit = trendCache[scope], Date().timeIntervalSince(hit.fetchedAt) < trendCacheTTL,
           hit.trend.asOfDayKey == SentimentTrendDayParser.etTodayKey() {
            present(hit.trend)
            trendTask = nil
            return
        }
        // The SAME scope redraws at once from the 90-day answer it already holds — any window,
        // no spinner, no previous window's numbers — and the request below only refreshes it.
        // Another scope's chart must never sit under this scope's card while it is in flight.
        if let source = trendSource, source.scope == scope {
            show(source)
        } else {
            sentimentTrend = nil
            trendSource = nil
        }
        trendTask = Task { [weak self] in
            await self?.loadTrend(scope: scope)
        }
    }

    /// Fetch the scope's 90-day answer — the one series every window is cut from.
    private func loadTrend(scope: String) async {
        let fetchWindow = SentimentTrendWindow.widest
        do {
            let response: SentimentTrendResponse = try await apiClient.request(
                endpoint: .getSentimentTrend(scope: scope, days: fetchWindow.days),
                responseType: SentimentTrendResponse.self
            )
            // The SCOPE is checked, never the window: this answer serves every window, so a
            // toggle tapped while it was in flight must not throw it away (dropping it, and
            // re-fetching per window, was the lag of TestFlight 1.0 (11)).
            guard !Task.isCancelled, selectedTab?.scope == scope else { return }
            let trend = SentimentTrend(dto: response, window: fetchWindow)
            // A building answer is never cached: the next re-check must see the next state.
            if !trend.isBuildingHistory { trendCache[scope] = (Date(), trend) }
            present(trend)
            print("✅ UpdatesVM: news-tone trend \(scope) \(fetchWindow.rawValue) (showing \(trendWindow.rawValue)): \(trend.days.count) day(s), history=\(trend.historyStatus?.rawValue ?? "n/a")")
        } catch {
            if error is CancellationError || (error as? URLError)?.code == .cancelled { return }
            guard !Task.isCancelled, selectedTab?.scope == scope else { return }
            // Not an error state: the chart is secondary to the feed, and a 503
            // SENTIMENT_TREND_UNAVAILABLE (a blip, or migration 180 not yet applied) must not
            // put an error banner over a feed that loaded fine. Logged so it is not silent.
            //
            // A failed REFRESH keeps this scope's chart (every window is still cut from the
            // answer it holds) and the toggle on the window it draws — nil-ing it removed the
            // card and the only toggle that could switch back. Only with nothing of this scope
            // on screen is it hidden.
            if let shown = sentimentTrend, shown.scope == scope {
                trendWindow = shown.window
                // A failed re-check of a history still being built must not end the
                // re-checks: the card would spin with nothing scheduled. The delay list still
                // bounds them (`trendPollAttempt` survives a poll's own fetch).
                if shown.isBuildingHistory { scheduleTrendPollIfBuilding(scope: scope) }
            } else {
                sentimentTrend = nil
                trendSource = nil
            }
            print("⚠️ UpdatesVM: news-tone trend unavailable for \(scope) \(fetchWindow.rawValue): \(AppError.from(error).message)")
        }
    }

    /// Show a fetched or cached 90-day answer, and keep re-checking one still being built.
    private func present(_ source: SentimentTrend) {
        show(source)
        scheduleTrendPollIfBuilding(scope: source.scope)
    }

    /// Draw `trendWindow` cut from the scope's 90-day answer — never a request. In auto mode a
    /// scope with under a week of history opens on 7D (a mostly empty month reads as broken),
    /// and on 30D once it has more. A window the user picked is shown as picked.
    private func show(_ source: SentimentTrend) {
        trendSource = source
        if !userPickedWindow {
            trendWindow = source.trackedDays() < SentimentTrend.shortHistoryDays ? .week : .month
        }
        sentimentTrend = source.trimmed(to: trendWindow)
    }

    /// While a scope's 90-day history is being built, re-check with a backoff so the
    /// "Building…" card turns into the chart without a pull-to-refresh. Stops when the
    /// history is ready, the scope changes, or the delays run out.
    private func scheduleTrendPollIfBuilding(scope: String) {
        guard sentimentTrend?.isBuildingHistory == true else {
            stalledScopes.remove(scope)
            trendPollExhausted = false
            return
        }
        guard trendPollAttempt < trendPollDelays.count else {
            stalledScopes.insert(scope)
            trendPollExhausted = true
            return
        }
        // Hidden tab: nothing is scheduled; `setTabActive(true)` re-checks on return.
        guard isTabActive else { return }
        let delay = trendPollDelays[trendPollAttempt]
        trendPollAttempt += 1
        trendPollTask?.cancel()
        trendPollTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: delay * 1_000_000_000)
            guard !Task.isCancelled, let self, self.selectedTab?.scope == scope else { return }
            self.startTrendLoad(scope: scope, force: true, fromPoll: true)
        }
    }

    // MARK: - Scroll-driven paging + enrichment

    /// Called from each timeline row's `onAppear`.
    ///
    /// Both the next page of history and the next enrichment batch hang off
    /// this: the reader approaching the end of the list is the only signal that
    /// they actually want more, and enrichment is a paid call that should not
    /// be spent on rows nobody scrolled to.
    func articleDidAppear(_ article: NewsArticle) {
        guard let index = newsArticles.firstIndex(where: { $0.id == article.id })
        else { return }
        lastAppearedIndex = index
        // A row built behind another tab (this tab is opacity-mounted, so a load that finished
        // after a tab-away still builds its rows) is not a reader: no paid enrichment, no page.
        // The next activation enriches the top of the feed (`deferredPostPaint`).
        guard isTabActive else { return }
        // DEBOUNCE: a burst of onAppear callbacks (fast scroll, or the reflow after
        // an enrichment merge / paginated append) collapses into ONE pass. Without
        // this, every callback spawned a task that ran a full regroup + maybe a
        // fetch, saturating the main actor → freeze. While a pass is scheduled,
        // later appears only update `lastAppearedIndex`.
        guard appearWorkTask == nil else { return }
        appearWorkTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 150_000_000)  // ~settle window
            guard let self, !Task.isCancelled else { return }
            self.appearWorkTask = nil               // allow the next burst to schedule
            guard let scope = self.selectedTab?.scope else { return }
            let idx = self.lastAppearedIndex
            let token = self.loadToken
            // Paginate only near the end of the list — FIRST, and in its own task: the page is a
            // cheap read, the window enrichment a paid POST that can take seconds (its 30 s
            // timeout when the model is degraded, and then it is re-sent on every pass). Awaited
            // first, it held a reader at the end of the list with no page and no spinner.
            // A row the reader scrolled to is intent, so it pages even when the footer paused.
            if idx >= self.newsArticles.count - self.prefetchThreshold {
                self.startPaging(scope: scope, token: token, automatic: false)
            }
            // Enrich the window the reader is ACTUALLY looking at (this row + a
            // lookahead), not the first N rows from the top — beside the page, never ahead of it.
            self.startWindowEnrichment(around: idx, scope: scope, token: token)
        }
    }

    /// The timeline's footer came on screen (`UpdatesView.timelineFooterRow`): the reader is at the
    /// end of what is loaded — or a filter left the list so short that every row is on screen,
    /// where no row's `onAppear` fires again. Its identity changes after every page run, a
    /// page-0 load and a re-arm of paging (`timelineFooterID`), so this fires again while it
    /// stays on screen. Automatic: a failed or paused footer waits for its button.
    func timelineFooterDidAppear() {
        // Not during a page-0 load: its answer replaces these rows (the footer is inserted again
        // when it ends — `timelineFooterID`).
        guard isTabActive, snapshotSavedAt == nil, !isLoading, let scope = selectedTab?.scope else { return }
        let token = loadToken
        startPaging(scope: scope, token: token, automatic: true)
        // Under a sentiment filter the rows that could fill the screen are hidden until they
        // are scored: score the next ones past the last visible row (`enrichmentWindowIDs`).
        if !effectiveFilterOptions.sentiments.isEmpty {
            startWindowEnrichment(around: max(newsArticles.count - 1, 0), scope: scope, token: token)
        }
    }

    /// The footer's Retry (after a failed page) and "Load older stories" (after a pause): the
    /// reader asked, so the failure and the pause are cleared first. Under a sentiment filter it
    /// also scores the hidden rows past the last visible one, as the footer does: paging alone
    /// only piled more unscored rows under the button.
    func retryLoadMore() {
        guard isTabActive, snapshotSavedAt == nil, let scope = selectedTab?.scope else { return }
        resetPagingProgress()
        startPaging(scope: scope, token: loadToken, automatic: false)
        if !effectiveFilterOptions.sentiments.isEmpty {
            startWindowEnrichment(around: max(newsArticles.count - 1, 0), scope: scope, token: loadToken)
        }
    }

    /// The session healed (`UpdatesView`'s `onChange(of: appState.auth.status)`). A page refused
    /// while it restored has no Retry (it would be refused again), so it is asked for here.
    func sessionDidHeal() {
        guard loadMoreFailure == .signInRequired else { return }
        loadMoreFailure = nil
        guard isTabActive, snapshotSavedAt == nil, let scope = selectedTab?.scope else { return }
        startPaging(scope: scope, token: loadToken, automatic: true)
    }

    /// A tab return (`setTabActive(true)`): the last row seen was near the end — which is every
    /// row of a short list — so page on, as its `onAppear` would have on an active tab.
    private func resumePagingOnReturn() {
        guard let scope = selectedTab?.scope,
              lastAppearedIndex >= newsArticles.count - prefetchThreshold else { return }
        startPaging(scope: scope, token: loadToken, automatic: true)
    }

    /// The one way a page run starts: in `pagingTask`, so no caller waits on it, one at a time,
    /// and only for the feed on screen of the active tab. `automatic` (the footer, a tab return,
    /// a healed session) leaves a failed or paused footer to its button; a row the reader
    /// scrolled to, or the button itself, does not.
    private func startPaging(scope: String, token: UUID, automatic: Bool) {
        guard isTabActive, snapshotSavedAt == nil, loadToken == token, selectedTab?.scope == scope,
              !isLoadingMore, !isLoading, pagingTask == nil else { return }
        // Never a deep page over a placeholder page 0: a cold page whose cache write failed says
        // has_more=true over `temp_` rows, but an offset counted over them maps to no row of the
        // server's feed, and a failed deep page's Retry would ask that offset again. The footer's
        // only Retry there is the page-0 reload (`.firstPageUnavailable` → `refresh()`).
        guard !feedRowsArePlaceholders else { return }
        // Never past the route's offset bound: that page is a 422 no Retry can fix, so the feed
        // ends there. Every re-arm is gated already (`pageMayFollow`); this is the last line,
        // and it ends the feed rather than leaving `.more` up with nothing asking.
        if hasMorePages, loadedOffset > maxFeedOffset {
            hasMorePages = false
            Self.log.warning("updates: paging \(scope, privacy: .public) re-armed at offset \(self.loadedOffset, privacy: .public), past the feed's bound — ended")
        }
        // A run is a page, or — under a sentiment filter, the end of the feed included — the
        // scoring of rows hidden only for want of a score (`loadMoreIfNeeded`).
        guard hasMorePages || hiddenRowsAwaitScore else { return }
        if automatic, pagingPaused || loadMoreFailure != nil { return }
        pagingTask = Task { [weak self] in
            await self?.loadMoreIfNeeded(scope: scope, token: token)
            // A newer load or an identity change already dropped (and cancelled) this task.
            guard let self, self.loadToken == token else { return }
            self.pagingTask = nil
        }
    }

    /// A failed or paused footer of the previous list says nothing about the next one.
    private func resetPagingProgress() {
        loadMoreFailure = nil
        pagingPaused = false
        fruitlessAutoPages = 0
    }

    /// Fetch the next page of retained history and append it — and the next, up to
    /// `maxChainedPages` in a row, while a page adds fewer than `prefetchThreshold` visible rows.
    /// A page a filter hides (or that only repeats rows on screen) inserts no row whose
    /// `onAppear` could ask for the one after it, so paging used to stop there for good with
    /// `hasMorePages` still true. Loops HERE, never by re-entering through `isLoadingMore`.
    ///
    /// Under a SENTIMENT filter a row with no score yet is hidden, so a page of fresh history
    /// (written without sentiment) showed nothing and counted as fruitless: three such pages
    /// paused the walk under "No matching stories" while most of their rows were never scored.
    /// There a round is the page AND the scoring of the rows it hides (`scoreUnratedRows`,
    /// bounded), a page is fetched only once no row already here waits for a score (else the
    /// round scores those instead), and a run is ONE round: each one may pay for its scoring.
    /// That scoring runs at the end of the feed too (no page follows): a short page 0 says
    /// has_more=false, and its unscored rows would otherwise stay hidden under "No stories match".
    private func loadMoreIfNeeded(scope: String, token: UUID) async {
        // The feed this run was started for, first: a run created under a token a chip switch or
        // reload has since replaced still runs its body once cancelled, and setting
        // `isLoadingMore` here would leave the NEW feed's footer spinning (its defer clears the
        // flag only for its own token) with paging refused until the next load.
        guard loadToken == token, !Task.isCancelled, selectedTab?.scope == scope else { return }
        // Backstop of `startPaging`'s: never a deep page over a placeholder page 0.
        guard (hasMorePages && loadedOffset <= maxFeedOffset) || hiddenRowsAwaitScore,
              !feedRowsArePlaceholders, !isLoadingMore, !isLoading else { return }
        isLoadingMore = true
        loadMoreFailure = nil
        // Only for the load that set it: a page answered after a refresh would clear the
        // NEW load's flag, two requests would leave for one offset, and the offset would
        // move twice — a page of stories skipped. Every token change resets the flag itself.
        defer { if loadToken == token { isLoadingMore = false } }
        // One new footer identity per run that finished a round, never per round: the footer's
        // `onAppear` should ask again only once this run is over (`pageGeneration`). Also for a
        // run dropped because an aged refresh restarted the list under it: nothing else changes
        // the footer's identity then, and it would sit on `.more` with nothing asking.
        var rounds = 0
        var listRestarted = false
        defer { if rounds > 0 || listRestarted, loadToken == token { pageGeneration &+= 1 } }

        while true {
            let visibleBefore = newsArticles.count
            let scoresHidden = !effectiveFilterOptions.sentiments.isEmpty
            // nil: no page this round — rows already here wait for a score first, or no page
            // follows (the end of the feed, or the route's offset bound) and the round only scores.
            var pageRowCount: Int?
            if hasMorePages, loadedOffset <= maxFeedOffset, !hiddenRowsAwaitScore {
                let requestedOffset = loadedOffset
                let response: UpdatesFeedResponse
                do {
                    response = try await apiClient.request(
                        endpoint: .getUpdatesFeed(
                            scope: scope, limit: feedLimit, offset: requestedOffset
                        ),
                        responseType: UpdatesFeedResponse.self
                    )
                } catch {
                    // A newer load (or an identity change) owns the footer now.
                    guard loadToken == token else { return }
                    let appError = AppError.from(error)
                    if error is CancellationError || appError.isCancellation { return }
                    // Deliberately NOT surfaced as `self.error`: the timeline already on screen is
                    // valid, and replacing it with a full-screen failure because page 3 did not
                    // load would destroy what the reader has. `hasMorePages` stays true: the
                    // footer says so and offers Retry (never for a refusal while the session
                    // restores — that request would be refused again), and the next scroll retries.
                    if case .signInRequired = appError {
                        loadMoreFailure = .signInRequired
                    } else {
                        loadMoreFailure = .retryable
                    }
                    Self.log.warning("updates: load-more \(scope, privacy: .public) at offset \(requestedOffset, privacy: .public) failed: \(appError.message)")
                    return
                }
                // The user switched tabs (or pulled to refresh) mid-flight —
                // appending now would splice this scope's history into another's.
                guard loadToken == token, selectedTab?.scope == scope else { return }
                // The aged refresh restarted the list meanwhile: this page no longer follows it.
                // The footer is inserted again (`listRestarted`), so it asks for the NEW list's.
                guard loadedOffset == requestedOffset else {
                    listRestarted = true
                    return
                }

                let dtos = response.articles ?? []
                let page = dtos.compactMap { NewsArticle(dto: $0) }

                // De-dup by the backend id. `published_at` is not unique (FMP stamps
                // whole batches to the same minute) and a refresh between pages can
                // shift the window, so a non-empty id already on screen must never be
                // appended again — the timeline's `ForEach(id: \.stableID)` renders
                // garbled rows on a duplicate. Seed only NON-EMPTY ids: empty-`apiId`
                // rows carry a unique UUID and must all survive (the old
                // `Set(map { apiId })` lumped them under "" and dropped every
                // empty-id page row after the first).
                let seen = Set(allNewsArticles.map { $0.apiId }.filter { !$0.isEmpty })
                let fresh = dedupedByApiID(page, alreadySeen: seen)

                allNewsArticles.append(contentsOf: fresh)
                loadedOffset += dtos.count
                hasMorePages = pageMayFollow(response.hasMore, after: loadedOffset)
                // Accepted trade-off: a saved publisher first seen on this page starts filtering mid-scroll.
                applyFiltersAndGroup()
                feedCache[scope] = (allNewsArticles, insightSummary, loadedOffset, hasMorePages)
                pageRowCount = dtos.count
                let shownNow = newsArticles.count - visibleBefore
                let freshCount = fresh.count, dupes = dtos.count - fresh.count
                let total = allNewsArticles.count, more = hasMorePages
                Self.log.info("updates: page \(scope, privacy: .public) at offset \(requestedOffset, privacy: .public) → +\(freshCount, privacy: .public) new (\(dupes, privacy: .public) dupes, \(shownNow, privacy: .public) visible), total \(total, privacy: .public), more: \(more, privacy: .public)")
            }
            // Under a sentiment filter the round is judged only after the rows it hides for want
            // of a score were scored (bounded): unscored is unknown, not "no match".
            if scoresHidden {
                await scoreUnratedRows(scope: scope, token: token)
                guard loadToken == token, selectedTab?.scope == scope else { return }
            }
            rounds += 1
            // Rows that became VISIBLE (a filter can hide a whole page; a narrowed source list
            // can even shrink it; a score can reveal one), not rows appended.
            let addedRows = newsArticles.count - visibleBefore

            if addedRows > 0 {
                fruitlessAutoPages = 0
                pagingPaused = false
            } else {
                fruitlessAutoPages += 1
            }
            // The end: has_more false — a deeper page that came back empty with has_more false
            // included, or the route's offset bound — and no row left to score. The footer then
            // says there is nothing older.
            guard hasMorePages || hiddenRowsAwaitScore else { return }
            // Bounded: each deeper page may cost the server a provider read, each scoring round a
            // paid batch, and a filter can hide page after page. The footer offers to go on
            // (`pagingPaused`) — and says so honestly when rows still wait for a score. Rounds
            // that only score (no page follows) are bounded the same way.
            if fruitlessAutoPages >= maxFruitlessAutoPages {
                pagingPaused = true
                let fruitless = fruitlessAutoPages
                Self.log.info("updates: paging \(scope, privacy: .public) paused at offset \(self.loadedOffset, privacy: .public) — \(fruitless, privacy: .public) rounds in a row added no visible story")
                return
            }
            // Chain on only while the page left the reader short of rows: a sentiment filter (a
            // run is one round there), a round with no page or an empty page (it moved nothing, so
            // the same request would answer the same), a page that filled the screen, the
            // per-trigger cap, a hidden tab or a cancelled run all stop here.
            guard !scoresHidden, (pageRowCount ?? 0) > 0, addedRows < prefetchThreshold,
                  rounds < maxChainedPages, isTabActive, !Task.isCancelled else { return }
        }
    }

    // MARK: - AI enrichment

    /// Under a sentiment filter, the rows hidden ONLY because they have no score yet: no
    /// sentiment, un-enriched and enrichable, and shown by the SOURCE filter (a row that filter
    /// hides stays hidden whatever its score). `unsentOnly` leaves out the rows this load already
    /// sent (`hiddenEnrichAttempts`) — what a scoring batch may still pay for; without it, what
    /// the paused footer must not call "no match". Newest first; empty without a sentiment filter.
    private func unratedHiddenRows(unsentOnly: Bool) -> [NewsArticle] {
        let effective = effectiveFilterOptions
        guard !effective.sentiments.isEmpty else { return [] }
        var sourceOnly = effective
        sourceOnly.sentiments = []
        let attempted: Set<String> = unsentOnly ? hiddenEnrichAttempts : []
        return allNewsArticles.filter { (article: NewsArticle) -> Bool in
            article.sentiment == nil && !article.aiProcessed && article.isEnrichable
                && sourceOnly.matches(article) && !attempted.contains(article.apiId)
        }
    }

    /// Rows a scoring round may still send (`unratedHiddenRows(unsentOnly: true)`): a page run
    /// scores them even when no page follows, and the footer keeps the walk going over them.
    /// Unsent only — a row whose answer came back degraded stays sent, so it never holds a
    /// spinner or a button up for good.
    private var hiddenRowsAwaitScore: Bool {
        !unratedHiddenRows(unsentOnly: true).isEmpty
    }

    /// A paging round's scoring under a sentiment filter (`loadMoreIfNeeded`): the rows hidden
    /// for want of a score (`unratedHiddenRows`, newest first), at most
    /// `maxScoringBatchesPerRound` paid batches of `enrichBatchSize`, so a page is judged on what
    /// it holds. Each row is sent once per load (`hiddenEnrichAttempts`, as the window does): a
    /// degraded answer is not merged and would otherwise be paid for again every round. A batch
    /// whose request THREW (offline, a timeout, a 5xx or 429 — it may never have reached the
    /// model) is unsent again, so a later round or "Keep looking" sends it; the rounds stay
    /// bounded by the pause (`maxFruitlessAutoPages`). Stops at a batch that scored nothing (a
    /// degraded model, an outage, a refusal), a hidden tab, a new load or a cancelled run. Shares
    /// `isEnriching` with the window batches, so the same ids never go out twice: a batch already
    /// out is waited for, never doubled.
    private func scoreUnratedRows(scope: String, token: UUID) async {
        for _ in 0..<maxScoringBatchesPerRound {
            guard !Task.isCancelled, loadToken == token, selectedTab?.scope == scope, isTabActive
            else { return }
            if isEnriching {
                // The footer's window or the post-paint batch: it may score some of these rows.
                _ = await windowEnrichTask?.value
                _ = await enrichTask?.value
                guard !isEnriching, !Task.isCancelled, loadToken == token, selectedTab?.scope == scope,
                      isTabActive else { return }
            }
            let ids: [String] = unratedHiddenRows(unsentOnly: true).prefix(enrichBatchSize).map { $0.apiId }
            guard !ids.isEmpty else { return }
            hiddenEnrichAttempts.formUnion(ids)
            isEnriching = true
            let outcome = await requestEnrichment(ids: ids, scope: scope, token: token, source: "hidden")
            // Only this load's flag: a newer load reset it and may own it by now.
            if loadToken == token { isEnriching = false }
            // Thrown, not answered: these rows may be sent again (this load's set only).
            if case .failed = outcome, loadToken == token { hiddenEnrichAttempts.subtract(ids) }
            let scored = outcome.mergedCount
            guard scored > 0 else {
                // A new load or a cancelled run is not a scoring failure worth a line.
                if loadToken == token, !Task.isCancelled {
                    let sent = ids.count
                    Self.log.info("updates: scoring hidden rows of \(scope, privacy: .public) stopped — a batch of \(sent, privacy: .public) scored none")
                }
                return
            }
        }
    }

    /// Enrich the un-enriched rows in the reader's current window (the row that
    /// just appeared, a couple behind it, and a lookahead ahead of it). This is
    /// the fix for "scrolled-to cards have no sentiment/summary": enrichment now
    /// follows the scroll position instead of always draining the top of the list.
    private func enrichVisibleWindow(around index: Int, scope: String, token: UUID) async {
        // Never a paid enrich for snapshot rows: the live page replaces them within a few
        // hundred ms. (The on-tap `summarizeArticle` stays allowed — a tap is intent.)
        guard snapshotSavedAt == nil else { return }
        // Only for the feed this window was started for: a window task created under a token a
        // chip switch or reload has since replaced still runs its body once cancelled. It must
        // not take the new feed's ids, mark them sent, or set `isEnriching` (the new feed's
        // post-paint batch would return on it, leaving its top rows bare).
        guard loadToken == token, !Task.isCancelled, selectedTab?.scope == scope else { return }
        guard !isEnriching else { return }
        let sentBefore = hiddenEnrichAttempts
        let ids = enrichmentWindowIDs(around: index)
        guard !ids.isEmpty else { return }
        // The hidden rows this batch marked sent (`enrichmentWindowIDs`).
        let markedNow = hiddenEnrichAttempts.subtracting(sentBefore)
        isEnriching = true
        // Only this load's flag: a newer load reset it and may own it by now.
        defer { if loadToken == token { isEnriching = false } }
        let outcome = await requestEnrichment(ids: ids, scope: scope, token: token, source: "window")
        // An ANSWERED pass only (`.merged`): each sent row it came back without a summary for takes
        // a strike, however many rows were sent and whatever the others got. Review #6: an answer
        // that summarised nothing used to strike nothing (it may be a model outage), so two rows
        // the server holds — answered bare at once, no model call — were re-sent on every scroll
        // pass and drained the account's enrich bucket. The decline ends after
        // `windowEnrichDeclineSeconds`. A first strike cools the row down for
        // `windowEnrichCooldownSeconds` (reviews #7, #8), so one burst of passes during a brief
        // model outage cannot strike a row twice.
        if loadToken == token, case .merged(_, let bare) = outcome, !bare.isEmpty {
            strikeBareWindowRows(bare, scope: scope)
        }
        guard loadToken == token, !markedNow.isEmpty else { return }
        // The hidden rows this batch took are sent now — or, if it threw, unsent again. Neither is
        // a published change, and the footer's walk reads them (`hiddenRowsAwaitScore`): redraw it,
        // or a footer drawn while they were out keeps its `.more` spinner with nothing asking.
        objectWillChange.send()
        // Thrown, not answered: its hidden rows may be sent again (a degraded answer stays sent).
        if case .failed = outcome {
            hiddenEnrichAttempts.subtract(markedNow)
            // At the end of the feed a footer already drawn (`.end`, or `.more` whose `onAppear`
            // already fired) keeps its identity: ask for the round here. Automatic, so a paused or
            // failed walk waits for its button — never a loop.
            if !hasMorePages { startPaging(scope: scope, token: token, automatic: true) }
        }
    }

    /// One strike per row a window pass's ANSWER gave no summary (`windowEnrichStrikes`); a row
    /// at `windowEnrichStrikesToDecline` is declined for `windowEnrichDeclineSeconds`
    /// (`windowEnrichDeclined`) and starts again from no strikes once that ends. Each pass sends
    /// a row at most once, so every strike is a separate pass. A struck row below the threshold
    /// cools down for `windowEnrichCooldownSeconds` instead of going out again on the next pass,
    /// so its two strikes are at least that far apart.
    private func strikeBareWindowRows(_ bare: Set<String>, scope: String) {
        let now = Date()
        var declinedNow = 0
        for id in bare where (windowEnrichDeclined[id] ?? .distantPast) <= now {
            let strikes = windowEnrichStrikes[id, default: 0] + 1
            windowEnrichStrikes[id] = strikes
            if strikes >= windowEnrichStrikesToDecline {
                windowEnrichDeclined[id] = now.addingTimeInterval(windowEnrichDeclineSeconds)
                windowEnrichStrikes[id] = nil
                declinedNow += 1
            } else {
                windowEnrichDeclined[id] = now.addingTimeInterval(windowEnrichCooldownSeconds)
            }
        }
        guard declinedNow > 0 else { return }
        let bareCount = bare.count, declined = declinedNow, strikesToDecline = windowEnrichStrikesToDecline
        let minutes = Int(windowEnrichDeclineSeconds / 60)
        Self.log.info("updates: window enrichment of \(scope, privacy: .public): \(bareCount, privacy: .public) row(s) came back bare — \(declined, privacy: .public) now declined for \(minutes, privacy: .public) min (\(strikesToDecline, privacy: .public) strikes); a tap still asks")
    }

    /// The ids one window batch sends: the un-enriched rows around the `index`-th VISIBLE row.
    ///
    /// Under a SENTIMENT filter the candidates come from the whole feed instead: a row is
    /// hidden there until it is scored (no sentiment fails the facet), so picking from the
    /// visible list sent only rows that were already scored — nothing — and the hidden rows
    /// never got the score that would show them. The window starts at the place in
    /// `allNewsArticles` of the visible row two behind `index` (as the visible window does),
    /// or at the top when that is the first row, the list is empty or the index is gone — so
    /// the hidden rows ABOVE the first visible one are reached too. Rows the SOURCE filter
    /// hides stay out (they stay hidden whatever their score), and a hidden row is sent at
    /// most once per load (`hiddenEnrichAttempts`): a degraded answer is not merged, so it
    /// would otherwise be paid for again on every pass. In both branches a row the server
    /// answered bare in two passes (`windowEnrichDeclined`) is not sent again while declined.
    private func enrichmentWindowIDs(around index: Int) -> [String] {
        let visible = newsArticles
        let effective = effectiveFilterOptions
        let now = Date()
        let declined = Set(windowEnrichDeclined.compactMap { $0.value > now ? $0.key : nil })
        guard !effective.sentiments.isEmpty else {
            guard !visible.isEmpty, index >= 0, index < visible.count else { return [] }
            let lower = max(0, index - 2)
            let upper = min(visible.count, index + enrichLookahead)
            return visible[lower..<upper]
                .filter { !$0.aiProcessed && $0.isEnrichable && !declined.contains($0.apiId) }
                .prefix(enrichBatchSize)
                .map { $0.apiId }
        }
        let all = allNewsArticles
        guard !all.isEmpty else { return [] }
        var start = 0
        let lowerRow = max(0, index - 2)
        if lowerRow > 0, lowerRow < visible.count {
            let anchorID = visible[lowerRow].id
            start = all.firstIndex(where: { $0.id == anchorID }) ?? 0
        }
        var sourceOnly = effective
        sourceOnly.sentiments = []
        let attempted = hiddenEnrichAttempts
        let picked: [NewsArticle] = Array(
            all[start...]
                .filter { (article: NewsArticle) -> Bool in
                    guard !article.aiProcessed, article.isEnrichable, !declined.contains(article.apiId),
                          sourceOnly.matches(article) else { return false }
                    // A shown row is retried like any visible one; a hidden one is sent once.
                    return effective.matches(article) || !attempted.contains(article.apiId)
                }
                .prefix(enrichBatchSize)
        )
        hiddenEnrichAttempts.formUnion(picked.filter { !effective.matches($0) }.map { $0.apiId })
        return picked.map { $0.apiId }
    }

    /// The scroll pass's window enrichment, in its own task (`windowEnrichTask`) so the pass —
    /// and the page it starts — never waits on a paid POST. While a batch is out, later passes
    /// are dropped (`isEnriching`), so when it returns the reader may have scrolled past what it
    /// covered: then exactly ONE follow-up window runs at the row they reached, if the feed and
    /// the tab are still the same.
    private func startWindowEnrichment(around index: Int, scope: String, token: UUID) {
        guard isTabActive, snapshotSavedAt == nil, !isEnriching, windowEnrichTask == nil else { return }
        windowEnrichTask = Task { [weak self] in
            await self?.enrichVisibleWindow(around: index, scope: scope, token: token)
            await self?.followUpWindowIfMoved(after: index, scope: scope, token: token)
            // A newer load or an identity change already dropped (and cancelled) this task.
            guard let self, self.loadToken == token else { return }
            self.windowEnrichTask = nil
        }
    }

    /// After a window batch: while it was out, every later pass was dropped (`isEnriching`), so
    /// if the reader has since scrolled outside the window it covered, enrich ONE more window
    /// at the row they reached — once, never a loop — while the feed, the chip and the tab are
    /// the ones the batch was for. Without it the rows they stopped on stayed bare until they
    /// scrolled again.
    private func followUpWindowIfMoved(after index: Int, scope: String, token: UUID) async {
        let reached = lastAppearedIndex
        let covered = max(0, index - 2)..<(index + enrichLookahead)
        guard !Task.isCancelled, loadToken == token, selectedTab?.scope == scope, isTabActive,
              !covered.contains(reached) else { return }
        await enrichVisibleWindow(around: reached, scope: scope, token: token)
    }

    /// Everything a load starts once its rows have painted: the enrichment of the top of the
    /// feed (a paid call) and, for a network answer, the Insights re-poll. On a HIDDEN tab
    /// nothing starts — the first load now finishes after a tab-away, and enriching 20 rows
    /// nobody sees (plus two /feed re-polls) is exactly the spend `articleDidAppear` exists to
    /// avoid. It is recorded instead, and `setTabActive(true)` starts it if still current.
    private func startPostPaintWork(scope: String, token: UUID, pollInsight: Bool) {
        guard isTabActive else {
            deferredPostPaint = (scope: scope, token: token, pollInsight: pollInsight)
            return
        }
        deferredPostPaint = nil
        startEnrichment(scope: scope, token: token)
        if pollInsight {
            scheduleInsightPollIfNeeded(scope: scope, token: token)
        }
    }

    /// The post-paint enrichment of the top of the feed, as a tracked task instead of an
    /// `await` inside the load: the load returns at paint. Replaces any previous one.
    private func startEnrichment(scope: String, token: UUID) {
        enrichTask?.cancel()
        enrichTask = Task { [weak self] in
            await self?.enrichVisibleWindow(around: 0, scope: scope, token: token)
            // The reader may scroll while this first batch is out (their passes are dropped).
            await self?.followUpWindowIfMoved(after: 0, scope: scope, token: token)
        }
    }

    /// On-demand summary for a single tapped card. High-intent, so it bypasses the
    /// background `isEnriching` serialisation and shows a per-card spinner via
    /// `summarizingIDs`. This is what makes tapping an un-enriched card summarise
    /// it in-app instead of dumping the reader onto a (often paywalled) link.
    func summarizeArticle(_ article: NewsArticle) {
        guard article.isEnrichable, !article.aiProcessed else { return }
        guard !summarizingIDs.contains(article.apiId) else { return }
        guard let scope = selectedTab?.scope else { return }
        let token = loadToken
        summarizingIDs.insert(article.apiId)
        Task {
            defer { summarizingIDs.remove(article.apiId) }
            await requestEnrichment(
                ids: [article.apiId], scope: scope, token: token, source: "tap"
            )
        }
    }

    /// What one POST /enrich came to. The callers that send a HIDDEN row once per load
    /// (`hiddenEnrichAttempts`) tell a degraded answer (sent: never re-sent automatically) from a
    /// request that threw (it may never have reached the model: it may be sent again).
    private enum EnrichOutcome {
        /// A 2xx answer for the feed on screen: how many rows it merged (0 = a degraded answer),
        /// and `bare` — the SENT ids the answer gave no summary: carried back with ai_processed
        /// false and no bullets, or left out (a row the server no longer has). The window strikes
        /// those (`strikeBareWindowRows`).
        case merged(Int, bare: Set<String>)
        /// The request threw — offline, a timeout, a 5xx, a 429 — not a cancellation.
        case failed
        /// Cancelled, or answered for a feed no longer on screen.
        case dropped

        var mergedCount: Int {
            if case .merged(let count, _) = self { return count }
            return 0
        }
    }

    /// Shared POST /enrich + merge. Never surfaced as `self.error`: the timeline
    /// already on screen is valid, it just lacks AI bullets on some rows. Returns what it came to
    /// (`EnrichOutcome`): merged rows — 0 for a degraded answer (`scoreUnratedRows` stops on it) —
    /// a request that threw, or a cancelled / stale one.
    @discardableResult
    private func requestEnrichment(
        ids: [String], scope: String, token: UUID, source: String
    ) async -> EnrichOutcome {
        guard !ids.isEmpty else { return .merged(0, bare: []) }
        do {
            let response: EnrichUpdatesNewsResponse = try await apiClient.request(
                endpoint: .enrichUpdatesNews(scope: scope, articleIds: ids),
                responseType: EnrichUpdatesNewsResponse.self
            )
            // Two-part staleness check: the token alone can pass against a NEWER
            // tab, applying this scope's enrichment to the wrong feed. The scope
            // check pins it to the visible tab.
            guard loadToken == token, selectedTab?.scope == scope else { return .dropped }
            let merged = mergeEnrichment(response, scope: scope)
            let bare = Self.bareEnrichedIDs(in: response, sent: ids)
            let sent = ids.count, bareCount = bare.count
            Self.log.info("updates: enriched \(merged, privacy: .public)/\(sent, privacy: .public) rows of \(scope, privacy: .public) (\(source, privacy: .public)), \(bareCount, privacy: .public) answered bare")
            return .merged(merged, bare: bare)
        } catch {
            let appError = AppError.from(error)
            // A cancelled enrich (scope or identity change) is not a failure worth a log line.
            // APIClient wraps a cancellation into a network error, so the task is asked too.
            if appError.isCancellation || Task.isCancelled { return .dropped }
            let sent = ids.count
            Self.log.warning("updates: enrichment (\(source, privacy: .public)) of \(sent, privacy: .public) rows of \(scope, privacy: .public) failed: \(appError.message)")
            return .failed
        }
    }

    /// The SENT ids an answer gave no summary: every sent id except those it carried back
    /// processed or with bullets. So a row carried back bare (ai_processed false, no bullets —
    /// the rows `mergeEnrichment` skips) AND a row the answer left out are both here. Review #6:
    /// the server answers nothing for a row it no longer has (the cleanup deleted it), and an
    /// id left out was never struck, so it was re-sent on every pass. An id nobody sent never is.
    private static func bareEnrichedIDs(in response: EnrichUpdatesNewsResponse, sent ids: [String]) -> Set<String> {
        let sent = Set(ids)
        var summarised: Set<String> = []
        for dto in response.articles ?? [] where sent.contains(dto.id) {
            let processed = dto.aiProcessed ?? false
            let bullets = dto.summaryBullets ?? []
            if processed || !bullets.isEmpty { summarised.insert(dto.id) }
        }
        return sent.subtracting(summarised)
    }

    /// Merge enrichment DTOs into `allNewsArticles` by id. Returns how many rows
    /// changed. Only accepts an enrichment that actually produced something — the
    /// backend returns rows unchanged when Gemini degraded, and marking those
    /// `aiProcessed` would permanently hide the summary a later retry would supply.
    @discardableResult
    private func mergeEnrichment(_ response: EnrichUpdatesNewsResponse, scope: String) -> Int {
        let byId = Dictionary(
            (response.articles ?? []).map { ($0.id, $0) },
            uniquingKeysWith: { first, _ in first }
        )
        var merged = 0
        for i in allNewsArticles.indices {
            guard let dto = byId[allNewsArticles[i].apiId] else { continue }
            let bullets = dto.summaryBullets ?? []
            let processed = dto.aiProcessed ?? false
            guard processed || !bullets.isEmpty else { continue }
            allNewsArticles[i].summaryBullets = bullets
            allNewsArticles[i].aiProcessed = true
            if let s = NewsSentiment(backend: dto.sentiment) {
                allNewsArticles[i].sentiment = s
            }
            merged += 1
        }
        if merged > 0 {
            applyFiltersAndGroup()
            // Snapshot rows (a tap-summarised one) never enter the cache: its cached branch
            // would serve them later as this session's live feed.
            if snapshotSavedAt == nil {
                feedCache[scope] = (allNewsArticles, insightSummary, loadedOffset, hasMorePages)
            }
        }
        return merged
    }

    /// When the backend served the deterministic fallback card it also flags
    /// `refreshing` — the sweeper is producing a real one. Re-check a couple of
    /// times, then stop. Bounded on purpose: an unbounded poll would spin
    /// forever if the sweeper never gets to this scope.
    private func scheduleInsightPollIfNeeded(scope: String, token: UUID) {
        guard insightSummary?.isRefreshing == true else { return }
        refreshPollTask?.cancel()
        refreshPollTask = Task { [weak self] in
            for delay in [10.0, 45.0] {
                try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
                if Task.isCancelled { return }
                // No `await` on `loadToken`: this Task inherits the enclosing @MainActor
                // isolation, so the read is synchronous. (`repollInsight` below is genuinely
                // async and keeps its `await`.)
                guard let self, self.loadToken == token else { return }
                let done = await self.repollInsight(scope: scope, token: token)
                if done { return }
            }
        }
    }

    /// A card from the NETWORK (never the snapshot or `feedCache`) goes to the widget, which
    /// refreshes when the card is newer than the tile — see
    /// `WidgetRefreshService.insightCardArrived`. The stamp is the DTO's own: `updatedAt`
    /// falls back to now when it does not parse, which would beat any snapshot.
    private func noteInsightForWidget(_ card: NewsInsightSummary?, stamp: String?, scope: String) {
        guard let card else { return }
        WidgetRefreshService.shared.insightCardArrived(
            scope: scope,
            generatedAt: UpdatesDateParser.parse(stamp),
            isAIGenerated: card.isAIGenerated
        )
    }

    /// Returns true when a real AI card arrived (stop polling).
    private func repollInsight(scope: String, token: UUID) async -> Bool {
        do {
            let response: UpdatesFeedResponse = try await apiClient.request(
                endpoint: .getUpdatesFeed(scope: scope, limit: feedLimit),
                responseType: UpdatesFeedResponse.self
            )
            guard loadToken == token,
                  let dto = response.insight,
                  let card = NewsInsightSummary(dto: dto) else { return false }
            insightSummary = card
            feedCache[scope] = (allNewsArticles, card, loadedOffset, hasMorePages)
            noteInsightForWidget(card, stamp: dto.generatedAt, scope: scope)
            if card.isAIGenerated {
                print("✅ UpdatesVM: AI insight arrived for \(scope)")
                return true
            }
            return false
        } catch {
            print("⚠️ UpdatesVM: Insight re-poll failed for \(scope): \(AppError.from(error).message)")
            return true   // stop polling on error rather than hammering
        }
    }

    // MARK: - Identity dedup

    /// Drop rows whose NON-EMPTY `apiId` already appeared, preserving order and
    /// keeping EVERY empty-`apiId` row (each carries a unique `UUID` fallback for
    /// identity). This guarantees `NewsArticle.stableID` is unique across the
    /// feed, so the timeline's `ForEach(id: \.stableID)` can never hit a
    /// duplicate key — a duplicate renders garbled rows and risks a crash. Seed
    /// `alreadySeen` with the non-empty ids already on screen (pagination); pass
    /// empty for a fresh load.
    private func dedupedByApiID(
        _ articles: [NewsArticle],
        alreadySeen: Set<String> = []
    ) -> [NewsArticle] {
        var seen = alreadySeen
        var result: [NewsArticle] = []
        result.reserveCapacity(articles.count)
        for article in articles {
            if article.apiId.isEmpty {
                result.append(article)                 // no server id → unique UUID identity
            } else if seen.insert(article.apiId).inserted {
                result.append(article)                 // first sighting of this server id
            }
        }
        return result
    }

    // MARK: - Filtering + grouping

    /// Regroup when the phone's day changed since the rows were grouped: the section titles
    /// (TODAY / YESTERDAY) are fixed at grouping time, and a quiet chip — no new story, so no
    /// merge — kept yesterday's stories under TODAY after midnight. Called on a foreground
    /// (`UpdatesView`'s didBecomeActive), a clock / day change, and a tab return. Snapshot rows
    /// on a hidden tab wait for the tab (the live page replaces them on activation).
    func regroupIfLocalDayChanged() {
        guard let day = groupedLocalDay,
              day != Calendar.current.startOfDay(for: Date()) else { return }
        guard isTabActive || snapshotSavedAt == nil else { return }
        applyFiltersAndGroup()
    }

    /// True when the source/sentiment sheet is narrowing the feed. Drives the empty state's
    /// copy ("No stories match your filters" vs "No recent stories").
    var hasActiveFeedFilter: Bool {
        effectiveFilterOptions.hasActiveFilters
    }

    private func applyFiltersAndGroup() {
        // Sources for the filter sheet come from the UNFILTERED feed on purpose —
        // narrowing them by the active keyword would hide togglable publishers.
        //
        // FIRST, before filtering: `effectiveFilterOptions` intersects the saved sources with
        // this list, so filtering ahead of it would apply the previous scope's publishers.
        availableSources = Array(
            Set(allNewsArticles.map { $0.source.displayName })
        ).sorted()
        let effective = effectiveFilterOptions
        newsArticles = allNewsArticles.filter { effective.matches($0) }
        groupNewsArticles()
    }

    private func groupNewsArticles() {
        // TODAY / YESTERDAY below are relative to this day (`regroupIfLocalDayChanged`).
        groupedLocalDay = Calendar.current.startOfDay(for: Date())
        var groups: [String: [NewsArticle]] = [:]
        for article in newsArticles {
            groups[article.sectionTitle, default: []].append(article)
        }

        // Sort by the newest article in each group. The previous comparator
        // compared section TITLES lexicographically, so "Sep 3, 2026" sorted
        // above "Dec 28, 2026" — older news rendered above newer.
        groupedNews = groups
            .map { title, articles in
                (title: title, articles: articles.sorted { $0.publishedAt > $1.publishedAt })
            }
            .sorted { lhs, rhs in
                let l = lhs.articles.first?.publishedAt ?? .distantPast
                let r = rhs.articles.first?.publishedAt ?? .distantPast
                return l > r
            }
            .map { GroupedNews(sectionTitle: $0.title, articles: $0.articles) }
    }
}
