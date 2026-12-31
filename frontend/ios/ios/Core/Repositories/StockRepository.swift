//
//  StockRepository.swift
//  ios
//
//  Repository Pattern - Data Access Layer
//
//  Repositories abstract data fetching and caching from ViewModels:
//  - ViewModels call repositories for data
//  - Repositories handle: API calls, caching, data transformation
//  - Single source of truth for data operations
//
//  Benefits:
//  - ViewModels stay focused on UI logic
//  - Easy to add caching without changing ViewModels
//  - Testable with mock repositories
//

import Foundation
import os
import SwiftUI

// MARK: - Stock Repository Protocol

/// Protocol for stock data access
/// Allows mocking for tests and previews
@MainActor
protocol StockRepositoryProtocol {
    func searchStocks(query: String, limit: Int) async throws -> [StockSearchResult]
    func getStock(ticker: String) async throws -> StockDetail
    func getStockOverview(ticker: String, range: String, interval: String?, extendedHours: Bool) async throws -> StockOverviewResponseDTO
    func getStockOverviewCore(ticker: String, range: String, interval: String?, extendedHours: Bool) async throws -> StockOverviewCoreResponseDTO
    func getStockQuote(ticker: String) async throws -> StockQuote
    func getStockNews(ticker: String, limit: Int, offset: Int) async throws -> TickerNewsFeedResponse
    func enrichStockNews(ticker: String, articleIds: [String]) async throws -> EnrichStockNewsResponse
    func getStockChart(ticker: String, range: String, interval: String?, extendedHours: Bool) async throws -> StockChartResponse
    func getAnalystAnalysis(ticker: String) async throws -> AnalystAnalysisDTO
    func getSentimentAnalysis(ticker: String) async throws -> SentimentAnalysisDTO
    func getTechnicalAnalysis(ticker: String) async throws -> TechnicalAnalysisDTO
    func getTechnicalAnalysisDetail(ticker: String) async throws -> TechnicalAnalysisDetailDTO
    func getChartEvents(ticker: String) async throws -> ChartEventDates
    func getEarnings(ticker: String) async throws -> EarningsDTO
    func getGrowth(ticker: String) async throws -> GrowthResponseDTO
    func getProfitPower(ticker: String) async throws -> ProfitPowerResponseDTO
    func getRevenueBreakdown(ticker: String) async throws -> RevenueBreakdownDTO
    func getHealthCheck(ticker: String) async throws -> HealthCheckResponseDTO
    func getSignalOfConfidence(ticker: String) async throws -> SignalOfConfidenceResponseDTO
    func getHolders(ticker: String) async throws -> HoldersResponseDTO
    func getETFDetail(symbol: String, range: String, interval: String?) async throws -> ETFDetailResponseDTO
    func getCommodityDetail(symbol: String, range: String, interval: String?) async throws -> CommodityDetailResponseDTO
    func getCommodityQuote(symbol: String, range: String?, interval: String?) async throws -> CommodityQuoteResponseDTO
    func getETFQuote(symbol: String, range: String?, interval: String?) async throws -> ETFQuoteResponseDTO
    func getIndexQuote(symbol: String, range: String?, interval: String?) async throws -> IndexQuoteResponse
    // Fast-core first paint — see the implementations for why these are NOT the
    // `*Quote` slices, which are projections of the full build.
    func getIndexCore(symbol: String, range: String, interval: String?) async throws -> IndexCoreResponseDTO
    func getETFCore(symbol: String, range: String, interval: String?) async throws -> ETFCoreResponseDTO
    func getCommodityCore(symbol: String, range: String, interval: String?) async throws -> CommodityCoreResponseDTO
    func getCryptoCore(symbol: String, range: String, interval: String?) async throws -> CryptoCoreResponseDTO
    // Chart bars: older pages for the pan-left scroll-back (`ChartHistoryLoader`), and the
    // crypto screen's bars-only range switch.
    func getChartHistory(asset: ChartHistoryAsset, symbol: String, interval: String, before: String, limit: Int?, extendedHours: Bool) async throws -> ChartHistoryResponse
    func getCryptoChart(symbol: String, range: String, interval: String?) async throws -> StockChartResponse
    // The ETF / index / commodity screens' bars-only fetch (a 3M+ first paint, a range tap).
    func getAssetChart(asset: ChartHistoryAsset, symbol: String, range: String, interval: String?) async throws -> StockChartResponse
}

// MARK: - Stock Repository

/// Repository for stock-related data operations
@MainActor
final class StockRepository: StockRepositoryProtocol {

    // MARK: - Singleton

    static let shared = StockRepository()

    // MARK: - Cache TTL Constants (aligned with backend split cache)

    private enum CacheTTL {
        static let volatile: TimeInterval = 120        // 2 min — quote, overview
        static let chart: TimeInterval = 25            // 25 sec — under the 30s refresh interval
        /// 5 min — a daily/weekly/monthly chart. Only its LAST bar moves, and no timer
        /// refreshes it (the 30s loops run for intraday ranges only), so 25s made every
        /// range-pill round trip a network call for bars that had not changed.
        static let chartDaily: TimeInterval = 300
        /// 1 hour — an older-history page (`chartHistoryPages`). Its bars are settled and
        /// never change within a close cycle; a new cycle (or a split re-adjusting the series)
        /// moves `settled_through`, and the first page fetched under it drops the series'
        /// older-cycle pages (`storeChartHistoryPage`), so this only bounds a page's age.
        static let chartHistory: TimeInterval = 3600
        static let news: TimeInterval = 60             // 1 min — news updates frequently
        // 24 hours — profile, ETF profile/holdings/dividends, holders. Does NOT "match" the
        // backend's 24h Supabase tier: the two ADD (a row 23h old there, then 24h here).
        static let fundamental: TimeInterval = 86400
        static let analysis: TimeInterval = 1800       // 30 min — analyst, sentiment, technical
        static let events: TimeInterval = 86400        // 24 hours — chart events rarely change
        /// 30 min — the six Financials cards (earnings, growth, profit power, health check,
        /// signal of confidence, revenue breakdown).
        ///
        /// Was `fundamental` (24h). Stacked on the backend's own 24h tier that pinned a bad
        /// upstream value for ~47h in a live process (the AVGO earnings-feed revenue glitch,
        /// 2026-09-23), showed a just-reported quarter as pending all evening, and kept a
        /// DEGRADED 200 the server itself refused to persist. The backend's 5-min memory +
        /// 24h Supabase tiers already absorb the FMP cost, so this only has to dedupe a
        /// session's reopen burst. A degraded or empty payload is never cached at all
        /// (`FinancialsCacheable.isCacheable`).
        static let financials: TimeInterval = 1800
        // A Financials / holders body the server BUILT more than a day ago (its `as_of`) is a
        // stale-while-revalidate serve, rebuilt right now: it is kept ~60 s only, as a
        // per-entry cap (`ServerBuildTime.cacheCap`), so the next visit picks the rebuild up.
    }

    // MARK: - Properties

    private let apiClient: APIClient
    private var cache: [String: CacheEntry] = [:]
    private let maxCacheEntries = 200
    /// Bumped by `clearCache()` (so by `clearForEndedSession()`) and by a plan-change
    /// invalidation (`invalidate(symbol:aliases:fenceEverySymbol: true)`). A ticker-detail
    /// fetch captures it BEFORE its request (`cacheFence`) and caches the answer only if it has
    /// not moved (`setCache(_:value:ifEpoch:)`): an answer still in flight when a session ended,
    /// or when the plan changed, must not re-cache data fetched for the previous account or
    /// tier (auth.md §7 — holders and the overview are tier-shaped), whatever its ticker.
    private var cacheEpoch: UInt64 = 0
    /// A pull-to-refresh fences only ITS symbol: `invalidate(symbol:)` moves this counter and
    /// stamps each invalidated symbol with it, and an answer is dropped only when a component
    /// of its key was stamped after the answer's request started. Bumping `cacheEpoch` there
    /// dropped every OTHER ticker's answer in flight too (a pushed screen's cold load, every
    /// open screen on a plan change), so their re-open went back to the network.
    private var invalidationCount: UInt64 = 0
    /// Upper-cased symbol → the `invalidationCount` it was last invalidated at. Emptied by
    /// `clearCache()`, whose epoch bump fences everything older anyway.
    private var symbolInvalidatedAt: [String: UInt64] = [:]
    /// What a fetch captures before its request (see `cacheEpoch`, `invalidationCount`).
    struct CacheFence {
        let epoch: UInt64
        let invalidations: UInt64
    }
    private var cacheFence: CacheFence {
        CacheFence(epoch: cacheEpoch, invalidations: invalidationCount)
    }
    /// Older-history pages (`getChartHistory`), kept APART from `cache`. One fling back
    /// through a year of 5-minute bars is dozens of pages; in the shared 200-entry
    /// dictionary they would evict the screen's own overview and Financials entries 20 at a
    /// time. Bounded on its own (`maxChartHistoryPages`), emptied by `clearCache()` with
    /// everything else, and never touched by `invalidate(symbol:)` — a page holds settled
    /// bars a pull-to-refresh cannot change.
    private var chartHistoryPages: [String: ChartHistoryPageEntry] = [:]
    private static let maxChartHistoryPages = 64
    private static let chartHistoryKeyPrefix = "chartHistory_"
    private static let log = Logger(subsystem: "com.caydex.ios", category: "StockRepository")

    private init() {
        self.apiClient = .shared
    }

    /// For dependency injection (e.g. ResearchViewModel with custom APIClient)
    init(apiClient: APIClient) {
        self.apiClient = apiClient
    }

    // MARK: - Search

    func searchStocks(query: String, limit: Int = 10) async throws -> [StockSearchResult] {
        try await apiClient.request(
            endpoint: .searchStocks(query: query, limit: limit),
            responseType: [StockSearchResult].self
        )
    }

    // MARK: - Report Pre-warm

    /// Fire-and-forget: ask the backend to warm the report's persona-neutral
    /// collection cache for `ticker` (so a later Generate Analysis skips the
    /// ~20-call FMP fan-out). Best-effort — callers should ignore errors and
    /// never block the UI on it. Returns 202 immediately server-side.
    func prewarmReportCollection(ticker: String) async throws {
        try await apiClient.request(endpoint: .prewarmReportCollection(ticker: ticker))
    }

    // MARK: - Stock Detail

    func getStock(ticker: String) async throws -> StockDetail {
        let cacheKey = "stock_\(ticker)"

        // `CacheTTL.volatile`, like the quote: this payload carries the PRICE and day change, and
        // its one reader (the detail screen's overview-failed fallback) can put them on the
        // header. Kept 24 h (served stale-while-revalidate), a fallback could paint yesterday's
        // price as live.
        if let cached: StockDetail = getCached(cacheKey, maxAge: CacheTTL.volatile) {
            return cached
        }

        // Fetch from API
        let epoch = cacheFence
        let stock = try await apiClient.request(
            endpoint: .getStock(ticker: ticker),
            responseType: StockDetail.self
        )

        setCache(cacheKey, value: stock, ifEpoch: epoch)
        return stock
    }

    // MARK: - Overview (aggregated endpoint)

    func getStockOverview(ticker: String, range: String = "3M", interval: String? = nil, extendedHours: Bool = false) async throws -> StockOverviewResponseDTO {
        try await fetchStockOverview(ticker: ticker, range: range, interval: interval, extendedHours: extendedHours).value
    }

    func fetchStockOverview(ticker: String, range: String = "3M", interval: String? = nil, extendedHours: Bool = false) async throws -> RepositoryFetch<StockOverviewResponseDTO> {
        let cacheKey = "overview_\(ticker)_\(range)_\(interval ?? "default")_\(extendedHours)"

        // A hit carries the time its answer was STORED: the screen compares it with the bars
        // it already drew, and a re-open within the TTL must not put a two-minute-old chart
        // and price over newer ones (`TickerDetailViewModel.applyOverview`).
        if let hit: (value: StockOverviewResponseDTO, storedAt: Date) = getCachedWithTime(cacheKey, maxAge: CacheTTL.volatile) {
            return RepositoryFetch(value: hit.value, body: nil, capturedAt: hit.storedAt)
        }

        let epoch = cacheFence
        let (response, body) = try await apiClient.requestReturningBody(
            endpoint: .getStockOverview(ticker: ticker, range: range, interval: interval, extendedHours: extendedHours),
            responseType: StockOverviewResponseDTO.self
        )

        // A response whose Caydex estimate is TEMPORARILY unavailable is shown but not
        // cached: caching it would replay the gap for the cache's lifetime after the
        // backend has recovered.
        if response.hasUnavailableCaydexEstimate {
            Self.log.warning("overview: not caching \(ticker, privacy: .public) — its Caydex estimate is temporarily unavailable")
        } else if response.isIncomplete {
            // The server could not fill every section (`incomplete_sections`) and refused to
            // cache it itself: replaying it here would pin the hole it is already healing.
            let missing = (response.incompleteSections ?? []).joined(separator: ",")
            Self.log.warning("overview: not caching \(ticker, privacy: .public) — incomplete sections [\(missing, privacy: .public)]")
        } else {
            setCache(cacheKey, value: response, ifEpoch: epoch)
        }
        print("✅ StockRepository: Got overview for \(ticker), range=\(range), interval=\(interval ?? "default"), extendedHours=\(extendedHours)")
        return RepositoryFetch(value: response, body: body, capturedAt: Date())
    }

    /// Fast subset (price + chart + name) for the instant first paint. Mirrors
    /// `getStockOverview` but hits `/overview/core`; the full overview supersedes it.
    func getStockOverviewCore(ticker: String, range: String = "3M", interval: String? = nil, extendedHours: Bool = false) async throws -> StockOverviewCoreResponseDTO {
        let cacheKey = "overview_core_\(ticker)_\(range)_\(interval ?? "default")_\(extendedHours)"

        if let cached: StockOverviewCoreResponseDTO = getCached(cacheKey, maxAge: CacheTTL.volatile) {
            return cached
        }

        let epoch = cacheFence
        let response = try await apiClient.request(
            endpoint: .getStockOverviewCore(ticker: ticker, range: range, interval: interval, extendedHours: extendedHours),
            responseType: StockOverviewCoreResponseDTO.self
        )

        setCache(cacheKey, value: response, ifEpoch: epoch)
        return response
    }

    // MARK: - ETF Detail

    func getETFDetail(symbol: String, range: String = "3M", interval: String? = nil) async throws -> ETFDetailResponseDTO {
        let cacheKey = "etf_detail_\(symbol)_\(range)_\(interval ?? "default")"

        if let cached: ETFDetailResponseDTO = getCached(cacheKey, maxAge: CacheTTL.volatile) {
            return cached
        }

        let response = try await apiClient.request(
            endpoint: .getETFDetail(symbol: symbol, range: range, interval: interval),
            responseType: ETFDetailResponseDTO.self
        )

        setCache(cacheKey, value: response)
        print("✅ StockRepository: Got ETF detail for \(symbol), range=\(range), interval=\(interval ?? "default")")
        return response
    }

    // MARK: - Commodity Detail
    //
    // The commodity screen used to call `APIClient` directly, bypassing this repository
    // entirely — so `invalidate(symbol:)` on pull-to-refresh matched nothing and logged
    // "invalidated 0 cached entries". Routing it here is what makes that gesture real,
    // and gives the screen the same client-side TTLs the ETF screen already had.

    func getCommodityDetail(symbol: String, range: String = "3M", interval: String? = nil) async throws -> CommodityDetailResponseDTO {
        let cacheKey = "commodity_detail_\(symbol)_\(range)_\(interval ?? "default")"

        if let cached: CommodityDetailResponseDTO = getCached(cacheKey, maxAge: CacheTTL.volatile) {
            return cached
        }

        let response = try await apiClient.request(
            endpoint: .getCommodityDetail(symbol: symbol, range: range, interval: interval),
            responseType: CommodityDetailResponseDTO.self
        )

        setCache(cacheKey, value: response)
        print("✅ StockRepository: Got commodity detail for \(symbol), range=\(range)")
        return response
    }

    /// The light refresh slice. `CacheTTL.chart` (25s) deliberately sits UNDER the 30s
    /// poll interval, so a poll is never answered from cache — the same reasoning already
    /// applied to `getStockQuote`, where a 120s TTL made most "live" polls a cache hit.
    func getCommodityQuote(symbol: String, range: String?, interval: String?) async throws -> CommodityQuoteResponseDTO {
        let cacheKey = "commodity_quote_\(symbol)_\(range ?? "none")_\(interval ?? "default")"

        if let cached: CommodityQuoteResponseDTO = getCached(cacheKey, maxAge: CacheTTL.chart) {
            return cached
        }

        let response = try await apiClient.request(
            endpoint: .getCommodityQuote(symbol: symbol, range: range, interval: interval),
            responseType: CommodityQuoteResponseDTO.self
        )

        setCache(cacheKey, value: response)
        return response
    }

    /// The light refresh slice for the ETF screen. `CacheTTL.chart` (25s) deliberately
    /// sits UNDER the 30s poll interval, so a poll is never answered from cache. The ETF
    /// detail's `CacheTTL.volatile` (120s) meant roughly three of every four "live" polls
    /// were served from the client cache — the header only really moved every two minutes.
    func getETFQuote(symbol: String, range: String?, interval: String?) async throws -> ETFQuoteResponseDTO {
        let cacheKey = "etf_quote_\(symbol)_\(range ?? "none")_\(interval ?? "default")"

        if let cached: ETFQuoteResponseDTO = getCached(cacheKey, maxAge: CacheTTL.chart) {
            return cached
        }

        let response = try await apiClient.request(
            endpoint: .getETFQuote(symbol: symbol, range: range, interval: interval),
            responseType: ETFQuoteResponseDTO.self
        )

        setCache(cacheKey, value: response)
        return response
    }

    // MARK: - Index Detail
    //
    // The index screen calls `APIClient` directly for its detail payload and so has no
    // client-side cache at all — but the light slice routes through here, which is what
    // lets `invalidate(symbol:)` reach it on pull-to-refresh.

    func getIndexQuote(symbol: String, range: String?, interval: String?) async throws -> IndexQuoteResponse {
        let cacheKey = "index_quote_\(symbol)_\(range ?? "none")_\(interval ?? "default")"

        if let cached: IndexQuoteResponse = getCached(cacheKey, maxAge: CacheTTL.chart) {
            return cached
        }

        let response = try await apiClient.request(
            endpoint: .getIndexQuote(symbol: symbol, range: range, interval: interval),
            responseType: IndexQuoteResponse.self
        )

        setCache(cacheKey, value: response)
        return response
    }

    // MARK: - Fast-core first paint
    //
    // These exist because the four sibling detail screens gated their ENTIRE first paint
    // on one aggregated response: `^GSPC` measured 5.63s cold against 0.14s warm, and a
    // TestFlight tester reported the screen as "very slow at first time open it".
    //
    // Deliberately NOT the `*Quote` slices above: those are projections of the full
    // build, so on a cold cache they cost exactly what the full detail costs.
    //
    // `CacheTTL.chart` (25s), the same short TTL the `*Quote` slices use: these carry a
    // LIVE price, and a first-paint accelerator holding one for minutes would paint a
    // stale number on re-entry — the exact failure the cache-decomposition pass undid.

    func getIndexCore(symbol: String, range: String, interval: String?) async throws -> IndexCoreResponseDTO {
        let cacheKey = "index_core_\(symbol)_\(range)_\(interval ?? "default")"

        if let cached: IndexCoreResponseDTO = getCached(cacheKey, maxAge: CacheTTL.chart) {
            return cached
        }

        let response = try await apiClient.request(
            endpoint: .getIndexCore(symbol: symbol, range: range, interval: interval),
            responseType: IndexCoreResponseDTO.self
        )

        setCache(cacheKey, value: response)
        return response
    }

    func getETFCore(symbol: String, range: String, interval: String?) async throws -> ETFCoreResponseDTO {
        let cacheKey = "etf_core_\(symbol)_\(range)_\(interval ?? "default")"

        if let cached: ETFCoreResponseDTO = getCached(cacheKey, maxAge: CacheTTL.chart) {
            return cached
        }

        let response = try await apiClient.request(
            endpoint: .getETFCore(symbol: symbol, range: range, interval: interval),
            responseType: ETFCoreResponseDTO.self
        )

        setCache(cacheKey, value: response)
        return response
    }

    func getCommodityCore(symbol: String, range: String, interval: String?) async throws -> CommodityCoreResponseDTO {
        let cacheKey = "commodity_core_\(symbol)_\(range)_\(interval ?? "default")"

        if let cached: CommodityCoreResponseDTO = getCached(cacheKey, maxAge: CacheTTL.chart) {
            return cached
        }

        let response = try await apiClient.request(
            endpoint: .getCommodityCore(symbol: symbol, range: range, interval: interval),
            responseType: CommodityCoreResponseDTO.self
        )

        setCache(cacheKey, value: response)
        return response
    }

    func getCryptoCore(symbol: String, range: String, interval: String?) async throws -> CryptoCoreResponseDTO {
        let cacheKey = "crypto_core_\(symbol)_\(range)_\(interval ?? "default")"

        if let cached: CryptoCoreResponseDTO = getCached(cacheKey, maxAge: CacheTTL.chart) {
            return cached
        }

        let response = try await apiClient.request(
            endpoint: .getCryptoCore(symbol: symbol, range: range, interval: interval),
            responseType: CryptoCoreResponseDTO.self
        )

        setCache(cacheKey, value: response)
        return response
    }

    // MARK: - ETF Dividend History

    func getETFDividends(symbol: String) async throws -> ETFDividendHistoryResponseDTO {
        let cacheKey = "etf_dividends_\(symbol)"

        if let cached: ETFDividendHistoryResponseDTO = getCached(cacheKey, maxAge: CacheTTL.fundamental) {
            return cached
        }

        let response = try await apiClient.request(
            endpoint: .getETFDividends(symbol: symbol),
            responseType: ETFDividendHistoryResponseDTO.self
        )

        setCache(cacheKey, value: response)
        print("✅ StockRepository: Got \(response.totalDividends) dividends for \(symbol)")
        return response
    }

    // MARK: - ETF Holdings & Risk

    func getETFHoldingsRisk(symbol: String) async throws -> ETFHoldingsRiskDTO {
        let cacheKey = "etf_holdings_risk_\(symbol)"

        if let cached: ETFHoldingsRiskDTO = getCached(cacheKey, maxAge: CacheTTL.fundamental) {
            return cached
        }

        let response = try await apiClient.request(
            endpoint: .getETFHoldingsRisk(symbol: symbol),
            responseType: ETFHoldingsRiskDTO.self
        )

        setCache(cacheKey, value: response)
        print("✅ StockRepository: Got holdings risk for \(symbol)")
        return response
    }

    // MARK: - ETF Profile

    func getETFProfile(symbol: String) async throws -> ETFProfileDTO {
        let cacheKey = "etf_profile_\(symbol)"

        if let cached: ETFProfileDTO = getCached(cacheKey, maxAge: CacheTTL.fundamental) {
            return cached
        }

        let response = try await apiClient.request(
            endpoint: .getETFProfile(symbol: symbol),
            responseType: ETFProfileDTO.self
        )

        setCache(cacheKey, value: response)
        print("✅ StockRepository: Got profile for \(symbol)")
        return response
    }

    // MARK: - Quote

    func getStockQuote(ticker: String) async throws -> StockQuote {
        try await getStockQuote(ticker: ticker, maxAge: CacheTTL.volatile)
    }

    /// - Parameter maxAge: how stale a cached quote may be. The REST price poll passes
    ///   a value below its own 15-second period: `CacheTTL.volatile` is 120s, so seven
    ///   of every eight polls were answered from cache and the header price advanced at
    ///   most once every two minutes while claiming to be live. That poll is the ONLY
    ///   price source when the WebSocket cannot connect, which is exactly when accuracy
    ///   matters most.
    func getStockQuote(ticker: String, maxAge: TimeInterval) async throws -> StockQuote {
        let cacheKey = "quote_\(ticker)"

        if maxAge > 0, let cached: StockQuote = getCached(cacheKey, maxAge: maxAge) {
            return cached
        }

        let quote = try await apiClient.request(
            endpoint: .getStockQuote(ticker: ticker),
            responseType: StockQuote.self
        )

        setCache(cacheKey, value: quote)
        return quote
    }

    // MARK: - News
    //
    // The three detail feeds below page with `offset` (2026-12-21). Only the FIRST page is
    // cached, under the same key as before: a deeper page shifts as new stories land at the
    // head, and one key per offset would crowd the 200-entry cache, so it always goes to the
    // network (the backend's own cache tiers absorb the cost). Page 0 is fenced like every
    // ticker-detail read (`cacheFence`), and a successful enrichment is written into it
    // (`mergeEnrichmentIntoCachedNews`).

    func getStockNews(ticker: String, limit: Int = 50, offset: Int = 0) async throws -> TickerNewsFeedResponse {
        let cacheKey = "news_\(ticker)"
        let isFirstPage = offset <= 0

        if isFirstPage, let cached: TickerNewsFeedResponse = getCached(cacheKey, maxAge: CacheTTL.news) {
            return cached
        }

        let epoch = cacheFence
        let response = try await apiClient.request(
            endpoint: .getStockNews(ticker: ticker, limit: limit, offset: max(0, offset)),
            responseType: TickerNewsFeedResponse.self
        )

        if isFirstPage {
            setCache(cacheKey, value: response, ifEpoch: epoch)
        }
        return response
    }

    func enrichStockNews(ticker: String, articleIds: [String]) async throws -> EnrichStockNewsResponse {
        let response = try await apiClient.request(
            endpoint: .enrichStockNews(ticker: ticker, articleIds: articleIds),
            responseType: EnrichStockNewsResponse.self
        )
        mergeEnrichmentIntoCachedNews("news_\(ticker)", enriched: response.articles)
        return response
    }

    // MARK: - Crypto News

    func getCryptoNews(symbol: String, limit: Int = 50, offset: Int = 0) async throws -> TickerNewsFeedResponse {
        let cacheKey = "crypto_news_\(symbol)"
        let isFirstPage = offset <= 0

        if isFirstPage, let cached: TickerNewsFeedResponse = getCached(cacheKey, maxAge: CacheTTL.news) {
            return cached
        }

        // Fenced like `getStockNews`: an answer still in flight across a sign-out, or across a
        // pull-to-refresh whose faster answer already landed, must not overwrite the cache.
        let epoch = cacheFence
        let response = try await apiClient.request(
            endpoint: .getCryptoNews(symbol: symbol, limit: limit, offset: max(0, offset)),
            responseType: TickerNewsFeedResponse.self
        )

        if isFirstPage {
            setCache(cacheKey, value: response, ifEpoch: epoch)
        }
        return response
    }

    func enrichCryptoNews(symbol: String, articleIds: [String]) async throws -> EnrichStockNewsResponse {
        let response = try await apiClient.request(
            endpoint: .enrichCryptoNews(symbol: symbol, articleIds: articleIds),
            responseType: EnrichStockNewsResponse.self
        )
        mergeEnrichmentIntoCachedNews("crypto_news_\(symbol)", enriched: response.articles)
        return response
    }

    // MARK: - ETF News
    // ETF news comes from the SAME shared cache as stocks/crypto (backend
    // /etfs/{symbol}/news → news_cache_service), so an ETF's News tab and its
    // Updates tab show the same articles + AI summaries.

    func getETFNews(symbol: String, limit: Int = 50, offset: Int = 0) async throws -> TickerNewsFeedResponse {
        let cacheKey = "etf_news_\(symbol)"
        let isFirstPage = offset <= 0

        if isFirstPage, let cached: TickerNewsFeedResponse = getCached(cacheKey, maxAge: CacheTTL.news) {
            return cached
        }

        // Fenced like `getStockNews` (see `getCryptoNews`).
        let epoch = cacheFence
        let response = try await apiClient.request(
            endpoint: .getETFNews(symbol: symbol, limit: limit, offset: max(0, offset)),
            responseType: TickerNewsFeedResponse.self
        )

        if isFirstPage {
            setCache(cacheKey, value: response, ifEpoch: epoch)
        }
        return response
    }

    func enrichETFNews(symbol: String, articleIds: [String]) async throws -> EnrichStockNewsResponse {
        let response = try await apiClient.request(
            endpoint: .enrichETFNews(symbol: symbol, articleIds: articleIds),
            responseType: EnrichStockNewsResponse.self
        )
        mergeEnrichmentIntoCachedNews("etf_news_\(symbol)", enriched: response.articles)
        return response
    }

    /// Writes a successful enrichment into the CACHED first page of that feed. The view models
    /// merge it into their own rows only, so reopening the screen within `CacheTTL.news` showed
    /// the pre-enrichment page again (no summaries) and sent the same ids to be enriched again.
    /// Only an entry still cached changes, and it keeps its age and cap: this never extends a
    /// page's life, nor brings back one a sign-out or a pull-to-refresh dropped.
    private func mergeEnrichmentIntoCachedNews(_ cacheKey: String, enriched: [StockNewsArticle]) {
        guard let entry = cache[cacheKey], let page = entry.data as? TickerNewsFeedResponse else { return }
        let byId = Dictionary(
            enriched.filter { $0.isEnriched }.map { ($0.id, $0) },
            uniquingKeysWith: { first, _ in first }
        )
        guard !byId.isEmpty else { return }
        var changed = 0
        let merged = page.articles.map { article -> StockNewsArticle in
            guard let row = byId[article.id] else { return article }
            changed += 1
            return article.applyingEnrichment(row)
        }
        guard changed > 0 else { return }
        cache[cacheKey] = CacheEntry(
            data: page.replacingArticles(merged), timestamp: entry.timestamp, maxAge: entry.maxAge
        )
    }

    // MARK: - Crypto Fear & Greed

    func getCryptoFearGreed() async throws -> CryptoFearGreedDTO {
        let cacheKey = "crypto_fear_greed"

        if let cached: CryptoFearGreedDTO = getCached(cacheKey, maxAge: CacheTTL.analysis) {
            return cached
        }

        let response = try await apiClient.request(
            endpoint: .getCryptoFearGreed,
            responseType: CryptoFearGreedDTO.self
        )

        setCache(cacheKey, value: response)
        return response
    }

    // MARK: - Crypto Sentiment

    func getCryptoSentiment(symbol: String) async throws -> SentimentAnalysisDTO {
        let cacheKey = "crypto_sentiment_\(symbol)"

        if let cached: SentimentAnalysisDTO = getCached(cacheKey, maxAge: CacheTTL.analysis) {
            return cached
        }

        let response = try await apiClient.request(
            endpoint: .getCryptoSentiment(symbol: symbol),
            responseType: SentimentAnalysisDTO.self
        )

        setCache(cacheKey, value: response)
        return response
    }

    // MARK: - Chart

    func getStockChart(ticker: String, range: String, interval: String? = nil, extendedHours: Bool = false) async throws -> StockChartResponse {
        let cacheKey = "chart_\(ticker)_\(range)_\(interval ?? "default")_\(extendedHours)"

        if let cached: StockChartResponse = getCached(cacheKey, maxAge: chartTTL(range: range, interval: interval)) {
            return cached
        }

        let chart = try await apiClient.request(
            endpoint: .getStockChart(ticker: ticker, range: range, interval: interval, extendedHours: extendedHours),
            responseType: StockChartResponse.self
        )

        setCache(cacheKey, value: chart)
        return chart
    }

    /// The crypto screen's bars-only fetch (a range or interval switch). `CacheTTL.chart`
    /// (25s) whatever the interval: crypto trades round the clock, so even a daily chart's
    /// last bar is live.
    func getCryptoChart(symbol: String, range: String, interval: String?) async throws -> StockChartResponse {
        let cacheKey = "crypto_chart_\(symbol)_\(range)_\(interval ?? "default")"

        if let cached: StockChartResponse = getCached(cacheKey, maxAge: CacheTTL.chart) {
            return cached
        }

        let chart = try await apiClient.request(
            endpoint: .getCryptoChart(symbol: symbol, range: range, interval: interval),
            responseType: StockChartResponse.self
        )

        setCache(cacheKey, value: chart)
        return chart
    }

    /// The ETF / index / commodity screens' bars-only fetch: a screen opening on a
    /// remembered 3M+ (their `/core` carries no 3M+ bars) and a range tap. Same TTLs as
    /// `getStockChart` (`chartTTL`): these are equity-session bars, not round-the-clock.
    func getAssetChart(asset: ChartHistoryAsset, symbol: String, range: String, interval: String?) async throws -> StockChartResponse {
        // Segments split on "_" so `invalidate(symbol:)` (pull-to-refresh) finds the symbol.
        let cacheKey = "asset_chart_\(asset.rawValue)_\(symbol.uppercased())_\(range)_\(interval ?? "default")"

        if let cached: StockChartResponse = getCached(cacheKey, maxAge: chartTTL(range: range, interval: interval)) {
            return cached
        }

        let chart = try await apiClient.request(
            endpoint: .getAssetChart(asset: asset, symbol: symbol, range: range, interval: interval),
            responseType: StockChartResponse.self
        )

        setCache(cacheKey, value: chart)
        return chart
    }

    /// The client TTL for one `getStockChart` payload: `CacheTTL.chart` (25s) for intraday
    /// bars, which move with the live session, and `CacheTTL.chartDaily` (5 min) for
    /// daily/weekly/monthly. A nil interval means the range's default one (1D/1W are
    /// intraday). An interval or range this build does not know gets the SHORT TTL — a
    /// stale chart is the worse failure.
    private func chartTTL(range: String, interval: String?) -> TimeInterval {
        let resolved: ChartInterval?
        if let interval {
            resolved = ChartInterval(rawValue: interval)
        } else {
            resolved = ChartTimeRange(rawValue: range)?.defaultInterval
        }
        guard let resolved, !resolved.isIntraday else { return CacheTTL.chart }
        return CacheTTL.chartDaily
    }

    // MARK: - Chart History

    /// One page of bars strictly older than `before` — the chart's pan-left scroll-back
    /// (`ChartHistoryLoader`). Cached in `chartHistoryPages` for `CacheTTL.chartHistory`
    /// (1 hour): re-panning across the same edge, or reopening the screen, costs no round trip.
    ///
    /// The key carries the symbol UPPER-cased (the loader sends it that way) and every input
    /// that shapes the page. `limit` joins the key only when set, so the common nil-limit
    /// key stays `chartHistory_<asset>_<SYMBOL>_<interval>_<before>_<ext>`.
    func getChartHistory(asset: ChartHistoryAsset, symbol: String, interval: String, before: String, limit: Int?, extendedHours: Bool) async throws -> ChartHistoryResponse {
        let series = "\(asset.rawValue)_\(symbol.uppercased())_\(interval)_\(extendedHours)"
        var cacheKey = "\(Self.chartHistoryKeyPrefix)\(asset.rawValue)_\(symbol.uppercased())_\(interval)_\(before)_\(extendedHours)"
        if let limit { cacheKey += "_limit\(limit)" }

        if let entry = chartHistoryPages[cacheKey],
           Date().timeIntervalSince(entry.fetchedAt) < CacheTTL.chartHistory {
            return entry.page
        }

        let page = try await apiClient.request(
            endpoint: .getChartHistory(
                asset: asset, symbol: symbol, interval: interval,
                before: before, limit: limit, extendedHours: extendedHours
            ),
            responseType: ChartHistoryResponse.self
        )

        storeChartHistoryPage(page, key: cacheKey, series: series, before: before)
        return page
    }

    /// Write-through for `getChartHistory`, with the three rules a plain TTL cache gets wrong.
    private func storeChartHistoryPage(_ page: ChartHistoryResponse, key: String, series: String, before: String) {
        // An EMPTY page that still claims older history is not an answer — the loader stops
        // on it, having no cursor to advance with. Pinning it for an hour would end the
        // scroll-back on every reopen too. (`bars: []` + `has_more: false` IS an answer: the
        // series starts at the cursor.)
        guard !page.bars.isEmpty || !page.hasMore else {
            Self.log.warning("chart history: not caching an empty has_more=true page for \(series, privacy: .public) before \(before, privacy: .public)")
            return
        }
        let now = Date()
        // A new close cycle re-settles the series (a split re-adjusts every older bar). A page
        // cached under the previous `settled_through` must not answer the cursor next to this
        // one's bars: the loader restarts its older bars on every such change, so mixed pages
        // would restart it on alternate pages until the old ones expired.
        if let settled = page.settledThrough {
            let countBefore = chartHistoryPages.count
            chartHistoryPages = chartHistoryPages.filter { _, entry in
                entry.series != series || entry.page.settledThrough == settled
            }
            let dropped = countBefore - chartHistoryPages.count
            if dropped > 0 {
                Self.log.debug("chart history: dropped \(dropped) page(s) of \(series, privacy: .public) not settled through \(settled, privacy: .public)")
            }
        }
        // Bounded: expired pages go first, then the oldest.
        if chartHistoryPages.count >= Self.maxChartHistoryPages {
            chartHistoryPages = chartHistoryPages.filter { _, entry in
                now.timeIntervalSince(entry.fetchedAt) < CacheTTL.chartHistory
            }
        }
        if chartHistoryPages.count >= Self.maxChartHistoryPages {
            let excess = chartHistoryPages.count - Self.maxChartHistoryPages + 1
            let oldest = chartHistoryPages.sorted { $0.value.fetchedAt < $1.value.fetchedAt }.prefix(excess)
            for (oldKey, _) in oldest { chartHistoryPages.removeValue(forKey: oldKey) }
        }
        chartHistoryPages[key] = ChartHistoryPageEntry(page: page, fetchedAt: now, series: series)
    }

    // MARK: - Analyst Analysis

    func getAnalystAnalysis(ticker: String) async throws -> AnalystAnalysisDTO {
        try await fetchAnalystAnalysis(ticker: ticker).value
    }

    func fetchAnalystAnalysis(ticker: String) async throws -> RepositoryFetch<AnalystAnalysisDTO> {
        let cacheKey = "analyst_\(ticker)"

        if let cached: AnalystAnalysisDTO = getCached(cacheKey, maxAge: CacheTTL.analysis) {
            return RepositoryFetch(value: cached, body: nil, capturedAt: Date())
        }

        let epoch = cacheFence
        let (response, body) = try await apiClient.requestReturningBody(
            endpoint: .getAnalystAnalysis(ticker: ticker),
            responseType: AnalystAnalysisDTO.self
        )

        setCache(cacheKey, value: response, ifEpoch: epoch)
        print("✅ StockRepository: Got analyst analysis for \(ticker) — \(response.totalAnalysts) analysts")
        return RepositoryFetch(value: response, body: body, capturedAt: Date())
    }

    // MARK: - Sentiment Analysis

    func getSentimentAnalysis(ticker: String) async throws -> SentimentAnalysisDTO {
        let cacheKey = "sentiment_\(ticker)"

        if let cached: SentimentAnalysisDTO = getCached(cacheKey, maxAge: CacheTTL.analysis) {
            return cached
        }

        let epoch = cacheFence
        let response = try await apiClient.request(
            endpoint: .getSentimentAnalysis(ticker: ticker),
            responseType: SentimentAnalysisDTO.self
        )

        setCache(cacheKey, value: response, ifEpoch: epoch)
        print("✅ StockRepository: Got sentiment for \(ticker) — mood: \(response.moodScore)")
        return response
    }

    // MARK: - Technical Analysis

    func getTechnicalAnalysis(ticker: String) async throws -> TechnicalAnalysisDTO {
        try await fetchTechnicalAnalysis(ticker: ticker).value
    }

    func fetchTechnicalAnalysis(ticker: String) async throws -> RepositoryFetch<TechnicalAnalysisDTO> {
        let cacheKey = "technical_\(ticker)"

        if let cached: TechnicalAnalysisDTO = getCached(cacheKey, maxAge: CacheTTL.analysis) {
            return RepositoryFetch(value: cached, body: nil, capturedAt: Date())
        }

        let epoch = cacheFence
        let (response, body) = try await apiClient.requestReturningBody(
            endpoint: .getTechnicalAnalysis(ticker: ticker),
            responseType: TechnicalAnalysisDTO.self
        )

        setCache(cacheKey, value: response, ifEpoch: epoch)
        print("✅ StockRepository: Got technical analysis for \(ticker) — gauge: \(response.gaugeValue)")
        return RepositoryFetch(value: response, body: body, capturedAt: Date())
    }

    // MARK: - Technical Analysis Detail

    /// The gauge and its "Details" levels are kept apart, each for its own 30 minutes. Whoever asks
    /// for them again drops both, or the sheet lists nine sells under a gauge that says eleven.
    func dropTechnicalAnalysis(ticker: String) {
        cache["technical_\(ticker)"] = nil
        cache["tech_detail_\(ticker)"] = nil
    }

    func getTechnicalAnalysisDetail(ticker: String) async throws -> TechnicalAnalysisDetailDTO {
        let cacheKey = "tech_detail_\(ticker)"

        if let cached: TechnicalAnalysisDetailDTO = getCached(cacheKey, maxAge: CacheTTL.analysis) {
            return cached
        }

        let epoch = cacheFence
        let response = try await apiClient.request(
            endpoint: .getTechnicalAnalysisDetail(ticker: ticker),
            responseType: TechnicalAnalysisDetailDTO.self
        )

        setCache(cacheKey, value: response, ifEpoch: epoch)
        print("✅ StockRepository: Got technical analysis detail for \(ticker)")
        return response
    }

    func getChartEvents(ticker: String) async throws -> ChartEventDates {
        let cacheKey = "chart_events_\(ticker)"

        if let cached: ChartEventDates = getCached(cacheKey, maxAge: CacheTTL.events) {
            return cached
        }

        let epoch = cacheFence
        let response = try await apiClient.request(
            endpoint: .getChartEvents(ticker: ticker),
            responseType: ChartEventDates.self
        )

        setCache(cacheKey, value: response, ifEpoch: epoch)
        print("✅ StockRepository: Got chart events for \(ticker)")
        return response
    }

    // MARK: - Earnings

    func getEarnings(ticker: String) async throws -> EarningsDTO {
        try await fetchEarnings(ticker: ticker).value
    }

    func fetchEarnings(ticker: String) async throws -> RepositoryFetch<EarningsDTO> {
        let cacheKey = "earnings_\(ticker)"

        if let cached: EarningsDTO = getCached(cacheKey, maxAge: CacheTTL.financials) {
            // The entry describes the world BEFORE its own "next" report. Once that day has
            // arrived (UTC, the backend's `today_str`) the just-released quarter would sit
            // there as pending under a past "Next Earnings" date — the backend's tier already
            // invalidates on the same condition, so ask it.
            if cached.nextEarningsDayHasArrived() {
                cache.removeValue(forKey: cacheKey)
                print("🗑️ StockRepository: earnings for \(ticker) passed its next earnings date — refetching")
            } else {
                return RepositoryFetch(value: cached, body: nil, capturedAt: Date())
            }
        }

        let epoch = cacheFence
        let (response, body) = try await apiClient.requestReturningBody(
            endpoint: .getEarnings(ticker: ticker),
            responseType: EarningsDTO.self
        )

        cacheFinancialsIfComplete(cacheKey, response: response, section: "earnings", ticker: ticker, epoch: epoch)
        print("✅ StockRepository: Got earnings for \(ticker) — \(response.epsQuarters.count) EPS quarters")
        return RepositoryFetch(value: response, body: body, capturedAt: Date())
    }

    func getGrowth(ticker: String) async throws -> GrowthResponseDTO {
        try await fetchGrowth(ticker: ticker).value
    }

    func fetchGrowth(ticker: String) async throws -> RepositoryFetch<GrowthResponseDTO> {
        let cacheKey = "growth_\(ticker)"

        if let cached: GrowthResponseDTO = getCached(cacheKey, maxAge: CacheTTL.financials) {
            return RepositoryFetch(value: cached, body: nil, capturedAt: Date())
        }

        let epoch = cacheFence
        let (response, body) = try await apiClient.requestReturningBody(
            endpoint: .getGrowth(ticker: ticker),
            responseType: GrowthResponseDTO.self
        )

        cacheFinancialsIfComplete(cacheKey, response: response, section: "growth", ticker: ticker, epoch: epoch)
        print("✅ StockRepository: Got growth for \(ticker)")
        return RepositoryFetch(value: response, body: body, capturedAt: Date())
    }

    // MARK: - Profit Power

    func getProfitPower(ticker: String) async throws -> ProfitPowerResponseDTO {
        try await fetchProfitPower(ticker: ticker).value
    }

    func fetchProfitPower(ticker: String) async throws -> RepositoryFetch<ProfitPowerResponseDTO> {
        let cacheKey = "profit_power_\(ticker)"

        if let cached: ProfitPowerResponseDTO = getCached(cacheKey, maxAge: CacheTTL.financials) {
            return RepositoryFetch(value: cached, body: nil, capturedAt: Date())
        }

        let epoch = cacheFence
        let (response, body) = try await apiClient.requestReturningBody(
            endpoint: .getProfitPower(ticker: ticker),
            responseType: ProfitPowerResponseDTO.self
        )

        cacheFinancialsIfComplete(cacheKey, response: response, section: "profit power", ticker: ticker, epoch: epoch)
        print("✅ StockRepository: Got profit power for \(ticker)")
        return RepositoryFetch(value: response, body: body, capturedAt: Date())
    }

    // MARK: - Health Check

    func getHealthCheck(ticker: String) async throws -> HealthCheckResponseDTO {
        try await fetchHealthCheck(ticker: ticker).value
    }

    func fetchHealthCheck(ticker: String) async throws -> RepositoryFetch<HealthCheckResponseDTO> {
        let cacheKey = "health_check_\(ticker)"

        if let cached: HealthCheckResponseDTO = getCached(cacheKey, maxAge: CacheTTL.financials) {
            return RepositoryFetch(value: cached, body: nil, capturedAt: Date())
        }

        let epoch = cacheFence
        let (response, body) = try await apiClient.requestReturningBody(
            endpoint: .getHealthCheck(ticker: ticker),
            responseType: HealthCheckResponseDTO.self
        )

        cacheFinancialsIfComplete(cacheKey, response: response, section: "health check", ticker: ticker, epoch: epoch)
        print("✅ StockRepository: Got health check for \(ticker)")
        return RepositoryFetch(value: response, body: body, capturedAt: Date())
    }

    // MARK: - Signal of Confidence

    func getSignalOfConfidence(ticker: String) async throws -> SignalOfConfidenceResponseDTO {
        try await fetchSignalOfConfidence(ticker: ticker).value
    }

    func fetchSignalOfConfidence(ticker: String) async throws -> RepositoryFetch<SignalOfConfidenceResponseDTO> {
        let cacheKey = "signal_of_confidence_\(ticker)"

        if let cached: SignalOfConfidenceResponseDTO = getCached(cacheKey, maxAge: CacheTTL.financials) {
            return RepositoryFetch(value: cached, body: nil, capturedAt: Date())
        }

        let epoch = cacheFence
        let (response, body) = try await apiClient.requestReturningBody(
            endpoint: .getSignalOfConfidence(ticker: ticker),
            responseType: SignalOfConfidenceResponseDTO.self
        )

        cacheFinancialsIfComplete(cacheKey, response: response, section: "signal of confidence", ticker: ticker, epoch: epoch)
        print("✅ StockRepository: Got signal of confidence for \(ticker)")
        return RepositoryFetch(value: response, body: body, capturedAt: Date())
    }

    // MARK: - Holders

    /// Protocol-conforming entry point (exact signature required by
    /// `StockRepositoryProtocol` — a defaulted extra parameter does NOT satisfy
    /// a protocol requirement in Swift).
    func getHolders(ticker: String) async throws -> HoldersResponseDTO {
        try await getHolders(ticker: ticker, forceRefresh: false)
    }

    /// - Parameter forceRefresh: skip the 24h in-memory entry. Without this an
    ///   explicit user gesture (pull-to-refresh, "Try Again") was a no-op for the
    ///   whole app process: `CacheTTL.fundamental` is 86400s and the repository
    ///   is a process-lifetime singleton, so a DTO cached at 08:00 was still
    ///   being returned at 16:00 even after the backend had rebuilt it with
    ///   overnight Form 4s and congressional disclosures.
    func getHolders(ticker: String, forceRefresh: Bool) async throws -> HoldersResponseDTO {
        try await fetchHolders(ticker: ticker, forceRefresh: forceRefresh).value
    }

    func fetchHolders(ticker: String, forceRefresh: Bool) async throws -> RepositoryFetch<HoldersResponseDTO> {
        let cacheKey = "holders_\(ticker)"

        if !forceRefresh,
           let cached: HoldersResponseDTO = getCached(cacheKey, maxAge: CacheTTL.fundamental) {
            return RepositoryFetch(value: cached, body: nil, capturedAt: Date())
        }

        let epoch = cacheFence
        let (response, body) = try await apiClient.requestReturningBody(
            endpoint: .getHoldersData(ticker: ticker),
            responseType: HoldersResponseDTO.self
        )

        // A build the server marked degraded (an ownership leg failed) is shown, never kept:
        // cached here for 24 h it would pin the gap the server is already rebuilding. A body
        // the server built over a day ago (a stale-while-revalidate serve) is kept for ~60 s,
        // so the next visit picks up the rebuild.
        if response.isDegraded {
            let reasons = (response.degraded ?? []).joined(separator: ",")
            Self.log.warning("holders: not caching \(ticker, privacy: .public) — degraded [\(reasons, privacy: .public)]")
        } else {
            setCache(cacheKey, value: response, ifEpoch: epoch,
                     maxAge: ServerBuildTime.cacheCap(asOf: response.asOf))
        }
        print("✅ StockRepository: Got holders for \(ticker)")
        return RepositoryFetch(value: response, body: body, capturedAt: Date())
    }

    // MARK: - Revenue Breakdown

    func getRevenueBreakdown(ticker: String) async throws -> RevenueBreakdownDTO {
        try await fetchRevenueBreakdown(ticker: ticker).value
    }

    func fetchRevenueBreakdown(ticker: String) async throws -> RepositoryFetch<RevenueBreakdownDTO> {
        let cacheKey = "revenue_breakdown_\(ticker)"

        if let cached: RevenueBreakdownDTO = getCached(cacheKey, maxAge: CacheTTL.financials) {
            return RepositoryFetch(value: cached, body: nil, capturedAt: Date())
        }

        let epoch = cacheFence
        let (response, body) = try await apiClient.requestReturningBody(
            endpoint: .getRevenueBreakdown(ticker: ticker),
            responseType: RevenueBreakdownDTO.self
        )

        cacheFinancialsIfComplete(cacheKey, response: response, section: "revenue breakdown", ticker: ticker, epoch: epoch)
        print("✅ StockRepository: Got revenue breakdown for \(ticker)")
        return RepositoryFetch(value: response, body: body, capturedAt: Date())
    }

    // MARK: - Cache Helpers

    /// The ONLY way a Financials payload enters the cache.
    ///
    /// A build the server marked `degraded` (an upstream leg failed) is one it deliberately
    /// refused to persist — it keeps it for a short in-memory TTL and rebuilds — so caching
    /// it here for 30 minutes would pin the hole the backend already healed. An EMPTY payload
    /// (no quarters / points / metrics) is the same failure arriving without a flag, e.g.
    /// from a backend older than the `degraded` field. Neither is cached; the next open asks
    /// again, and the backend's own tiers absorb the cost.
    private func cacheFinancialsIfComplete<T: FinancialsCacheable>(
        _ key: String, response: T, section: String, ticker: String, epoch: CacheFence
    ) {
        guard response.isCacheable else {
            print("⚠️ StockRepository: NOT caching \(section) for \(ticker) — degraded=\(response.degraded ?? []) empty=\(response.isEmptyPayload)")
            return
        }
        // A body the server built more than a day ago (`as_of`) is a stale-while-revalidate
        // serve: the rebuild is running now, so keep it ~60 s, not 30 minutes.
        setCache(key, value: response, ifEpoch: epoch, maxAge: ServerBuildTime.cacheCap(asOf: response.asOf))
    }

    private struct CacheEntry {
        let data: Any
        let timestamp: Date
        /// A per-entry cap below the caller's TTL (`ServerBuildTime.cacheCap`); nil = none.
        var maxAge: TimeInterval? = nil
    }

    private struct ChartHistoryPageEntry {
        let page: ChartHistoryResponse
        let fetchedAt: Date
        /// `<asset>_<SYMBOL>_<interval>_<ext>`: the series the page belongs to, so a new
        /// `settled_through` can drop that series' older-cycle pages and nothing else.
        let series: String
    }

    private func getCached<T>(_ key: String, maxAge: TimeInterval) -> T? {
        guard let entry = cache[key],
              Date().timeIntervalSince(entry.timestamp) < min(maxAge, entry.maxAge ?? maxAge),
              let value = entry.data as? T else {
            return nil
        }
        return value
    }

    /// `getCached`, plus when the entry was stored: a cache hit is as old as its answer, not
    /// as old as the call that read it.
    private func getCachedWithTime<T>(_ key: String, maxAge: TimeInterval) -> (value: T, storedAt: Date)? {
        guard let value: T = getCached(key, maxAge: maxAge), let entry = cache[key] else { return nil }
        return (value, entry.timestamp)
    }

    private func isCacheStale(_ key: String, maxAge: TimeInterval) -> Bool {
        guard let entry = cache[key] else { return true }
        return Date().timeIntervalSince(entry.timestamp) > maxAge
    }

    private func setCache(_ key: String, value: Any, maxAge: TimeInterval? = nil) {
        // LRU eviction: remove oldest entries when at capacity
        if cache.count >= maxCacheEntries {
            let sortedByAge = cache.sorted { $0.value.timestamp < $1.value.timestamp }
            for entry in sortedByAge.prefix(20) {
                cache.removeValue(forKey: entry.key)
            }
        }
        cache[key] = CacheEntry(data: value, timestamp: Date(), maxAge: maxAge)
    }

    /// Caches `value` only while the cache epoch is still `epoch` — the value the caller
    /// captured before its request. A session end or an invalidation in between drops it.
    /// `maxAge` caps this entry below the reader's TTL (a stale-served body, ~60 s).
    private func setCache(_ key: String, value: Any, ifEpoch epoch: CacheFence, maxAge: TimeInterval? = nil) {
        guard epoch.epoch == cacheEpoch else {
            Self.log.info("not caching \(key, privacy: .public) — the cache was cleared or invalidated while it was in flight")
            return
        }
        // Only THIS key's symbol: a component stamped after the request started.
        if epoch.invalidations != invalidationCount,
           key.split(separator: "_").contains(where: { (symbolInvalidatedAt[String($0)] ?? 0) > epoch.invalidations }) {
            Self.log.info("not caching \(key, privacy: .public) — its symbol was invalidated while it was in flight")
            return
        }
        setCache(key, value: value, maxAge: maxAge)
    }

    func clearCache() {
        cacheEpoch &+= 1
        symbolInvalidatedAt.removeAll()
        cache.removeAll()
        chartHistoryPages.removeAll()
    }

    /// Session-end reset, called from `AppState.discardDataForEndedSession()` (auth.md §7).
    /// Named separately from `clearCache()` so the funnel's guard can pin the call site: the
    /// holders payload is tier-shaped (`congress_locked`), so an entry cached under one
    /// account must not outlive that account's session.
    func clearForEndedSession() {
        clearCache()
    }

    /// Drop every cached entry belonging to `symbol`, so the next fetch really goes to
    /// the network.
    ///
    /// Pull-to-refresh was doing no network work at all for most of a detail screen.
    /// This repository is a process-lifetime `@MainActor` singleton and
    /// `CacheTTL.fundamental` is 86_400s, so chart-events and the ETF profile/holdings-risk/
    /// dividends (and, until they moved to `CacheTTL.financials`, the six Financials cards)
    /// could not be refreshed for the life of the app; `CacheTTL.analysis` (1_800s) froze
    /// analyst/sentiment/technical for half an hour, as `CacheTTL.financials` now holds the
    /// Financials cards. Only `getHolders` had an escape hatch. The gesture
    /// bypasses the CLIENT cache only — the backend's own tiers still absorb the
    /// upstream cost, so this is not an FMP amplifier.
    ///
    /// Matching is on whole, case-SENSITIVE key components: keys are built as
    /// `"growth_AAPL"` / `"overview_AAPL_1D_5min_false"`, where the literal parts are
    /// lower-case and the symbol is upper-case. Comparing upper-cased symbols against
    /// raw components therefore cannot collide a ticker with a literal (a stock really
    /// called CORE will not evict every `overview_core_*` entry).
    ///
    /// Older-history pages are KEPT: they live in `chartHistoryPages`, which this never
    /// touches. They hold settled bars a refresh cannot change, so dropping them would only
    /// make the chart refetch every page the user already panned through. A split is caught
    /// by the `settled_through` purge in `storeChartHistoryPage` and the loader's seam check,
    /// not by this gesture.
    ///
    /// - Parameter aliases: other spellings the same asset is cached under — e.g. crypto
    ///   is stored bare ("BTC") by some calls and as the FMP pair ("BTCUSD") by others.
    /// - Parameter fenceEverySymbol: a PLAN change: every answer still in flight, for any
    ///   ticker, was requested under the old plan (holders and the overview are tier-shaped),
    ///   so none of them may be cached. A pull-to-refresh leaves it false and fences only
    ///   this symbol.
    func invalidate(symbol: String, aliases: [String] = [], fenceEverySymbol: Bool = false) {
        var wanted = Set(aliases.map { $0.uppercased() })
        wanted.insert(symbol.uppercased())
        guard !wanted.isEmpty else { return }
        // An answer for this symbol still in flight (fetched before the refresh) must not
        // re-cache what this call drops; other symbols' answers are left alone.
        invalidationCount &+= 1
        for name in wanted { symbolInvalidatedAt[name] = invalidationCount }
        if fenceEverySymbol { cacheEpoch &+= 1 }
        let before = cache.count
        cache = cache.filter { key, _ in
            !key.split(separator: "_").contains { wanted.contains(String($0)) }
        }
        print("🗑️ StockRepository: invalidated \(before - cache.count) cached entries for \(symbol)")
    }

    /// A PLAN change (`AppState.applyProfile`, whether or not a ticker screen is open): drop
    /// every plan-shaped entry for EVERY ticker, and fence every answer still in flight.
    ///
    /// Holders (`holders_<T>`, 24 h: `congress_locked`) and the full overview
    /// (`overview_<T>_…`, 120 s: the Caydex estimate's lock) are shaped by the caller's plan,
    /// and their keys carry no plan. `invalidate(symbol:fenceEverySymbol: true)` dropped the
    /// OPEN ticker's entries only, so a user who upgraded kept the Congress paywall on every
    /// ticker viewed before the purchase for up to a day, and a lapse kept Pro-shaped Congress
    /// rows on a Free account. The fast core (`overview_core_<T>_…`) is price, chart and name,
    /// the same under every plan, and stays. Matching is on the key's literal first components
    /// (lower-case), never a symbol (upper-case), so a ticker called HOLDERS cannot collide.
    func dropPlanShapedEntries() {
        cacheEpoch &+= 1
        let before = cache.count
        cache = cache.filter { key, _ in !Self.isPlanShapedKey(key) }
        Self.log.info("plan change: dropped \(before - self.cache.count) plan-shaped cached entries (holders, overview)")
    }

    /// `holders_<T>`, or a full overview `overview_<T>_…` — never the core `overview_core_<T>_…`.
    nonisolated static func isPlanShapedKey(_ key: String) -> Bool {
        let parts: [Substring] = key.split(separator: "_")
        guard let first = parts.first else { return false }
        if first == "holders" { return true }
        guard first == "overview" else { return false }
        return parts.count < 2 || parts[1] != "core"
    }
}

// MARK: - Stock Models (DTO)

struct StockSearchResult: Codable, Identifiable {
    /// Symbol AND asset type — the same composite `SearchSelection.id` uses.
    ///
    /// `/stocks/search` deliberately returns TWO rows for one symbol when a coin in the
    /// crypto map is also a real US listing: "BTC" is Bitcoin AND the Grayscale Bitcoin
    /// Mini Trust ETF, "ETH" its Ethereum twin, "SOL" an NYSE equity. With the bare ticker
    /// as the identity those two rows were one `ForEach` child — SwiftUI's documented
    /// "undefined results": the ETF row drew as an empty slot and tapping the row labelled
    /// "BTC · Bitcoin · CRYPTO" opened the ETF screen (reproduced 2026-09-17 in
    /// `TickerLiveSearchSheet`; `AddAssetSheet` iterates the same array). The Home
    /// `SearchView` was never affected because it re-wraps rows with a UUID.
    ///
    /// Byte-equal to `SearchSelection.id` on purpose: the selection a row builds is
    /// `SearchSelection(symbol: ticker, type: type ?? "stock")`, so the two identities
    /// agree. Pinned by `tests/test_ios_search_result_identity.py`.
    var id: String { "\(ticker)_\(type ?? "stock")" }
    let ticker: String
    let companyName: String
    let exchange: String?
    let sector: String?
    let logoUrl: String?
    let type: String?  // "stock" or "crypto"

    // Backend GET /api/v1/stocks/search returns: symbol, name, exchange_short_name, exchange_full_name, currency, type
    // sector and logo_url are not in search results (Optional — decode as nil)
    enum CodingKeys: String, CodingKey {
        case ticker = "symbol"
        case companyName = "name"
        case exchange = "exchange_short_name"
        case sector
        case logoUrl = "logo_url"
        case type
    }
}

struct StockDetail: nonisolated Codable, Identifiable {
    var id: String { ticker }
    let ticker: String
    let companyName: String
    let exchange: String?
    let sector: String?
    let industry: String?
    let description: String?
    let website: String?
    let logoUrl: String?
    let marketCap: Double?
    let price: Double?
    let change: Double?
    let changePercent: Double?
    let volume: Double?
    let avgVolume: Double?
    let high52Week: Double?
    let low52Week: Double?
    // Additional fields from FMP profile
    let beta: Double?
    let lastDiv: Double?
    let ceo: String?
    /// Decoded leniently: FMP `/stable` sends this as a STRING ("166000"), and a
    /// plain `Int?` THROWS on that mismatch, failing the whole `StockDetail` decode.
    private let fullTimeEmployeesRaw: LenientInt?
    var fullTimeEmployees: Int? { fullTimeEmployeesRaw?.value }
    let country: String?
    let city: String?
    let state: String?
    let ipoDate: String?
    let dcf: Double?
    // Enriched fields from key-metrics / analyst estimates
    var peForward: Double? = nil
    var shortPercentFloat: Double? = nil
    var floatShares: Double? = nil
    var percentInsiders: Double? = nil
    var percentInstitutional: Double? = nil
    /// The delisting label's four keys (`DelistedListing`), on `GET /stocks/{t}` too, so the
    /// detail screen's fallback path (the overview failed) still says "Delisted". All null
    /// unless the backend confirmed a delisting. `var` with a default, never `let`: a `let`
    /// with an inline default is skipped by synthesized Decodable (see `StockNewsArticle`).
    var listingStatus: String? = nil
    var delistedDate: String? = nil
    var delistedExchange: String? = nil
    var lastTradeDate: String? = nil

    /// Explicit init so call sites keep passing a plain `Int?`. The lenient wrapper on
    /// `fullTimeEmployeesRaw` is a decode-boundary concern, not part of this type's API,
    /// and a `private` stored property would otherwise leave the synthesized memberwise
    /// init unreachable from anything but this type.
    init(
        ticker: String, companyName: String, exchange: String? = nil, sector: String? = nil,
        industry: String? = nil, description: String? = nil, website: String? = nil,
        logoUrl: String? = nil, marketCap: Double? = nil, price: Double? = nil,
        change: Double? = nil, changePercent: Double? = nil, volume: Double? = nil,
        avgVolume: Double? = nil, high52Week: Double? = nil, low52Week: Double? = nil,
        beta: Double? = nil, lastDiv: Double? = nil, ceo: String? = nil,
        fullTimeEmployees: Int? = nil, country: String? = nil, city: String? = nil,
        state: String? = nil, ipoDate: String? = nil, dcf: Double? = nil,
        peForward: Double? = nil, shortPercentFloat: Double? = nil,
        floatShares: Double? = nil, percentInsiders: Double? = nil,
        percentInstitutional: Double? = nil
    ) {
        self.ticker = ticker
        self.companyName = companyName
        self.exchange = exchange
        self.sector = sector
        self.industry = industry
        self.description = description
        self.website = website
        self.logoUrl = logoUrl
        self.marketCap = marketCap
        self.price = price
        self.change = change
        self.changePercent = changePercent
        self.volume = volume
        self.avgVolume = avgVolume
        self.high52Week = high52Week
        self.low52Week = low52Week
        self.beta = beta
        self.lastDiv = lastDiv
        self.ceo = ceo
        self.fullTimeEmployeesRaw = fullTimeEmployees.map(LenientInt.init)
        self.country = country
        self.city = city
        self.state = state
        self.ipoDate = ipoDate
        self.dcf = dcf
        self.peForward = peForward
        self.shortPercentFloat = shortPercentFloat
        self.floatShares = floatShares
        self.percentInsiders = percentInsiders
        self.percentInstitutional = percentInstitutional
    }

    enum CodingKeys: String, CodingKey {
        case ticker = "symbol"
        case companyName = "company_name"
        case exchange, sector, industry, description, website
        case logoUrl = "image"
        case marketCap = "market_cap"
        case price
        case change = "changes"
        case changePercent = "change_percent"
        case volume
        case avgVolume = "vol_avg"
        case high52Week = "year_high"
        case low52Week = "year_low"
        case beta
        case lastDiv = "last_div"
        case ceo
        case fullTimeEmployeesRaw = "full_time_employees"
        case country, city, state
        case ipoDate = "ipo_date"
        case dcf
        case peForward = "pe_forward"
        case shortPercentFloat = "short_percent_float"
        case floatShares = "float_shares"
        case percentInsiders = "percent_insiders"
        case percentInstitutional = "percent_institutional"
        case listingStatus = "listing_status"
        case delistedDate = "delisted_date"
        case delistedExchange = "delisted_exchange"
        case lastTradeDate = "last_trade_date"
    }

    /// Non-nil only for a confirmed delisting — the one wire rule, `DelistedListing.from`.
    var delisting: DelistedListing? {
        DelistedListing.from(status: listingStatus, delistedDate: delistedDate,
                             exchange: delistedExchange, lastTradeDate: lastTradeDate)
    }

    var isPositive: Bool {
        (changePercent ?? 0) >= 0
    }

    var formattedPrice: String {
        guard let price = price else { return "--" }
        return String(format: "$%.2f", price)
    }

    var formattedChange: String {
        guard let change = change else { return "--" }
        let sign = change >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.2f", change))"
    }

    var formattedChangePercent: String {
        guard let percent = changePercent else { return "--" }
        let sign = percent >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.2f", percent))%"
    }

    var formattedMarketCap: String {
        guard let cap = marketCap else { return "--" }
        if cap >= 1_000_000_000_000 {
            return String(format: "$%.2fT", cap / 1_000_000_000_000)
        } else if cap >= 1_000_000_000 {
            return String(format: "$%.2fB", cap / 1_000_000_000)
        } else if cap >= 1_000_000 {
            return String(format: "$%.2fM", cap / 1_000_000)
        }
        return String(format: "$%.0f", cap)
    }
}

struct StockQuote: nonisolated Codable {
    let ticker: String
    let price: Double?
    let change: Double?
    let changePercent: Double?
    let open: Double?
    let high: Double?
    let low: Double?
    let previousClose: Double?
    let volume: Double?
    let timestamp: Int?
    // Additional fields from FMP quote
    let eps: Double?
    let pe: Double?
    let sharesOutstanding: Double?
    let avgVolume: Double?
    let marketCap: Double?
    let yearHigh: Double?
    let yearLow: Double?
    /// The delisting label's four keys (`DelistedListing`), on `GET /stocks/{t}/quote` too:
    /// the detail screen's 15 s poll reads them, so a screen that opened before the backend
    /// confirmed the delisting picks it up and stops polling. `var` with a default (a `let`
    /// with one is never decoded); trailing, so the memberwise init still compiles.
    var listingStatus: String? = nil
    var delistedDate: String? = nil
    var delistedExchange: String? = nil
    var lastTradeDate: String? = nil

    // Backend (FMP quote) returns: symbol, changes_percentage, day_high, day_low, timestamp (unix int),
    // eps, pe, shares_outstanding, avg_volume, market_cap, year_high, year_low
    enum CodingKeys: String, CodingKey {
        case ticker = "symbol"
        case price, change
        // `change_percentage` is what FMP `/stable` yields after normalization. The backend
        // ALSO emits the legacy `changes_percentage` alias, so both spellings work — but key
        // on the current one so this does not silently break if the alias is ever tidied up.
        case changePercent = "change_percentage"
        case open
        case high = "day_high"
        case low = "day_low"
        case previousClose = "previous_close"
        case volume, timestamp
        case eps, pe
        case sharesOutstanding = "shares_outstanding"
        case avgVolume = "avg_volume"
        case marketCap = "market_cap"
        case yearHigh = "year_high"
        case yearLow = "year_low"
        case listingStatus = "listing_status"
        case delistedDate = "delisted_date"
        case delistedExchange = "delisted_exchange"
        case lastTradeDate = "last_trade_date"
    }

    /// Non-nil only for a confirmed delisting — the one wire rule, `DelistedListing.from`.
    var delisting: DelistedListing? {
        DelistedListing.from(status: listingStatus, delistedDate: delistedDate,
                             exchange: delistedExchange, lastTradeDate: lastTradeDate)
    }
}

struct StockNewsArticle: nonisolated Codable, Identifiable {
    let id: String
    let title: String
    let summary: String?
    let summaryBullets: [String]?
    let source: String?
    /// Publisher logo (`source_logo_url`). The Updates DTO decoded this but the
    /// detail DTO dropped the key, so the same shared row showed a logo on
    /// Updates and none on the detail News tab. MUST be `var`, not `let`: a `let`
    /// with an inline default (`let x: String? = nil`) is SKIPPED by Swift's
    /// synthesized Decodable — the key is never read and the property stays nil
    /// forever, silently defeating this parity fix. A `var` with a default IS
    /// decoded (decodeIfPresent), and the default keeps the manual construction
    /// site below compiling.
    var sourceLogoUrl: String? = nil
    let publishedAt: String?
    let url: String?
    let imageUrl: String?
    let sentiment: String?
    let sentimentConfidence: Int?
    let relatedTickers: [String]?
    let aiProcessed: Bool?
    /// `related_ticker_types`: the asset class of each NON-stock related symbol the server
    /// could classify (`{"SPY": "etf", "GCUSD": "commodity"}`), so a chip opens the ETF /
    /// coin / commodity / index screen instead of the equity one. Absent from an older
    /// backend, and read LOSSILY (`NewsTickerTypeMap`): a malformed map is an empty one, never
    /// a feed that fails to decode. `var` with a default, for the reason `sourceLogoUrl` gives.
    var relatedTickerTypes: NewsTickerTypeMap? = nil

    // Backend returns: headline, source_name, source_logo_url, thumbnail_url,
    // article_url, published_at, summary_bullets, sentiment_confidence,
    // ai_processed (from ticker_news_cache)
    enum CodingKeys: String, CodingKey {
        case id
        case title = "headline"
        case summary
        case summaryBullets = "summary_bullets"
        case source = "source_name"
        case sourceLogoUrl = "source_logo_url"
        case publishedAt = "published_at"
        case url = "article_url"
        case imageUrl = "thumbnail_url"
        case sentiment
        case sentimentConfidence = "sentiment_confidence"
        case relatedTickers = "related_tickers"
        case aiProcessed = "ai_processed"
        case relatedTickerTypes = "related_ticker_types"
    }
}

extension StockNewsArticle {
    /// The server really enriched this row: it says so, or it carries AI bullets. The one test
    /// every enrichment merge applies, so a row the model could not summarise stays retryable.
    var isEnriched: Bool {
        (aiProcessed ?? false) || summaryBullets?.isEmpty == false
    }

    /// This row with the AI fields of `enriched` (bullets, sentiment, confidence), for the
    /// repository's cached first page. Only real AI bullets, never a raw-summary pseudo-bullet
    /// (the view models' merge, `NewsFeedPager.mergeEnrichment`, does the same).
    func applyingEnrichment(_ enriched: StockNewsArticle) -> StockNewsArticle {
        StockNewsArticle(
            id: id,
            title: title,
            summary: summary,
            summaryBullets: enriched.summaryBullets ?? [],
            source: source,
            sourceLogoUrl: sourceLogoUrl,
            publishedAt: publishedAt,
            url: url,
            imageUrl: imageUrl,
            sentiment: enriched.sentiment,
            sentimentConfidence: enriched.sentimentConfidence,
            relatedTickers: relatedTickers,
            aiProcessed: true,
            relatedTickerTypes: relatedTickerTypes
        )
    }
}

/// `related_ticker_types`, decoded key by key. A value that is not a string is skipped, and a
/// field that is not an object at all decodes as an empty map: one malformed entry must never
/// fail the whole news feed (a decode failure is the tab's failure card). The symbol keys and
/// class values are kept as sent; `NewsTickerChip.routableTypes(_:)` normalises and filters.
struct NewsTickerTypeMap: nonisolated Codable, Sendable {
    let types: [String: String]

    init(_ types: [String: String] = [:]) {
        self.types = types
    }

    nonisolated init(from decoder: Decoder) throws {
        guard let object = try? decoder.container(keyedBy: NewsTickerTypeKey.self) else {
            self.types = [:]
            return
        }
        var types: [String: String] = [:]
        for key in object.allKeys {
            if let value = try? object.decode(String.self, forKey: key) {
                types[key.stringValue] = value
            }
        }
        self.types = types
    }

    nonisolated func encode(to encoder: Encoder) throws {
        var object = encoder.container(keyedBy: NewsTickerTypeKey.self)
        for (symbol, value) in types {
            guard let key = NewsTickerTypeKey(stringValue: symbol) else { continue }
            try object.encode(value, forKey: key)
        }
    }
}

/// Dynamic coding key: `related_ticker_types` is keyed by ticker symbol.
private struct NewsTickerTypeKey: CodingKey {
    var stringValue: String
    var intValue: Int?
    init?(stringValue: String) { self.stringValue = stringValue }
    init?(intValue: Int) { self.stringValue = String(intValue); self.intValue = intValue }
}

// MARK: - Ticker News Feed Response (wrapper from /stocks/{ticker}/news)

struct TickerNewsFeedResponse: nonisolated Codable {
    let articles: [StockNewsArticle]
    let ticker: String
    let cached: Bool?
    let cacheAgeSeconds: Int?
    /// The `offset` this page starts at (the five detail news routes page since 2026-12-21).
    /// Optional: an older backend omits it. `var` with a default, as `StockNewsArticle` explains.
    var offset: Int? = nil
    /// `has_more`: another page MAY exist at `offset + articles.count`. Missing (an older
    /// backend) means no: the tab then reveals only what this page holds, as it always did.
    var hasMore: Bool? = nil

    enum CodingKeys: String, CodingKey {
        case articles, ticker, cached
        case cacheAgeSeconds = "cache_age_seconds"
        case offset
        case hasMore = "has_more"
    }

    /// This page with `articles` in place of its own (the repository's enrichment merge).
    func replacingArticles(_ articles: [StockNewsArticle]) -> TickerNewsFeedResponse {
        TickerNewsFeedResponse(
            articles: articles,
            ticker: ticker,
            cached: cached,
            cacheAgeSeconds: cacheAgeSeconds,
            offset: offset,
            hasMore: hasMore
        )
    }
}

// MARK: - Enrich Stock News Response (from POST /stocks/{ticker}/news/enrich)

struct EnrichStockNewsResponse: nonisolated Codable {
    let articles: [StockNewsArticle]
    let ticker: String
}

// MARK: - Stock Chart Response

struct StockChartResponse: nonisolated Codable {
    let symbol: String
    let prices: [StockPricePoint]
}

/// `nonisolated` + `Sendable` so `ChartSeries.build` can read bars off the main actor —
/// a prepended multi-decade history is merged and its indicators computed in the
/// background, never inside a frame.
nonisolated struct StockPricePoint: Codable, Equatable, Sendable {
    let date: String
    let close: Double
    let open: Double?
    let high: Double?
    let low: Double?
    let volume: Double?

    /// Whether this data point falls outside regular US market hours (09:30–16:00 ET).
    var isExtendedHours: Bool {
        // Only intraday data has time components (length > 10, e.g. "2025-03-10 08:30:00")
        guard date.count > 10 else { return false }
        let timeStr = String(date.suffix(from: date.index(date.startIndex, offsetBy: 11)))
        let parts = timeStr.split(separator: ":")
        guard parts.count >= 2,
              let hour = Int(parts[0]),
              let minute = Int(parts[1]) else { return false }
        let totalMinutes = hour * 60 + minute
        // Regular hours: 09:30 (570) to 15:59 (959)
        return totalMinutes < 570 || totalMinutes >= 960
    }
}

// MARK: - Analyst Analysis DTOs

struct AnalystAnalysisDTO: nonisolated Codable {
    let symbol: String
    /// False when NO analyst covers this ticker. Optional + defaulted so an older
    /// backend (which never sends it) keeps the previous behaviour.
    let hasCoverage: Bool?
    /// False when the DATA SOURCE is outside our FMP licence — a different statement from
    /// `hasCoverage`, and the card must react differently. `hasCoverage == false` means we
    /// asked and nobody covers this ticker; this means we cannot ask at all, and showing the
    /// no-coverage card for it tells the user nobody covers Apple. Optional + defaulted for
    /// the same older-backend reason.
    let sectionAvailable: Bool?
    let totalAnalysts: Int
    let updatedDate: String
    let consensus: String
    let targetPrice: Double
    let targetUpside: Double
    let distributions: [AnalystDistributionDTO]
    let priceTarget: AnalystPriceTargetDTO
    let momentumData: [AnalystMomentumDTO]
    let netPositive: Int
    let netNegative: Int
    let actionsSummary: AnalystActionsSummaryDTO
    let actions: [AnalystActionDTO]

    // ── Street estimates ────────────────────────────────────────────────────────────
    // A SEPARATE, entitled dataset (FMP package 8) behind its OWN flag. Every field is
    // Optional: an older backend never sends them, and the card must not fail to decode.
    // These deliberately do not affect `sectionAvailable` (that flag guards the zero-default
    // consensus / price target). Decoded and carried on `AnalystRatingsData` for Cay AI's
    // grounding lines; no card renders them since 2026-09-17.
    let estimatesAvailable: Bool?
    let estimatesHaveCoverage: Bool?
    let estimates: [AnalystEstimatePeriodDTO]?
    let estimatesNextPeriod: String?

    enum CodingKeys: String, CodingKey {
        case symbol
        case hasCoverage = "has_coverage"
        case sectionAvailable = "section_available"
        case totalAnalysts = "total_analysts"
        case updatedDate = "updated_date"
        case consensus
        case targetPrice = "target_price"
        case targetUpside = "target_upside"
        case distributions
        case priceTarget = "price_target"
        case momentumData = "momentum_data"
        case netPositive = "net_positive"
        case netNegative = "net_negative"
        case actionsSummary = "actions_summary"
        case actions
        case estimatesAvailable = "estimates_available"
        case estimatesHaveCoverage = "estimates_have_coverage"
        case estimates
        case estimatesNextPeriod = "estimates_next_period"
    }
}

/// Street low/avg/high for one forecast line item.
///
/// Every field Optional because the backend sends `null`, never `0.0`, for an unknown
/// number — a zero forecast printed beside a real analyst count is a fabricated
/// measurement. Decoding it as a non-Optional `Double` would undo that at the boundary.
struct AnalystEstimateRangeDTO: nonisolated Codable {
    let low: Double?
    let avg: Double?
    let high: Double?
}

struct AnalystEstimatePeriodDTO: nonisolated Codable {
    let fiscalPeriod: String
    let date: String
    let isForward: Bool
    let revenue: AnalystEstimateRangeDTO?
    let ebitda: AnalystEstimateRangeDTO?
    let ebit: AnalystEstimateRangeDTO?
    let netIncome: AnalystEstimateRangeDTO?
    let eps: AnalystEstimateRangeDTO?
    let numAnalystsRevenue: Int?
    let numAnalystsEps: Int?

    enum CodingKeys: String, CodingKey {
        case fiscalPeriod = "fiscal_period"
        case date
        case isForward = "is_forward"
        case revenue, ebitda, ebit, eps
        case netIncome = "net_income"
        case numAnalystsRevenue = "num_analysts_revenue"
        case numAnalystsEps = "num_analysts_eps"
    }
}

struct AnalystDistributionDTO: nonisolated Codable {
    let label: String
    let count: Int
}

struct AnalystPriceTargetDTO: nonisolated Codable {
    let lowPrice: Double
    let averagePrice: Double
    let highPrice: Double
    let currentPrice: Double

    enum CodingKeys: String, CodingKey {
        case lowPrice = "low_price"
        case averagePrice = "average_price"
        case highPrice = "high_price"
        case currentPrice = "current_price"
    }
}

struct AnalystMomentumDTO: nonisolated Codable {
    let month: String
    let positiveCount: Int
    let negativeCount: Int

    enum CodingKeys: String, CodingKey {
        case month
        case positiveCount = "positive_count"
        case negativeCount = "negative_count"
    }
}

struct AnalystActionsSummaryDTO: nonisolated Codable {
    let upgrades: Int
    let maintains: Int
    let downgrades: Int
}

struct AnalystActionDTO: nonisolated Codable {
    let firmName: String
    let actionType: String
    let date: String
    let previousRating: String?
    let newRating: String
    let previousPriceTarget: Double?
    let newPriceTarget: Double?

    enum CodingKeys: String, CodingKey {
        case firmName = "firm_name"
        case actionType = "action_type"
        case date
        case previousRating = "previous_rating"
        case newRating = "new_rating"
        case previousPriceTarget = "previous_price_target"
        case newPriceTarget = "new_price_target"
    }
}

// MARK: - Sentiment Analysis DTO

struct SentimentAnalysisDTO: nonisolated Codable {
    let symbol: String
    // 24h
    let moodScore: Int
    let last24hMood: String
    let socialMentions: Double
    let socialMentionsChange: Double
    let newsArticles: Int
    let newsArticlesChange: Double
    let newsBullish: Int
    let newsBearish: Int
    let newsNeutral: Int
    // 7d
    let moodScore7d: Int
    let last7dMood: String
    let socialMentions7d: Double
    let socialMentionsChange7d: Double
    let newsArticles7d: Int
    let newsArticlesChange7d: Double
    let newsBullish7d: Int
    let newsBearish7d: Int
    let newsNeutral7d: Int
    // Social data availability
    let socialDataAvailable: Bool
    // Per-window "was it looked up" companions (2026-09-11). Optional on the wire because
    // older backends did not send them; absent means "measured", the pre-flag meaning.
    let socialMentionsKnown: Bool?
    let socialMentions7dKnown: Bool?
    /// Was the news arm MEASURED? Absent on older backends → measured (`?? true`).
    let newsKnown: Bool?

    enum CodingKeys: String, CodingKey {
        case symbol
        case moodScore = "mood_score"
        case last24hMood = "last_24h_mood"
        case socialMentions = "social_mentions"
        case socialMentionsChange = "social_mentions_change"
        case newsArticles = "news_articles"
        case newsArticlesChange = "news_articles_change"
        case newsBullish = "news_bullish"
        case newsBearish = "news_bearish"
        case newsNeutral = "news_neutral"
        case moodScore7d = "mood_score_7d"
        case last7dMood = "last_7d_mood"
        case socialMentions7d = "social_mentions_7d"
        case socialMentionsChange7d = "social_mentions_change_7d"
        case newsArticles7d = "news_articles_7d"
        case newsArticlesChange7d = "news_articles_change_7d"
        case newsBullish7d = "news_bullish_7d"
        case newsBearish7d = "news_bearish_7d"
        case newsNeutral7d = "news_neutral_7d"
        case socialDataAvailable = "social_data_available"
        case socialMentionsKnown = "social_mentions_known"
        case socialMentions7dKnown = "social_mentions_7d_known"
        case newsKnown = "news_known"
    }

    func toDisplayModel() -> SentimentAnalysisData {
        SentimentAnalysisData(
            moodScore: moodScore,
            last24hMood: MarketMoodLevel.fromScore(moodScore),
            socialMentions: socialMentions,
            socialMentionsChange: socialMentionsChange,
            newsArticles: newsArticles,
            newsArticlesChange: newsArticlesChange,
            newsBullish: newsBullish,
            newsBearish: newsBearish,
            newsNeutral: newsNeutral,
            moodScore7d: moodScore7d,
            last7dMood: MarketMoodLevel.fromScore(moodScore7d),
            socialMentions7d: socialMentions7d,
            socialMentionsChange7d: socialMentionsChange7d,
            newsArticles7d: newsArticles7d,
            newsArticlesChange7d: newsArticlesChange7d,
            newsBullish7d: newsBullish7d,
            newsBearish7d: newsBearish7d,
            newsNeutral7d: newsNeutral7d,
            socialDataAvailable: socialDataAvailable,
            socialMentionsKnown: socialMentionsKnown ?? true,
            socialMentions7dKnown: socialMentions7dKnown ?? true,
            newsKnown: newsKnown ?? true
        )
    }
}

// MARK: - Technical Analysis DTO

struct TechnicalAnalysisDTO: nonisolated Codable {
    let symbol: String
    let dailySignal: TechnicalIndicatorResult
    let weeklySignal: TechnicalIndicatorResult
    let overallSignal: TechnicalSignal
    let gaugeValue: Double

    enum CodingKeys: String, CodingKey {
        case symbol
        case dailySignal = "daily_signal"
        case weeklySignal = "weekly_signal"
        case overallSignal = "overall_signal"
        case gaugeValue = "gauge_value"
    }

    func toDisplayModel() -> TechnicalAnalysisData {
        TechnicalAnalysisData(
            dailySignal: dailySignal,
            weeklySignal: weeklySignal,
            overallSignal: overallSignal,
            gaugeValue: gaugeValue
        )
    }
}

// MARK: - Crypto Fear & Greed DTO

struct FearGreedHistoryEntryDTO: nonisolated Codable {
    let value: Int
    let classification: String
    let timestamp: String
}

struct CryptoFearGreedDTO: nonisolated Codable {
    let value: Int
    let classification: String
    let value7d: Int
    let classification7d: String
    let value30d: Int
    let classification30d: String
    let history: [FearGreedHistoryEntryDTO]

    enum CodingKeys: String, CodingKey {
        case value, classification, history
        case value7d = "value_7d"
        case classification7d = "classification_7d"
        case value30d = "value_30d"
        case classification30d = "classification_30d"
    }

    func toDisplayModel() -> CryptoFearGreedData {
        CryptoFearGreedData(
            value: value,
            classification: classification,
            value7d: value7d,
            classification7d: classification7d,
            value30d: value30d,
            classification30d: classification30d,
            history: history.map { entry in
                FearGreedHistoryEntry(
                    value: entry.value,
                    classification: entry.classification,
                    timestamp: entry.timestamp
                )
            }
        )
    }
}

// MARK: - Technical Analysis Detail DTO

struct MovingAverageIndicatorDTO: nonisolated Codable {
    let name: String
    let value: Double?
    let signal: String

    func toDisplayModel() -> MovingAverageIndicator {
        MovingAverageIndicator(
            name: name,
            // Pass the null THROUGH. `?? 0` turned "not computable" into the price
            // level "0.00" — see MovingAverageIndicator.formattedValue.
            value: value,
            signal: IndicatorSignal(rawValue: signal) ?? .neutral
        )
    }
}

struct OscillatorIndicatorDTO: nonisolated Codable {
    let name: String
    let value: Double?
    let signal: String

    func toDisplayModel() -> OscillatorIndicator {
        OscillatorIndicator(
            name: name,
            // Pass the null THROUGH. `?? 0` turned "not computable" into the price
            // level "0.00" — see MovingAverageIndicator.formattedValue.
            value: value,
            signal: IndicatorSignal(rawValue: signal) ?? .neutral
        )
    }
}

struct IndicatorSummaryDTO: nonisolated Codable {
    let buyCount: Int
    let neutralCount: Int
    let sellCount: Int

    enum CodingKeys: String, CodingKey {
        case buyCount = "buy_count"
        case neutralCount = "neutral_count"
        case sellCount = "sell_count"
    }

    func toDisplayModel() -> IndicatorSummary {
        IndicatorSummary(buyCount: buyCount, neutralCount: neutralCount, sellCount: sellCount)
    }
}

struct PivotPointLevelDTO: nonisolated Codable {
    let name: String
    let value: Double
    let levelType: String

    enum CodingKeys: String, CodingKey {
        case name, value
        case levelType = "level_type"
    }

    func toDisplayModel() -> PivotPointLevel {
        let type: PivotLevelType
        switch levelType {
        case "resistance": type = .resistance
        case "support": type = .support
        default: type = .pivot
        }
        return PivotPointLevel(name: name, value: value, levelType: type)
    }
}

struct PivotPointsDTO: nonisolated Codable {
    let method: String
    let levels: [PivotPointLevelDTO]

    func toDisplayModel() -> PivotPointsData {
        PivotPointsData(method: method, levels: levels.map { $0.toDisplayModel() })
    }
}

struct VolumeAnalysisDTO: nonisolated Codable {
    let currentVolume: Double
    let currentVolumeChange: Double
    let avgVolume30d: Double
    let volumeTrend: String
    let obv: Double
    let moneyFlowIndex: Double
    /// Optional so a payload predating the field still decodes; absent means the
    /// old contract, where the number was always real. See money_flow_index_known
    /// in backend/app/schemas/technical_analysis.py.
    let moneyFlowIndexKnown: Bool?

    enum CodingKeys: String, CodingKey {
        case currentVolume = "current_volume"
        case currentVolumeChange = "current_volume_change"
        case avgVolume30d = "avg_volume_30d"
        case volumeTrend = "volume_trend"
        case obv
        case moneyFlowIndex = "money_flow_index"
        case moneyFlowIndexKnown = "money_flow_index_known"
    }

    func toDisplayModel() -> VolumeAnalysisData {
        VolumeAnalysisData(
            currentVolume: currentVolume,
            currentVolumeChange: currentVolumeChange,
            avgVolume30d: avgVolume30d,
            volumeTrend: VolumeTrend(rawValue: volumeTrend) ?? .stable,
            obv: obv,
            moneyFlowIndex: moneyFlowIndex,
            moneyFlowIndexKnown: moneyFlowIndexKnown ?? true
        )
    }
}

struct FibonacciLevelDTO: nonisolated Codable {
    let percentage: String
    let value: Double
    let isKey: Bool

    enum CodingKeys: String, CodingKey {
        case percentage, value
        case isKey = "is_key"
    }

    func toDisplayModel() -> FibonacciLevel {
        FibonacciLevel(percentage: percentage, value: value, isKey: isKey)
    }
}

struct FibonacciRetracementDTO: nonisolated Codable {
    let timeframe: String
    let levels: [FibonacciLevelDTO]

    func toDisplayModel() -> FibonacciRetracementData {
        FibonacciRetracementData(timeframe: timeframe, levels: levels.map { $0.toDisplayModel() })
    }
}

struct SupportResistanceLevelDTO: nonisolated Codable {
    let name: String
    let value: Double
    let strength: String

    func toDisplayModel() -> SupportResistanceLevel {
        SupportResistanceLevel(
            name: name,
            value: value,
            strength: LevelStrength(rawValue: strength) ?? .moderate
        )
    }
}

struct SupportResistanceDTO: nonisolated Codable {
    let currentPrice: Double
    let resistanceLevels: [SupportResistanceLevelDTO]
    let supportLevels: [SupportResistanceLevelDTO]

    enum CodingKeys: String, CodingKey {
        case currentPrice = "current_price"
        case resistanceLevels = "resistance_levels"
        case supportLevels = "support_levels"
    }

    func toDisplayModel() -> SupportResistanceData {
        SupportResistanceData(
            currentPrice: currentPrice,
            resistanceLevels: resistanceLevels.map { $0.toDisplayModel() },
            supportLevels: supportLevels.map { $0.toDisplayModel() }
        )
    }
}

struct TechnicalAnalysisDetailDTO: nonisolated Codable {
    let symbol: String
    // Daily
    let movingAverages: [MovingAverageIndicatorDTO]
    let movingAveragesSummary: IndicatorSummaryDTO
    let oscillators: [OscillatorIndicatorDTO]
    let oscillatorsSummary: IndicatorSummaryDTO
    // Weekly
    let weeklyMovingAverages: [MovingAverageIndicatorDTO]?
    let weeklyMovingAveragesSummary: IndicatorSummaryDTO?
    let weeklyOscillators: [OscillatorIndicatorDTO]?
    let weeklyOscillatorsSummary: IndicatorSummaryDTO?
    // Extras
    let pivotPoints: PivotPointsDTO
    let volumeAnalysis: VolumeAnalysisDTO
    let fibonacciRetracement: FibonacciRetracementDTO
    let supportResistance: SupportResistanceDTO

    enum CodingKeys: String, CodingKey {
        case symbol
        case movingAverages = "moving_averages"
        case movingAveragesSummary = "moving_averages_summary"
        case oscillators
        case oscillatorsSummary = "oscillators_summary"
        case weeklyMovingAverages = "weekly_moving_averages"
        case weeklyMovingAveragesSummary = "weekly_moving_averages_summary"
        case weeklyOscillators = "weekly_oscillators"
        case weeklyOscillatorsSummary = "weekly_oscillators_summary"
        case pivotPoints = "pivot_points"
        case volumeAnalysis = "volume_analysis"
        case fibonacciRetracement = "fibonacci_retracement"
        case supportResistance = "support_resistance"
    }

    func toDisplayModel() -> TechnicalAnalysisDetailData {
        TechnicalAnalysisDetailData(
            symbol: symbol,
            movingAverages: movingAverages.map { $0.toDisplayModel() },
            movingAveragesSummary: movingAveragesSummary.toDisplayModel(),
            oscillators: oscillators.map { $0.toDisplayModel() },
            oscillatorsSummary: oscillatorsSummary.toDisplayModel(),
            weeklyMovingAverages: weeklyMovingAverages?.map { $0.toDisplayModel() } ?? [],
            weeklyMovingAveragesSummary: weeklyMovingAveragesSummary?.toDisplayModel(),
            weeklyOscillators: weeklyOscillators?.map { $0.toDisplayModel() } ?? [],
            weeklyOscillatorsSummary: weeklyOscillatorsSummary?.toDisplayModel(),
            pivotPoints: pivotPoints.toDisplayModel(),
            volumeAnalysis: volumeAnalysis.toDisplayModel(),
            fibonacciRetracement: fibonacciRetracement.toDisplayModel(),
            supportResistance: supportResistance.toDisplayModel()
        )
    }
}

// MARK: - DTO → Display Model Mapper

extension AnalystAnalysisDTO {
    /// Convert backend DTO to the display model used by SwiftUI views.
    func toDisplayModel() -> AnalystRatingsData {
        let dateFormatter = DateFormatter()
        dateFormatter.dateFormat = "yyyy-MM-dd"
        dateFormatter.locale = Locale(identifier: "en_US_POSIX")
        // ⚠️ NO `?? Date()`. `updated_date` is legitimately "" — no grades at all, or a
        // newest row whose `date` is null — and substituting today rendered
        // "Updated On <today> ET" as if an analyst had just acted. nil hides the line.
        let parsedDate = dateFormatter.date(from: updatedDate)

        let consensusEnum = AnalystConsensus(rawValue: consensus) ?? .hold

        // #4ADE80 was 1.74:1 on a light card and #991B1B 1.89:1 on a dark one —
        // each of the two frozen hexes failed in the opposite mode. The token
        // pairs carry a Strong/normal distinction that adapts in both.
        let distColors: [String: Color] = [
            "Strong Buy": AppColors.gain,
            "Buy": AppColors.gain,
            "Hold": AppColors.caution,
            "Sell": AppColors.loss,
            "Strong Sell": AppColors.loss,
        ]
        let distModels = distributions.map { dto in
            AnalystRatingDistribution(
                label: dto.label,
                count: dto.count,
                color: distColors[dto.label] ?? AppColors.textSecondary
            )
        }

        let pt = AnalystPriceTarget(
            lowPrice: priceTarget.lowPrice,
            averagePrice: priceTarget.averagePrice,
            highPrice: priceTarget.highPrice,
            currentPrice: priceTarget.currentPrice
        )

        let momentum = momentumData.map { dto in
            AnalystMomentumMonth(
                month: dto.month,
                positiveCount: dto.positiveCount,
                negativeCount: dto.negativeCount
            )
        }

        let summary = AnalystActionsSummary(
            upgrades: actionsSummary.upgrades,
            maintains: actionsSummary.maintains,
            downgrades: actionsSummary.downgrades
        )

        let actionModels = actions.map { dto in
            AnalystAction(
                firmName: dto.firmName,
                actionType: AnalystActionType(rawValue: dto.actionType) ?? .maintain,
                date: dateFormatter.date(from: dto.date) ?? Date(),
                previousRating: dto.previousRating.flatMap { Self.mapRatingType($0) },
                // NO `?? .neutral`. An unmappable grade — including the backend's own
                // "N/A" sentinel — is not a Neutral rating, and pretending otherwise fed
                // a fabricated opinion to both the Actions list and the AI grounding.
                newRating: Self.mapRatingType(dto.newRating),
                newRatingLabel: dto.newRating,
                previousPriceTarget: dto.previousPriceTarget,
                newPriceTarget: dto.newPriceTarget
            )
        }

        let estimateModels: [AnalystEstimatePeriod] = (estimates ?? []).map {
            AnalystEstimatePeriod(
                fiscalPeriod: $0.fiscalPeriod,
                date: $0.date,
                isForward: $0.isForward,
                revenue: AnalystEstimateRange(low: $0.revenue?.low, avg: $0.revenue?.avg,
                                              high: $0.revenue?.high),
                eps: AnalystEstimateRange(low: $0.eps?.low, avg: $0.eps?.avg,
                                          high: $0.eps?.high),
                revenueAnalysts: $0.numAnalystsRevenue ?? 0,
                epsAnalysts: $0.numAnalystsEps ?? 0
            )
        }

        return AnalystRatingsData(
            hasCoverage: hasCoverage ?? true,
            sectionAvailable: sectionAvailable ?? true,
            totalAnalysts: totalAnalysts,
            updatedDate: parsedDate,
            consensus: consensusEnum,
            targetPrice: targetPrice,
            targetUpside: targetUpside,
            distributions: distModels,
            priceTarget: pt,
            momentumData: momentum,
            netPositive: netPositive,
            netNegative: netNegative,
            actionsSummary: summary,
            actions: actionModels,
            estimatesAvailable: (estimatesAvailable ?? false)
                && (estimatesHaveCoverage ?? false),
            estimates: estimateModels
        )
    }

    /// Map raw FMP grade string → AnalystRatingType enum.
    private static func mapRatingType(_ raw: String) -> AnalystRatingType? {
        let lower = raw.lowercased().trimmingCharacters(in: .whitespaces)
        switch lower {
        case "strong buy", "long term buy", "conviction buy":
            return .strongBuy
        case "buy", "positive", "accumulate", "add":
            return .buy
        case "outperform", "overweight", "market outperform", "sector outperform":
            return .overweight
        case "equal-weight", "equal weight", "equalweight":
            return .equalWeight
        case "neutral", "hold", "market perform", "sector perform",
             "peer perform", "in-line", "in line", "perform", "sector weight":
            return .neutral
        case "underperform", "underweight", "negative", "reduce",
             // ⚠️ `sector underperform` and `market underperform` are RANK 1 in the
             // backend's `_RATING_RANK` — Sells. They were absent here, so they fell to
             // the `default: nil` arm and the caller's `?? .neutral` turned a downgrade
             // into "to Neutral" — including in the line fed to a credit-charged AI turn.
             "sector underperform", "market underperform":
            return .underperform
        case "sell":
            return .sell
        case "strong sell":
            return .strongSell
        default:
            return nil
        }
    }
}

// MARK: - Financials cache contract

/// The six Financials payloads, as far as `StockRepository`'s cache is concerned.
///
/// `degraded` is the server's own list of reasons a build is PARTIAL (an upstream leg
/// failed). It is Optional on every DTO: a shipped backend never sends it, and a missing key
/// must decode, not throw. `isEmptyPayload` is the structural belt for the same failure
/// arriving without the flag — nothing a card can draw.
protocol FinancialsCacheable {
    var degraded: [String]? { get }
    var isEmptyPayload: Bool { get }
    /// When the server built the payload (`as_of`, ISO-8601). nil from an older backend.
    var asOf: String? { get }
}

/// One detail-screen answer and, when it came off the wire, the exact response bytes it was
/// decoded from (the device snapshot keeps those bytes, never a re-encoded model). `body` is
/// nil on an in-memory cache hit: nothing new to keep. `capturedAt` = when it was received.
nonisolated struct RepositoryFetch<T> {
    let value: T
    let body: Data?
    let capturedAt: Date
}

/// The server's build time (`as_of`) of a detail section, read once and in one way.
enum ServerBuildTime {
    /// Parses the backend's ISO-8601 `as_of` (`datetime.isoformat()`: up to six fractional
    /// digits and a `+00:00` offset; `.withFractionalSeconds` parses those). nil when absent
    /// or unreadable — never "now".
    static func date(_ raw: String?) -> Date? {
        guard let raw = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else { return nil }
        return fractional.date(from: raw) ?? plain.date(from: raw)
    }

    /// The per-entry cache cap for a body built at `asOf`: `staleServedSeconds` when the
    /// server built it more than `staleBuildAgeSeconds` ago, nil (no cap) otherwise or when
    /// the build time is unknown.
    static func cacheCap(asOf: String?, now: Date = Date()) -> TimeInterval? {
        guard let built = date(asOf) else { return nil }
        return now.timeIntervalSince(built) > staleBuildAgeSeconds ? staleServedSeconds : nil
    }

    /// ~60 s for a body built over 24 h ago (plan I1: "keep a body whose asOf is > 24 h old
    /// for only ~60 s").
    static let staleServedSeconds: TimeInterval = 60
    static let staleBuildAgeSeconds: TimeInterval = 24 * 60 * 60

    private static let fractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    private static let plain: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()
}

extension FinancialsCacheable {
    /// Complete AND non-empty. Anything else is served but never cached on the device.
    var isCacheable: Bool {
        (degraded ?? []).isEmpty && !isEmptyPayload
    }
}

// MARK: - Earnings DTOs

struct EarningsQuarterDTO: nonisolated Codable {
    let quarter: String
    let actualValue: Double?
    let estimateValue: Double
    let surprisePercent: Double?
    let fiscalDate: String?
    /// False when no comparable analyst consensus existed. The backend still fills
    /// `estimate_value` with the actual (so shipped builds keep decoding), which is exactly
    /// why this flag — not an equality test — decides "no estimate". Optional: nil from an
    /// older backend keeps today's behaviour.
    let hasEstimate: Bool?
    /// The day this quarter was ANNOUNCED ("yyyy-MM-dd"); nil for a future quarter, an
    /// unannounced one, or an older backend. The price line pins the dot to it.
    let reportDate: String?

    enum CodingKeys: String, CodingKey {
        case quarter
        case actualValue = "actual_value"
        case estimateValue = "estimate_value"
        case surprisePercent = "surprise_percent"
        case fiscalDate = "fiscal_date"
        case hasEstimate = "has_estimate"
        case reportDate = "report_date"
    }

    func toDisplayModel() -> EarningsQuarterData {
        var quarter = EarningsQuarterData(
            quarter: self.quarter,
            actualValue: actualValue,
            estimateValue: estimateValue,
            surprisePercent: surprisePercent,
            fiscalDate: fiscalDate
        )
        quarter.hasEstimate = hasEstimate ?? true
        quarter.reportDate = reportDate
        return quarter
    }
}

struct EarningsPricePointDTO: nonisolated Codable {
    let quarter: String
    let price: Double
    let fiscalDate: String?

    enum CodingKeys: String, CodingKey {
        case quarter, price
        case fiscalDate = "fiscal_date"
    }
}

struct EarningsDailyPricePointDTO: nonisolated Codable {
    let date: String
    let price: Double
}

struct NextEarningsDateDTO: nonisolated Codable {
    let date: String
    let isConfirmed: Bool
    let timing: String

    enum CodingKeys: String, CodingKey {
        case date
        case isConfirmed = "is_confirmed"
        case timing
    }
}

struct EarningsDTO: nonisolated Codable, FinancialsCacheable {
    let symbol: String
    let epsQuarters: [EarningsQuarterDTO]
    let revenueQuarters: [EarningsQuarterDTO]
    let priceHistory: [EarningsPricePointDTO]
    let dailyPriceHistory: [EarningsDailyPricePointDTO]?
    let nextEarningsDate: NextEarningsDateDTO?
    /// Why this build is partial; nil/empty when complete. Never cached when non-empty.
    let degraded: [String]?
    /// When the server BUILT this payload (ISO-8601, UTC). A stale-while-revalidate serve can
    /// be days old; `StockRepository` keeps a body older than 24 h for ~60 s only, and the
    /// device snapshot stamps it with min(capture, asOf). Optional: older backends omit it.
    let asOf: String?

    enum CodingKeys: String, CodingKey {
        case symbol
        case epsQuarters = "eps_quarters"
        case revenueQuarters = "revenue_quarters"
        case priceHistory = "price_history"
        case dailyPriceHistory = "daily_price_history"
        case nextEarningsDate = "next_earnings_date"
        case degraded
        case asOf = "as_of"
    }

    var isEmptyPayload: Bool {
        epsQuarters.isEmpty && revenueQuarters.isEmpty
    }

    /// True once this payload's "next" earnings day (UTC — the backend compares its own
    /// `today_str` the same way) is today or earlier: the quarter it calls pending has
    /// reported, or is reporting, so the copy is stale whatever its age.
    ///
    /// It cannot catch a payload fetched ON report day — the backend already rolls the date
    /// forward to the following quarter then — which is what the short
    /// `CacheTTL.financials` covers.
    func nextEarningsDayHasArrived(now: Date = Date()) -> Bool {
        guard let raw = nextEarningsDate?.date, raw.count >= 10 else { return false }
        // "yyyy-MM-dd" sorts lexicographically, so a string compare is a day compare.
        return String(raw.prefix(10)) <= Self.utcDayFormatter.string(from: now)
    }

    private static let utcDayFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        f.dateFormat = "yyyy-MM-dd"
        return f
    }()

    func toDisplayModel() -> EarningsData {
        let dateFormatter = DateFormatter()
        dateFormatter.dateFormat = "yyyy-MM-dd"
        dateFormatter.locale = Locale(identifier: "en_US_POSIX")
        // The DEVICE zone, on purpose: the Date parsed here is used only to feed
        // `NextEarningsDate.formattedDate`, whose display formatter
        // (TickerDetailFormatters.longDateFormatter) is device-local too, so the
        // parse/format round-trip renders the same calendar day everywhere.
        // Forcing UTC on only THIS side broke that round-trip (rendered a day
        // early west of UTC). 2026-12-21 (EARN-IOS-2): both sides now SET the zone
        // (`.autoupdatingCurrent`) and the Gregorian calendar, rather than inheriting
        // a default that need not be the same object on each side.
        dateFormatter.calendar = Calendar(identifier: .gregorian)
        dateFormatter.timeZone = .autoupdatingCurrent

        // One mapper for both series, so `hasEstimate` cannot be carried on one and
        // forgotten on the other.
        let eps = epsQuarters.map { $0.toDisplayModel() }
        let revenue = revenueQuarters.map { $0.toDisplayModel() }
        let prices = priceHistory.map { p in
            EarningsPricePoint(quarter: p.quarter, price: p.price, fiscalDate: p.fiscalDate)
        }
        let dailyPrices = (dailyPriceHistory ?? []).map { dp in
            EarningsDailyPricePoint(date: dp.date, price: dp.price)
        }
        var nextDate: NextEarningsDate? = nil
        if let nd = nextEarningsDate {
            if let d = dateFormatter.date(from: nd.date) {
                nextDate = NextEarningsDate(
                    date: d,
                    isConfirmed: nd.isConfirmed,
                    timing: EarningsReportTiming(rawValue: nd.timing) ?? .unknown
                )
            } else {
                // Log rather than silently dropping the whole next-earnings
                // block (including isConfirmed/timing) on a date-format change —
                // an unparseable date here is backend<->iOS contract drift.
                print("⚠️ EarningsDTO: unparseable next_earnings_date \(nd.date)")
            }
        }
        var data = EarningsData(
            epsQuarters: eps,
            revenueQuarters: revenue,
            priceHistory: prices,
            dailyPriceHistory: dailyPrices,
            nextEarningsDate: nextDate
        )
        // The server's reasons this build is partial (an FMP leg failed). Dropped here, an
        // outage with no quarters read as "No Adjusted EPS history available for this
        // ticker" — a statement about the company. Assigned after construction so the
        // memberwise init (and every preview) is unchanged; nil from an older backend is [].
        data.degraded = degraded ?? []
        return data
    }
}

// MARK: - Growth DTOs

struct GrowthDataPointDTO: nonisolated Codable {
    let period: String
    let value: Double
    let yoyChangePercent: Double?
    let sectorAverageYoy: Double?
    /// 2026-12-21 (GROWTH-I-1): true on a quarterly point that covers six months (a half-year
    /// filer). Optional: null elsewhere, absent from an older backend or a frozen report.
    let coversSixMonths: Bool?

    enum CodingKeys: String, CodingKey {
        case period
        case value
        case yoyChangePercent = "yoy_change_percent"
        case sectorAverageYoy = "sector_average_yoy"
        case coversSixMonths = "covers_six_months"
    }
}

struct GrowthResponseDTO: nonisolated Codable, FinancialsCacheable {
    let symbol: String
    let epsAnnual: [GrowthDataPointDTO]
    let epsQuarterly: [GrowthDataPointDTO]
    let revenueAnnual: [GrowthDataPointDTO]
    let revenueQuarterly: [GrowthDataPointDTO]
    let netIncomeAnnual: [GrowthDataPointDTO]
    let netIncomeQuarterly: [GrowthDataPointDTO]
    let operatingProfitAnnual: [GrowthDataPointDTO]
    let operatingProfitQuarterly: [GrowthDataPointDTO]
    let freeCashFlowAnnual: [GrowthDataPointDTO]
    let freeCashFlowQuarterly: [GrowthDataPointDTO]
    /// Why this build is partial (e.g. "quarterly_income"); never cached when non-empty.
    /// Optional — the report payload reuses this DTO, and legacy reports never carry it.
    let degraded: [String]?
    /// When the server BUILT this payload (ISO-8601, UTC). A stale-while-revalidate serve can
    /// be days old; `StockRepository` keeps a body older than 24 h for ~60 s only, and the
    /// device snapshot stamps it with min(capture, asOf). Optional: older backends omit it.
    let asOf: String?
    /// Per-series peer group ("industry" / "sector"), keyed "eps_annual",
    /// "revenue_quarterly", "fcf_annual"… Optional for older payloads: nil keeps the
    /// legend's "Sector" wording.
    let peerGroupLevels: [String: String]?
    /// 2026-12-21 (GROWTH-I-1): the ONE ISO code the charted rows are filed in ("TWD"), never
    /// converted. Optional: nil when unknown or mixed, and from an older backend, a device-cached
    /// payload or a report frozen before the field.
    let reportingCurrency: String?
    /// 2026-12-22: the charted rows are in two currencies (a company that changed its reporting
    /// currency). Optional: an older backend, a device-cached payload and a report frozen
    /// before the field lack the key, and read as before.
    let currencyMixed: Bool?

    enum CodingKeys: String, CodingKey {
        case symbol
        case epsAnnual = "eps_annual"
        case epsQuarterly = "eps_quarterly"
        case revenueAnnual = "revenue_annual"
        case revenueQuarterly = "revenue_quarterly"
        case netIncomeAnnual = "net_income_annual"
        case netIncomeQuarterly = "net_income_quarterly"
        case operatingProfitAnnual = "operating_profit_annual"
        case operatingProfitQuarterly = "operating_profit_quarterly"
        case freeCashFlowAnnual = "free_cash_flow_annual"
        case freeCashFlowQuarterly = "free_cash_flow_quarterly"
        case degraded
        case asOf = "as_of"
        case peerGroupLevels = "peer_group_levels"
        case reportingCurrency = "reporting_currency"
        case currencyMixed = "currency_mixed"
    }

    var isEmptyPayload: Bool {
        [epsAnnual, epsQuarterly, revenueAnnual, revenueQuarterly, netIncomeAnnual,
         netIncomeQuarterly, operatingProfitAnnual, operatingProfitQuarterly,
         freeCashFlowAnnual, freeCashFlowQuarterly].allSatisfy { $0.isEmpty }
    }

    func toDisplayModel() -> GrowthSectionData {
        func convert(_ dtos: [GrowthDataPointDTO]) -> [GrowthDataPoint] {
            dtos.map {
                GrowthDataPoint(
                    period: $0.period,
                    value: $0.value,
                    // Preserve nil ("not meaningful") — do NOT coalesce to 0.0,
                    // which would render a fake flat green +0.0% / 0% sector point.
                    yoyChangePercent: $0.yoyChangePercent,
                    sectorAverageYoY: $0.sectorAverageYoy,
                    // 2026-12-21 (GROWTH-I-1): a half-year filer's six-month point.
                    coversSixMonths: $0.coversSixMonths ?? false
                )
            }
        }
        var section = GrowthSectionData(
            epsAnnual: convert(epsAnnual),
            epsQuarterly: convert(epsQuarterly),
            revenueAnnual: convert(revenueAnnual),
            revenueQuarterly: convert(revenueQuarterly),
            netIncomeAnnual: convert(netIncomeAnnual),
            netIncomeQuarterly: convert(netIncomeQuarterly),
            operatingProfitAnnual: convert(operatingProfitAnnual),
            operatingProfitQuarterly: convert(operatingProfitQuarterly),
            freeCashFlowAnnual: convert(freeCashFlowAnnual),
            freeCashFlowQuarterly: convert(freeCashFlowQuarterly)
        )
        // Assigned after construction so the memberwise init (and every preview) is unchanged.
        section.peerGroupLevels = peerGroupLevels ?? [:]
        // 2026-12-21 (GROWTH-I-1): the figures' own currency, for the one muted caption.
        section.reportingCurrency = reportingCurrency
        // 2026-12-22: two currencies, said so (the caption names neither).
        section.currencyMixed = currencyMixed ?? false
        return section
    }
}

// MARK: - Profit Power DTOs

struct ProfitPowerDataPointDTO: nonisolated Codable {
    let period: String
    let grossMargin: Double?
    let operatingMargin: Double?
    let fcfMargin: Double?
    let netMargin: Double?
    let sectorAverageNetMargin: Double?
    // Per-margin sector medians — added for the report's Profitability drill-down
    // (the 2-line chart needs a sector line per metric). Optional → the live detail
    // Profit Power chart, which only draws the NET sector line, ignores these.
    let sectorAverageGrossMargin: Double?
    let sectorAverageOperatingMargin: Double?
    let sectorAverageFcfMargin: Double?

    enum CodingKeys: String, CodingKey {
        case period
        case grossMargin = "gross_margin"
        case operatingMargin = "operating_margin"
        case fcfMargin = "fcf_margin"
        case netMargin = "net_margin"
        case sectorAverageNetMargin = "sector_average_net_margin"
        case sectorAverageGrossMargin = "sector_average_gross_margin"
        case sectorAverageOperatingMargin = "sector_average_operating_margin"
        case sectorAverageFcfMargin = "sector_average_fcf_margin"
    }
}

struct ProfitPowerResponseDTO: nonisolated Codable, FinancialsCacheable {
    let symbol: String
    let annual: [ProfitPowerDataPointDTO]
    let quarterly: [ProfitPowerDataPointDTO]
    // "industry" / "sector" — which peer group the benchmark lines represent.
    // Optional → old payloads decode as nil and the UI keeps the "Sector" wording.
    let peerGroupLevel: String?
    /// Per series ("annual" / "quarterly"): the peer level of the points that series draws;
    /// only a series with a drawn peer line carries a key. Optional — an older backend, a
    /// device-cached DTO and a stored report have none, and the legend keeps `peerGroupLevel`.
    let peerGroupLevels: [String: String]?
    /// Why this build is partial; never cached when non-empty. Optional — the report reuses
    /// this DTO and legacy reports never carry it.
    let degraded: [String]?
    /// When the server BUILT this payload (ISO-8601, UTC). A stale-while-revalidate serve can
    /// be days old; `StockRepository` keeps a body older than 24 h for ~60 s only, and the
    /// device snapshot stamps it with min(capture, asOf). Optional: older backends omit it.
    let asOf: String?

    enum CodingKeys: String, CodingKey {
        case symbol, annual, quarterly
        case peerGroupLevel = "peer_group_level"
        case peerGroupLevels = "peer_group_levels"
        case degraded
        case asOf = "as_of"
    }

    var isEmptyPayload: Bool {
        annual.isEmpty && quarterly.isEmpty
    }

    func toDisplayModel() -> ProfitPowerSectionData {
        func convert(_ dtos: [ProfitPowerDataPointDTO]) -> [ProfitPowerDataPoint] {
            dtos.map {
                // Preserve nil — do NOT coalesce to 0.0. A null margin means the
                // input doesn't exist (a bank reports no grossProfit; a thin
                // industry has no sector median), and `?? 0.0` drew a real-looking
                // 0% line plus a dashed "Sector Avg 0.0%" for data we don't have.
                // Same policy as the Growth mapping below.
                ProfitPowerDataPoint(
                    period: $0.period,
                    grossMargin: $0.grossMargin,
                    operatingMargin: $0.operatingMargin,
                    fcfMargin: $0.fcfMargin,
                    netMargin: $0.netMargin,
                    sectorAverageNetMargin: $0.sectorAverageNetMargin
                )
            }
        }
        var section = ProfitPowerSectionData(
            annualData: convert(annual),
            quarterlyData: convert(quarterly),
            // Was decoded and then dropped — the legend could never say
            // "Industry Avg" even when the backend said the medians were
            // industry-level.
            peerGroupLevel: peerGroupLevel
        )
        // Assigned after construction so the memberwise init (and every preview) is unchanged.
        section.peerGroupLevels = peerGroupLevels ?? [:]
        return section
    }
}

// MARK: - Health Check DTOs

struct HealthCheckMetricDTO: nonisolated Codable {
    let type: String
    let value: Double
    let comparisonValue: Double?
    let percentDifference: Double?
    let gaugePosition: Double
    let status: String
    let insightText: String
    let highlightedValue: String?
    let highlightedLabel: String?
    /// "industry" | "sector": the peer group `comparisonValue` is the median of. Optional —
    /// an older backend, a cached DTO and a row with no peer comparison (Altman Z, a thin
    /// group) send none, and the label then keeps its plain "vs X".
    let peerLevel: String?

    enum CodingKeys: String, CodingKey {
        case type, value, status
        case comparisonValue = "comparison_value"
        case percentDifference = "percent_difference"
        case gaugePosition = "gauge_position"
        case insightText = "insight_text"
        case highlightedValue = "highlighted_value"
        case highlightedLabel = "highlighted_label"
        case peerLevel = "peer_level"
    }
}

struct HealthCheckResponseDTO: nonisolated Codable, FinancialsCacheable {
    let symbol: String
    let overallRating: String
    let passedCount: Int
    let totalCount: Int
    let metrics: [HealthCheckMetricDTO]
    /// Why this build is partial (e.g. "no_metrics"); never cached when non-empty.
    let degraded: [String]?
    /// When the server BUILT this payload (ISO-8601, UTC). A stale-while-revalidate serve can
    /// be days old; `StockRepository` keeps a body older than 24 h for ~60 s only, and the
    /// device snapshot stamps it with min(capture, asOf). Optional: older backends omit it.
    let asOf: String?

    enum CodingKeys: String, CodingKey {
        case symbol
        case overallRating = "overall_rating"
        case passedCount = "passed_count"
        case totalCount = "total_count"
        case metrics
        case degraded
        case asOf = "as_of"
    }

    /// Zero metrics is not a verdict — the server answers it with `total 0` and an
    /// `overall_rating` of "mix", which rendered "[0/0] Mix". Never cached, and the
    /// ViewModel maps it to no card at all.
    ///
    /// Nothing SCORED is the same answer: a payload whose only rows are not-meaningful
    /// (ROE over negative equity, every other leg missing) also arrives as `total 0` /
    /// "mix". `allSatisfy` is true for an empty list, so this covers both.
    var isEmptyPayload: Bool {
        metrics.allSatisfy { $0.highlightedValue == HealthCheckMetric.notMeaningfulToken }
    }

    func toDisplayModel() -> HealthCheckSectionData {
        let ratingMap: [String: HealthCheckRating] = [
            "excellent": .excellent,
            "good": .good,
            "mix": .mix,
            "caution": .caution,
            "poor": .poor,
        ]

        let typeMap: [String: HealthCheckMetricType] = [
            "debt_to_equity": .debtToEquity,
            "pe_ratio": .peRatio,
            "roe": .returnOnEquity,
            "current_ratio": .currentRatio,
            "altman_z_score": .altmanZScore,
            "interest_coverage": .interestCoverage,
            "quick_ratio": .quickRatio,
        ]

        let statusMap: [String: HealthCheckMetricStatus] = [
            "positive": .positive,
            "neutral": .neutral,
            "negative": .negative,
        ]

        let displayMetrics = metrics.compactMap { dto -> HealthCheckMetric? in
            guard let metricType = typeMap[dto.type],
                  let metricStatus = statusMap[dto.status] else {
                // A metric the app doesn't know how to render (backend added or
                // renamed one). Log it — this is contract drift, and silently
                // dropping it also desynced the [N/M] badge from the rows.
                print("⚠️ HealthCheckDTO: unmapped metric type=\(dto.type) status=\(dto.status)")
                return nil
            }

            return HealthCheckMetric(
                type: metricType,
                value: dto.value,
                comparisonValue: dto.comparisonValue,
                percentDifference: dto.percentDifference,
                gaugePosition: dto.gaugePosition,
                status: metricStatus,
                insightText: dto.insightText,
                highlightedValue: dto.highlightedValue,
                highlightedLabel: dto.highlightedLabel,
                peerLevel: dto.peerLevel
            )
        }

        // The badge counts the SCORED rows we can show — never a not-meaningful one.
        //
        // An N/M row (ROE over negative equity) is shown but judged by nobody: the server
        // leaves it out of `passed_count` / `total_count` (`health_check_service`, Phase 5),
        // so a Boeing-shaped payload is 7 rows over `total_count` 6. Counting every shown row
        // rendered "[3/7] Mix" on the card and told Cay AI the same, while the info sheet
        // says an N/M metric is not scored.
        //
        // Recounted, never passed through: compactMap may also drop a metric this build
        // can't draw (contract drift), and a server count over rows we don't show let the
        // badge read "[3/7]" above 5 visible cards. With every row mapped this equals the
        // server's own counts (`passed_count` = positives among the scored rows); when it
        // does not, say so in the log rather than in the badge.
        let scored = displayMetrics.filter { !$0.isNotMeaningful }
        let scoredPassed = scored.filter { $0.status == .positive }.count
        if scored.count != totalCount || scoredPassed != passedCount {
            print("⚠️ HealthCheckDTO: \(symbol) badge recounted to [\(scoredPassed)/\(scored.count)] from server [\(passedCount)/\(totalCount)] — \(metrics.count) rows, \(displayMetrics.count) shown, \(displayMetrics.count - scored.count) not meaningful")
        }
        return HealthCheckSectionData(
            overallRating: ratingMap[overallRating] ?? .mix,
            passedCount: scoredPassed,
            totalCount: scored.count,
            // Every mappable row stays on screen, the N/M one included (it explains itself).
            metrics: displayMetrics
        )
    }
}

// MARK: - Revenue Breakdown DTOs

struct RevenueSourceDTO: nonisolated Codable {
    let name: String
    let value: Double
}

struct RevenueBreakdownDTO: nonisolated Codable, FinancialsCacheable {
    let symbol: String
    let fiscalYear: String
    let revenueSources: [RevenueSourceDTO]
    let costOfSales: Double
    let operatingExpense: Double
    let tax: Double

    // ── The composition, sent by the backend so the client stops deriving it ──
    //
    // ⚠️ Optional, and that is load-bearing in BOTH directions. A response cached before
    // this change carries none of them, and they must arrive as nil so the model can fall
    // back to the old derived residual — decoding a missing field as 0 would render the
    // company as having earned exactly nothing, which is a worse lie than the bug.

    /// The real bottom line (FMP `netIncome`). nil ⇒ fall back to the derived residual.
    let netIncome: Double?
    /// Reported revenue — the correct percentage denominator. The SUM OF SEGMENTS is not
    /// revenue (LMT FY2025: 74.4B of segments vs 75.06B reported).
    let reportedRevenue: Double?
    /// Interest, non-operating items, minority interest, discontinued ops — the plug that
    /// closes the waterfall. Legitimately negative when non-operating income exceeds them.
    let otherExpense: Double?
    /// POSITIVE magnitude of intersegment sales the segments include and consolidation
    /// removes (INTC FY2025: 70.5B of segments vs 52.9B of revenue → 17.7B). The segments
    /// arrive AS REPORTED; the chart draws this as the first waterfall step down from the
    /// gross stack. nil ⇒ the stack already sums to revenue, or an older backend.
    let intersegmentEliminations: Double?
    /// Why this build is partial (e.g. "segmentation_unavailable"); never cached when
    /// non-empty. Optional so an older backend still decodes.
    let degraded: [String]?
    /// When the server BUILT this payload (ISO-8601, UTC). A stale-while-revalidate serve can
    /// be days old; `StockRepository` keeps a body older than 24 h for ~60 s only, and the
    /// device snapshot stamps it with min(capture, asOf). Optional: older backends omit it.
    let asOf: String?

    enum CodingKeys: String, CodingKey {
        case symbol
        case fiscalYear = "fiscal_year"
        case revenueSources = "revenue_sources"
        case costOfSales = "cost_of_sales"
        case operatingExpense = "operating_expense"
        case tax
        case netIncome = "net_income"
        case reportedRevenue = "reported_revenue"
        case otherExpense = "other_expense"
        case intersegmentEliminations = "intersegment_eliminations"
        case degraded
        case asOf = "as_of"
    }

    /// No segment AND no reported revenue: nothing to draw. A reported revenue of 0 is a
    /// real (pre-revenue) answer and is not "empty".
    var isEmptyPayload: Bool {
        revenueSources.isEmpty && reportedRevenue == nil
    }

    /// 2026-12-21 (FIN-X-1 / FIN-STATE-3 / RB-IOS-4): the segment feed FAILED for this build —
    /// its one Total Revenue bar is an outage, not the company's answer. EXACTLY
    /// "segmentation_unavailable": "earnings_calendar_unavailable" only loses the freshness
    /// bound, and "income_statement_empty" / "revenue_unreported" describe the company.
    var segmentsUnavailable: Bool {
        (degraded ?? []).contains("segmentation_unavailable")
    }

    func toDisplayModel() -> RevenueBreakdownData {
        // Assign colors from a rotating palette — largest segments get the most prominent colors
        // Every entry clears 3:1 on BOTH card colours. The previous frozen hexes
        // failed 4 of 8 on a light card (#F97316 2.80, #06B6D4 2.43, #FBBF24
        // 1.67, #9CA3AF 2.54), so a 6-segment breakdown lost half its segments.
        let colorPalette: [Color] = [
            AppColors.primaryBlue,   // Blue
            AppColors.alertPurple,      // Purple
            AppColors.alertOrange,      // Orange
            AppColors.accentCyan,    // Cyan
            AppColors.caution,          // Amber (green stays reserved for profit)
            Color(lightHex: "BE185D", darkHex: "F472B6"),  // Pink
            Color(lightHex: "0F766E", darkHex: "2DD4BF"),  // Teal
            AppColors.segmentBrown,     // Brown  (8th-10th: registered tokens, 2026-12-21)
            AppColors.segmentIndigo,    // Indigo
            AppColors.segmentPlum,      // Plum
        ]
        // NB: gray 9CA3AF is deliberately NOT in the rotation — it is reserved
        // for the "Other" bucket. It used to be the 6th entry, so a 6th real
        // segment was coloured identically to "Other".

        // 2026-12-21 (RB-IOS-6): the palette advances only for a NAMED segment. Indexing by
        // position spent a colour on a grey row, so a mid-stack "Other" pushed the seventh
        // named segment onto the largest one's blue. Ten colours, so up to ten named segments
        // stay distinct; an eleventh wraps onto blue (plum, the tenth, sits apart from it).
        var namedIndex: Int = 0
        var sources: [RevenueSource] = []
        for source in revenueSources {
            // "Other", the backend's "Unallocated" (revenue the segmentation feed did not
            // cover) and a lender's "Interest Paid and Other" (no segment earned it) are
            // always gray; real segments take the palette in order.
            let color: Color
            if source.name == "Unallocated" || source.name == "Interest Paid and Other" {
                // 2026-12-21 (RB-IOS-5): a DARKER grey than "Other" (2.0:1 apart on a light
                // card), so the two catch-all slices that sit side by side at the end of the
                // stack, and their two legend dots, can be told apart. Text-safe, so it clears
                // the 3:1 a chart fill needs on both cards in both modes.
                color = AppColors.textSecondary
            } else if source.name == "Other" {
                color = AppColors.growthSectorGray
            } else {
                color = colorPalette[namedIndex % colorPalette.count]
                namedIndex += 1
            }
            sources.append(RevenueSource(name: source.name, value: source.value, color: color))
        }

        // Segments do not have to add up to reported revenue — LMT FY2025 reports 75.06B
        // against 74.4B of segments. Percentages now divide by REPORTED revenue, so without
        // this the revenue bar would come up visibly short of 100% and the two columns would
        // stop agreeing. Fold the unallocated remainder into "Other" (merging with an
        // existing "Other" rather than drawing two identically-coloured grey segments).
        // Skipped when the backend flagged the stack as GROSS: there the segments exceed
        // revenue on purpose and the eliminations step, not a filler slice, reconciles them.
        if intersegmentEliminations == nil, let reportedRevenue, reportedRevenue > 0 {
            let segmentSum = sources.reduce(0) { $0 + $1.value }
            let remainder = reportedRevenue - segmentSum
            // 0.5% floor: below that it is rounding noise and a sliver nobody can read.
            if remainder > reportedRevenue * 0.005 {
                if let idx = sources.firstIndex(where: { $0.name == "Other" }) {
                    sources[idx] = RevenueSource(name: "Other",
                                                 value: sources[idx].value + remainder,
                                                 color: AppColors.growthSectorGray)
                } else {
                    sources.append(RevenueSource(name: "Other",
                                                 value: remainder,
                                                 color: AppColors.growthSectorGray))
                }
            }
        }

        return RevenueBreakdownData(
            tickerSymbol: symbol,
            fiscalYear: fiscalYear,
            revenueSources: sources,
            costOfSales: costOfSales,
            operatingExpense: operatingExpense,
            tax: tax,
            reportedNetIncome: netIncome,
            reportedRevenue: reportedRevenue,
            otherExpense: otherExpense,
            intersegmentEliminations: intersegmentEliminations,
            // 2026-12-21 (FIN-X-1): the outage reaches the display model the view model holds.
            segmentsUnavailable: segmentsUnavailable
        )
    }
}

// MARK: - Signal of Confidence DTOs

struct SignalOfConfidenceDataPointDTO: nonisolated Codable {
    let period: String
    let dividendYield: Double
    let buybackYield: Double
    let dividendAmount: Double
    let buybackAmount: Double
    /// Optional: FMP genuinely returns `weightedAverageShsOut: 0` on some rows, and the
    /// backend now sends null rather than passing a sentinel off as a measurement.
    let sharesOutstanding: Double?
    /// False when no cash-flow figures are on hand for this quarter (no cash-flow filing on
    /// record for it, or the whole cash-flow fetch failed — see `cashFlowLegFailed`): the four
    /// cash fields above are then 0.0 placeholders (they stay non-Optional so shipped builds
    /// keep decoding), not measurements. Optional: an older backend, a device-cached DTO or
    /// a stored report has no key, and nil means reported — today's behaviour.
    let cashFlowReported: Bool?
    /// The market cap (USD millions) the yields were divided by — the Capital view's scale
    /// floor. Optional: an older backend, a cached DTO or a stored report has no key, and
    /// nil means "no floor" (the chart scales to its data, as before).
    let marketCap: Double?
    /// True when this report covers six months (Rio Tinto, Unilever). Optional: null on a
    /// quarter, and absent from an older backend, a cached DTO or a stored report.
    let coversSixMonths: Bool?
    /// 2026-12-21: true when `sharesOutstanding` is the server's EPS-implied estimate, not a
    /// reported count. Optional: null for a reported count, absent from an older backend.
    let sharesEstimated: Bool?

    enum CodingKeys: String, CodingKey {
        case period
        case dividendYield = "dividend_yield"
        case buybackYield = "buyback_yield"
        case dividendAmount = "dividend_amount"
        case buybackAmount = "buyback_amount"
        case sharesOutstanding = "shares_outstanding"
        case cashFlowReported = "cash_flow_reported"
        case marketCap = "market_cap"
        case coversSixMonths = "covers_six_months"
        case sharesEstimated = "shares_estimated"
    }

    /// The ONE DTO → display mapping, shared by the Financials-tab card
    /// (`SignalOfConfidenceResponseDTO.toDisplayModel`) and the report's capital-allocation
    /// block (`TickerReportResponse`), so the flag cannot be dropped on one path only.
    func toDisplayPoint() -> SignalOfConfidenceDataPoint {
        SignalOfConfidenceDataPoint(
            period: period,
            dividendYield: dividendYield,
            buybackYield: buybackYield,
            dividendAmount: dividendAmount,
            buybackAmount: buybackAmount,
            sharesOutstanding: sharesOutstanding,
            marketCap: marketCap,
            coversSixMonths: coversSixMonths ?? false,
            sharesEstimated: sharesEstimated ?? false,
            cashFlowReported: cashFlowReported ?? true
        )
    }
}

struct SignalOfConfidenceSummaryDTO: nonisolated Codable {
    let totalYield: Double
    let dividendYield: Double
    let buybackYield: Double
    let shareCountChange: Double
    /// Optional so an older backend (which only carried this on `dividend_info`)
    /// still decodes. The buyback verdict lives here because it depends solely on
    /// `buybackYield` + `shareCountChange`, and `dividendInfo` is nil for every
    /// non-dividend payer — which silently discarded it for the biggest repurchasers.
    let buybackStatus: String?
    /// False when fewer than two quarters reported a share count, so `share_count_change`
    /// is the 0.0 sentinel rather than a measurement ("unchanged" would be invented).
    /// Optional: nil from an older backend keeps today's behaviour.
    let shareCountChangeKnown: Bool?
    /// False when the yields are 0.0 placeholders (no safe currency rate, 2026-12-20).
    /// Optional: nil from an older backend or a stored answer means measured.
    let yieldsKnown: Bool?
    /// 2026-12-21: the first / last quarters that REPORT a share count — the window
    /// `shareCountChange` spans. Optional: nil when unknown and from an older backend.
    let shareCountChangeFrom: String?
    let shareCountChangeTo: String?

    enum CodingKeys: String, CodingKey {
        case totalYield = "total_yield"
        case dividendYield = "dividend_yield"
        case buybackYield = "buyback_yield"
        case shareCountChange = "share_count_change"
        case buybackStatus = "buyback_status"
        case shareCountChangeKnown = "share_count_change_known"
        case yieldsKnown = "yields_known"
        case shareCountChangeFrom = "share_count_change_from"
        case shareCountChangeTo = "share_count_change_to"
    }
}

struct DividendInfoDTO: nonisolated Codable {
    let exDividendDate: String?
    let paymentDate: String?
    let fiveYearAvgYield: Double
    let status: String
    let buybackStatus: String
    // Annual dividend AMOUNTS, from the entitled `ratios` (period=annual). All Optional
    // so an older backend, which never sends them, decodes exactly as it does today.
    let annualDividends: [AnnualDividendDTO]?
    let dividendPerShare: Double?
    let dividendPerShareYear: String?
    let dividendGrowthPct: Double?
    let dividendGrowthYears: Int?
    /// The window `five_year_avg_yield` actually averaged ("8Q", "5Y"…). Optional: an older
    /// backend never sends it, and the card then keeps its "5Y" wording.
    let avgYieldWindow: String?
    /// 2026-12-21 (SOC-IOS-1): the ISO code of `annual_dividends` / `dividend_per_share`.
    /// Optional: nil (unknown, mixed, older backend) keeps "$".
    let perShareCurrency: String?

    enum CodingKeys: String, CodingKey {
        case exDividendDate = "ex_dividend_date"
        case paymentDate = "payment_date"
        case fiveYearAvgYield = "five_year_avg_yield"
        case status
        case buybackStatus = "buyback_status"
        case annualDividends = "annual_dividends"
        case dividendPerShare = "dividend_per_share"
        case dividendPerShareYear = "dividend_per_share_year"
        case dividendGrowthPct = "dividend_growth_pct"
        case dividendGrowthYears = "dividend_growth_years"
        case avgYieldWindow = "avg_yield_window"
        case perShareCurrency = "per_share_currency"
    }
}

/// Dividends paid per share in one completed fiscal year.
///
/// ⚠️ `perShare` of 0.0 is a real measurement — the company paid nothing that year. The
/// backend trims years BEFORE a company started paying, so a leading zero never arrives
/// and a trailing one (Intel suspending its dividend) is never confused with one.
struct AnnualDividendDTO: nonisolated Codable {
    let year: String
    let perShare: Double
    /// 2026-12-22: the ISO code this year's amount is in (wire `currency`), never converted.
    /// Optional: an older backend and every device-cached snapshot lack the key.
    let currency: String?

    enum CodingKeys: String, CodingKey {
        case year
        case perShare = "per_share"
        case currency
    }
}

struct SignalOfConfidenceResponseDTO: nonisolated Codable, FinancialsCacheable {
    let symbol: String
    let dataPoints: [SignalOfConfidenceDataPointDTO]
    let summary: SignalOfConfidenceSummaryDTO
    let dividendInfo: DividendInfoDTO?
    /// Why this build is partial; never cached when non-empty. Optional so an older backend
    /// still decodes.
    let degraded: [String]?
    /// When the server BUILT this payload (ISO-8601, UTC). A stale-while-revalidate serve can
    /// be days old; `StockRepository` keeps a body older than 24 h for ~60 s only, and the
    /// device snapshot stamps it with min(capture, asOf). Optional: older backends omit it.
    let asOf: String?
    /// 2026-12-21 (SOC-IOS-1): the ISO code every dividend / buyback amount is in. Optional:
    /// nil (unknown, mixed, older backend, device-cached DTO) keeps "$" unless `currencyMixed`.
    let reportingCurrency: String?
    /// 2026-12-22: true when the amounts are in two currencies (a filer under four quarters past
    /// a change of reporting currency): printed with no symbol, beside a note. Optional: nil (an
    /// older backend or device-cached DTO) and false keep the rule above.
    let currencyMixed: Bool?

    enum CodingKeys: String, CodingKey {
        case symbol
        case dataPoints = "data_points"
        case summary
        case dividendInfo = "dividend_info"
        case degraded
        case asOf = "as_of"
        case reportingCurrency = "reporting_currency"
        case currencyMixed = "currency_mixed"
    }

    /// No quarter at all: the server's summary is then all zeros — "0.0% yield, share count
    /// unchanged", a fabricated returns-nothing verdict. Never cached, and the ViewModel
    /// maps it to no card.
    var isEmptyPayload: Bool {
        dataPoints.isEmpty
    }

    /// The quarterly cash-flow FETCH failed (an FMP 429/5xx or a malformed answer — the
    /// server's "cash_flow" reason). Every point then arrives with `cash_flow_reported:
    /// false` and 0.0 placeholders, and the summary is a fabricated 0% / "Low" verdict,
    /// even though `dataPoints` is not empty: an outage to retry, not a card to draw.
    /// EXACTLY "cash_flow" — never "cash_flow_row" / "cash_flow_statement_missing", which
    /// describe what the company has filed (a retry returns the same answer), and never any
    /// other leg ("market_cap", "annual_ratios" still leave a valid chart).
    var cashFlowLegFailed: Bool {
        (degraded ?? []).contains("cash_flow")
    }

    func toDisplayModel() -> SignalOfConfidenceSectionData {
        let points = dataPoints.map { $0.toDisplayPoint() }

        var summaryModel = SignalOfConfidenceSummary(
            totalYield: summary.totalYield,
            dividendYield: summary.dividendYield,
            buybackYield: summary.buybackYield,
            shareCountChange: summary.shareCountChange,
            // Fall back to the dividend block for an older backend, then to .low.
            buybackStatus: summary.buybackStatus.flatMap(BuybackStatus.init(rawValue:))
                ?? dividendInfo.flatMap { BuybackStatus(rawValue: $0.buybackStatus) }
                ?? .low
        )
        // Assigned after construction so the memberwise init (and every preview) is unchanged.
        summaryModel.shareCountChangeKnown = summary.shareCountChangeKnown ?? true
        summaryModel.yieldsKnown = summary.yieldsKnown ?? true
        // 2026-12-21 (SOC-IOS-3): with no quarter of measured cash (a cash-flow statement that
        // matched no displayed quarter) every yield is a 0.0 placeholder — unknown, never a
        // measured "0.0%" graded "Low". The server now says so itself; this holds for a cached
        // or older answer too.
        if !points.contains(where: { $0.cashFlowReported }) {
            summaryModel.yieldsKnown = false
        }
        summaryModel.shareCountChangeFrom = summary.shareCountChangeFrom
        summaryModel.shareCountChangeTo = summary.shareCountChangeTo

        var divInfo: DividendInfo? = nil
        if let dto = dividendInfo {
            let dateFormatter = DateFormatter()
            dateFormatter.dateFormat = "yyyy-MM-dd"
            dateFormatter.locale = Locale(identifier: "en_US_POSIX")
            // The DEVICE zone — matches the device-local DISPLAY formatter in DividendInfo
            // (formattedExDividendDate / formattedPaymentDate) so the round-trip renders the
            // same day everywhere (see EarningsDTO). 2026-12-21 (EARN-IOS-2): both sides now
            // SET the Gregorian calendar and the zone (`.autoupdatingCurrent`), never UTC on
            // one side only.
            dateFormatter.calendar = Calendar(identifier: .gregorian)
            dateFormatter.timeZone = .autoupdatingCurrent

            let exDate = dto.exDividendDate.flatMap { dateFormatter.date(from: $0) }
            let payDate = dto.paymentDate.flatMap { dateFormatter.date(from: $0) }

            let yieldStatus = DividendYieldStatus(rawValue: dto.status) ?? .fair
            let bbStatus = BuybackStatus(rawValue: dto.buybackStatus) ?? .low

            var info = DividendInfo(
                exDividendDate: exDate,
                paymentDate: payDate,
                // 0.0 means the backend had too little history to average, not that the
                // average IS zero — mapped to nil so the card renders an em dash rather
                // than a confident "0.00%". The wire field stays a non-Optional Double
                // because shipped builds decode it that way.
                fiveYearAvgYield: dto.fiveYearAvgYield > 0 ? dto.fiveYearAvgYield : nil,
                status: yieldStatus,
                buybackStatus: bbStatus,
                annualDividends: (dto.annualDividends ?? []).map {
                    // 2026-12-22: each year in its own code (a company that changed its
                    // reporting currency); an older payload names none, so the block's.
                    AnnualDividend(year: $0.year, perShare: $0.perShare,
                                   currency: $0.currency ?? dto.perShareCurrency)
                },
                perShare: dto.dividendPerShare,
                perShareYear: dto.dividendPerShareYear,
                growthPct: dto.dividendGrowthPct,
                growthYears: dto.dividendGrowthYears
            )
            // The window the average really spans; nil (older backend) keeps "5Y".
            info.avgYieldWindowLabel = dto.avgYieldWindow
            // 2026-12-21 (SOC-IOS-1): per-share amounts in their own currency, never "$".
            // 2026-12-22: the headline is the newest year's amount, so its OWN year's code: a
            // company that changed its reporting currency has no one code for every year.
            info.perShareCurrency = (dto.annualDividends ?? [])
                .last(where: { $0.year == dto.dividendPerShareYear })?.currency
                ?? dto.perShareCurrency
            divInfo = info
        }

        var section = SignalOfConfidenceSectionData(
            dataPoints: points,
            summary: summaryModel,
            dividendInfo: divInfo
        )
        // 2026-12-21 (SOC-IOS-1): the amounts' currency, assigned so `init` stays unchanged.
        section.reportingCurrency = reportingCurrency
        // 2026-12-22: amounts in two currencies print no symbol; nil (older payload) = false.
        section.currencyMixed = currencyMixed ?? false
        return section
    }
}

// MARK: - Holders DTOs

private enum HoldersISODateFormatter {
    static let shared: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd"
        f.locale = Locale(identifier: "en_US_POSIX")
        return f
    }()
}

struct HoldersResponseDTO: nonisolated Codable {
    let symbol: String
    let shareholderBreakdown: ShareholderBreakdownDTO
    let insiderData: SmartMoneyDataDTO
    // NAMING: `hedgeFundsData` (FMP 13F institutional ownership) is shown in the UI
    // as the "Institutions" tab — SmartMoneyTab.hedgeFunds = "Institutions".
    let hedgeFundsData: SmartMoneyDataDTO
    let congressData: SmartMoneyDataDTO
    let recentActivities: RecentActivitiesDTO
    // Congress is Pro/Max (2026-09-17). Optional so a backend predating the pair still
    // decodes; absent → unlocked, because enforcement is SERVER-side (a Free caller
    // receives `congress_data` empty) and the flag only drives the locked stub.
    let congressLocked: Bool?
    let congressTierRequired: String?
    /// Why this build is partial (an upstream leg failed). Non-empty = "show it, never keep
    /// it": `StockRepository` does not cache it and the device snapshot never persists it.
    /// Optional: an older backend omits it.
    let degraded: [String]?
    /// When the server BUILT this payload (ISO-8601, UTC) — see `EarningsDTO.asOf`.
    let asOf: String?

    enum CodingKeys: String, CodingKey {
        case symbol
        case shareholderBreakdown = "shareholder_breakdown"
        case insiderData = "insider_data"
        case hedgeFundsData = "hedge_funds_data"
        case congressData = "congress_data"
        case recentActivities = "recent_activities"
        case congressLocked = "congress_locked"
        case congressTierRequired = "congress_tier_required"
        case degraded
        case asOf = "as_of"
    }

    /// True when the server said this build is partial.
    var isDegraded: Bool {
        !(degraded ?? []).isEmpty
    }

    func toDisplayModel() -> HoldersData {
        return HoldersData(
            shareholderBreakdown: shareholderBreakdown.toDisplayModel(),
            insiderData: insiderData.toDisplayModel(),
            hedgeFundsData: hedgeFundsData.toDisplayModel(),
            congressData: congressData.toDisplayModel(),
            recentActivities: recentActivities.toDisplayModel(),
            isCongressLocked: congressLocked ?? false,
            congressTierRequired: congressTierRequired
        )
    }
}

struct ShareholderBreakdownDTO: nonisolated Codable {
    let insidersPercent: Double
    let institutionsPercent: Double
    let publicOtherPercent: Double
    let topHolders: [InstitutionalHolderDTO]
    let top10Owners: Top10OwnersDTO
    // `pe_known`-style companion flag: an implausible 13F aggregate (AAPL read
    // "Institutions 100.0% / Public 0.0%") is UNKNOWN. The two floats above stay
    // non-Optional (shipped builds decode a plain Double) and carry 0.0 placeholders
    // when this is true. Optional so a backend predating the flag still decodes.
    let institutionsUnknown: Bool?
    // The same for the insiders: no usable share-count row (Berkshire, NuScale). Their 0.0 is a
    // placeholder then, and the public's share, worked out from it, holds them too.
    let insidersUnknown: Bool?

    enum CodingKeys: String, CodingKey {
        case insidersPercent = "insiders_percent"
        case institutionsPercent = "institutions_percent"
        case publicOtherPercent = "public_other_percent"
        case topHolders = "top_holders"
        case top10Owners = "top_10_owners"
        case institutionsUnknown = "institutions_unknown"
        case insidersUnknown = "insiders_unknown"
    }

    func toDisplayModel() -> ShareholderBreakdown {
        return ShareholderBreakdown(
            insidersPercent: insidersPercent,
            institutionsPercent: institutionsPercent,
            publicOtherPercent: publicOtherPercent,
            institutionsUnknown: institutionsUnknown ?? false,
            insidersUnknown: insidersUnknown ?? false,
            topHolders: topHolders.map { $0.toDisplayModel() },
            top10Owners: top10Owners.toDisplayModel()
        )
    }
}

struct InstitutionalHolderDTO: nonisolated Codable {
    let name: String
    let sharesHeld: Double
    let percentOwnership: Double
    let changePercent: Double?

    enum CodingKeys: String, CodingKey {
        case name
        case sharesHeld = "shares_held"
        case percentOwnership = "percent_ownership"
        case changePercent = "change_percent"
    }

    func toDisplayModel() -> InstitutionalHolder {
        return InstitutionalHolder(
            name: name,
            sharesHeld: sharesHeld,
            percentOwnership: percentOwnership,
            changePercent: changePercent
        )
    }
}

struct Top10OwnersDTO: nonisolated Codable {
    let institutions: [TopInstitutionDTO]
    let insiders: [TopInsiderDTO]

    func toDisplayModel() -> Top10OwnersData {
        return Top10OwnersData(
            institutions: institutions.map { $0.toDisplayModel() },
            insiders: insiders.map { $0.toDisplayModel() }
        )
    }
}

struct TopInstitutionDTO: nonisolated Codable {
    let rank: Int
    let name: String
    let category: String
    let valueInBillions: Double
    let percentOwnership: Double

    enum CodingKeys: String, CodingKey {
        case rank, name, category
        case valueInBillions = "value_in_billions"
        case percentOwnership = "percent_ownership"
    }

    func toDisplayModel() -> TopInstitution {
        return TopInstitution(
            rank: rank,
            name: name,
            category: category,
            valueInBillions: valueInBillions,
            percentOwnership: percentOwnership
        )
    }
}

struct TopInsiderDTO: nonisolated Codable {
    let rank: Int
    let name: String
    let title: String
    let valueInMillions: Double
    let percentOwnership: Double

    enum CodingKeys: String, CodingKey {
        case rank, name, title
        case valueInMillions = "value_in_millions"
        case percentOwnership = "percent_ownership"
    }

    func toDisplayModel() -> TopInsider {
        return TopInsider(
            rank: rank,
            name: name,
            title: title,
            valueInMillions: valueInMillions,
            percentOwnership: percentOwnership
        )
    }
}

// MARK: - Smart Money DTOs

struct DailyPricePointDTO: nonisolated Codable {
    let date: String
    let price: Double

    func toDisplayModel() -> DailyPricePoint {
        return DailyPricePoint(date: date, price: price)
    }
}

struct SmartMoneyDataDTO: nonisolated Codable {
    let tab: String
    let priceData: [StockPriceDataPointDTO]
    let dailyPrices: [DailyPricePointDTO]?
    let flowData: [SmartMoneyFlowDataPointDTO]
    let summary: SmartMoneyFlowSummaryDTO
    // true when the backend's fetch for this tab FAILED (Insider, 2026-10-03). Optional:
    // older backends and cached rows omit it.
    let unavailable: Bool?

    enum CodingKeys: String, CodingKey {
        case tab
        case priceData = "price_data"
        case dailyPrices = "daily_prices"
        case flowData = "flow_data"
        case summary, unavailable
    }

    func toDisplayModel() -> SmartMoneyData {
        let smartTab: SmartMoneyTab
        switch tab {
        case "Insider": smartTab = .insider
        case "Institutions": smartTab = .hedgeFunds
        case "Congress": smartTab = .congress
        default: smartTab = .insider
        }

        // Hedge-fund (13F) and insider (Form 4) flow are denominated in SHARES
        // — both report exact share counts. Congress is dollars (STOCK Act
        // discloses only dollar ranges, no shares).
        let flowUnit: SmartMoneyFlowUnit =
            (smartTab == .hedgeFunds || smartTab == .insider) ? .shares : .dollars
        return SmartMoneyData(
            tab: smartTab,
            priceData: priceData.map { $0.toDisplayModel() },
            dailyPrices: (dailyPrices ?? []).map { $0.toDisplayModel() },
            flowData: flowData.map { $0.toDisplayModel() },
            summary: summary.toDisplayModel(unit: flowUnit),
            isUnavailable: unavailable == true
        )
    }
}

struct StockPriceDataPointDTO: nonisolated Codable {
    let month: String
    let price: Double

    func toDisplayModel() -> StockPriceDataPoint {
        return StockPriceDataPoint(month: month, price: price)
    }
}

struct SmartMoneyFlowDataPointDTO: nonisolated Codable {
    let buyVolume: Double
    let sellVolume: Double
    let month: String
    let hasActivity: Bool?
    // Real 13F signals for the hedge-fund chart (nil for insider/congress and
    // legacy reports). netFlow is the real net share change; the counts are how
    // many institutions added vs trimmed.
    let netFlow: Double?
    let buyersCount: Int?
    let sellersCount: Int?

    enum CodingKeys: String, CodingKey {
        case month
        case buyVolume = "buy_volume"
        case sellVolume = "sell_volume"
        case hasActivity = "has_activity"
        case netFlow = "net_flow"
        case buyersCount = "buyers_count"
        case sellersCount = "sellers_count"
    }

    func toDisplayModel() -> SmartMoneyFlowDataPoint {
        return SmartMoneyFlowDataPoint(
            month: month,
            buyVolume: buyVolume,
            sellVolume: sellVolume,
            hasActivity: hasActivity ?? (buyVolume > 0 || sellVolume > 0),
            netShares: netFlow,
            buyersCount: buyersCount,
            sellersCount: sellersCount
        )
    }
}

struct SmartMoneyFlowSummaryDTO: nonisolated Codable {
    let totalNetFlow: Double
    let totalBuy: Double?
    let totalSell: Double?
    let isPositive: Bool
    let periodDescription: String
    /// Dollar totals, sent for the INSIDER tab only. When present they are the VERDICT
    /// (see `SmartMoneyFlowSummary`); the bars stay in `totalNetFlow`'s unit. Optional so
    /// an older backend simply keeps the previous share-denominated badge.
    let netFlowUsdMillions: Double?
    let totalBuyUsdMillions: Double?
    let totalSellUsdMillions: Double?
    /// True when those dollars include a trade valued at its close (no price on the filing).
    let usdEstimated: Bool?

    enum CodingKeys: String, CodingKey {
        case totalNetFlow = "total_net_flow"
        case totalBuy = "total_buy"
        case totalSell = "total_sell"
        case isPositive = "is_positive"
        case periodDescription = "period_description"
        case netFlowUsdMillions = "net_flow_usd_millions"
        case totalBuyUsdMillions = "total_buy_usd_millions"
        case totalSellUsdMillions = "total_sell_usd_millions"
        case usdEstimated = "usd_estimated"
    }

    func toDisplayModel(unit: SmartMoneyFlowUnit = .dollars) -> SmartMoneyFlowSummary {
        return SmartMoneyFlowSummary(
            totalNetFlow: totalNetFlow,
            totalBuy: totalBuy ?? 0,
            totalSell: totalSell ?? 0,
            isPositive: isPositive,
            periodDescription: periodDescription,
            unit: unit,
            // Non-finite is dropped rather than propagated: a NaN here would make the
            // badge read "nan" and poison every comparison it feeds.
            netFlowUsdMillions: netFlowUsdMillions.finiteOrNil,
            totalBuyUsdMillions: totalBuyUsdMillions.finiteOrNil,
            totalSellUsdMillions: totalSellUsdMillions.finiteOrNil,
            usdEstimated: usdEstimated == true
        )
    }
}

// MARK: - Recent Activities DTOs

struct RecentActivitiesDTO: nonisolated Codable {
    let institutionalFlowSummary: RecentActivitiesFlowSummaryDTO
    let institutionalActivities: [InstitutionalActivityDTO]
    let insiderActivities: InsiderActivitiesDataDTO
    let congressActivities: CongressActivitiesDataDTO?

    enum CodingKeys: String, CodingKey {
        case institutionalFlowSummary = "institutional_flow_summary"
        case institutionalActivities = "institutional_activities"
        case insiderActivities = "insider_activities"
        case congressActivities = "congress_activities"
    }

    func toDisplayModel() -> RecentActivitiesData {
        return RecentActivitiesData(
            institutionalFlowSummary: institutionalFlowSummary.toDisplayModel(),
            institutionalActivities: institutionalActivities.map { $0.toDisplayModel() },
            insiderActivities: insiderActivities.toDisplayModel(),
            // Honest-empty on the (backend-prevented) absence of the field —
            // never fabricated sample congress trades for the current ticker.
            congressActivities: congressActivities?.toDisplayModel() ?? CongressActivitiesData.empty
        )
    }
}

struct RecentActivitiesFlowSummaryDTO: nonisolated Codable {
    let periodDescription: String
    let quarterDescription: String
    let inFlowInBillions: Double
    let outFlowInBillions: Double
    // 2026-12-28. Optional: a payload from before (an older server, a page kept on this device)
    // carries only the two above, whose difference is the same net.
    let netFlowInBillions: Double?
    let institutionsAdded: Int?
    let institutionsTrimmed: Int?
    let listedHoldersOnly: Bool?

    enum CodingKeys: String, CodingKey {
        case periodDescription = "period_description"
        case quarterDescription = "quarter_description"
        case inFlowInBillions = "in_flow_in_billions"
        case outFlowInBillions = "out_flow_in_billions"
        case netFlowInBillions = "net_flow_in_billions"
        case institutionsAdded = "institutions_added"
        case institutionsTrimmed = "institutions_trimmed"
        case listedHoldersOnly = "listed_holders_only"
    }

    func toDisplayModel() -> RecentActivitiesFlowSummary {
        let hasOldPair: Bool = inFlowInBillions != 0 || outFlowInBillions != 0
        let oldNet: Double? = hasOldPair ? inFlowInBillions - outFlowInBillions : nil
        return RecentActivitiesFlowSummary(
            periodDescription: periodDescription,
            quarterDescription: quarterDescription,
            netFlowInBillions: netFlowInBillions ?? oldNet,
            institutionsAdded: institutionsAdded,
            institutionsTrimmed: institutionsTrimmed,
            listedHoldersOnly: listedHoldersOnly ?? false
        )
    }
}

struct InstitutionalActivityDTO: nonisolated Codable {
    let institutionName: String
    let category: String
    let date: String
    let changeInMillions: Double
    let changePercent: Double
    let totalHeldInBillions: Double
    // Optional so an older backend (no key) still decodes cleanly.
    let isNewPosition: Bool?

    enum CodingKeys: String, CodingKey {
        case category, date
        case institutionName = "institution_name"
        case changeInMillions = "change_in_millions"
        case changePercent = "change_percent"
        case totalHeldInBillions = "total_held_in_billions"
        case isNewPosition = "is_new_position"
    }

    func toDisplayModel() -> InstitutionalActivity {
        let parsedDate = HoldersISODateFormatter.shared.date(from: date) ?? Date()

        return InstitutionalActivity(
            institutionName: institutionName,
            category: category,
            date: parsedDate,
            changeInMillions: changeInMillions,
            changePercent: changePercent,
            totalHeldInBillions: totalHeldInBillions,
            isNewPosition: isNewPosition ?? false
        )
    }
}

struct InsiderActivitiesDataDTO: nonisolated Codable {
    let summary: InsiderActivitySummaryDTO
    let activities: [InsiderActivityDTO]
    // true when the backend's insider fetch FAILED (2026-10-03). Optional for older payloads.
    let unavailable: Bool?

    func toDisplayModel() -> InsiderActivitiesData {
        return InsiderActivitiesData(
            summary: summary.toDisplayModel(),
            activities: activities.map { $0.toDisplayModel() },
            isUnavailable: unavailable == true
        )
    }
}

struct InsiderActivitySummaryDTO: nonisolated Codable {
    let periodDescription: String
    let informativeBuysInMillions: Double
    let informativeSellsInMillions: Double
    let numBuyers: Int
    let numSellers: Int

    enum CodingKeys: String, CodingKey {
        case periodDescription = "period_description"
        case informativeBuysInMillions = "informative_buys_in_millions"
        case informativeSellsInMillions = "informative_sells_in_millions"
        case numBuyers = "num_buyers"
        case numSellers = "num_sellers"
    }

    func toDisplayModel() -> InsiderActivitySummary {
        return InsiderActivitySummary(
            periodDescription: periodDescription,
            informativeBuysInMillions: informativeBuysInMillions,
            informativeSellsInMillions: informativeSellsInMillions,
            numBuyers: numBuyers,
            numSellers: numSellers
        )
    }
}

struct InsiderActivityDTO: nonisolated Codable {
    let name: String
    let title: String
    let date: String
    let changeInMillions: Double
    let transactionType: String
    let priceAtTransaction: Double
    /// True when the price is the trade-date close because the filing showed none.
    let priceEstimated: Bool?

    enum CodingKeys: String, CodingKey {
        case name, title, date
        case changeInMillions = "change_in_millions"
        case transactionType = "transaction_type"
        case priceAtTransaction = "price_at_transaction"
        case priceEstimated = "price_estimated"
    }

    func toDisplayModel() -> InsiderActivity {
        let parsedDate = HoldersISODateFormatter.shared.date(from: date) ?? Date()

        let txType: InsiderTransactionType
        switch transactionType {
        case "Informative Buy": txType = .informativeBuy
        case "Informative Sell": txType = .informativeSell
        case "Uninformative Buy": txType = .uninformativeBuy
        case "Uninformative Sell": txType = .uninformativeSell
        default: txType = .uninformativeSell
        }

        return InsiderActivity(
            name: name,
            title: title,
            date: parsedDate,
            changeInMillions: changeInMillions,
            transactionType: txType,
            priceAtTransaction: priceAtTransaction,
            priceEstimated: priceEstimated == true
        )
    }
}

// MARK: - Congress DTOs

struct CongressActivitiesDataDTO: nonisolated Codable {
    let summary: CongressActivitySummaryDTO
    let activities: [CongressActivityDTO]

    func toDisplayModel() -> CongressActivitiesData {
        return CongressActivitiesData(
            summary: summary.toDisplayModel(),
            activities: activities.map { $0.toDisplayModel() }
        )
    }
}

struct CongressActivitySummaryDTO: nonisolated Codable {
    let periodDescription: String
    /// The first trade day the totals count; nil from a server that does not say it.
    let windowStart: String?
    let totalBuysInMillions: Double
    let totalSellsInMillions: Double
    let numBuyers: Int
    let numSellers: Int

    enum CodingKeys: String, CodingKey {
        case periodDescription = "period_description"
        case windowStart = "window_start"
        case totalBuysInMillions = "total_buys_in_millions"
        case totalSellsInMillions = "total_sells_in_millions"
        case numBuyers = "num_buyers"
        case numSellers = "num_sellers"
    }

    func toDisplayModel() -> CongressActivitySummary {
        return CongressActivitySummary(
            periodDescription: periodDescription,
            windowStart: windowStart.flatMap { HoldersISODateFormatter.shared.date(from: $0) },
            totalBuysInMillions: totalBuysInMillions,
            totalSellsInMillions: totalSellsInMillions,
            numBuyers: numBuyers,
            numSellers: numSellers
        )
    }
}

struct CongressActivityDTO: nonisolated Codable {
    let name: String
    let role: String
    let date: String
    let changeInMillions: Double
    let amountRange: String
    let amountRangeMaxMillions: Double
    let owner: String
    let transactionType: String
    let priceAtTransaction: Double

    enum CodingKeys: String, CodingKey {
        case name, role, date, owner
        case changeInMillions = "change_in_millions"
        case amountRange = "amount_range"
        case amountRangeMaxMillions = "amount_range_max_millions"
        case transactionType = "transaction_type"
        case priceAtTransaction = "price_at_transaction"
    }

    func toDisplayModel() -> CongressActivity {
        let parsedDate = HoldersISODateFormatter.shared.date(from: date) ?? Date()

        return CongressActivity(
            name: name,
            role: role,
            date: parsedDate,
            changeInMillions: changeInMillions,
            amountRange: amountRange,
            amountRangeMaxMillions: amountRangeMaxMillions,
            owner: owner,
            transactionType: transactionType,
            priceAtTransaction: priceAtTransaction
        )
    }
}

// MARK: - Mock Repository for Previews

#if DEBUG
@MainActor
final class MockStockRepository: StockRepositoryProtocol {
    func getETFDetail(symbol: String, range: String, interval: String?) async throws -> ETFDetailResponseDTO {
        throw APIError.networkError(NSError(domain: "Mock", code: 0))
    }

    func getCommodityDetail(symbol: String, range: String, interval: String?) async throws -> CommodityDetailResponseDTO {
        throw APIError.networkError(NSError(domain: "Mock", code: 0))
    }

    func getCommodityQuote(symbol: String, range: String?, interval: String?) async throws -> CommodityQuoteResponseDTO {
        throw APIError.networkError(NSError(domain: "Mock", code: 0))
    }

    func getETFQuote(symbol: String, range: String?, interval: String?) async throws -> ETFQuoteResponseDTO {
        throw APIError.networkError(NSError(domain: "Mock", code: 0))
    }

    func getIndexQuote(symbol: String, range: String?, interval: String?) async throws -> IndexQuoteResponse {
        throw APIError.networkError(NSError(domain: "Mock", code: 0))
    }

    func getIndexCore(symbol: String, range: String, interval: String?) async throws -> IndexCoreResponseDTO {
        throw APIError.networkError(NSError(domain: "Mock", code: 0))
    }

    func getETFCore(symbol: String, range: String, interval: String?) async throws -> ETFCoreResponseDTO {
        throw APIError.networkError(NSError(domain: "Mock", code: 0))
    }

    func getCommodityCore(symbol: String, range: String, interval: String?) async throws -> CommodityCoreResponseDTO {
        throw APIError.networkError(NSError(domain: "Mock", code: 0))
    }

    func getCryptoCore(symbol: String, range: String, interval: String?) async throws -> CryptoCoreResponseDTO {
        throw APIError.networkError(NSError(domain: "Mock", code: 0))
    }

    func getChartHistory(asset: ChartHistoryAsset, symbol: String, interval: String, before: String, limit: Int?, extendedHours: Bool) async throws -> ChartHistoryResponse {
        // Previews have no older history: an exhausted page, never invented bars.
        ChartHistoryResponse(symbol: symbol, interval: interval, bars: [], hasMore: false, settledThrough: nil, reachedStart: false)
    }

    func getCryptoChart(symbol: String, range: String, interval: String?) async throws -> StockChartResponse {
        throw APIError.networkError(NSError(domain: "Mock", code: 0))
    }

    func getAssetChart(asset: ChartHistoryAsset, symbol: String, range: String, interval: String?) async throws -> StockChartResponse {
        throw APIError.networkError(NSError(domain: "Mock", code: 0))
    }


    func searchStocks(query: String, limit: Int) async throws -> [StockSearchResult] {
        [
            StockSearchResult(ticker: "AAPL", companyName: "Apple Inc.", exchange: "NASDAQ", sector: "Technology", logoUrl: nil, type: "stock"),
            StockSearchResult(ticker: "MSFT", companyName: "Microsoft Corp.", exchange: "NASDAQ", sector: "Technology", logoUrl: nil, type: "stock")
        ]
    }

    func getStockOverview(ticker: String, range: String, interval: String? = nil, extendedHours: Bool = false) async throws -> StockOverviewResponseDTO {
        // Mock: just throw so ViewModel falls back to sample data
        throw URLError(.badServerResponse)
    }

    func getStockOverviewCore(ticker: String, range: String, interval: String? = nil, extendedHours: Bool = false) async throws -> StockOverviewCoreResponseDTO {
        // Mock: throw so the core-first path is a no-op (VM still loads the full/fallback).
        throw URLError(.badServerResponse)
    }

    func getStock(ticker: String) async throws -> StockDetail {
        StockDetail(
            ticker: ticker,
            companyName: "Apple Inc.",
            exchange: "NASDAQ",
            sector: "Technology",
            industry: "Consumer Electronics",
            description: "Apple Inc. designs, manufactures, and markets smartphones, personal computers...",
            website: "apple.com",
            logoUrl: nil,
            marketCap: 3_000_000_000_000,
            price: 175.50,
            change: 2.35,
            changePercent: 1.36,
            volume: 50_000_000,
            avgVolume: 55_000_000,
            high52Week: 199.62,
            low52Week: 124.17,
            beta: 1.25,
            lastDiv: 0.24,
            ceo: "Tim Cook",
            fullTimeEmployees: 161000,
            country: "US",
            city: "Cupertino",
            state: "CA",
            ipoDate: "1980-12-12",
            dcf: 185.00
        )
    }

    func getStockQuote(ticker: String) async throws -> StockQuote {
        StockQuote(
            ticker: ticker,
            price: 175.50,
            change: 2.35,
            changePercent: 1.36,
            open: 173.15,
            high: 176.20,
            low: 172.80,
            previousClose: 173.15,
            volume: 50_000_000,
            timestamp: Int(Date().timeIntervalSince1970),
            eps: 6.75,
            pe: 26.0,
            sharesOutstanding: 15_638_000_000,
            avgVolume: 55_000_000,
            marketCap: 2_740_000_000_000,
            yearHigh: 199.62,
            yearLow: 164.08
        )
    }

    func getStockNews(ticker: String, limit: Int, offset: Int) async throws -> TickerNewsFeedResponse {
        // One page: anything deeper is the end of the feed.
        guard offset <= 0 else {
            return TickerNewsFeedResponse(
                articles: [], ticker: ticker, cached: true, cacheAgeSeconds: 0,
                offset: offset, hasMore: false
            )
        }
        return TickerNewsFeedResponse(
            articles: [
                StockNewsArticle(
                    id: "1",
                    title: "Apple Reports Strong Q4 Earnings",
                    summary: "Apple exceeded analyst expectations...",
                    summaryBullets: [
                        "Apple beat Wall Street estimates with strong iPhone and Services revenue growth",
                        "Services segment reached all-time high, signaling successful diversification",
                        "Management guided for continued growth despite broader economic uncertainty"
                    ],
                    source: "Reuters",
                    publishedAt: ISO8601DateFormatter().string(from: Date()),
                    url: "https://example.com/news/1",
                    imageUrl: nil,
                    sentiment: "bullish",
                    sentimentConfidence: 85,
                    relatedTickers: ["AAPL"],
                    aiProcessed: true
                )
            ],
            ticker: ticker,
            cached: true,
            cacheAgeSeconds: 0,
            offset: 0,
            hasMore: false
        )
    }

    func enrichStockNews(ticker: String, articleIds: [String]) async throws -> EnrichStockNewsResponse {
        EnrichStockNewsResponse(articles: [], ticker: ticker)
    }

    func getStockChart(ticker: String, range: String, interval: String? = nil, extendedHours: Bool = false) async throws -> StockChartResponse {
        StockChartResponse(
            symbol: ticker,
            prices: [
                StockPricePoint(date: "2024-01-01", close: 170.0, open: 168.0, high: 171.0, low: 167.0, volume: 50_000_000),
                StockPricePoint(date: "2024-01-02", close: 172.0, open: 170.0, high: 173.0, low: 169.0, volume: 48_000_000),
                StockPricePoint(date: "2024-01-03", close: 175.0, open: 172.0, high: 176.0, low: 171.0, volume: 52_000_000)
            ]
        )
    }

    func getAnalystAnalysis(ticker: String) async throws -> AnalystAnalysisDTO {
        throw URLError(.badServerResponse)
    }

    func getSentimentAnalysis(ticker: String) async throws -> SentimentAnalysisDTO {
        throw URLError(.badServerResponse)
    }

    func getTechnicalAnalysis(ticker: String) async throws -> TechnicalAnalysisDTO {
        throw URLError(.badServerResponse)
    }

    func getTechnicalAnalysisDetail(ticker: String) async throws -> TechnicalAnalysisDetailDTO {
        throw URLError(.badServerResponse)
    }

    func getChartEvents(ticker: String) async throws -> ChartEventDates {
        ChartEventDates(earningsDates: ["2024-01-25", "2024-04-25", "2024-07-25", "2024-10-31"],
                        dividendDates: ["2024-02-09", "2024-05-10", "2024-08-12", "2024-11-01"])
    }

    func getEarnings(ticker: String) async throws -> EarningsDTO {
        throw URLError(.badServerResponse)
    }

    func getGrowth(ticker: String) async throws -> GrowthResponseDTO {
        throw URLError(.badServerResponse)
    }

    func getProfitPower(ticker: String) async throws -> ProfitPowerResponseDTO {
        throw URLError(.badServerResponse)
    }

    func getRevenueBreakdown(ticker: String) async throws -> RevenueBreakdownDTO {
        throw URLError(.badServerResponse)
    }

    func getHealthCheck(ticker: String) async throws -> HealthCheckResponseDTO {
        throw URLError(.badServerResponse)
    }

    func getSignalOfConfidence(ticker: String) async throws -> SignalOfConfidenceResponseDTO {
        throw URLError(.badServerResponse)
    }

    func getHolders(ticker: String) async throws -> HoldersResponseDTO {
        throw URLError(.badServerResponse)
    }
}
#endif
