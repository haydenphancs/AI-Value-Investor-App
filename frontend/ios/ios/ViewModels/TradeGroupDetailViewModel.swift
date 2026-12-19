//
//  TradeGroupDetailViewModel.swift
//  ios
//
//  ViewModel for the Trade Group Detail screen
//

import Foundation
import SwiftUI
import Combine

@MainActor
class TradeGroupDetailViewModel: ObservableObject {
    // MARK: - Published Properties

    @Published var tradeGroup: WhaleTradeGroup
    @Published var selectedFilter: TradeFilterTab = .all
    @Published var selectedAssetNavigation: SearchSelection?
    @Published var isLoading: Bool = false
    @Published var loadError: String?
    /// A PLAN refusal (403 WHALE_FOLLOW_LOCKED) — TERMINAL. The same request can never
    /// succeed on this plan, so the retry affordance must be suppressed and the user
    /// pointed at the upgrade instead of at a button that will fail identically.
    @Published var isPlanLocked: Bool = false
    /// The server no longer has this filing (404) — TERMINAL too. Its code is the one an
    /// unknown investor gets, whose copy ("couldn't find that investor") is false here.
    @Published private(set) var isRemoved: Bool = false

    let whaleName: String
    /// nil when the feed row did not say which kind of filer this is.
    let isCongressionalWhale: Bool?

    /// Retry is offered only when the same request could answer differently.
    var canRetry: Bool { !isPlanLocked && !isRemoved }

    var headerDate: String {
        tradeGroup.headerDate(whaleIsCongressional: isCongressionalWhale)
    }

    /// Whether the rows on screen are a member of Congress's.
    var showsCongressionalTrades: Bool {
        isCongressionalWhale == true || tradeGroup.isCongressional
    }

    /// The line above the list. "all" only when every trade of the group is here and no filter
    /// is hiding any: it used to say "all 18 trades" over 34 rows, and over a filtered five.
    var countLabel: String? {
        let held = tradeGroup.trades.count
        let total = max(tradeGroup.tradeCount, held)
        let shown = filteredTrades.count
        guard held > 0 else { return nil }
        func trades(_ n: Int) -> String { n == 1 ? "1 trade" : "\(n) trades" }

        if selectedFilter != .all {
            return total > held
                ? "Showing \(shown) of the top \(trades(held)) by value"
                : "Showing \(shown) of \(trades(total))"
        }
        if total > held { return "Showing top \(held) of \(trades(total)) by value" }
        return held == 1 ? "Showing 1 trade" : "Showing all \(trades(held))"
    }

    // MARK: - Private

    private let apiClient: APIClient
    private let whaleId: String?
    private let groupId: String?
    private var loadToken = 0

    // MARK: - Computed Properties

    var filteredTrades: [WhaleTrade] {
        switch selectedFilter {
        case .all:
            return tradeGroup.trades
        case .new:
            return tradeGroup.trades.filter { $0.tradeType == .new }
        case .increased:
            return tradeGroup.trades.filter { $0.tradeType == .increased }
        case .decreased:
            return tradeGroup.trades.filter { $0.tradeType == .decreased }
        case .closed:
            return tradeGroup.trades.filter { $0.tradeType == .closed }
        }
    }

    var filterCounts: [TradeFilterTab: Int] {
        var counts: [TradeFilterTab: Int] = [:]
        counts[.all] = tradeGroup.trades.count
        counts[.new] = tradeGroup.trades.filter { $0.tradeType == .new }.count
        counts[.increased] = tradeGroup.trades.filter { $0.tradeType == .increased }.count
        counts[.decreased] = tradeGroup.trades.filter { $0.tradeType == .decreased }.count
        counts[.closed] = tradeGroup.trades.filter { $0.tradeType == .closed }.count
        return counts
    }

    /// `true` while the initial fetch is running and we still have no trades
    /// to render — used to swap the trade list for a spinner.
    var showsLoadingState: Bool {
        isLoading && tradeGroup.trades.isEmpty
    }

    // MARK: - Initialization

    /// Production path: build a placeholder group from the activity so the
    /// header renders immediately, then fetch the real trades + insights from
    /// `GET /whales/{whaleId}/trade-groups/{groupId}`.
    init(activity: WhaleTradeGroupActivity, whaleName: String, apiClient: APIClient = .shared) {
        self.tradeGroup = WhaleTradeGroup(
            id: activity.id,
            date: activity.date,
            tradeCount: activity.tradeCount,
            netAction: activity.action == .bought ? .bought : .sold,
            netAmount: 0,
            summary: activity.summary,
            insights: [],
            trades: []
        )
        self.whaleName = whaleName
        self.isCongressionalWhale = activity.category.map { $0 == .politicians }
        self.apiClient = apiClient
        self.whaleId = activity.whaleId
        self.groupId = activity.id
        self.isLoading = !activity.whaleId.isEmpty

        Task { [weak self] in await self?.loadTradeGroup() }
    }

    /// From a profile: the group is already built, so it renders at once.
    ///
    /// The profile carries at most 50 rows per group while a member's filing can hold hundreds,
    /// so a cut congressional group is completed here. A 13F group is stored at 50: asking again
    /// returns the same rows. `whaleId` also makes pull-to-refresh work, which did nothing here.
    init(
        tradeGroup: WhaleTradeGroup,
        whaleId: String? = nil,
        whaleName: String,
        isCongressionalWhale: Bool? = nil,
        apiClient: APIClient = .shared
    ) {
        self.tradeGroup = tradeGroup
        self.whaleName = whaleName
        self.isCongressionalWhale = isCongressionalWhale
        self.apiClient = apiClient
        self.whaleId = whaleId
        self.groupId = whaleId == nil ? nil : tradeGroup.id

        let isCongress = tradeGroup.isCongressional || isCongressionalWhale == true
        if whaleId != nil, isCongress, tradeGroup.tradeCount > tradeGroup.trades.count {
            Task { [weak self] in await self?.loadTradeGroup() }
        }
    }

    // MARK: - Data Loading

    func loadTradeGroup() async {
        guard let whaleId = whaleId, !whaleId.isEmpty,
              let groupId = groupId, !groupId.isEmpty else {
            isLoading = false
            return
        }

        // Pull-to-refresh or a purchase can arrive while the first load is still out; the older
        // answer must not land on top of the newer one.
        loadToken &+= 1
        let token = loadToken
        isLoading = true
        loadError = nil
        isPlanLocked = false
        isRemoved = false
        defer { if token == loadToken { isLoading = false } }

        do {
            let dto = try await apiClient.request(
                endpoint: .getWhaleTradeGroupDetail(whaleId: whaleId, groupId: groupId),
                responseType: WhaleTradeGroupDTO.self
            )
            guard token == loadToken else { return }
            self.tradeGroup = dto.toWhaleTradeGroup()
            print("[TradeGroupDetailVM] ✅ Loaded \(dto.trades.count) trades for group \(groupId)")
        } catch {
            guard token == loadToken else { return }
            let appError = AppError.from(error)
            // A pull-to-refresh whose task SwiftUI dropped: nothing failed, nobody is waiting.
            if appError.isCancellation { return }
            print("[TradeGroupDetailVM] ❌ Failed to load trade group \(groupId): \(appError.title): \(error)")
            switch appError {
            case .planUpgradeRequired:
                self.isPlanLocked = true
                // Not the server's text, which is about following: this investor may be followed.
                self.loadError = "Your plan doesn't include this investor's trades. Upgrade to see them."
            case .notFound:
                self.isRemoved = true
                self.loadError = "These trades are no longer available."
            default:
                self.loadError = appError.message
            }
        }
    }

    /// Pull-to-refresh, and the reload after a purchase. The load runs in a task of its own:
    /// SwiftUI cancels a `.refreshable` action's task while the content changes under the
    /// spinner, which would end the request with nothing shown.
    func refresh() async {
        await Task { await self.loadTradeGroup() }.value
    }

    // MARK: - Actions

    func selectFilter(_ filter: TradeFilterTab) {
        withAnimation(.easeInOut(duration: 0.2)) {
            selectedFilter = filter
        }
    }

    func viewTrade(_ trade: WhaleTrade) {
        selectedAssetNavigation = SearchSelection(symbol: trade.ticker, type: trade.assetType)
    }
}
