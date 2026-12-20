//
//  ThemeDetailViewModel.swift
//  ios
//
//  Loads the Emerging Frontiers theme drill-down (hero + constituent companies)
//  from `GET /api/v1/home/themes/{slug}` and maps it to a display model.
//  Mirrors `SignalTickerDetailViewModel`, plus (since the plan gate, 2026-10-04) the two
//  things `TrillionClubDetailViewModel` needs for the same reason:
//
//   • RELOAD SAFETY. The screen reloads when a purchase lands (`entitlementGeneration`), so a
//     second load can start while the first is in flight. A generation counter drops the
//     stale answer — a slow Free response arriving after the Pro one would re-lock the list.
//   • KEEP WHAT WORKS. A failed reload — or one that came back with no companies at all —
//     keeps the detail already on screen and logs; only a first load with nothing to show
//     becomes the error state. Either way the next return to the app tries again
//     (`loadIfStale`), which is also how a screen left open overnight gets today's prices.
//
//  The tier gate is SERVER-side (`theme_detail_redaction.py`): a Free caller is never sent the
//  withheld companies, so nothing here hides anything — it renders what arrived.
//

import Foundation
import Combine
import os

@MainActor
final class ThemeDetailViewModel: ObservableObject {
    @Published var detail: ThemeDetail?
    @Published var isLoading = false
    @Published var errorMessage: String?
    /// The last reload failed and the page still shows what it had: the screen says so.
    @Published private(set) var showsEarlierNumbers = false
    /// The numbers on screen are from a later load than the one that opened the page.
    private(set) var reloaded = false

    let slug: String
    private let apiClient: APIClient
    private var loadGeneration = 0
    /// When the detail on screen was answered; nil after a reload that failed.
    private var loadedAt: Date?
    /// The server's own cache life for this page.
    private static let staleAfter: TimeInterval = 600
    private let log = Logger(subsystem: "com.phan.caydex", category: "theme-detail")

    init(slug: String, apiClient: APIClient = .shared) {
        self.slug = slug
        self.apiClient = apiClient
    }

    func load() async {
        loadGeneration &+= 1
        let generation = loadGeneration
        isLoading = true
        if detail == nil { errorMessage = nil }
        defer { if generation == loadGeneration { isLoading = false } }

        do {
            let dto = try await apiClient.request(
                endpoint: .getThemeDetail(slug: slug),
                responseType: ThemeDetailDTO.self
            )
            guard generation == loadGeneration else { return }
            let fresh = dto.toDisplay()
            if let current = detail, Self.lostCompanies(fresh, current: current) {
                log.warning("theme detail \(self.slug, privacy: .public): the reload came back with no companies — keeping the list on screen")
                loadedAt = nil
                showsEarlierNumbers = true
                return
            }
            reloaded = detail != nil
            detail = fresh
            loadedAt = fresh.isEmpty ? nil : Date()
            showsEarlierNumbers = false
            errorMessage = nil
        } catch {
            // APIClient wraps cancellation, so `catch is CancellationError` never matches —
            // the screen went away mid-load; nothing to report.
            guard !Task.isCancelled, generation == loadGeneration else { return }
            // Never surface a raw backend string — route through AppError.
            let appError = AppError.from(error)
            log.error("theme detail \(self.slug, privacy: .public) failed: \(String(describing: type(of: error)), privacy: .public): \(appError.message, privacy: .public)")
            loadedAt = nil
            if let detail {
                showsEarlierNumbers = !detail.isEmpty
            } else {
                errorMessage = appError.message
            }
        }
    }

    /// Back in the app: reload when the page is older than the server's own cache life, or when
    /// the last load failed (the error screen included). Not while a load is running.
    func loadIfStale(now: Date = Date()) async {
        guard !isLoading, detail != nil || errorMessage != nil else { return }
        if let loadedAt {
            let age = now.timeIntervalSince(loadedAt)
            if age >= 0 && age < Self.staleAfter { return }
        }
        await load()
    }

    /// Pull to refresh. Its own task: SwiftUI cancels the refresh action when the view updates
    /// under it, which would drop the answer.
    func refresh() async {
        await Task { await load() }.value
    }

    /// An empty list over a full one is a price outage on the server, not a theme that lost its
    /// companies. A plan that just changed is different: the full list must not outlive the
    /// plan, nor the locked rows a purchase.
    private static func lostCompanies(_ fresh: ThemeDetail, current: ThemeDetail) -> Bool {
        guard fresh.isEmpty, !current.isEmpty else { return false }
        return current.isLocked == fresh.isLocked
    }
}
