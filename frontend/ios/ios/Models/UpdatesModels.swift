//
//  UpdatesModels.swift
//  ios
//
//  Data models for the Updates/News screen
//

import Foundation

// MARK: - Shared Formatters
//
// Static (one per process), so they follow the phone's settings through `.autoupdatingCurrent`:
// a formatter left on its defaults keeps the zone and locale it was CREATED with, so after a
// flight (or a time-zone change) the row times and the dated section titles stayed in the old
// zone while TODAY / YESTERDAY (`Calendar.current`) moved — a story filed under TODAY at a time
// from yesterday. The calendar is deliberately the phone's (not pinned Gregorian): it must
// agree with the `Calendar.current` that decides TODAY / YESTERDAY.
private enum UpdatesFormatters {
    static let timeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.timeZone = .autoupdatingCurrent
        f.locale = .autoupdatingCurrent
        f.dateFormat = "h:mm a"
        return f
    }()

    static let sectionDateFormatter: DateFormatter = {
        let f = DateFormatter()
        f.timeZone = .autoupdatingCurrent
        f.locale = .autoupdatingCurrent
        f.dateFormat = "MMM d, yyyy"
        return f
    }()
}

// MARK: - News Sentiment
enum NewsSentiment: String, CaseIterable {
    case positive = "Positive"
    case negative = "Negative"
    case neutral = "Neutral"

    var displayName: String {
        rawValue
    }
}

// MARK: - News Filter Tab
struct NewsFilterTab: Identifiable, Equatable {
    let id = UUID()
    let title: String
    let ticker: String?
    let changePercent: Double?
    let isMarketTab: Bool
    /// Backend scope key — a ticker symbol, or `UpdatesScope.market`.
    var scope: String = UpdatesScope.market
    var companyName: String? = nil
    var logoURL: URL? = nil
    /// The caller's plan hides this ticker's FEED. It still appears in the Manage-Assets
    /// sheet — that sheet manages the user's own list, which is free — and is filtered out
    /// of the chip strip, where a single "+N more" chip stands in for all of them.
    var isLocked: Bool = false
    /// Wire asset class ("stock", "etf", …); nil on the Market tab or from an older backend.
    var assetType: String? = nil
    /// Sort keys only (`HoldingsSort`): the strip orders by Tracking's "Sort By". Never drawn.
    var price: Double? = nil
    var marketCap: Double? = nil
    /// When the ticker joined the watchlist — the "Date Added" sort key. Never drawn.
    var addedAt: Date? = nil

    /// The reference "Ask Cay AI" sends for this feed. A fund is declared ("SPY|ETF")
    /// because no symbol rule can tell one — without it the chat treated SPY as an
    /// operating company.
    var chatReferenceId: String {
        assetType?.lowercased() == "etf" ? "\(scope)|ETF" : scope
    }

    var isPositive: Bool {
        // Compare the ROUNDED value: -0.04 renders as "0.0%" but would be
        // flagged negative, painting a red "-0.0%" pill for a flat stock.
        (rounded ?? 0) >= 0
    }

    /// Change rounded to the precision actually displayed, signed zero collapsed.
    ///
    /// The `+ 0.0` matters: `(-0.04 * 10).rounded() / 10` is `-0.0`, which passes `>= 0` (the
    /// "+" branch) and still formats as "-0.0", so a tiny negative move rendered "+-0.0%".
    private var rounded: Double? {
        guard let change = changePercent, change.isFinite else { return nil }
        return (change * 10).rounded() / 10 + 0.0
    }

    var formattedChange: String? {
        guard let change = rounded else { return nil }
        // `change` is rounded with signed zero collapsed (above), so a tiny negative move
        // reads "+0.0%". Formatting the RAW value here is what produced "-0.0%".
        let sign = change >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.1f", change))%"
    }

    /// Identity for selection preservation across refreshes. `id` is a fresh
    /// UUID on every rebuild, so keying selection on it silently reset the user
    /// back to the Market tab on every pull-to-refresh.
    static func == (lhs: NewsFilterTab, rhs: NewsFilterTab) -> Bool {
        lhs.scope == rhs.scope
    }
}

/// Backend scope keys for the Updates screen.
enum UpdatesScope {
    /// Reserved key for the general (non-ticker) market feed. Must match
    /// `MARKET_SCOPE` in backend/app/services/news_cache_service.py.
    ///
    /// `nonisolated` because it is a default argument in two places
    /// (`NewsDetailViewModel.init` and `NewsDetailView.init`), and a default argument is
    /// evaluated at the CALL SITE, which the compiler checks as nonisolated — while this
    /// enum is implicitly `@MainActor` under `SWIFT_DEFAULT_ACTOR_ISOLATION`. Safe: an
    /// immutable `Sendable` literal. Annotating here fixes both consumers at once; do NOT
    /// inline the literal into them, or the backend-parity note above loses its anchor.
    nonisolated static let market = "__MARKET__"
}

// MARK: - News Source
struct NewsSource: Identifiable, Hashable {
    let id = UUID()
    let name: String
    /// Legacy local-asset name. NOTE: none of the historically referenced
    /// `icon_*` assets exist in Assets.xcassets — prefer `logoURL`.
    let iconName: String?
    /// Publisher logo served by the backend (`source_logo_url`). Defaulted so
    /// every existing call site keeps compiling.
    var logoURL: URL? = nil

    /// Display name with domain suffixes like .com, .net, .org stripped
    var displayName: String {
        let suffixes = [".com", ".net", ".org", ".co", ".io", ".us", ".uk", ".ca", ".au"]
        var result = name
        for suffix in suffixes {
            if result.lowercased().hasSuffix(suffix) {
                result = String(result.dropLast(suffix.count))
                break
            }
        }
        return result
    }

    var systemIconName: String {
        "newspaper.fill"
    }
    
    // Hashable conformance based on id
    func hash(into hasher: inout Hasher) {
        hasher.combine(id)
    }
    
    static func == (lhs: NewsSource, rhs: NewsSource) -> Bool {
        lhs.id == rhs.id
    }
}

// MARK: - News Article
struct NewsArticle: Identifiable, Hashable {
    let id = UUID()
    let headline: String
    let summary: String?
    let source: NewsSource
    /// Optional on purpose. An article that has not been AI-enriched has NO
    /// sentiment; defaulting it to `.neutral` renders a confident-looking badge
    /// that no model produced. Views must hide the badge when this is nil.
    /// `var` so a later enrichment response can fill it in.
    var sentiment: NewsSentiment?
    let publishedAt: Date
    let thumbnailName: String?
    let relatedTickers: [String]

    // ── Backend-backed fields ──
    // All default so existing call sites (previews, other screens) still compile.

    /// Stable server id, used for enrichment requests. Empty for local/mock rows.
    var apiId: String = ""
    /// Remote thumbnail. `thumbnailName` is the legacy local-asset path.
    var imageURL: URL? = nil
    /// Canonical link to the publisher's story.
    var articleURL: URL? = nil
    /// AI summary bullets — these ARE the News Detail "Key Takeaways".
    var summaryBullets: [String] = []
    /// Whether the backend has run AI enrichment on this article.
    var aiProcessed: Bool = false

    /// Enrichable = has a real server id (not a `temp_`/`raw_` placeholder).
    var isEnrichable: Bool {
        !apiId.isEmpty
            && !apiId.hasPrefix("temp_")
            && !apiId.hasPrefix("raw_")
            && !apiId.hasPrefix("sample_")
    }

    /// A degraded-path id the server mints when a cache write or read failed (`temp_N`,
    /// `raw_N`, or none at all). `sample_` fixture rows are NOT placeholders.
    var isServerPlaceholder: Bool {
        apiId.isEmpty || apiId.hasPrefix("temp_") || apiId.hasPrefix("raw_")
    }

    /// Stable `ForEach` identity. `id` is a fresh `UUID()` minted on every
    /// DTO→model build, so keying rows on it made pull-to-refresh / cache-miss
    /// reload / paging tear down and rebuild EVERY row (re-firing all `onAppear`
    /// and reloading all images — part of the Updates freeze). The backend
    /// `apiId` is stable across rebuilds, so prefer it; fall back to the unique
    /// UUID for local/mock rows that have no server id. The VM dedupes non-empty
    /// `apiId`s at build time, so this key can never collide.
    var stableID: String {
        apiId.isEmpty ? id.uuidString : apiId
    }

    var formattedTime: String {
        UpdatesFormatters.timeFormatter.string(from: publishedAt)
    }

    var isToday: Bool {
        Calendar.current.isDateInToday(publishedAt)
    }

    var isYesterday: Bool {
        Calendar.current.isDateInYesterday(publishedAt)
    }

    var sectionTitle: String {
        if isToday {
            return "TODAY"
        } else if isYesterday {
            return "YESTERDAY"
        } else {
            return UpdatesFormatters.sectionDateFormatter.string(from: publishedAt)
        }
    }
    
    // Hashable conformance based on id
    func hash(into hasher: inout Hasher) {
        hasher.combine(id)
    }
    
    static func == (lhs: NewsArticle, rhs: NewsArticle) -> Bool {
        lhs.id == rhs.id
    }
}

// MARK: - Insight Source
/// One source story the Insights summary was built from. These are the LITERAL
/// corpus inputs (headline + publisher url), so they're safe to attribute.
struct InsightSource: Identifiable {
    let id = UUID()
    let title: String
    /// nil when the source has no link (still nameable, just not tappable).
    let url: URL?
    /// The outlet NAME the backend reported ("CNBC Television"). nil on cards
    /// stored before the field existed, and on any source with no known outlet.
    let publisher: String?

    /// Publisher host for the row subtitle, e.g. "reuters.com".
    var host: String? {
        guard let h = url?.host else { return nil }
        return h.hasPrefix("www.") ? String(h.dropFirst(4)) : h
    }

    /// What the row actually shows. The host is the FALLBACK, not the answer:
    /// news feeds link broadcast segments to their video upload, so the host
    /// says "youtube.com" when the source is really Bloomberg or CNBC.
    var displayName: String? {
        if let p = publisher?.trimmingCharacters(in: .whitespacesAndNewlines),
           !p.isEmpty {
            return p
        }
        return host
    }

    /// True when the link opens a video rather than an article.
    ///
    /// Derived from the URL rather than sent by the backend, deliberately: it is
    /// a fact about the link this app already holds, so it also labels cards
    /// cached before `publisher` shipped — the ones that still show a bare host
    /// and would otherwise be the most confusing rows on the screen.
    var isVideo: Bool {
        guard let h = host?.lowercased() else { return false }
        return h == "youtube.com" || h == "m.youtube.com" || h == "youtu.be"
    }
}

// MARK: - News Insight Summary
struct NewsInsightSummary: Identifiable {
    let id = UUID()
    let headline: String
    let bulletPoints: [String]
    let sentiment: MarketSentiment
    let updatedAt: Date
    let summaryType: String
    /// The source stories this summary was built from; empty when unavailable
    /// (older cards) — the UI hides the tap affordance then.
    var sources: [InsightSource] = []

    // ── Provenance (backend-driven) ──
    /// False for the deterministic headline-list fallback. The UI must NOT show
    /// the AI badge when this is false — claiming AI authorship for text no
    /// model wrote is exactly the misinformation this screen was fixed to avoid.
    var isAIGenerated: Bool = true
    /// Past the soft-expiry window: still shown, but labelled as catching up.
    var isStale: Bool = false
    /// A real AI card is being produced; the client re-polls a couple of times.
    var isRefreshing: Bool = false
    var articleCount: Int = 0
    /// Stories in the list below that came out after this summary, as the server counted them.
    /// Nil from an older server, for the headline list, and when the summary's time is unknown.
    var newerStories: Int? = nil

    /// Nothing rewrites a summary while the market is closed: on Monday morning Thursday's still
    /// said "up to date" above fifty newer stories. For a quiet ticker one story can be all the
    /// news there is, so a single newer one already takes that claim away.
    var hasNewerStories: Bool {
        (newerStories ?? 0) > 0
    }

    /// Enough of them to point at the list. One or two may be small news.
    var hasNewerStoriesBelow: Bool {
        (newerStories ?? 0) >= 3
    }

    var timeAgo: String {
        let interval = Date().timeIntervalSince(updatedAt)
        // A server clock slightly ahead of the device yields a negative interval,
        // which used to render "Updated -1 hours ago".
        guard interval > 60 else { return "Updated just now" }
        let minutes = Int(interval / 60)
        if minutes < 60 {
            return "Updated \(minutes) min ago"
        }
        let hours = Int(interval / 3600)
        if hours < 24 {
            return "Updated \(hours) hour\(hours == 1 ? "" : "s") ago"
        }
        let days = Int(interval / 86400)
        return "Updated \(days) day\(days == 1 ? "" : "s") ago"
    }

    var summaryBadgeText: String {
        summaryType
    }
}

// MARK: - Grouped News
struct GroupedNews: Identifiable {
    /// Stable identity = the section title (unique per group). A fresh `UUID()`
    /// on every regroup made the pinned-header `LazyVStack` diff all sections as
    /// brand new after each enrichment merge / filter change → header flicker,
    /// scroll jumps, and re-fired row `onAppear` that re-triggered enrich/paging.
    var id: String { sectionTitle }
    let sectionTitle: String
    let articles: [NewsArticle]
}

// MARK: - News Filter Options
struct NewsFilterOptions {
    var sources: [String]
    var sectors: [String]
    var sentiments: [NewsSentiment]

    static var `default`: NewsFilterOptions {
        NewsFilterOptions(sources: [], sectors: [], sentiments: [])
    }

    var hasActiveFilters: Bool {
        !sources.isEmpty || !sectors.isEmpty || !sentiments.isEmpty
    }

    /// Label for the filter chip. Static "All" hid the fact that filters were on.
    var chipLabel: String {
        let n = sources.count + sentiments.count
        return n == 0 ? "All" : "\(n) filter\(n == 1 ? "" : "s")"
    }

    /// Does `article` survive the current filters? Empty facets mean "no
    /// constraint", and the two facets AND together.
    func matches(_ article: NewsArticle) -> Bool {
        if !sources.isEmpty {
            let name = article.source.displayName.lowercased()
            guard sources.contains(where: { name == $0.lowercased() }) else { return false }
        }
        if !sentiments.isEmpty {
            // An un-enriched article has no sentiment yet. Filtering it OUT is
            // correct: the user asked for a specific sentiment and we cannot
            // claim this article has it.
            guard let s = article.sentiment, sentiments.contains(s) else { return false }
        }
        return true
    }
}

// MARK: - News Filter persistence (device-only)

extension NewsSentiment {
    /// What the saved News filter stores — NEVER `rawValue`, which is the sheet's row label
    /// ("Positive") and would orphan every saved filter the day it is reworded. A storage
    /// contract: never change an id.
    var storageID: String {
        switch self {
        case .positive: return "positive"
        case .negative: return "negative"
        case .neutral: return "neutral"
        }
    }

    /// nil for an unknown id, which the reader drops.
    init?(storageID: String) {
        guard let match = Self.allCases.first(where: { $0.storageID == storageID }) else {
            return nil
        }
        self = match
    }
}

extension NewsFilterOptions {
    /// The Updates News filter, kept on THIS device (product decision, 2026-10-01) for the
    /// session: a FILTER on a device-global key, so `AppState.discardDataForEndedSession()`
    /// removes it (auth.md §7, like the Activity chip's) and `UpdatesViewModel` re-reads it on
    /// identity change. Stored as `["sources": [String], "sentiments": [storageID]]`.
    ///
    /// `sectors` is not stored: no control sets it and `matches(_:)` never reads it.
    static let storageKey = "caydex_updates_news_filter"

    /// The saved filter, or `.default` when nothing usable is stored. Unknown sentiment ids
    /// and blank sources are dropped on read; the store itself is left alone.
    static func loadSaved(from defaults: UserDefaults = .standard) -> NewsFilterOptions {
        guard let stored = defaults.dictionary(forKey: storageKey) else { return .default }
        let sources = (stored["sources"] as? [String] ?? [])
            .filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
        let sentiments = (stored["sentiments"] as? [String] ?? [])
            .compactMap { NewsSentiment(storageID: $0) }
        return NewsFilterOptions(
            sources: Array(Set(sources)).sorted(),
            sectors: [],
            sentiments: NewsSentiment.allCases.filter { sentiments.contains($0) }
        )
    }

    func save(to defaults: UserDefaults = .standard) {
        defaults.set([
            "sources": Array(Set(sources)).sorted(),
            "sentiments": Array(Set(sentiments.map(\.storageID))).sorted(),
        ], forKey: Self.storageKey)
    }

    /// These options with `sources` cut down to the publishers present in the loaded feed.
    ///
    /// A saved source is a preference that outlives the feed it was picked from: each scope
    /// has its own publishers, and the sheet lists only the loaded feed's. Applied as saved,
    /// a source this feed does not carry would empty the timeline behind a filter the sheet
    /// cannot even show. Case-insensitive, like `matches(_:)`. Display-side only — the
    /// caller must never write the result back over the saved filter.
    func restrictingSources(to available: [String]) -> NewsFilterOptions {
        guard !sources.isEmpty else { return self }
        let present = Set(available.map { $0.lowercased() })
        var narrowed = self
        narrowed.sources = sources.filter { present.contains($0.lowercased()) }
        return narrowed
    }
}

// MARK: - API DTOs
//
// The shared `APIClient` decoder deliberately does NOT use
// `.convertFromSnakeCase` (see APIClient.swift) — every DTO declares explicit
// snake_case CodingKeys. Dates arrive as ISO-8601 STRINGS and are parsed here,
// not by the decoder's date strategy, because the backend mixes FMP's
// "yyyy-MM-dd HH:mm:ss" with true ISO-8601.

struct UpdatesTabDTO: nonisolated Codable, Sendable {
    let scope: String
    let title: String
    let companyName: String?
    let changePercent: Double?
    let logoUrl: String?
    let isMarketTab: Bool?
    /// True when the caller's plan hides this ticker's feed. Locked tickers ARE sent —
    /// they are the user's own watchlist symbols, and the plan gates the aggregated feed,
    /// not the right to see or manage your own list. Optional so a backend predating the
    /// gate decodes (a non-Optional default would throw `keyNotFound` — see
    /// `UpdatesTabsResponse.lockedCount`).
    let isLocked: Bool?
    /// Wire asset class ("stock", "etf", "crypto", …). Optional: older backends omit it.
    let assetType: String?
    /// Sort keys for the Holdings "Sort By" order (`HoldingsSort`), never displayed. Optional:
    /// absent on the Market tab, on a missing quote, and from a backend predating them.
    let price: Double?
    let marketCap: Double?
    /// The "Date Added" sort key (UTC-milliseconds ISO string), never displayed. Optional for
    /// the same reasons.
    let addedAt: String?

    enum CodingKeys: String, CodingKey {
        case scope, title
        case companyName = "company_name"
        case changePercent = "change_percent"
        case logoUrl = "logo_url"
        case isMarketTab = "is_market_tab"
        case isLocked = "is_locked"
        case assetType = "asset_type"
        case price
        case marketCap = "market_cap"
        case addedAt = "added_at"
    }
}

struct UpdatesTabsResponse: nonisolated Codable, Sendable {
    let tabs: [UpdatesTabDTO]
    /// The name of the ACTIVE GROUP the ticker pills came from (migration 126), so this
    /// strip, Home's watchlist section and the Tracking tab all say the same word. Nil
    /// when the user has no active group and the pills fell back to the master watchlist.
    ///
    /// Optional because it is genuinely absent for a user with no active group — and,
    /// like the two below, on any backend deployment that predates this gate.
    var groupName: String? = nil
    /// How many of the group's tickers this user's PLAN is hiding. 0 for everyone who can
    /// see their whole group — and 0 is what suppresses the upsell chip entirely.
    ///
    /// ⚠️ Tolerated by the hand-written `init(from:)` below, NOT by this default. Swift
    /// synthesises `decodeIfPresent` **only for Optional properties**: a non-Optional
    /// `var x: T = default` in `CodingKeys` still emits a plain `decode(...)` and THROWS
    /// `keyNotFound`. Verified with `swiftc`. The Optional siblings tolerate absence for
    /// free; this one did not, and it fails the WHOLE response — so an app build that
    /// reached users before the backend deploy (or after a Railway rollback) would lose
    /// every ticker chip, leaving the Market pill alone with only a `print` to show for it.
    var lockedCount: Int = 0
    /// The plan that would reveal them ("pro" | "premium"), or nil when nothing is locked
    /// or the caller is already on the top tier. Sent so the client never carries its own
    /// copy of the tier ladder.
    var tierRequired: String? = nil

    enum CodingKeys: String, CodingKey {
        case tabs
        case groupName = "group_name"
        case lockedCount = "locked_count"
        case tierRequired = "tier_required"
    }

    nonisolated init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        tabs = try container.decode([UpdatesTabDTO].self, forKey: .tabs)
        groupName = try container.decodeIfPresent(String.self, forKey: .groupName)
        lockedCount = try container.decodeIfPresent(Int.self, forKey: .lockedCount) ?? 0
        tierRequired = try container.decodeIfPresent(String.self, forKey: .tierRequired)
    }
}

/// The retired "why it moved" block. Decoded only so a payload that still carries one keeps
/// decoding; never rendered. The backend serves `price_move: null` since the grounded
/// catalyst behind it was retired (2026-10-02).
struct PriceMoveDTO: nonisolated Codable, Sendable {
    let tier: String
    let changePercent: Double?
    let catalystTag: String?
    let reason: String

    enum CodingKeys: String, CodingKey {
        case tier, reason
        case changePercent = "change_percent"
        case catalystTag = "catalyst_tag"
    }
}

struct InsightSourceDTO: nonisolated Codable, Sendable {
    let title: String
    let url: String
    /// Optional so a card stored before this field existed still decodes — Swift
    /// synthesises `decodeIfPresent` for Optionals. A non-optional here would
    /// blank the whole Insights sheet for up to the card's 96h hard TTL.
    let publisher: String?
}

struct AIInsightCardDTO: nonisolated Codable, Sendable {
    let scope: String
    let headline: String
    let bullets: [String]?
    let sentiment: String?
    let badge: String?
    let articleCount: Int?
    let generatedAt: String?
    let isStale: Bool?
    let refreshing: Bool?
    let aiGenerated: Bool?
    let triggerReason: String?
    /// Always null from the backend now; Optional so any payload decodes. Not mapped.
    let priceMove: PriceMoveDTO?
    let sources: [InsightSourceDTO]?
    /// Optional: older servers and Market snapshots saved before it do not carry it.
    let newerStories: Int?

    enum CodingKeys: String, CodingKey {
        case scope, headline, bullets, sentiment, badge, sources
        case newerStories = "newer_stories"
        case articleCount = "article_count"
        case generatedAt = "generated_at"
        case isStale = "is_stale"
        case refreshing
        case aiGenerated = "ai_generated"
        case triggerReason = "trigger_reason"
        case priceMove = "price_move"
    }
}

struct UpdatesArticleDTO: nonisolated Codable, Sendable {
    let id: String
    let headline: String
    let summary: String?
    let summaryBullets: [String]?
    let sentiment: String?
    let sourceName: String?
    let sourceLogoUrl: String?
    let publishedAt: String?
    let thumbnailUrl: String?
    let articleUrl: String?
    let relatedTickers: [String]?
    let aiProcessed: Bool?

    enum CodingKeys: String, CodingKey {
        case id, headline, summary, sentiment
        case summaryBullets = "summary_bullets"
        case sourceName = "source_name"
        case sourceLogoUrl = "source_logo_url"
        case publishedAt = "published_at"
        case thumbnailUrl = "thumbnail_url"
        case articleUrl = "article_url"
        case relatedTickers = "related_tickers"
        case aiProcessed = "ai_processed"
    }
}

struct UpdatesFeedResponse: nonisolated Codable, Sendable {
    let scope: String
    let articles: [UpdatesArticleDTO]?
    let insight: AIInsightCardDTO?
    let cached: Bool?
    let cacheAgeSeconds: Int?
    /// Where this page started, echoed back by the backend.
    let offset: Int?
    /// Whether another page of retained history exists. Optional and defaulted
    /// to `false` at the use site — a backend that predates pagination omits
    /// it, and treating a missing value as "more" would loop forever.
    let hasMore: Bool?

    enum CodingKeys: String, CodingKey {
        case scope, articles, insight, cached, offset
        case cacheAgeSeconds = "cache_age_seconds"
        case hasMore = "has_more"
    }
}

struct EnrichUpdatesNewsResponse: nonisolated Codable, Sendable {
    let scope: String
    let articles: [UpdatesArticleDTO]?
}

// MARK: - DTO → UI mapping

enum UpdatesDateParser {
    /// The backend returns two shapes: true ISO-8601 (`2026-07-20T17:26:41Z`)
    /// from our own timestamps, and FMP's space-separated `2026-07-20 13:26:41`,
    /// which is New York wall-clock time (the backend's `market_hours.to_utc_instant`,
    /// verified live; read here as UTC it was 4-5 hours off). Returning nil for an
    /// unparseable value lets the caller drop the article rather than stamping it
    /// "now" and floating stale news to the top of the TODAY section.
    static func parse(_ raw: String?) -> Date? {
        guard let raw, !raw.isEmpty else { return nil }
        if let d = isoWithFraction.date(from: raw) { return d }
        if let d = iso.date(from: raw) { return d }
        return fmpSpaced.date(from: raw)
    }

    private static let iso: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    private static let isoWithFraction: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    private static let fmpSpaced: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd HH:mm:ss"
        // Fixed locale/timezone: without these the parse follows the DEVICE's
        // calendar and zone, so the same payload yields different dates abroad.
        // New York: FMP's own zone, as every news parser in the app reads it.
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "America/New_York")
        return f
    }()
}

extension NewsSentiment {
    /// Maps the backend's article-level sentiment. Returns nil for an unknown
    /// or missing value so the badge is hidden rather than guessed.
    init?(backend raw: String?) {
        guard let raw else { return nil }
        switch raw.trimmingCharacters(in: .whitespaces).lowercased() {
        case "bullish", "positive": self = .positive
        case "bearish", "negative": self = .negative
        case "neutral":             self = .neutral
        default:                    return nil
        }
    }
}

extension MarketSentiment {
    /// Maps the backend's CARD-level sentiment (Capitalized domain).
    init(insight raw: String?) {
        switch (raw ?? "").trimmingCharacters(in: .whitespaces).lowercased() {
        case "bullish", "positive": self = .bullish
        case "bearish", "negative": self = .bearish
        default:                    self = .neutral
        }
    }
}

extension NewsArticle {
    /// Build a UI article from the API DTO. Returns nil when the row is not
    /// renderable (no headline, or an unparseable date) — an honest omission
    /// beats a blank row or a story mis-filed under TODAY.
    init?(dto: UpdatesArticleDTO) {
        let headline = dto.headline.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !headline.isEmpty else { return nil }
        guard let published = UpdatesDateParser.parse(dto.publishedAt) else { return nil }

        self.headline = headline
        self.summary = dto.summary
        self.source = NewsSource(
            name: dto.sourceName?.isEmpty == false ? dto.sourceName! : "News",
            iconName: nil,
            logoURL: URL(string: dto.sourceLogoUrl ?? "")
        )
        self.sentiment = NewsSentiment(backend: dto.sentiment)
        self.publishedAt = published
        self.thumbnailName = nil
        self.relatedTickers = dto.relatedTickers ?? []
        self.apiId = dto.id
        self.imageURL = URL(string: dto.thumbnailUrl ?? "")
        self.articleURL = URL(string: dto.articleUrl ?? "")
        self.summaryBullets = dto.summaryBullets ?? []
        self.aiProcessed = dto.aiProcessed ?? false
    }
}

extension NewsInsightSummary {
    /// Build the Insights card from the API DTO. Returns nil when the payload
    /// cannot back a real card (no headline or no bullets) so the section is
    /// omitted instead of rendering an empty shell.
    init?(dto: AIInsightCardDTO) {
        let headline = dto.headline.trimmingCharacters(in: .whitespacesAndNewlines)
        let bullets = (dto.bullets ?? []).filter {
            !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
        guard !headline.isEmpty, !bullets.isEmpty else { return nil }

        self.headline = headline
        self.bulletPoints = bullets
        self.sentiment = MarketSentiment(insight: dto.sentiment)
        self.updatedAt = UpdatesDateParser.parse(dto.generatedAt) ?? Date()
        self.summaryType = dto.badge ?? "48h"
        self.isAIGenerated = dto.aiGenerated ?? true
        self.isStale = dto.isStale ?? false
        self.isRefreshing = dto.refreshing ?? false
        self.articleCount = dto.articleCount ?? 0
        self.newerStories = dto.newerStories
        self.sources = (dto.sources ?? []).compactMap { s in
            let title = s.title.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !title.isEmpty else { return nil }
            let trimmed = s.url.trimmingCharacters(in: .whitespacesAndNewlines)
            let pub = s.publisher?.trimmingCharacters(in: .whitespacesAndNewlines)
            return InsightSource(
                title: title,
                url: trimmed.isEmpty ? nil : URL(string: trimmed),
                publisher: (pub?.isEmpty ?? true) ? nil : pub
            )
        }
    }
}

extension NewsFilterTab {
    init(dto: UpdatesTabDTO) {
        let isMarket = dto.isMarketTab ?? (dto.scope == UpdatesScope.market)
        self.title = dto.title
        self.ticker = isMarket ? nil : dto.scope
        // Guard non-finite: the backend nulls NaN/Inf, but a future source
        // might not, and a NaN here renders "nan%".
        self.changePercent = (dto.changePercent?.isFinite ?? false) ? dto.changePercent : nil
        self.isMarketTab = isMarket
        self.scope = dto.scope
        self.companyName = dto.companyName
        self.logoURL = URL(string: dto.logoUrl ?? "")
        // A backend predating the gate sends nothing → nothing is locked, which is
        // exactly how that backend behaves.
        self.isLocked = dto.isLocked ?? false
        self.assetType = dto.assetType
        self.price = (dto.price?.isFinite ?? false) ? dto.price : nil
        self.marketCap = (dto.marketCap?.isFinite ?? false) ? dto.marketCap : nil
        self.addedAt = HoldingsSort.parseAddedAt(dto.addedAt)
    }
}

// MARK: - News Sentiment Trend (GET /updates/sentiment-trend)

/// The windows the news-tone chart offers. Raw values are the toggle labels, and `days`
/// must stay equal to the backend's `TREND_DAYS` (news_sentiment_trend_service.py).
enum SentimentTrendWindow: String, CaseIterable, Equatable {
    case week = "7D"
    case month = "30D"
    case quarter = "90D"

    var days: Int {
        switch self {
        case .week: return 7
        case .month: return 30
        case .quarter: return 90
        }
    }

    /// The window the app FETCHES — the widest. The backend's 7D and 30D answers are exact
    /// cuts of its 90D answer (same day rule, tracking start, partial days and history
    /// status — pinned by `test_every_window_is_an_exact_cut_of_the_90_day_answer`), so ONE
    /// request serves every window and a toggle redraws without waiting on the network
    /// (`SentimentTrend.trimmed`). TestFlight 1.0 (11): one request per window made the first
    /// tap on each window lag behind a spinner and the previous window's numbers.
    static let widest: SentimentTrendWindow = allCases.max { $0.days < $1.days } ?? .quarter

    /// What VoiceOver reads for the toggle's option: "7D" alone is read as "seven D".
    var spokenLabel: String { "\(days) days" }
}

extension SentimentTrendWindow {
    /// The window the user last picked on the news-tone toggle, kept on THIS device (product
    /// decision, 2026-10-01). Absent = auto mode. A display preference — deliberately NOT
    /// cleared by `AppState.discardDataForEndedSession()` (the same standing as
    /// `caydex_preferred_chart_type`). Stores `storageID`, never the toggle label.
    static let savedPickKey = "caydex_updates_trend_window"

    /// `rawValue` is the toggle's label ("7D"); this is the storage contract. Never change an id.
    var storageID: String {
        switch self {
        case .week: return "week"
        case .month: return "month"
        case .quarter: return "quarter"
        }
    }

    init?(storageID: String) {
        guard let match = Self.allCases.first(where: { $0.storageID == storageID }) else {
            return nil
        }
        self = match
    }

    /// The saved pick, or nil (auto mode) when none — or only garbage — is stored.
    static func savedPick(from defaults: UserDefaults = .standard) -> SentimentTrendWindow? {
        defaults.string(forKey: savedPickKey).flatMap { SentimentTrendWindow(storageID: $0) }
    }

    /// Record a TAP. Never call this with a window the code chose (auto mode, a snap-back).
    func saveAsPick(to defaults: UserDefaults = .standard) {
        defaults.set(storageID, forKey: Self.savedPickKey)
    }
}

/// One ET day of headlines Cay AI scored. The backend sends only days with at least one
/// scored headline — a missing day means "nothing scored", never zero news.
struct SentimentTrendDay: Identifiable, Equatable {
    /// "yyyy-MM-dd", the backend's ET calendar day — the day's identity and its only stored date.
    let dayKey: String
    let positive: Int
    let negative: Int
    let neutral: Int
    let isPartial: Bool

    var id: String { dayKey }
    /// Local midnight of that calendar day, so the chart labels the same date the backend
    /// meant in every time zone. DERIVED from `dayKey` at each use, never stored: a Date parsed
    /// before the device changed zone sat a day off every axis tick built after the change.
    /// `.distantPast` only for a key `parse` refuses, which `init(dto:)` never builds.
    var date: Date { SentimentTrendDayParser.parse(dayKey) ?? .distantPast }
    var total: Int { positive + negative + neutral }

    /// (positive − negative) / total as a whole percent, −100…100. Recomputed from the
    /// counts rather than trusted from the wire, so the label can never disagree with the bars.
    var netScore: Int { SentimentTrend.netScore(positive: positive, negative: negative, total: total) }
}

/// Where a scope's 90-day history stands (backend `history_status`). nil = no backfill
/// applies (the Market feed, an unsupported symbol) or an older backend.
enum SentimentHistoryStatus: String, Equatable {
    /// The 90 days are still being fetched and scored; bars fill in, newest weeks first.
    case building
    /// The 90 days are covered.
    case ready
}

struct SentimentTrend: Equatable {
    let scope: String
    let window: SentimentTrendWindow
    /// Oldest first.
    let days: [SentimentTrendDay]
    /// "yyyy-MM-dd" of the OLDEST ET day this scope has a scored headline on file (not just in
    /// this window). Stored as the key; `trackingSince` derives the Date at use, like
    /// `SentimentTrendDay.date`.
    let trackingSinceKey: String?
    /// A `var` with a default so the memberwise init (previews) keeps compiling.
    var historyStatus: SentimentHistoryStatus? = nil
    /// Whether the 90-day answer this window was CUT from holds any scored day (`init(dto:)`
    /// sets it, `trimmed` carries it). The "Building 90-day history…" placeholder is decided on
    /// it, not on the cut: a history that is filling in newest-weeks-first can leave 7D empty
    /// while 30D has bars, and that 7D is an empty chart, not "nothing yet". The memberwise
    /// default (false) keeps the old per-window rule, since the placeholder also needs this
    /// window to be empty.
    var sourceHasDays: Bool = false
    /// The ET day ("yyyy-MM-dd") this window ENDS on — "today" when it was cut (`trimmed`
    /// stamps it; a fetched answer is stamped when decoded). The chart's axis ends here, never
    /// on a live `etToday()`: the days were cut once, and after ET midnight a live "today" drew
    /// an 8th / 31st / 91st slot with an empty newest day. The ViewModel re-cuts on a new day.
    var asOfDayKey: String = SentimentTrendDayParser.etTodayKey()

    /// The OLDEST ET day this scope has a scored headline on file. The backend log keeps
    /// `retentionDays`, so past that edge it is just the oldest day still kept; the card shows
    /// it only for a history SHORTER than the selected window, which is always younger than the
    /// edge — so a date the card shows is the day scoring began.
    var trackingSince: Date? { trackingSinceKey.flatMap { SentimentTrendDayParser.parse($0) } }
    /// Local midnight of `asOfDayKey` (`etToday()` only for a key `parse` refuses, which no
    /// code path builds).
    var asOf: Date { SentimentTrendDayParser.parse(asOfDayKey) ?? SentimentTrendDayParser.etToday() }

    /// Below this many calendar days of tracking the chart is hidden: two bars is not a trend.
    static let minimumTrackedDays = 3
    /// Below this many tracked days the chart opens on 7D rather than a mostly empty 30D.
    static let shortHistoryDays = 7
    /// How many ET days the backend's label log keeps (`RETENTION_DAYS`, test-pinned equal).
    /// Every window is shorter (the widest is 90), which is why the card's "since" date — shown
    /// only while a window is not yet filled — is always the real first day of scoring.
    static let retentionDays = 120

    var isBuildingHistory: Bool { historyStatus == .building }

    var positive: Int { days.reduce(0) { $0 + $1.positive } }
    var negative: Int { days.reduce(0) { $0 + $1.negative } }
    var neutral: Int { days.reduce(0) { $0 + $1.neutral } }
    var total: Int { positive + negative + neutral }
    var netScore: Int { Self.netScore(positive: positive, negative: negative, total: total) }

    /// Whether there is enough history to draw. Measured from `trackingSince` (a property of
    /// the SCOPE, not the window), so a window with no scored headlines keeps the card — and
    /// its toggle — on screen with "No scored headlines in this window yet." instead of
    /// removing the only control that could switch back. `today` is the ET calendar day in
    /// the same local-midnight mapping the day keys use.
    func hasEnoughHistory(
        today: Date = SentimentTrendDayParser.etToday(), calendar: Calendar = .current
    ) -> Bool {
        trackedDays(today: today, calendar: calendar) >= Self.minimumTrackedDays
    }

    /// Calendar days from the scope's oldest scored day on file through `today`, inclusive; 0
    /// when nothing was ever scored. A property of the SCOPE (`trackingSince`), never of the
    /// window. Only its small values matter (`minimumTrackedDays`, `shortHistoryDays`), which
    /// the retention edge (`retentionDays`) never reaches.
    func trackedDays(
        today: Date = SentimentTrendDayParser.etToday(), calendar: Calendar = .current
    ) -> Int {
        guard let start = trackingSince ?? days.first?.date else { return 0 }
        let span = calendar.dateComponents(
            [.day], from: calendar.startOfDay(for: start), to: calendar.startOfDay(for: today)
        ).day ?? 0
        return max(0, span + 1)
    }

    /// The same trend cut to a window: today and the `target.days − 1` ET days before it, and
    /// nothing after today — the backend's own window rule (`window_slice`) — so every window
    /// the toggle offers is cut from the one 90-day answer at no request. The widest window is
    /// cut too (a new ET day drops its oldest day), and the cut is stamped with `today` as its
    /// `asOfDayKey`. Never widens: asking for a longer window returns self.
    func trimmed(
        to target: SentimentTrendWindow,
        today: Date = SentimentTrendDayParser.etToday(), calendar: Calendar = .current
    ) -> SentimentTrend {
        guard target.days <= window.days else { return self }
        let end = calendar.startOfDay(for: today)
        let start = calendar.date(byAdding: .day, value: -(target.days - 1),
                                  to: calendar.startOfDay(for: today)) ?? end
        return SentimentTrend(
            scope: scope, window: target,
            days: days.filter { calendar.startOfDay(for: $0.date) >= start }
                .filter { calendar.startOfDay(for: $0.date) <= end },
            trackingSinceKey: trackingSinceKey, historyStatus: historyStatus,
            sourceHasDays: sourceHasDays,
            asOfDayKey: SentimentTrendDayParser.dayKey(for: today, in: calendar.timeZone)
        )
    }

    static func netScore(positive: Int, negative: Int, total: Int) -> Int {
        guard total > 0 else { return 0 }
        let raw = (Double(positive - negative) * 100 / Double(total)).rounded()
        return Int(max(-100, min(100, raw)))
    }
}

struct SentimentTrendDayDTO: nonisolated Codable, Sendable {
    let date: String
    let bullish: Int?
    let bearish: Int?
    let neutral: Int?
    let total: Int?
    let netScore: Int?
    let isPartial: Bool?

    enum CodingKeys: String, CodingKey {
        case date, bullish, bearish, neutral, total
        case netScore = "net_score"
        case isPartial = "is_partial"
    }
}

struct SentimentTrendResponse: nonisolated Codable, Sendable {
    let scope: String
    let days: Int?
    let series: [SentimentTrendDayDTO]?
    let trackingSince: String?
    /// "building" / "ready" / absent. Decoded as a plain string so an unknown future value
    /// maps to nil instead of failing the whole response.
    let historyStatus: String?

    enum CodingKeys: String, CodingKey {
        case scope, days, series
        case trackingSince = "tracking_since"
        case historyStatus = "history_status"
    }
}

enum SentimentTrendDayParser {
    /// "yyyy-MM-dd" (a longer ISO string is cut to its first 10 characters) → local midnight of
    /// that calendar day, or nil for anything that is not a real day. Mapped in the DEVICE's
    /// zone on purpose: the key is already an ET calendar date, and Charts labels dates in the
    /// device zone — a UTC midnight would read as the previous day west of Greenwich.
    ///
    /// Built from the key's own year / month / day at CALL time, in the zone `Calendar.current`
    /// has NOW — never a cached formatter: a static DateFormatter froze `TimeZone.current` at
    /// first use while `Calendar.current` (the chart's `startOfDay` and tick arithmetic) follows
    /// the device, so after a zone change every bar sat a day off its tick. The components are
    /// Gregorian whatever calendar the device uses (a Buddhist-calendar phone would otherwise
    /// read 2026 as year 2026 BE).
    static func parse(_ raw: String?, in timeZone: TimeZone = Calendar.current.timeZone) -> Date? {
        guard let parts = keyParts(raw) else { return nil }
        let calendar = gregorian(in: timeZone)
        guard let date = calendar.date(from: DateComponents(year: parts.year, month: parts.month, day: parts.day))
        else { return nil }
        // A key like "2026-02-31" rolls over to March 3 — refused, as the strict formatter did.
        let back = calendar.dateComponents([.year, .month, .day], from: date)
        guard back.year == parts.year, back.month == parts.month, back.day == parts.day else { return nil }
        return date
    }

    /// The canonical "yyyy-MM-dd" key of `raw` — what the app stores and compares (keys sort
    /// chronologically as strings) — or nil when `parse` refuses it.
    static func validKey(_ raw: String?) -> String? {
        guard let parts = keyParts(raw), parse(raw) != nil else { return nil }
        return key(year: parts.year, month: parts.month, day: parts.day)
    }

    /// The "yyyy-MM-dd" key of the calendar day `date` falls on in `timeZone` — the inverse of
    /// `parse` for a date `parse` (or `etToday`) produced.
    static func dayKey(for date: Date, in timeZone: TimeZone = Calendar.current.timeZone) -> String {
        let c = gregorian(in: timeZone).dateComponents([.year, .month, .day], from: date)
        return key(year: c.year ?? 0, month: c.month ?? 0, day: c.day ?? 0)
    }

    /// Local midnight of the CURRENT ET calendar day — "today" as the backend counts it,
    /// in the same mapping as `parse`. The chart's axis must end on an ET day, not the device's
    /// own: at 22:30 in Denver it is already tomorrow in New York, and the backend's newest bar
    /// would otherwise sit past the end of the axis.
    static func etToday(now: Date = Date()) -> Date {
        parse(etTodayKey(now: now)) ?? Calendar.current.startOfDay(for: now)
    }

    /// The CURRENT ET calendar day as a "yyyy-MM-dd" key.
    static func etTodayKey(now: Date = Date()) -> String {
        let c = etCalendar.dateComponents([.year, .month, .day], from: now)
        return key(year: c.year ?? 0, month: c.month ?? 0, day: c.day ?? 0)
    }

    /// The ET calendar the backend counts days in. A fixed zone is correct HERE: it decides
    /// which ET day it is, never how a day is mapped onto the device's clock.
    private static let etCalendar: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: "America/New_York") ?? c.timeZone
        return c
    }()

    /// One Gregorian calendar per zone, built on first use: the chart maps every day key on each
    /// redraw (about 300 per 90-day chart), and building a Calendar for each was most of that
    /// work. Keyed by the ZONE itself, so after a device zone change the next lookup builds the
    /// new zone's calendar — no mapping is ever served from a stale zone.
    private static var gregorianByZone: [TimeZone: Calendar] = [:]

    private static func gregorian(in timeZone: TimeZone) -> Calendar {
        if let cached = gregorianByZone[timeZone] { return cached }
        var c = Calendar(identifier: .gregorian)
        c.timeZone = timeZone
        if gregorianByZone.count >= 8 { gregorianByZone.removeAll() }   // zones rarely change
        gregorianByZone[timeZone] = c
        return c
    }

    private static func key(year: Int, month: Int, day: Int) -> String {
        String(format: "%04d-%02d-%02d", year, month, day)
    }

    /// Strict "yyyy-MM-dd": four, two and two ASCII digits. A sign, a space or a one-digit
    /// month is refused, never guessed.
    private static func keyParts(_ raw: String?) -> (year: Int, month: Int, day: Int)? {
        guard let raw, raw.count >= 10 else { return nil }
        let parts = raw.prefix(10).split(separator: "-", omittingEmptySubsequences: false)
        guard parts.count == 3, parts[0].count == 4, parts[1].count == 2, parts[2].count == 2,
              parts.allSatisfy({ part in part.allSatisfy { $0.isASCII && $0.isWholeNumber } }),
              let year = Int(parts[0]), let month = Int(parts[1]), let day = Int(parts[2])
        else { return nil }
        return (year, month, day)
    }
}

extension SentimentTrend {
    /// Build from the DTO, dropping any day that cannot be dated or carries negative
    /// counts. A malformed day is skipped, never guessed.
    init(dto: SentimentTrendResponse, window: SentimentTrendWindow) {
        self.scope = dto.scope
        self.window = window
        self.trackingSinceKey = SentimentTrendDayParser.validKey(dto.trackingSince)
        self.historyStatus = dto.historyStatus.flatMap { SentimentHistoryStatus(rawValue: $0.lowercased()) }
        var seen = Set<String>()
        let days: [SentimentTrendDay] = (dto.series ?? []).compactMap { d in
            guard let key = SentimentTrendDayParser.validKey(d.date), !seen.contains(key) else { return nil }
            let pos = d.bullish ?? 0, neg = d.bearish ?? 0, neu = d.neutral ?? 0
            guard pos >= 0, neg >= 0, neu >= 0, pos + neg + neu > 0 else { return nil }
            seen.insert(key)
            return SentimentTrendDay(
                dayKey: key,
                positive: pos, negative: neg, neutral: neu,
                isPartial: d.isPartial ?? false
            )
        }
        // Canonical "yyyy-MM-dd" keys sort chronologically as strings (no Date parse per compare).
        .sorted { $0.dayKey < $1.dayKey }
        self.days = days
        self.sourceHasDays = !days.isEmpty
        // `asOfDayKey` keeps its default: the ET day this answer was decoded on.
    }
}
