//
//  SearchViewModel.swift
//  ios
//
//  ViewModel for the universal search screen.
//
//  ⚠️ `results` used to be called `recentSearches`, and that name WAS the bug. It only ever held
//  the live API results — reassigned on every debounced keystroke and emptied the instant the
//  field went blank — while `RecentSearchesSection` rendered it under a "Recent Searches"
//  heading. So the section could only ever say "No recent searches" at rest, and no ticker or
//  question was recorded anywhere. Live results and history are now two different things:
//  `results` here, and `SearchHistoryStore.shared.entries` for the real history.
//

import Combine
import Foundation
import OSLog

@MainActor
final class SearchViewModel: ObservableObject {
    // MARK: - Published Properties
    @Published var searchText: String = ""
    /// Live results for the CURRENT query. Empty whenever the field is empty.
    @Published var results: [SearchResultItem] = []
    /// The text `results` answer. nil until a search has finished, and again after a failed one:
    /// only a finished search may say that it found nothing.
    @Published private(set) var answeredQuery: String?
    @Published var isLoading: Bool = false
    @Published var error: String?

    /// Whether this screen also searches Wiser's own content. Only Wiser's door does.
    let searchesLearn: Bool
    /// Wiser's lessons, Money Moves, books and cores for the text typed NOW. Matched on the phone,
    /// so they never wait for the company search. Empty on every other door.
    @Published private(set) var learnHits: [LearnSearchHit] = []

    // MARK: - Navigation
    @Published var selectedSearchSelection: SearchSelection?
    @Published var openedArticle: MoneyMoveArticle?
    @Published var openedBook: LibraryBook?
    @Published var openedCore: NarratedCoreRoute?

    // MARK: - Dependencies
    private let stockRepository: StockRepository
    private let history: SearchHistoryStore
    private let trending: SearchTrendingStore

    private static let log = Logger(subsystem: "com.phan.caydex", category: "search")

    // Debounce support for live search
    private var searchTask: Task<Void, Never>?
    private var cancellables = Set<AnyCancellable>()

    private var learnIndex = LearnSearchIndex()
    /// Whether Wiser has rows for `answeredQuery`, the text a "Nothing found" would name.
    private var learnFindsAnsweredQuery = false

    // MARK: - Initialization
    init(
        searchesLearn: Bool = false,
        stockRepository: StockRepository? = nil,
        history: SearchHistoryStore? = nil,
        trending: SearchTrendingStore? = nil
    ) {
        self.searchesLearn = searchesLearn
        self.stockRepository = stockRepository ?? .shared
        self.history = history ?? .shared
        self.trending = trending ?? .shared

        // Starter questions shown as chips in the empty state → tapped, they seed a Cay AI
        // conversation (handled in SearchView), turning the empty search into a lightweight
        // AI discovery hub.

        // Live debounced search as the user types.
        $searchText
            .debounce(for: .milliseconds(300), scheduler: RunLoop.main)
            .removeDuplicates()
            .sink { [weak self] query in
                guard let self else { return }
                let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
                if trimmed.isEmpty {
                    // Clears the RESULTS only. History is durable and owned by
                    // SearchHistoryStore — emptying the field must not erase it, which is
                    // precisely what the old shared array did. A search still on its way is
                    // dropped with them: nobody waits for its answer or its failure any more.
                    self.searchTask?.cancel()
                    self.results = []
                    self.answeredQuery = nil
                    self.error = nil
                    self.isLoading = false
                    return
                }
                self.searchTask?.cancel()
                self.searchTask = Task { [weak self] in
                    await self?.performSearchAsync()
                }
            }
            .store(in: &cancellables)

        if searchesLearn { matchLearnContent() }
    }

    // MARK: - Wiser content

    /// Matching runs here only: on each letter, and when the content itself changed. Never from
    /// the view, which redraws far more often.
    private func matchLearnContent() {
        $searchText
            .removeDuplicates()
            .sink { [weak self] text in
                guard let self else { return }
                self.learnHits = self.learnIndex.hits(for: text)
            }
            .store(in: &cancellables)

        $answeredQuery
            .removeDuplicates()
            .sink { [weak self] query in
                guard let self else { return }
                self.learnFindsAnsweredQuery = !self.learnIndex.hits(for: query ?? "").isEmpty
            }
            .store(in: &cancellables)

        // An article or a lesson that arrives from the server while the screen is open.
        JourneyContentStore.shared.$revision.dropFirst()
            .merge(with: MoneyMovesContentStore.shared.$revision.dropFirst())
            .sink { [weak self] _ in self?.rebuildLearnIndex() }
            .store(in: &cancellables)
    }

    /// Reads what Wiser has. Both stores are normally filled long before this screen opens.
    func loadLearnContent() async {
        guard searchesLearn else { return }
        await JourneyContentStore.shared.bundledContentLoaded()
        await MoneyMovesContentStore.shared.bundledContentLoaded()
        rebuildLearnIndex()
    }

    private func rebuildLearnIndex() {
        learnIndex = LearnSearchIndex(entries: LearnSearchContent.entries())
        learnFindsAnsweredQuery = !learnIndex.hits(for: answeredQuery ?? "").isEmpty
        learnHits = learnIndex.hits(for: searchText)
    }

    /// "Nothing found" speaks for the whole screen, so the company part is left out when Wiser has
    /// rows for the text typed now, or had some for the text that line would name.
    var showsCompanyResults: Bool {
        nothingFoundFor == nil || (learnHits.isEmpty && !learnFindsAnsweredQuery)
    }

    /// Opens an article, a book or a core over the results. A lesson opens on the Journey, which
    /// Wiser itself shows once this screen has closed.
    ///
    /// Nothing is recorded: Recent Searches and "Trending searches" are lists of tickers.
    func openLearnHit(_ hit: LearnSearchHit) {
        switch hit.target {
        case .lesson:
            break
        case .moneyMove(let slug):
            openedArticle = MoneyMovesContentStore.shared.article(forSlug: slug)
        case .book(let order):
            openedBook = LibraryBook.sampleData.first { $0.curriculumOrder == order }
        case .core(let order, let number):
            openedCore = NarratedCoreRoute(curriculumOrder: order, coreNumber: number)
        }
    }

    // MARK: - Search Actions

    /// Called when the user submits the field (return key).
    func performSearch() {
        guard !searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        searchTask?.cancel()
        searchTask = Task { [weak self] in
            await self?.performSearchAsync()
        }
    }

    private func performSearchAsync() async {
        let query = searchText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else { return }

        isLoading = true
        error = nil

        do {
            let stocks = try await stockRepository.searchStocks(query: query, limit: 10)
            // Overtaken by the next letter: the search that replaced this one owns the screen.
            guard !Task.isCancelled else { return }
            results = stocks.map(Self.resultItem(from:))
            answeredQuery = query
        } catch {
            // The same, for the failure a cancelled request ends in. It used to raise an empty
            // warning box and put the spinner out while the next search was still running.
            guard !Task.isCancelled else { return }
            Self.log.error("search failed — \(type(of: error), privacy: .public): \(error.localizedDescription, privacy: .public)")
            results = []
            answeredQuery = nil
            let appError = AppError.from(error)
            self.error = appError.isCancellation ? nil : appError.message
        }

        isLoading = false
    }

    /// The text a finished search found nothing for, else nil. Like the rows, it stays until the
    /// next answer arrives, so it does not blink between two letters; it names its own text, so
    /// it is true meanwhile.
    var nothingFoundFor: String? {
        results.isEmpty ? answeredQuery : nil
    }

    private static func resultItem(from stock: StockSearchResult) -> SearchResultItem {
        let resultType: SearchResultType
        let subtitle: String
        switch stock.type {
        case "crypto":
            resultType = .crypto
            subtitle = "Crypto"
        case "etf":
            resultType = .etf
            subtitle = "ETF"
        case "fund":
            resultType = .etf   // Funds share the ETF icon.
            subtitle = "Fund"
        default:
            resultType = .stock
            subtitle = stock.exchange ?? stock.sector ?? "Stock"
        }
        return SearchResultItem(
            type: resultType,
            rawType: stock.type ?? "stock",
            ticker: stock.ticker,
            name: stock.companyName,
            subtitle: subtitle,
            imageName: nil,
            // Search results are deliberately NOT followable: following is account-scoped and
            // `.signInRequired` on both sides, and `WhaleService.toggleFollow` is the real
            // implementation. Making search results followable is a product decision, not a fix.
            isFollowable: false,
            isFollowing: false
        )
    }

    // MARK: - Selection

    /// Open a live result, and RECORD it.
    ///
    /// Recording here — on selection — rather than in the debounce sink is what makes the
    /// history a record of what the user chose instead of a transcript of the keyboard.
    func selectSearchResult(_ item: SearchResultItem) {
        guard let ticker = item.ticker, !ticker.isEmpty else { return }
        history.record(ticker: ticker, name: item.name, rawType: item.rawType)
        // A real search pick feeds "Trending searches" (anonymously, once a week per
        // ticker). Only HERE — never from a chip or a history row, which would feed the
        // list its own output.
        trending.recordPick(symbol: ticker, type: item.rawType)
        selectedSearchSelection = SearchSelection(symbol: ticker, type: item.rawType)
    }

    // MARK: - Trending chips

    /// The chips for the empty state. Read inside `SearchView.body`, so the `@Observable`
    /// store redraws the screen when its fetch lands.
    var trendingSections: [SearchTrendingSection] {
        trending.sections(for: .all)
    }

    func prefetchTrending() async {
        await trending.prefetch()
    }

    /// Open a trending chip. Recorded in the user's OWN Recent list (local, like any ticker
    /// they open) — but NOT as a search pick: a chip tap counting towards the chips is the
    /// feedback loop the list must not have.
    func openTrendingItem(_ item: SearchTrendingItem) {
        history.record(ticker: item.symbol, name: item.name, rawType: item.type)
        selectedSearchSelection = item.selection
    }

    /// Re-open a ticker straight from the history list.
    ///
    /// `rawType` is carried on the entry so this rebuilds the SAME selection the live result
    /// produced; defaulting it to "stock" would reopen a crypto or an ETF as a stock.
    func openHistoryEntry(_ entry: SearchHistoryEntry) {
        guard entry.kind == .ticker else { return }
        selectedSearchSelection = SearchSelection(symbol: entry.text, type: entry.rawType ?? "stock")
    }

    // MARK: - History

    func removeHistoryEntry(_ entry: SearchHistoryEntry) {
        history.remove(entry)
    }

    func clearAllHistory() {
        history.clearAll()
    }

    /// Dismiss error after the user acknowledges it.
    func dismissError() {
        error = nil
    }
}
