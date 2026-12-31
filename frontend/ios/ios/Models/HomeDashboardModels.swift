//
//  HomeDashboardModels.swift
//  ios
//
//  UI models for the redesigned Home dashboard (Caydex Home).
//
//  These are PRESENTATION models for the new home screen — they hold
//  display-ready strings (preformatted prices/percentages) so the views stay
//  dumb. They are intentionally separate from the legacy `HomeModels.swift`
//  feed DTOs so the redesign is self-contained and the old backend-connected
//  Home keeps working untouched.
//
//  Reuse note: `MarketTickerType` (from HomeModels.swift) is reused so a tapped
//  market-pulse item can route to the correct existing detail screen.
//

import SwiftUI

// MARK: - Market Pulse

/// One tile in the horizontally-scrolling "Markets Open" pulse strip
/// (S&P 500, Nasdaq, Bitcoin, …).
struct MarketPulseItem: Identifiable, Hashable {
    /// Stable identity = the symbol (unique within the strip). A per-instance
    /// `UUID()` was re-minted every time the DTO was mapped, so the horizontal
    /// `ForEach` saw an all-new id set on each refresh and tore down/rebuilt all
    /// six cards — harmless when the screen loaded once, visible churn now that
    /// it auto-refreshes. Mirrors `TrackedAsset.id`, which was fixed the same way.
    var id: String { symbol }
    let name: String
    let symbol: String
    let type: MarketTickerType
    /// Pre-formatted price exactly as shown in the design (e.g. "6,952.40", "112,430").
    let priceText: String
    /// Pre-formatted change (e.g. "+0.62%", "-1.85%").
    let changeText: String
    let isPositive: Bool
    /// False when the backend could not measure today's move (a stale or missing
    /// `market_close_snapshot` row leaves the screener path with no denominator). The
    /// card then shows `changeText` — "—" — in the NEUTRAL colour rather than a green
    /// "+0.00%", which is a tile asserting flat-and-up about an unknown move.
    var changeKnown: Bool = true
    /// Latest-session intraday series, ascending = later in the session.
    let spark: [Double]
    /// Prior trading day's close. The card draws a dashed reference line here and
    /// colours the sparkline green ABOVE / red BELOW it. `nil` → the sparkline
    /// anchors to its first point instead.
    let previousClose: Double?
    /// Where `spark` sits inside this asset's session, as fractions of the tile
    /// width. Defaults to the full width — the behaviour before the backend sent
    /// a span — so mock fixtures and any degraded row render exactly as before.
    var sparkFrom: Double = 0
    var sparkTo: Double = 1
    /// Set only when the backend confirmed this listing is delisted (`DelistedListing`). The
    /// tile then shows a "Delisted" pill in place of its price, and no sparkline or change
    /// (owner decision 2026-11-13, D1). Only the Your Watchlist strip can hold one.
    let delisting: DelistedListing?
    /// The newest pre-market / after-hours print's session and its move FROM the regular
    /// price on the tile — the Assets rows' ☾ / ☀ chip (`AssetRow`). Both nil in the regular
    /// session, for the Bitcoin tile (24/7), for a Your Watchlist tile, and from an older
    /// backend. The card still gates on New York's clock (`MarketPulseCard.extendedMove`).
    var extendedSession: ExtendedSession? = nil
    var extendedChangePercent: Double? = nil
    /// The gray after-hours tail's raw inputs (`TrackedAsset.extendedSparkline` & co.).
    /// Stored raw, not as a `SparklineTail`: that type is only Equatable and this one is
    /// Hashable. Read through `afterHoursTail`.
    var extendedSparkline: [Double] = []
    var extendedRegularShare: Double? = nil
    var extendedSpanTo: Double? = nil

    var isDelisted: Bool { delisting != nil }

    /// The drawable gray tail, or nil — the exact guards of `TrackedAsset.afterHoursTail`
    /// (a tail the session line cannot hang off is dropped whole, never half-drawn).
    var afterHoursTail: SparklineTail? {
        let data = extendedSparkline.filter(\.isFinite)
        guard !data.isEmpty,
              let share = extendedRegularShare, share.isFinite,
              let spanTo = extendedSpanTo, spanTo.isFinite,
              share > 0, share < spanTo, spanTo <= 1 else { return nil }
        return SparklineTail(data: data, regularShare: share, spanTo: spanTo)
    }

    // Explicit init with defaults for the trailing fields so existing call sites
    // (the mock fixtures) keep compiling while the live repository supplies them.
    init(name: String, symbol: String, type: MarketTickerType,
         priceText: String, changeText: String, isPositive: Bool,
         spark: [Double], previousClose: Double? = nil,
         sparkFrom: Double = 0, sparkTo: Double = 1,
         changeKnown: Bool = true,
         extendedSession: ExtendedSession? = nil,
         extendedChangePercent: Double? = nil,
         extendedSparkline: [Double] = [],
         extendedRegularShare: Double? = nil,
         extendedSpanTo: Double? = nil,
         delisting: DelistedListing? = nil) {
        self.delisting = delisting
        self.extendedSession = extendedSession
        self.extendedChangePercent = extendedChangePercent
        self.extendedSparkline = extendedSparkline
        self.extendedRegularShare = extendedRegularShare
        self.extendedSpanTo = extendedSpanTo
        self.changeKnown = changeKnown
        self.name = name
        self.symbol = symbol
        self.type = type
        self.priceText = priceText
        self.changeText = changeText
        self.isPositive = isPositive
        self.spark = spark
        self.previousClose = previousClose
        self.sparkFrom = sparkFrom
        self.sparkTo = sparkTo
    }
}

// MARK: - Daily Scanners

enum ScannerKind: Hashable {
    case movers   // Today's Top Movers — gainers / losers toggle
    case volume   // Heavy Traffic — unusual trading volume
    case shorts   // Skeptical Money — highest short interest
}

/// A single leaderboard entry inside a scanner card's expanded list.
/// `primaryText` / `secondaryText` meaning depends on the scanner kind:
///   • movers  → primary = "+14.2%" (colored),  secondary = "$58.30"
///   • volume  → primary = "8.4×"  (white),     secondary = "+3.2%" (colored)
///   • shorts  → primary = "41.2%" (amber),     secondary = "$5.80"
struct ScannerEntry: Identifiable, Hashable {
    let id = UUID()
    let rank: Int
    let symbol: String
    let name: String
    let primaryText: String
    let secondaryText: String
    let isPositive: Bool
    /// Only the head (rank 1) entry carries a sparkline; rows render none.
    var spark: [Double] = []
    /// Session span of `spark`; full width when the server sent none.
    var sparkFrom: Double = 0
    var sparkTo: Double = 1
}

/// One card in the "Daily Scanners" swipeable carousel.
struct DailyScanner: Identifiable {
    /// Stable identity = the kind. Each kind appears at most once per payload
    /// (`HomeRepository.mapScanners` builds one card per kind, and so does the mock).
    ///
    /// ⚠️ Never a fresh `UUID()` again. `mapScanners` re-runs on every fetch and the Home
    /// ViewModel re-assigns `data` on its 60 s auto-refresh, so a minted id gave every card a
    /// NEW identity once a minute: `DailyScannersSection` keys the carousel and `.id(...)` on
    /// it, SwiftUI rebuilt each `ScannerCard`, and its local state reset — the Gainers/Losers
    /// toggle snapped back to Gainers (TestFlight 1.0 (9)), and the expanded-card set on the
    /// Home screen held ids that no longer existed, so open cards closed by themselves.
    var id: ScannerKind { kind }
    let kind: ScannerKind
    let title: String
    let subtitle: String
    let iconSystemName: String
    let accent: Color
    /// Pill shown top-right for volume/shorts ("Volume", "Shorts"). Movers shows
    /// a Gainers/Losers toggle instead, so this is nil there.
    let badgeText: String?
    /// Label on the expand button ("See full leaderboard", …).
    let expandCTA: String
    /// Optional explainer note (shorts card only).
    let infoNote: String?

    // Movers uses two lists (toggle); volume/shorts use `entries`.
    let gainers: [ScannerEntry]
    let losers: [ScannerEntry]
    let entries: [ScannerEntry]

    /// nil for a live card. "Sep 25" — the session its numbers describe — when this card is
    /// the on-device snapshot from an EARLIER US-market session
    /// (`HomeDashboardViewModel.presentedSnapshot`): `ScannerCard` then drops its "#1 today",
    /// because that ranking is not today's.
    var asOfDayLabel: String? = nil

    init(
        kind: ScannerKind,
        title: String,
        subtitle: String,
        iconSystemName: String,
        accent: Color,
        badgeText: String? = nil,
        expandCTA: String,
        infoNote: String? = nil,
        gainers: [ScannerEntry] = [],
        losers: [ScannerEntry] = [],
        entries: [ScannerEntry] = []
    ) {
        self.kind = kind
        self.title = title
        self.subtitle = subtitle
        self.iconSystemName = iconSystemName
        self.accent = accent
        self.badgeText = badgeText
        self.expandCTA = expandCTA
        self.infoNote = infoNote
        self.gainers = gainers
        self.losers = losers
        self.entries = entries
    }

    /// This card under another title, dated `asOfDayLabel`. Every field is `let`, so this is
    /// a copy; the rows and the stable `id` (the kind) are unchanged.
    func relabelled(title: String, asOfDayLabel: String?) -> DailyScanner {
        var copy = DailyScanner(
            kind: kind,
            title: title,
            subtitle: subtitle,
            iconSystemName: iconSystemName,
            accent: accent,
            badgeText: badgeText,
            expandCTA: expandCTA,
            infoNote: infoNote,
            gainers: gainers,
            losers: losers,
            entries: entries
        )
        copy.asOfDayLabel = asOfDayLabel
        return copy
    }
}

// MARK: - App-Exclusive Signals

/// A leader inside an expanded signal row (e.g. "NVDA · 4 buys").
struct SignalLeader: Identifiable, Hashable {
    /// Stable identity = the symbol. A per-instance `UUID()` was re-minted on every 60 s
    /// refresh, so `ForEach(signal.leaders)` in `SignalDisclosureRow` tore down and rebuilt
    /// every leader row of an open card once a minute — the churn already fixed for
    /// `MarketPulseItem.id` and `ExclusiveSignal.id`. Unique within one card: every backend
    /// aggregator keys its entries on the symbol (congress / whale / CEO aggregate per
    /// symbol; earnings dedups into `best[sym]`).
    var id: String { symbol }
    let symbol: String
    /// Cleaned company name (e.g. "Nike"); "" for congress/whale rows (backend sends
    /// no name there) — the row then shows the ticker alone.
    let companyName: String
    let stat: String
}

/// One row in the glowing "App-Exclusive Signals" card.
struct ExclusiveSignal: Identifiable {
    /// Stable identity = the kind, plus the lock state. A fresh `UUID()` re-minted every row
    /// on the 60 s Home refresh, so an expanded row closed itself (the Home screen's
    /// `expandedSignalIDs` held ids that no longer existed) — see `DailyScanner.id`.
    ///
    /// Why not the kind alone: `HomeRepository.mapSignals` emits one row per kind, but the
    /// `SignalDisclosureRow` preview lists `signals + lockedSignals` side by side, and two
    /// equal ids in one `ForEach` is undefined behaviour. The lock is also a genuinely
    /// different row (it never expands; its tap opens the paywall), so an upgrade mid-session
    /// rebuilding the row is correct, not a cost.
    var id: String { isLocked ? "\(kind)#locked" : kind }
    /// "congress" | "whale" | "earnings" | "ceo" — routes the leader tap (the
    /// `drillDownKinds` open the per-ticker detail; earnings opens TickerDetailView).
    let kind: String
    /// The row's only label — there is no subtitle (it truncated on every row and was
    /// removed, TestFlight 2026-09-23).
    let title: String
    let iconSystemName: String
    let accent: Color
    /// The headline ticker — or, when `isLocked`, the server's bullet MASK. The real
    /// symbol is never sent to a locked caller, so the row's blur is cosmetic on top of
    /// a server-side redaction rather than the gate itself.
    let topSymbol: String
    /// Survives the lock: "3 members disclosed buys" names no ticker, and it is what makes the
    /// upgrade feel worth taking.
    let topStat: String
    /// Empty when `isLocked` — a locked row opens the paywall instead of expanding.
    let leaders: [SignalLeader]
    /// Signals are a Pro/Max surface (backend `entitlements.signals_unlocked`). Free and
    /// guest callers still see the card, with the ticker withheld.
    var isLocked: Bool = false
    /// How many leaders are behind the lock — for upsell copy ("Unlock all 10").
    var lockedCount: Int = 0

    /// The kinds whose leaders open `SignalTickerDetailView` (who bought, when, how
    /// much). The single iOS copy of the backend's `_VALID_SIGNAL_KINDS` — a kind missing
    /// here silently routes to the plain ticker screen, and one the backend lacks 400s.
    /// Pinned both ways by `backend/tests/test_ios_signal_kinds_parity.py`.
    static let drillDownKinds: Set<String> = ["whale", "congress", "ceo"]
}

// MARK: - Emerging Frontiers (Trending Themes)

/// One tile in the "Emerging Frontiers" grid — a server-driven megatrend card.
struct TrendingTheme: Identifiable {
    let id = UUID()
    /// Stable server id (e.g. "silicon-rush") — opens the theme detail on tap.
    let slug: String
    /// The "Next-Wave" name shown on the card, e.g. "The New Oil".
    let title: String
    /// The line under the title on the theme's page. The card does not draw it: it travels
    /// with the tap so the page paints its hero at once. nil from an older backend.
    var subtitle: String? = nil
    /// e.g. "8 stocks".
    let count: String
    /// Pre-formatted signed change, e.g. "+3.4%". Empty when the backend had no
    /// resolvable quotes → the tile hides the badge.
    let changeText: String
    /// The trading day that change describes (ISO, New York), named on the theme's page.
    var changeDay: String? = nil
    /// Drives the badge colour (green up / red down).
    let isPositive: Bool
    /// Remote card image (Supabase Storage). `nil`/empty → an accent-gradient
    /// placeholder is drawn instead.
    let imageUrl: String?
    let accent: Color
    /// The same accent as the theme page's hero draws it (`.fill`, under white ink) — the
    /// tile's `accent` is `.graphic`. Clamped in the repository, like `accent`.
    var heroAccent: Color = AppColors.primaryFill
    /// Day the monthly review last checked this list; the section header shows the
    /// newest one once ("Updated Oct 1") — every theme is reviewed in the same run.
    var reviewedOn: Date? = nil

    /// This card's number, for the badge on the theme's own page.
    var dayMove: ThemeDayMove? {
        changeText.isEmpty ? nil
            : ThemeDayMove(text: changeText, day: changeDay, isPositive: isPositive)
    }
}

/// A theme's day change as both badges show it: the card prints `text` alone (every card is
/// about the same day), the theme page adds the day.
struct ThemeDayMove {
    let text: String
    /// ISO trading day, New York; nil → unknown, and no day is named.
    let day: String?
    let isPositive: Bool

    /// What the theme page shows: exactly the tapped card's number when the page opens (the two
    /// are cached apart, so they can be minutes out of step), and the page's own once it has
    /// been reloaded or its rows are about another trading day.
    static func shown(page: ThemeDayMove?, card: ThemeDayMove?, reloaded: Bool) -> ThemeDayMove? {
        guard let page else { return card }
        guard let card, !reloaded, card.day == page.day else { return page }
        return card
    }
}

/// A theme card's day change → what the badge prints, its colour, and the day it is about.
enum ThemeDayChange {
    /// `1.534 → "+1.53%"`; nil / non-finite → "" (no badge). A move that rounds to zero prints
    /// "+0.00%": a raw "-0.00%" in red read as a loss.
    static func text(_ percent: Double?) -> String {
        guard let percent, percent.isFinite else { return "" }
        let rounded: Double = (percent * 100).rounded() / 100
        return String(format: "%+.2f%%", rounded == 0 ? 0 : rounded)
    }

    /// The sign of the PRINTED number, so the colour can never contradict it.
    static func readsNonNegative(_ percent: Double?) -> Bool {
        guard let percent, percent.isFinite else { return true }
        return (percent * 100).rounded() >= 0
    }

    /// Whether that day is today in New York, whatever zone the phone is in.
    static func isToday(_ iso: String?, now: Date) -> Bool {
        guard let day = ThemeReviewDate.parse(iso) else { return false }
        return ThemeReviewDate.iso(day) == newYorkDay.string(from: now)
    }

    private static let newYorkDay: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "America/New_York")
        f.dateFormat = "yyyy-MM-dd"
        return f
    }()
}

/// A server series → the points a line can draw.
enum ThemeTrend {
    /// Finite points only; fewer than two cannot draw a line, so none are returned.
    static func points(_ raw: [Double]?) -> [Double] {
        let finite = (raw ?? []).filter { $0.isFinite }
        return finite.count >= 2 ? finite : []
    }
}

/// "2026-10-01" ⇄ "Oct 1". A date-only wire value is parsed AND printed in UTC, so a
/// reader west of Greenwich never sees the review dated the day before.
enum ThemeReviewDate {
    static func parse(_ iso: String?) -> Date? {
        guard let iso, iso.count >= 10 else { return nil }
        return parser.date(from: String(iso.prefix(10)))
    }

    static func short(_ date: Date) -> String { printer.string(from: date) }

    /// "Dec 2025".
    static func monthYear(_ date: Date) -> String { monthPrinter.string(from: date) }

    /// "2025-12-18" — what `parse` reads.
    static func iso(_ date: Date) -> String { parser.string(from: date) }

    private static let parser: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        f.dateFormat = "yyyy-MM-dd"
        return f
    }()

    private static let printer: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        f.dateFormat = "MMM d"
        return f
    }()

    private static let monthPrinter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        f.dateFormat = "MMM yyyy"
        return f
    }()
}

// MARK: - Aggregate

/// Everything the redesigned Home screen renders, supplied by `HomeRepositoryProtocol`.
struct HomeDashboardData {
    let marketStatusText: String   // "Markets Open"
    let marketIsOpen: Bool
    let pulse: [MarketPulseItem]
    /// `var` for one reason: `HomeDashboardViewModel.presentedSnapshot` dates the movers card of
    /// an earlier session's snapshot by copying the whole dashboard and replacing only this
    /// field, so no other section can be dropped on the way. Every other field stays `let`.
    var scanners: [DailyScanner]
    let signals: [ExclusiveSignal]
    let themes: [TrendingTheme]
    /// The user's OWN watchlist — the only user-scoped section on Home. Empty for an
    /// anonymous caller, and empty when the backend read degraded; either way the
    /// view hides the section rather than rendering a header over nothing.
    let watchlist: [MarketPulseItem]
    /// The heading that section renders under: the name of the user's ACTIVE GROUP, so
    /// this screen, the Updates chips and the Tracking tab all say the same word. Falls
    /// back to "Your Watchlist" when the user has no active group.
    let watchlistTitle: String
    /// True when `watchlistTitle` names a real group the user owns. The ONLY way to tell an
    /// empty GROUP ("Crypto", just created) from a user with no tickers at all — both are an
    /// empty `watchlist`, and the section hides itself for the second.
    let watchlistIsGroup: Bool
    /// "Trillion-Dollar Club Bets" (see `TrillionClubModels.swift`). Empty → the section hides.
    /// Defaulted so a constructor that predates the section still compiles; both repositories
    /// pass it explicitly (`HomeRepository.mapTrillionClub` / the mock).
    var trillionClub: TrillionClubGroup = .empty
}

// MARK: - Snapshot eligibility (HomeDashboardSnapshotStore)

extension HomeDashboardData {
    /// The entitled-ETF tiles the backend's pulse strip carries — `len(_PULSE_SYMBOLS)` in
    /// `home_dashboard_service.py`, pinned equal by `test_ios_home_instant_paint_guards.py`.
    nonisolated static let expectedEquityPulseTiles = 5

    /// Pulse tiles that are NOT the crypto tile — the backend's `_equity_tile_count`. The
    /// crypto tile comes from a separate upstream and cache, so its absence alone is not a
    /// degraded strip.
    var equityPulseTileCount: Int {
        pulse.filter { $0.type != .crypto }.count
    }

    /// Whether this dashboard may REPLACE the on-device snapshot.
    ///
    /// The backend has no degraded flag — a section that timed out is simply served empty — so
    /// completeness is judged here: the whole equity pulse strip, and at least one other
    /// section. A degraded 200 must never overwrite a good snapshot (the same "refuse degraded
    /// over good" rule as `WidgetSnapshotStore`), or the next cold launch paints the outage.
    var isWorthPersisting: Bool {
        equityPulseTileCount >= Self.expectedEquityPulseTiles
            && !(scanners.isEmpty && signals.isEmpty && themes.isEmpty && trillionClub.isEmpty)
    }

    /// The watchlist heading when the user has no active group — the backend's
    /// `_WATCHLIST_DEFAULT_TITLE`, pinned equal by `test_ios_home_instant_paint_guards.py`.
    /// `HomeRepository` falls back to it for a missing or blank title.
    nonisolated static let defaultWatchlistTitle = "Your Watchlist"

    /// The shape the backend sends when the watchlist read DEGRADED (`_get_watchlist_guarded`
    /// on a timeout or a read error answers `("Your Watchlist", False, [])`) — on the wire,
    /// the same as a user with no tickers.
    var hasDefaultEmptyWatchlist: Bool {
        watchlist.isEmpty && !watchlistIsGroup && watchlistTitle == Self.defaultWatchlistTitle
    }

    /// This dashboard's watchlist came back with NO tiles where `saved`'s has some, in a shape
    /// a failed read produces — so `HomeDashboardSnapshotStore.save` will not let it replace
    /// `saved`. Two shapes, and the backend flags neither:
    ///   • the degraded-read shape (`hasDefaultEmptyWatchlist`), whatever list was saved — a
    ///     group user's read that timed out also answers it;
    ///   • the SAME list (heading and group-ness) with every tile gone — `_build_watchlist`
    ///     drops each tile it has no quote for, so a failed quote fetch empties a group.
    /// A different list that is empty (the user switched to a new, empty group) is real.
    func hasDegradedWatchlist(comparedTo saved: HomeDashboardData) -> Bool {
        guard watchlist.isEmpty, !saved.watchlist.isEmpty else { return false }
        if hasDefaultEmptyWatchlist { return true }
        return watchlistTitle == saved.watchlistTitle && watchlistIsGroup == saved.watchlistIsGroup
    }
}

// MARK: - Live wire models (DTOs)

/// Decoded from `GET /api/v1/home/dashboard` by the live `HomeRepository`, then
/// mapped into the presentation models above. These carry RAW numbers — the
/// repository formats them into the display strings the views consume.
///
/// Explicit snake_case `CodingKeys` are required: the iOS `APIClient` decoder
/// deliberately does NOT use `.convertFromSnakeCase`, so every DTO declares its
/// own keys (mismatch = a decode crash).
struct HomeDashboardResponseDTO: nonisolated Decodable {
    let marketStatusText: String
    let marketIsOpen: Bool
    let pulse: [MarketPulseItemDTO]
    /// Optional so an older backend that omits it can't crash decode.
    let scanners: ScannerGroupsDTO?
    /// Optional for the same reason — a backend that predates signals decodes nil.
    let signals: SignalGroupsDTO?
    /// Optional for the same reason — a backend that predates themes decodes nil.
    let themes: ThemesGroupDTO?
    /// The caller's OWN watchlist — the one user-scoped section on Home. Optional for
    /// the same reason as the others, and empty for an anonymous caller. Reuses the
    /// pulse tile shape; `spark` is always empty here (a per-ticker intraday series
    /// would be one API call each on the most-visited screen).
    let watchlist: [MarketPulseItemDTO]?
    /// The active group's name (migration 126). Optional so a backend that predates it
    /// decodes nil and the repository falls back to the label this section always showed.
    let watchlistTitle: String?
    /// Optional so a backend predating migration 126 decodes as "not a group" — which is
    /// exactly how that backend behaves.
    let watchlistIsGroup: Bool?
    /// "Trillion-Dollar Club Bets" (migration 175). Optional for the same reason as the others,
    /// AND its decoder cannot throw (`TrillionClubGroupDTO.init(from:)`): a malformed group
    /// hides that one section instead of failing this whole decode.
    let trillionClub: TrillionClubGroupDTO?

    enum CodingKeys: String, CodingKey {
        case marketStatusText = "market_status_text"
        case marketIsOpen = "market_is_open"
        case pulse
        case scanners
        case signals
        case themes
        case watchlist
        case watchlistTitle = "watchlist_title"
        case watchlistIsGroup = "watchlist_is_group"
        case trillionClub = "trillion_club"
    }
}

/// One Market Pulse tile as served by the backend (raw values).
struct MarketPulseItemDTO: nonisolated Decodable {
    let symbol: String
    let name: String
    let type: String          // "index" | "crypto" | "commodity" | "stock" | "etf"
    let price: Double
    let changePercent: Double
    /// Was `changePercent` actually measured? Optional for the same reason `sparkFrom`
    /// is: a non-Optional field named in `CodingKeys` throws `keyNotFound` against a
    /// backend that predates it, which would blank the WHOLE Home dashboard until
    /// Railway deploys. `HomeRepository` substitutes `true` — the pre-flag meaning.
    let changeKnown: Bool?
    /// Prior trading day's close → the dashed reference line. May be null.
    let previousClose: Double?
    /// Latest-session intraday closes, oldest-first. May be empty.
    let spark: [Double]
    /// Where `spark` sits inside this asset's own session, as fractions of the
    /// tile width — the series' only time axis.
    ///
    /// ⚠️ **Optional on purpose.** A non-Optional `var x: Double = 1` whose name is
    /// in `CodingKeys` still emits a plain `decode(...)` and throws `keyNotFound`
    /// against a backend that predates the field — the exact trap that shipped
    /// `PortfolioDTO.isActive`. Here that would blank the WHOLE Home dashboard
    /// against production until Railway deploys. `HomeRepository` substitutes the
    /// full-width default.
    let sparkFrom: Double?
    let sparkTo: Double?
    /// The delisting label's four keys (`DelistedListing`). All null unless the backend
    /// confirmed a delisting. ⚠️ Optional for the same reason as `sparkFrom`: a non-Optional
    /// key would blank the WHOLE Home dashboard against a backend (or a saved snapshot) that
    /// predates it. `HomeRepository.mapPulse` turns them into the model's `delisting`.
    let listingStatus: String?
    let delistedDate: String?
    let delistedExchange: String?
    let lastTradeDate: String?
    /// The pre-market / after-hours print and its gray tail (`MarketPulseItem.extended*`).
    /// ⚠️ ALL Optional, for the same reason as `sparkFrom`: `HomeDashboardSnapshotStore`
    /// re-decodes saved raw bytes (up to 96 h old) through this DTO, and an older backend
    /// omits them — a non-Optional key would blank the WHOLE Home dashboard.
    let extendedPrice: Double?
    let extendedChangePercent: Double?
    let extendedSession: String?
    let extendedSparkline: [Double]?
    let extendedRegularShare: Double?
    let extendedSpanTo: Double?
    /// The night session's print and its move, both or neither (`overnight_*`). Optional too.
    let overnightPrice: Double?
    let overnightChangePercent: Double?

    enum CodingKeys: String, CodingKey {
        case symbol, name, type, price, spark
        case extendedPrice = "extended_price"
        case extendedChangePercent = "extended_change_percent"
        case extendedSession = "extended_session"
        case extendedSparkline = "extended_sparkline"
        case extendedRegularShare = "extended_regular_share"
        case extendedSpanTo = "extended_span_to"
        case overnightPrice = "overnight_price"
        case overnightChangePercent = "overnight_change_percent"
        case changePercent = "change_percent"
        case changeKnown = "change_known"
        case previousClose = "previous_close"
        case sparkFrom = "spark_from"
        case sparkTo = "spark_to"
        case listingStatus = "listing_status"
        case delistedDate = "delisted_date"
        case delistedExchange = "delisted_exchange"
        case lastTradeDate = "last_trade_date"
    }
}

// MARK: - Daily Scanner DTOs

/// One ranked leaderboard row (raw numbers; the repository formats them per kind).
struct ScannerRowDTO: nonisolated Decodable {
    let rank: Int
    let symbol: String
    let name: String
    let price: Double
    let changePercent: Double
    let marketCap: Double?              // shown next to price as "· 45.2B Cap"
    let volumeMultiple: Double?         // Heavy Traffic (RVOL)
    let shortPercentOfFloat: Double?    // Skeptical Money
    let spark: [Double]                 // rank-1 only, else []
    /// Session span of `spark` — Optional for the same reason as
    /// `MarketPulseItemDTO.sparkFrom`; see that comment before making it required.
    let sparkFrom: Double?
    let sparkTo: Double?

    enum CodingKeys: String, CodingKey {
        case rank, symbol, name, price, spark
        case changePercent = "change_percent"
        case marketCap = "market_cap"
        case volumeMultiple = "volume_multiple"
        case shortPercentOfFloat = "short_percent_of_float"
        case sparkFrom = "spark_from"
        case sparkTo = "spark_to"
    }
}

/// One scanner card's data. Movers uses gainers+losers; volume/shorts use entries.
struct ScannerGroupDTO: nonisolated Decodable {
    let kind: String
    let gainers: [ScannerRowDTO]
    let losers: [ScannerRowDTO]
    let entries: [ScannerRowDTO]
    /// Card-level "as of" settlement date (ISO `yyyy-MM-dd`) — SHORTS only; nil
    /// for movers/volume (and for shorts when no shown row carries a date). The
    /// repository renders it as the "As of Jun 15" subtitle. Optional → decode-safe.
    let asOfDate: String?

    enum CodingKeys: String, CodingKey {
        case kind, gainers, losers, entries
        case asOfDate = "as_of_date"
    }
}

/// The three scanner cards. A null group → that card is omitted.
struct ScannerGroupsDTO: nonisolated Decodable {
    let movers: ScannerGroupDTO?
    let volume: ScannerGroupDTO?
    let shorts: ScannerGroupDTO?
}

// MARK: - App-Exclusive Signal DTOs

/// One ranked leader row in a signal card (raw numbers; the repository formats
/// them per kind). `value` is polymorphic by the enclosing group's `kind`:
/// congress → distinct-member count · whale → distinct-fund count · earnings →
/// SIGNED EPS surprise % (beat +, miss −) · ceo → total USD bought by the CEO(s)
/// in the last 30 days of Form 4 filings. All keys are already snake_case-safe
/// (single words), so no `CodingKeys` map is needed.
struct SignalRowDTO: nonisolated Decodable {
    let rank: Int
    let symbol: String
    /// Optional for decode-safety: the backend always sends it (defaults to "")
    /// but it's unused by `mapSignals`, so a missing key must NOT crash the whole
    /// dashboard decode. `?` makes `keyNotFound` a no-op instead of a fatal error.
    let name: String?
    let value: Double
}

/// One signal card's data. The headline (top ticker + its stat) is `entries[0]`
/// — the repository derives it, mirroring the scanner cards.
struct SignalGroupDTO: nonisolated Decodable {
    let kind: String                // "congress" | "whale" | "earnings" | "ceo"
    let entries: [SignalRowDTO]
    /// Card-level "as of" context (ISO `yyyy-MM-dd`) or nil. Optional → decode-safe.
    let asOfDate: String?

    // ── Tier gate (backend `entitlements.signals_unlocked`) ───────────────────
    // Optional for the same decode-safety reason as `name` above, and with a second
    // consequence worth stating: absent → `?? false` → UNLOCKED. A new build talking to
    // an older backend therefore behaves exactly as it does today, rather than showing a
    // phantom lock on data it was served in full. Failing open is correct HERE because
    // the enforcement is server-side — the older backend simply sent the real tickers.
    let isLocked: Bool?
    /// The plan that unlocks ("pro"), echoed from the server so the client never carries
    /// a second copy of the tier ladder.
    let tierRequired: String?
    /// Leaders withheld behind the lock.
    let lockedCount: Int?

    enum CodingKeys: String, CodingKey {
        case kind, entries
        case asOfDate = "as_of_date"
        case isLocked = "is_locked"
        case tierRequired = "tier_required"
        case lockedCount = "locked_count"
    }
}

/// The App-Exclusive Signal cards. A null (or absent) group → that card is omitted, so
/// this build decodes an older backend that never sends `ceo`, and an older build
/// ignores the key. Every group stays Optional — a required one would crash the whole
/// dashboard decode the day its source degrades.
struct SignalGroupsDTO: nonisolated Decodable {
    let congress: SignalGroupDTO?
    let whale: SignalGroupDTO?
    let earnings: SignalGroupDTO?
    let ceo: SignalGroupDTO?
}

// MARK: - Emerging Frontiers (Trending Theme) DTOs

/// One Emerging Frontiers card as served by the backend (raw numbers; the
/// repository formats count/percent + picks the badge colour). `category` and the
/// constituent tickers are NOT on the wire — they drive the metrics server-side,
/// so editing them in Supabase updates the card with no app release.
struct TrendingThemeDTO: nonisolated Decodable {
    let slug: String
    let title: String
    /// Public Supabase Storage URL, or nil → the tile draws an accent gradient.
    let imageUrl: String?
    /// 6-digit hex WITHOUT a leading '#', e.g. "22D3EE". Decoded via `Color(hex:)`.
    let accentHex: String
    /// Number of configured tickers → "N stocks".
    let tickerCount: Int
    /// Avg daily % over the resolvable tickers; nil → the tile hides the % badge.
    let changePercent: Double?
    /// The trading day `changePercent` describes ("2026-12-18") → "today" / "Fri".
    let changeDate: String?
    // Monthly rotation + daily insights (backend migration 174). ALL optional: an older
    // backend, an un-migrated database, or a theme not reviewed yet simply omits them.
    /// ISO date the monthly review last checked this list ("2026-10-01").
    let updatedOn: String?
    /// Stocks replaced in that review (0 = reviewed, nothing better found).
    let changeCount: Int?
    /// Equal-weight 1-month return of the current stocks, as a FRACTION (0.042 = +4.2%), and
    /// its series. Not drawn since 2026-12-20: a red month under a green day read as a
    /// contradiction. The server still sends both for the 1.05 app.
    let return1m: Double?
    let spark1m: [Double]?
    /// The theme page's subtitle, sent with the card so a tap paints the page's hero at once.
    /// Optional (decoded only if present): an older backend — and every Home snapshot saved
    /// before it — has no such key, and a missing key must never fail the whole dashboard.
    let subtitle: String?

    enum CodingKeys: String, CodingKey {
        case slug, title
        case imageUrl = "image_url"
        case accentHex = "accent_hex"
        case tickerCount = "ticker_count"
        case changePercent = "change_percent"
        case changeDate = "change_date"
        case updatedOn = "updated_on"
        case changeCount = "change_count"
        case return1m = "return_1m"
        case spark1m = "spark_1m"
        case subtitle
    }
}

/// The Emerging Frontiers list. The wire shape is an OBJECT (`{"themes":[...]}`,
/// symmetric with ScannerGroupsDTO/SignalGroupsDTO), so this wrapper matches it
/// exactly — decoding the field as a bare array would crash. Empty list → hidden.
struct ThemesGroupDTO: nonisolated Decodable {
    let themes: [TrendingThemeDTO]
}
