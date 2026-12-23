//
//  NewsFeedPager.swift
//  ios
//
//  The paging state of ONE detail News tab (stock, ETF, index, crypto, commodity), shared by
//  all five view models so the five tabs page the same way.
//
//  Why it exists (2026-12-21): each tab fetched ONE page of 50 and revealed it ten at a time
//  on the client, so the list ended at 50 stories whatever the feed held, and a thin ticker
//  (JOBY) could never show more than its first page. The five `/news` routes now take an
//  `offset` and answer `has_more`; this keeps what was loaded and decides, per scroll, whether
//  to reveal ten more rows already in memory or to ask the server for the next page.
//
//  A value type with SYNCHRONOUS mutating methods only: a view model holds it in one
//  `@Published` property, does the network call itself, and folds the answer back in with
//  `apply`. Holding an `inout` across an `await` on a published struct would race.
//

import Foundation
import os

struct NewsFeedPager {
    /// Rows revealed per scroll to the end of the list.
    static let revealStep = 10
    /// Rows asked of the server per page (the routes cap `limit` at 50).
    static let serverPageSize = 50
    /// The deepest `offset` the routes accept (`0...500`): a deeper page is never asked for.
    static let maxOffset = 500
    /// Most ids one enrichment request carries. The five `/news/enrich` routes refuse more than
    /// 50 (`MAX_ENRICH_ARTICLE_IDS`: 400 INVALID_INPUT, the whole batch), and the model answers
    /// a batch in ONE call, so a smaller one also brings the first summaries back sooner. Before
    /// paging the list held at most 50 rows; it now holds ~550, so a backlog (a fast scroll
    /// during a slow batch, an AI outage) is sent in turns, never in one request.
    static let maxEnrichIds = 20

    /// Every row loaded so far, oldest page last, de-duplicated by `apiId`.
    private(set) var articles: [TickerNewsArticle] = []
    /// Rows the SERVER sent, counted before the client dropped any (no date, no headline) or
    /// de-duplicated any: the next page starts here. Counting rendered rows instead would ask
    /// for a page the reader already has. A first-page merge never moves it, so it may trail the
    /// server's own offset by the rows merged on top: the next page then repeats those, and
    /// `append` drops them (`mergeFirstPage`).
    private(set) var rowsReceived = 0
    /// The server said another page may exist (`has_more`); an older backend never says so.
    private(set) var serverHasMore = false
    /// How many of `articles` are on screen.
    private(set) var displayCount = 0
    /// A server page is in flight: the tab draws a spinner row instead of the sentinel.
    private(set) var isLoadingMore = false
    /// Why the last server page failed (already mapped through `AppError`). The feed keeps
    /// `serverHasMore`, so the tab draws a retry row rather than looking finished.
    private(set) var loadMoreFailure: String?
    /// Bumped by every first page: a deeper page that answers after a refresh is dropped.
    private(set) var generation = 0
    /// The load-more sentinel's identity. Bumped after a reveal settles, so a sentinel still on
    /// screen (a short list) appears again and asks for the next rows instead of stalling.
    private(set) var sentinelToken = 0
    /// Rows the server answered for WITHOUT a summary while it summarised others in the same
    /// answer, in `enrichStrikesToDecline` separate runs: what the model cannot summarise (the
    /// server's own two-strike test). Never sent again on this screen, where every reveal starts
    /// a new run. A row not declined here (one strike, or only ever in all-bare answers) is sent
    /// again; once the server's own memo has struck it, the server answers it bare with no model
    /// call. Cleared only when a first page replaces the feed (`resetWithFirstPage`).
    private(set) var enrichDeclined: Set<String> = []
    /// Per row: how many runs' answers carried it WITHOUT a summary while summarising another
    /// row of the same answer (`settleEnrichBatch`). One such answer is not enough to decline:
    /// a rate-limited or overloaded model still answers 200 with the rows summarised elsewhere
    /// (the sweeper, another reader) and the rest bare. A row is sent at most once per run
    /// (the run's `attempted` set), so each strike is a separate run. Cleared with
    /// `enrichDeclined`.
    private(set) var enrichStrikes: [String: Int] = [:]
    /// Strikes before a row is declined: the server's own `_UNENRICHABLE_AFTER_FAILURES` (2).
    static let enrichStrikesToDecline = 2
    /// A pull-to-refresh asked for a fresh feed: the next first page replaces the loaded rows
    /// rather than merging on top of them (`takeFirstPage`). Kept until a first page replaces
    /// the feed, so a pull whose load failed, or joined one already in flight, still starts
    /// over with the next first page that lands.
    private(set) var startsOverOnNextFirstPage = false

    /// The rows on screen.
    var visible: [TickerNewsArticle] { Array(articles.prefix(displayCount)) }

    /// More can be shown: rows in memory not yet revealed, or a server page still to ask for.
    var hasMore: Bool { articles.count > displayCount || serverHasMore }

    enum NextPage: Equatable {
        /// Ten more rows already in memory were revealed.
        case revealed
        /// Ask the server for the page at `offset`, then hand the answer to `apply`.
        case fetch(offset: Int, generation: Int)
        /// Nothing to do: the feed is finished, or a page is already in flight.
        case none
    }

    enum PageOutcome {
        case page(TickerNewsFeedResponse)
        /// The page could not be read: the `AppError` message to show beside a retry.
        case failed(String)
        /// The request was cancelled (the screen went away): nothing to show.
        case cancelled
    }

    // MARK: - First page

    /// Replaces everything with a fresh first page: a pull-to-refresh, the first load, or a
    /// page `mergeFirstPage` could not place (`takeFirstPage` decides).
    mutating func resetWithFirstPage(
        _ response: TickerNewsFeedResponse,
        map: (StockNewsArticle) -> TickerNewsArticle?
    ) {
        generation += 1
        articles = []
        append(response.articles.compactMap(map))
        rowsReceived = response.articles.count
        serverHasMore = Self.serverSaysMore(response, rowsReceived: rowsReceived)
        displayCount = min(Self.revealStep, articles.count)
        isLoadingMore = false
        loadMoreFailure = nil
        enrichDeclined = []
        enrichStrikes = [:]
        startsOverOnNextFirstPage = false
    }

    /// Pull-to-refresh: the next first page replaces the feed instead of merging into it.
    mutating func startOverOnNextFirstPage() {
        startsOverOnNextFirstPage = true
    }

    /// The first page a load brought. After a pull-to-refresh (`startOverOnNextFirstPage`) it
    /// replaces the feed. Any other load — the first one, a retry, the screen re-appearing
    /// after an article closed or a pushed screen popped (its `.task` runs the load again) —
    /// keeps the reader's place: the page is merged on top of the loaded rows when it can be
    /// (`mergeFirstPage`) and replaces them when it cannot.
    mutating func takeFirstPage(
        _ response: TickerNewsFeedResponse,
        map: (StockNewsArticle) -> TickerNewsArticle?
    ) {
        if !startsOverOnNextFirstPage, mergeFirstPage(response, map: map) { return }
        resetWithFirstPage(response, map: map)
    }

    /// Folds a fresh first page into a feed the reader is already in. Only when the page is
    /// the loaded head with newer stories on top: those are added above, and everything else
    /// stays — the deeper pages, how far the reader got (`displayCount`), `generation` (a
    /// deeper page in flight still lands) and the next offset (`rowsReceived`).
    ///
    /// The offset is NEVER moved here. Offset paging cannot tell which server state a count
    /// belongs to: a deeper page applied after the head grew is already counted in the new
    /// state, and a row the client dropped above its head (no headline) was already counted by
    /// the first page — moving the offset by the rows above the anchor counted them twice and
    /// skipped as many stories for good. Unmoved, the next page may repeat at most the rows
    /// merged here, which `append` drops by id: a repeat costs nothing, a skip loses a story.
    ///
    /// Returns false and changes nothing when it cannot tell where the page sits: nothing
    /// loaded, a placeholder id (`raw_` / `temp_`: positional, so a different story under the
    /// same id would pass every check) on the loaded head or on any row it would compare or
    /// add, the loaded head is not in the page (more new stories than a page), or the rows
    /// under the new ones are not exactly the loaded head (a story moved, vanished or was
    /// slotted in between). `takeFirstPage` then replaces the feed.
    @discardableResult
    mutating func mergeFirstPage(
        _ response: TickerNewsFeedResponse,
        map: (StockNewsArticle) -> TickerNewsArticle?
    ) -> Bool {
        guard let anchor = articles.first?.apiId, Self.isServerRowId(anchor),
              let at = response.articles.firstIndex(where: { $0.id == anchor })
        else { return false }
        let newer = response.articles[..<at].compactMap(map)
        let below = response.articles[at...].compactMap(map)
        guard below.first?.apiId == anchor, below.count <= articles.count,
              below.allSatisfy({ Self.isServerRowId($0.apiId) }),
              zip(below, articles).allSatisfy({ $0.apiId == $1.apiId })
        else { return false }
        var seen = Set(articles.map(\.apiId))
        for row in newer {
            // A placeholder new row, or one already loaded lower down, is no row identity or a
            // reorder: no merge.
            guard Self.isServerRowId(row.apiId), seen.insert(row.apiId).inserted else { return false }
        }
        articles.insert(contentsOf: newer, at: 0)
        displayCount = min(articles.count, displayCount + newer.count)
        // Summaries the server stored since (the sweeper, another reader) reach the rows kept.
        mergeEnrichment(Array(response.articles[at...]))
        return true
    }

    // MARK: - Next page

    /// What scrolling to the end of the list should do. Reveals local rows first; asks the
    /// server only when every loaded row is already on screen.
    mutating func requestNextPage() -> NextPage {
        guard !isLoadingMore else { return .none }
        if articles.count > displayCount {
            displayCount = min(articles.count, displayCount + Self.revealStep)
            return .revealed
        }
        guard serverHasMore else { return .none }
        let offset = rowsReceived
        guard offset > 0, offset <= Self.maxOffset else {
            serverHasMore = false
            return .none
        }
        isLoadingMore = true
        loadMoreFailure = nil
        return .fetch(offset: offset, generation: generation)
    }

    /// Folds a server page in. Returns false when the answer belongs to an older first page
    /// (a refresh landed while it was in flight) and was dropped.
    @discardableResult
    mutating func apply(
        _ outcome: PageOutcome,
        offset: Int,
        generation: Int,
        map: (StockNewsArticle) -> TickerNewsArticle?
    ) -> Bool {
        guard generation == self.generation, isLoadingMore else { return false }
        isLoadingMore = false
        switch outcome {
        case .page(let response):
            let shown = min(displayCount, articles.count)
            rowsReceived = offset + response.articles.count
            append(response.articles.compactMap(map))
            displayCount = min(articles.count, shown + Self.revealStep)
            serverHasMore = Self.serverSaysMore(response, rowsReceived: rowsReceived)
            loadMoreFailure = nil
        case .failed(let message):
            // Kept: the feed is not finished, it failed. The retry row asks again.
            loadMoreFailure = message
        case .cancelled:
            break
        }
        return true
    }

    /// Lets the sentinel fire again (see `sentinelToken`).
    mutating func rearmSentinel() {
        sentinelToken &+= 1
    }

    // MARK: - Enrichment

    /// The next ids one enrichment request sends: on-screen rows not summarised yet, with a
    /// server id, not sent in this run (`attempted`) and not declined on this screen — at most
    /// `maxEnrichIds`, the lowest on screen first (where the reader is: after a fast scroll or
    /// an outage the rows in view are summarised before the ones scrolled past). Empty when
    /// nothing is left. The ONE batch rule the five tabs share.
    func nextEnrichBatch(excluding attempted: Set<String>) -> [String] {
        var batch: [String] = []
        for article in articles.prefix(displayCount).reversed() {
            guard batch.count < Self.maxEnrichIds else { break }
            let id = article.apiId
            guard !article.aiProcessed, Self.isServerRowId(id),
                  !attempted.contains(id), !enrichDeclined.contains(id)
            else { continue }
            batch.append(id)
        }
        return batch
    }

    /// The ids `answer` itself came back summarised for, among those `sent`. Read from the
    /// ANSWER, never from the loaded rows: a first-page merge that ran while the batch was out
    /// may have marked a sent row processed, which says nothing about this answer. The ONE
    /// count the five tabs' retry decision and `settleEnrichBatch` share.
    static func summarisedIds(in answer: [StockNewsArticle], sent: Set<String>) -> Set<String> {
        Set(answer.filter { $0.isEnriched && sent.contains($0.id) }.map { $0.id })
    }

    /// Settles a batch the server ANSWERED (never one that threw), from that answer alone.
    /// An answer with NOTHING summarised says the model is down or busy, not that these stories
    /// are bad: nothing is recorded, and the run stops (the next reveal tries again) rather
    /// than paying for every remaining batch to fail the same way. Otherwise every sent row the
    /// answer carried WITHOUT a summary takes a strike (`enrichStrikes`; a row the answer left
    /// out was not judged), and only a row at `enrichStrikesToDecline` strikes is declined for
    /// this screen (`enrichDeclined`): one answer can leave a row bare for a reason that
    /// passes (a rate limit while another row came back summarised from the cache).
    /// Returns whether the run may send its next batch.
    mutating func settleEnrichBatch(
        _ batch: [String],
        answer: [StockNewsArticle],
        screen: String,
        symbol: String
    ) -> Bool {
        let sent = Set(batch)
        let summarised = Self.summarisedIds(in: answer, sent: sent)
        guard !summarised.isEmpty else {
            Self.log.warning("\(screen, privacy: .public) news enrichment for \(symbol, privacy: .public): none of \(sent.count) row(s) came back summarised — this run stops; the next reveal asks again")
            return false
        }
        let missed = Set(answer.map { $0.id }.filter { sent.contains($0) }).subtracting(summarised)
        for id in missed {
            let strikes = enrichStrikes[id, default: 0] + 1
            enrichStrikes[id] = strikes
            if strikes >= Self.enrichStrikesToDecline { enrichDeclined.insert(id) }
        }
        if !missed.isEmpty {
            let declined = missed.filter { enrichDeclined.contains($0) }.count
            let strikesToDecline = Self.enrichStrikesToDecline
            Self.log.info("\(screen, privacy: .public) news enrichment for \(symbol, privacy: .public): \(missed.count) of \(sent.count) row(s) came back without a summary — \(declined, privacy: .public) now declined for this screen (\(strikesToDecline, privacy: .public) strikes), the rest asked again by a later run")
        }
        return true
    }

    /// A server row id, not a client placeholder (`temp_` / `raw_` are positional: the same id
    /// can name a different story on the next page). Only these can be enriched, and only
    /// these can anchor or be compared in a first-page merge.
    private static func isServerRowId(_ id: String) -> Bool {
        !id.isEmpty && !id.hasPrefix("temp_") && !id.hasPrefix("raw_")
    }

    /// Merges AI enrichment into the loaded rows: only rows the server really enriched, and
    /// only real AI bullets (never a raw-summary pseudo-bullet, parity with Updates); a row it
    /// could not enrich stays un-processed so a later pass can retry it. Returns how many rows
    /// changed. The ONE copy of the merge the five tabs used to carry each.
    @discardableResult
    mutating func mergeEnrichment(_ enriched: [StockNewsArticle]) -> Int {
        let byId = Dictionary(
            enriched.filter { $0.isEnriched }.map { ($0.id, $0) },
            uniquingKeysWith: { first, _ in first }
        )
        guard !byId.isEmpty else { return 0 }
        var merged = 0
        for i in articles.indices {
            guard let row = byId[articles[i].apiId] else { continue }
            articles[i].summaryBullets = row.summaryBullets ?? []
            articles[i].sentiment = NewsSentiment(backend: row.sentiment)
            articles[i].aiProcessed = true
            merged += 1
        }
        return merged
    }

    /// The asset class the server gave `symbol` on any loaded row (`related_ticker_types`),
    /// or nil when no row classified it (then the chip routes as before, as a stock).
    func knownAssetType(of symbol: String) -> String? {
        let key = NewsTickerChip.normalized(symbol)
        for article in articles {
            if let type = article.relatedTickerTypes[key] { return type }
        }
        return nil
    }

    /// Where a tap on a related-ticker chip goes: the symbol with the class the server gave it
    /// (an ETF chip opens the ETF screen, a coin the coin screen), "stock" when it gave none,
    /// and nil for the screen's own symbol. The ONE route the five tabs' chip taps take.
    func tickerSelection(
        for chip: String,
        screenSymbol: String,
        assetType: MarketTickerType
    ) -> SearchSelection? {
        NewsTickerChip.selection(
            for: chip,
            ownChipSymbol: NewsTickerChip.ownChipSymbol(screenSymbol, assetType: assetType),
            knownType: knownAssetType(of: chip)
        )
    }

    // MARK: - Network

    private static let log = Logger(subsystem: "com.caydex.ios", category: "NewsFeedPager")

    /// Runs one deeper-page request and maps how it ended. A failure is routed through
    /// `AppError` (never a raw backend string) and logged with what was asked; a cancellation
    /// (the task, or one `APIClient` wrapped as a network error) is not a failure.
    static func fetchPage(
        screen: String,
        symbol: String,
        offset: Int,
        _ request: () async throws -> TickerNewsFeedResponse
    ) async -> PageOutcome {
        do {
            return .page(try await request())
        } catch {
            let failure = AppError.from(error)
            if Task.isCancelled || failure.isCancellation { return .cancelled }
            log.error("\(screen, privacy: .public) news page at offset \(offset, privacy: .public) for \(symbol, privacy: .public) failed — \(String(describing: type(of: error)), privacy: .public): \(String(describing: error), privacy: .public)")
            return .failed(failure.message)
        }
    }

    // MARK: - Private

    private mutating func append(_ rows: [TickerNewsArticle]) {
        var seen = Set(articles.map(\.apiId).filter { !$0.isEmpty })
        for row in rows {
            // A row with no id cannot be matched, so it is never dropped as a duplicate.
            if row.apiId.isEmpty || seen.insert(row.apiId).inserted {
                articles.append(row)
            }
        }
    }

    /// Another page may exist: the server said so, this page was not empty (an empty page with
    /// `has_more` would loop), and the next offset is one the routes accept.
    private static func serverSaysMore(_ response: TickerNewsFeedResponse, rowsReceived: Int) -> Bool {
        (response.hasMore ?? false) && !response.articles.isEmpty && rowsReceived <= maxOffset
    }
}

// MARK: - Related-ticker chips

/// The detail News tabs' related-ticker chips: which one is the screen's own symbol, and where
/// a tap on the others goes. Shared by the chip row (highlight) and the five view models (tap),
/// so the two can never disagree.
enum NewsTickerChip {
    /// Upper-cased and trimmed: the one spelling every comparison uses.
    static func normalized(_ symbol: String) -> String {
        symbol.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
    }

    /// The screen's own symbol in the spelling the chip row compares against. A coin or a
    /// commodity takes its PAIR (`BTC` → `BTCUSD`, `GC` → `GCUSD`), which is what tells
    /// `isOwnSymbol` to compare roots; every other screen keeps its symbol as is.
    static func ownChipSymbol(_ screenSymbol: String, assetType: MarketTickerType) -> String {
        switch assetType {
        case .crypto, .commodity:
            return normalized(CryptoSymbol.pair(screenSymbol))
        case .stock, .etf, .index:
            return normalized(screenSymbol)
        }
    }

    /// Whether `chip` names the screen's own symbol (`ownChipSymbol`'s spelling). The same
    /// spelling always matches. A coin or commodity PAIR also matches its root either way
    /// (`BTC` on `BTCUSD`, `BTCUSDT` on `BTCUSD`, `GC` on `GCUSD`). Never stripped for an
    /// equity, ETF or index: `CL` (Colgate) is not crude oil, and `CC` is not cocoa.
    static func isOwnSymbol(_ chip: String, ownChipSymbol: String?) -> Bool {
        guard let ownChipSymbol else { return false }
        let own = normalized(ownChipSymbol)
        let candidate = normalized(chip)
        guard !own.isEmpty, !candidate.isEmpty else { return false }
        if candidate == own { return true }
        switch MarketTickerType.resolve(nil, symbol: own) {
        case .crypto, .commodity:
            let root = pairRoot(own)
            return !root.isEmpty && pairRoot(candidate) == root
        case .stock, .etf, .index:
            return false
        }
    }

    /// `related_ticker_types` reduced to what may change a route: upper-cased symbols mapped to
    /// a class `MarketTickerType.resolve` trusts. "stock" and anything unknown are left out, so
    /// those symbols keep routing exactly as before.
    static func routableTypes(_ map: NewsTickerTypeMap?) -> [String: String] {
        guard let map else { return [:] }
        var out: [String: String] = [:]
        for (symbol, raw) in map.types {
            let key = normalized(symbol)
            let type = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            guard !key.isEmpty, routable.contains(type) else { continue }
            out[key] = type
        }
        return out
    }

    /// Where a tap on `chip` goes, or nil for the screen's own symbol (drawn highlighted and
    /// not tappable; a tap that still arrives must not push the same screen again). The
    /// server's class for the symbol when it gave one, else "stock" (the old route).
    static func selection(
        for chip: String,
        ownChipSymbol: String,
        knownType: String?
    ) -> SearchSelection? {
        let symbol = normalized(chip)
        guard !symbol.isEmpty, !isOwnSymbol(symbol, ownChipSymbol: ownChipSymbol) else { return nil }
        return SearchSelection(symbol: symbol, type: knownType ?? "stock")
    }

    private static let routable: Set<String> = ["etf", "crypto", "commodity", "index"]

    /// `BTCUSDT` → `BTC`, `BTCUSD` → `BTC`, `GCUSD` → `GC`, `BTC` → `BTC`. Only a suffix with
    /// something in front of it is stripped (`USD` stays `USD`).
    private static func pairRoot(_ symbol: String) -> String {
        for suffix in ["USDT", "USD"] where symbol.count > suffix.count && symbol.hasSuffix(suffix) {
            return String(symbol.dropLast(suffix.count))
        }
        return symbol
    }
}
