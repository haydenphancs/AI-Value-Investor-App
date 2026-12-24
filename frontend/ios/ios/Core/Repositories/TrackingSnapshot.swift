//
//  TrackingSnapshot.swift
//  ios
//
//  The Tracking tab's on-device snapshot: the last LIVE Holdings answer, so a cold launch
//  paints the active group's rows labelled "Updated <time>" and the live load replaces them in
//  place. The store, the owner fence and the disk rules are `AccountSnapshotStore`'s; this
//  file holds only what is Tracking's: the parts, their decode and the keep rule.
//
//  Parts — ALL captured from the SAME live load (Holdings = feed ∩ the active group's tickers,
//  so a mixed pair would filter one load's rows by another load's group):
//    • `assets`     (required) the exact `GET /tracking/assets` response bytes;
//    • `portfolios` (required) the exact `GET /portfolios` response bytes;
//    • `active`     (required) the active portfolio id, UTF-8 (`activePartBody(_:)`);
//    • `insights`   (optional) the exact `GET /portfolios/{active}/insights` bytes. Its JSON
//      `null` (fewer than the minimum holdings) is a KNOWN answer, kept apart from a failure;
//    • `kept-lines` (optional) the sparklines the screen kept from an earlier answer because
//      this one came without them (`TrackingRowCarryOver`): not response bytes, our own JSON.
//
//  ⚠️ DISPLAY-ONLY. The decoded portfolios must never be written into `PortfolioStore`:
//  `purgeTickers` / `setTickers` are whole-list PUTs, and a snapshot's membership written back
//  would delete what the user added since (data loss).
//

import Foundation
import OSLog

nonisolated private let trackingSnapshotLog = Logger(subsystem: "com.phan.caydex", category: "tracking-snapshot")

typealias TrackingSnapshotStore = AccountSnapshotStore<TrackingSnapshot>

extension AccountSnapshotConfig {
    /// `Library/Caches/TrackingSnapshot/tracking-snapshot.v1.plist`.
    nonisolated static let tracking = AccountSnapshotConfig(
        name: "tracking-snapshot",
        directoryName: "TrackingSnapshot",
        fileName: "tracking-snapshot.v1.plist",
        schemaVersion: 1,
        // `assets` holds up to WATCHLIST_MAX_ITEMS (500) rows with sparklines; the guard test
        // checks this cap against that limit.
        partCaps: [
            TrackingSnapshot.assetsPart: 4 * 1024 * 1024,
            TrackingSnapshot.portfoliosPart: 1024 * 1024,
            TrackingSnapshot.activePart: 256,
            TrackingSnapshot.insightsPart: 64 * 1024,
            // At most 50 points a row (a line and its gray tail), so 500 rows stay under it.
            TrackingSnapshot.keptLinesPart: 1024 * 1024,
        ],
        requiredParts: [TrackingSnapshot.assetsPart, TrackingSnapshot.portfoliosPart, TrackingSnapshot.activePart]
    )
}

/// The one shared instance. Memory-only in DEBUG screenshot mode (the store's init). Built on
/// the main actor, so it asks the file system nothing: the path resolves on the disk tail.
@MainActor private let trackingSnapshotStoreInstance = TrackingSnapshotStore(
    config: .tracking, persistsToDisk: true
)

extension AccountSnapshotStore where Payload == TrackingSnapshot {
    static var shared: TrackingSnapshotStore { trackingSnapshotStoreInstance }
}

/// The last live Holdings answer, mapped exactly as a live load maps it.
struct TrackingSnapshot: AccountSnapshotPayload {
    nonisolated static let assetsPart = "assets"
    nonisolated static let portfoliosPart = "portfolios"
    nonisolated static let activePart = "active"
    nonisolated static let insightsPart = "insights"
    nonisolated static let keptLinesPart = "kept-lines"

    /// The Portfolio Insights answer captured with the rows.
    enum Insights {
        /// No insights part was kept, or its bytes no longer decode: say nothing.
        case unknown
        /// The server answered for the active group: a score, or nil (too few holdings).
        case known(DiversificationScore?)
    }

    /// Every row of the feed (`toTrackedAsset()`), like `TrackingViewModel.trackedAssets`.
    let assets: [TrackedAsset]
    /// Every group, sorted by `sortOrder` like `PortfolioStore.portfolios`. Display-only.
    let portfolios: [Portfolio]
    /// The group that was active when the bodies were captured.
    let activePortfolioId: String?
    let insights: Insights

    init(assets: [TrackedAsset], portfolios: [Portfolio], activePortfolioId: String?, insights: Insights) {
        self.assets = assets
        self.portfolios = portfolios
        self.activePortfolioId = activePortfolioId
        self.insights = insights
    }

    var activePortfolio: Portfolio? {
        portfolios.first { $0.id == activePortfolioId }
    }

    /// What Holdings draws: the feed rows whose ticker is in the active group.
    var holdingsRows: [TrackedAsset] {
        Self.holdingsRows(assets: assets, portfolio: activePortfolio)
    }

    var insightsKnown: Bool {
        if case .known = insights { return true }
        return false
    }

    /// The kept score, or nil — for both "too few holdings" and `unknown` (check `insightsKnown`).
    var insightsScore: DiversificationScore? {
        if case .known(let score) = insights { return score }
        return nil
    }

    /// The same membership rule as `TrackingViewModel.filteredAssets`: uppercased tickers.
    static func holdingsRows(assets: [TrackedAsset], portfolio: Portfolio?) -> [TrackedAsset] {
        guard let portfolio else { return [] }
        let members = Set(portfolio.tickers.map { $0.uppercased() })
        return assets.filter { members.contains($0.ticker.uppercased()) }
    }

    /// The `active` part's bytes for a live `PortfolioStore.activePortfolioId`. nil → empty
    /// bytes, which no save accepts (and a nil id draws no rows, so the decision drops the file).
    nonisolated static func activePartBody(_ portfolioId: String?) -> Data {
        Data((portfolioId ?? "").utf8)
    }

    static func decode(parts: [String: Data], apiClient: APIClient) async throws -> TrackingSnapshot {
        guard let assetsBody = parts[assetsPart] else {
            throw AccountSnapshotDecodeError.missingPart(assetsPart)
        }
        guard let portfoliosBody = parts[portfoliosPart] else {
            throw AccountSnapshotDecodeError.missingPart(portfoliosPart)
        }
        guard let activeBody = parts[activePart] else {
            throw AccountSnapshotDecodeError.missingPart(activePart)
        }
        guard let activeText = String(data: activeBody, encoding: .utf8) else {
            throw AccountSnapshotDecodeError.unreadablePart(activePart)
        }
        let trimmed = activeText.trimmingCharacters(in: .whitespacesAndNewlines)
        let activeId: String? = trimmed.isEmpty ? nil : trimmed

        let feed = try await apiClient.decodeBody(TrackingFeedResponse.self, from: assetsBody)
        let list = try await apiClient.decodeBody(PortfolioListResponseDTO.self, from: portfoliosBody)
        let insights = await decodeInsights(parts[insightsPart], apiClient: apiClient)

        let kept = await decodeKeptLines(parts[keptLinesPart], apiClient: apiClient)
        let rows = TrackingRowCarryOver.rows(feed.assets.map { $0.toTrackedAsset() }, with: kept)
        let groups = list.portfolios
            .map { $0.toPortfolio() }
            .sorted { $0.sortOrder < $1.sortOrder }
        return TrackingSnapshot(assets: rows, portfolios: groups, activePortfolioId: activeId, insights: insights)
    }

    /// Puts the lines `rows` kept from an earlier answer beside the answer's own bytes, or takes
    /// the part away when there are none.
    static func setKeptLines(of rows: [TrackedAsset], in parts: inout [String: Data]) {
        parts[keptLinesPart] = nil
        let kept = TrackingRowCarryOver.keptLines(in: rows)
        guard !kept.isEmpty else { return }
        do {
            parts[keptLinesPart] = try JSONEncoder().encode(kept)
        } catch {
            // The list itself is still saved; those rows open without a line.
            let detail = "\(type(of: error)): \(error)"
            trackingSnapshotLog.warning("tracking-snapshot: \(kept.count, privacy: .public) kept line(s) could not be encoded, not saved — \(detail, privacy: .public)")
        }
    }

    private static func decodeKeptLines(
        _ body: Data?, apiClient: APIClient
    ) async -> [TrackingRowCarryOver.KeptLine] {
        guard let body else { return [] }
        do {
            return try await apiClient.decodeBody([TrackingRowCarryOver.KeptLine].self, from: body)
        } catch {
            // The rows are still good; they are drawn without those lines.
            let detail = "\(type(of: error)): \(error)"
            trackingSnapshotLog.warning("tracking-snapshot: the kept lines no longer decode, dropped — \(detail, privacy: .public)")
            return []
        }
    }

    /// do/catch, never `try?`: `try?` on a `PortfolioInsightsDTO?` decode flattens a failure
    /// into the same nil as the server's KNOWN "too few holdings" answer.
    private static func decodeInsights(_ body: Data?, apiClient: APIClient) async -> Insights {
        guard let body else { return .unknown }
        do {
            let dto = try await apiClient.decodeBody(PortfolioInsightsDTO?.self, from: body)
            // The scale this device last saw LIVE (nil before any): a kept answer on another
            // scale is not painted at launch (review b2 #11).
            let liveVersion: Int? = TrackingScoringScale.storedLiveVersion()
            return keptInsights(dto?.toDiversificationScore(), liveVersion: liveVersion)
        } catch {
            // The rows are still good; only the score is dropped.
            let detail = "\(type(of: error)): \(error)"
            trackingSnapshotLog.warning("tracking-snapshot: the kept insights no longer decode, shown as unknown — \(detail, privacy: .public)")
            return .unknown
        }
    }

    /// Keys of the insights answer that hold for ONE live response only, so they are never
    /// kept: `ask_cay_ai` (the Ask Cay AI cue follows the server's switch and the account).
    nonisolated static let liveOnlyInsightsKeys: [String] = ["ask_cay_ai"]

    /// The keep rule for a decoded insights answer — on a load from disk AND on a save:
    ///   • a score on an OLDER scale than this build's (`scoringVersion` nil = the v1 server)
    ///     is never painted: v1 read two equal holdings as 100, v2 as 29, so the kept number
    ///     would jump on the live answer. Against the BUILD's scale it is `<`, never `!=`: a
    ///     NEWER server's answer is what the server returns live, and dropping it would end
    ///     instant paint until an app update.
    ///   • once a LIVE scale is known (`liveVersion`: the last live answer's, stored on this
    ///     device by `TrackingScoringScale`), a score on any OTHER scale is not painted either
    ///     (review b2 #11). Nil (no live scale seen yet) keeps the rule above alone.
    ///     Partial on purpose: the stored scale is the last one the device SAW, so the FIRST
    ///     cold launch after a server rollback (PORTFOLIO_SCORING_V2_ENABLED off) still holds
    ///     v2 and paints the kept v2 number once, then jumps to the live v1 answer — one jump
    ///     per device, as before; no app-side signal exists before that first paint. What the
    ///     stored scale adds: later launches start the offline estimate on v1, and a kept v2
    ///     file is never painted once a live v1 answer was seen (even one that saved nothing).
    ///   • the Ask Cay AI cue is never kept (`askCayAI` = nil).
    /// A kept null (too few holdings) stays `.known(nil)`.
    static func keptInsights(_ score: DiversificationScore?, liveVersion: Int?) -> Insights {
        guard var kept = score else { return .known(nil) }
        let version: Int = kept.scoringVersion ?? 1
        if version < DiversificationBreadth.scoringVersion {
            trackingSnapshotLog.warning("tracking-snapshot: the kept insights are on score scale v\(version, privacy: .public), older than v\(DiversificationBreadth.scoringVersion, privacy: .public), shown as unknown")
            return .unknown
        }
        if let liveVersion, version != liveVersion {
            trackingSnapshotLog.warning("tracking-snapshot: the kept insights are on score scale v\(version, privacy: .public), the live scale is v\(liveVersion, privacy: .public), shown as unknown")
            return .unknown
        }
        kept.askCayAI = nil
        return .known(kept)
    }

    /// The insights part a live save may keep, and the payload to hold beside it — or nil to
    /// keep none (the next launch then reads the score as unknown). The bytes lose the live-only
    /// keys; the payload goes through `keptInsights`, the same rule as a load, with the live
    /// scale the caller just published.
    static func keptInsightsPart(body: Data, score: DiversificationScore?,
                                 liveVersion: Int?) -> (body: Data, insights: Insights)? {
        let insights = keptInsights(score, liveVersion: liveVersion)
        guard case .known = insights else { return nil }
        guard let stripped = bodyWithoutLiveOnlyKeys(body) else { return nil }
        return (body: stripped, insights: insights)
    }

    /// `body` without `liveOnlyInsightsKeys`: unchanged when it holds none of them (and for the
    /// JSON `null` answer), re-serialised when it does, nil when it is not a JSON object.
    static func bodyWithoutLiveOnlyKeys(_ body: Data) -> Data? {
        let object: Any
        do {
            object = try JSONSerialization.jsonObject(with: body, options: [.fragmentsAllowed])
        } catch {
            let detail = "\(type(of: error)): \(error)"
            trackingSnapshotLog.warning("tracking-snapshot: the insights body is not JSON, not kept — \(detail, privacy: .public)")
            return nil
        }
        if object is NSNull { return body }
        guard var fields = object as? [String: Any] else {
            trackingSnapshotLog.warning("tracking-snapshot: the insights body is not a JSON object, not kept")
            return nil
        }
        var removed = false
        for key in liveOnlyInsightsKeys where fields[key] != nil {
            fields.removeValue(forKey: key)
            removed = true
        }
        guard removed else { return body }
        do {
            return try JSONSerialization.data(withJSONObject: fields, options: [])
        } catch {
            let detail = "\(type(of: error)): \(error)"
            trackingSnapshotLog.warning("tracking-snapshot: the insights body could not be re-serialised, not kept — \(detail, privacy: .public)")
            return nil
        }
    }

    /// A live answer with no row in the active group says the account has nothing to show:
    /// the saved file goes too. Rows with no known price (a failed price enrich) are not worth
    /// keeping over what is saved. Otherwise keep it.
    func persistDecision(previous: TrackingSnapshot?) -> AccountSnapshotPersistDecision {
        let rows = holdingsRows
        guard !rows.isEmpty else {
            return .deleteSaved("no holdings in the active group")
        }
        guard rows.contains(where: { $0.priceKnown }) else {
            return .keepPrevious("no holding has a known price")
        }
        return .save
    }
}

// MARK: - The last LIVE score scale (review b2 #11)

/// The `scoring_version` of the last LIVE Portfolio Insights score this device saw (a v1 server
/// sends none → 1), kept across launches so the snapshot keep rule and the offline estimate
/// follow the last scale the server was SEEN on. Nil until a live score was seen — then the
/// older rules apply alone. It cannot foresee a change: the first cold launch after a server
/// rollback of the score (PORTFOLIO_SCORING_V2_ENABLED off) still reads v2 here, so a kept v2
/// answer is painted once and jumps to the live v1 one (one jump per device). From the first
/// live v1 answer on, a kept v2 answer is not painted and the estimate starts on v1.
///
/// Server-wide, about no account or group — but device-global state all the same, so it is
/// cleared when a session ends (`AppState.discardDataForEndedSession`, auth.md §7).
nonisolated enum TrackingScoringScale {
    static let defaultsKey = "TrackingView.lastLiveScoringVersion"
    /// A stored value outside 1…this is no scale a server sent (a corrupted or foreign value).
    static let maxPlausibleVersion: Int = 99

    /// The stored live scale, or nil: none stored, or an implausible value (removed, logged).
    static func storedLiveVersion(defaults: UserDefaults = .standard) -> Int? {
        guard let raw = defaults.object(forKey: defaultsKey) else { return nil }
        guard let version = raw as? Int, version >= 1, version <= maxPlausibleVersion else {
            let detail = String(describing: raw)
            trackingSnapshotLog.warning("tracking-snapshot: the stored live score scale is not a plausible version (\(detail, privacy: .public)); removed, read as unknown")
            defaults.removeObject(forKey: defaultsKey)
            return nil
        }
        return version
    }

    /// Stores the scale of a live score just published. An implausible value is not stored.
    static func recordLiveVersion(_ version: Int, defaults: UserDefaults = .standard) {
        guard version >= 1, version <= maxPlausibleVersion else {
            trackingSnapshotLog.warning("tracking-snapshot: live score scale v\(version, privacy: .public) is not plausible; not stored")
            return
        }
        defaults.set(version, forKey: defaultsKey)
    }

    /// The session ended. Synchronous, like the snapshot clear beside it.
    static func clearForEndedSession(defaults: UserDefaults = .standard) {
        defaults.removeObject(forKey: defaultsKey)
    }
}
