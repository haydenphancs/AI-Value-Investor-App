//
//  HomeRepository.swift
//  ios
//
//  Repository layer for the redesigned Home dashboard.
//
//  Follows the same MVVM + Repository pattern as `StockRepository`: a protocol
//  the ViewModel depends on, with a swappable implementation. `HomeRepository`
//  is the live one (`GET /home/dashboard`) and the ViewModel's default;
//  `MockHomeRepository` is a UI-only data source (no backend / Supabase) populated
//  with realistic dummy data for previews and tests.
//

import SwiftUI

// MARK: - Protocol

protocol HomeRepositoryProtocol {
    /// Fetch everything the Home dashboard renders — plus, from a live source, the exact
    /// response bytes `HomeDashboardSnapshotStore` persists.
    func fetchHomeDashboard() async throws -> HomeDashboardFetch
}

/// One fetch: the mapped dashboard, and the wire bytes it was decoded from.
///
/// `body == nil` means "not persistable" — the mock and the previews have no wire bytes, so
/// nothing they return is ever written to the on-device snapshot.
struct HomeDashboardFetch {
    let data: HomeDashboardData
    let body: Data?
}

// MARK: - Live implementation (backend-backed)

/// Talks to `GET /api/v1/home/dashboard` via `APIClient`, decodes the
/// aggregated DTO, and maps it into the display-ready presentation models.
///
/// Mirrors `StockRepository`: an injected `APIClient`, with errors left to
/// propagate (the ViewModel maps them via `AppError`). Number→string
/// formatting and the green/red `isPositive` flag are computed HERE so the
/// views stay dumb — exactly what the mock did, just from live data.
///
/// All four sections are served: Market Pulse, Daily Scanners, App-Exclusive
/// Signals, and Emerging Frontiers themes. A section whose group is null/empty
/// maps to `[]`, which `HomeDashboardView` renders as nothing (the section hides).
final class HomeRepository: HomeRepositoryProtocol {

    private let apiClient: APIClient

    init(apiClient: APIClient = .shared) {
        self.apiClient = apiClient
    }

    func fetchHomeDashboard() async throws -> HomeDashboardFetch {
        // `requestReturningBody`, not `request`: the same gate, 401 refresh, GET-only 5xx retry
        // and error contract, but it also hands back the bytes it decoded, which the
        // ViewModel persists as the on-device snapshot after a successful load.
        let (dto, body) = try await apiClient.requestReturningBody(
            endpoint: .getHomeDashboard,
            responseType: HomeDashboardResponseDTO.self
        )
        return HomeDashboardFetch(data: Self.map(dto), body: body)
    }

    /// A persisted response body → the dashboard, through the SAME decode and mapping as a
    /// live fetch. Used by `HomeDashboardSnapshotStore.prime` at launch.
    ///
    /// Decoded by `APIClient`'s own decoder (same configuration, same isolation as the live
    /// path), so a file written by an older build reads exactly as that build's response
    /// would today — and a body the current DTOs cannot read throws `APIError.decodingError`,
    /// which the store answers by deleting the file.
    static func dashboard(fromSnapshotBody body: Data, apiClient: APIClient = .shared) async throws -> HomeDashboardData {
        let dto = try await apiClient.decodeBody(HomeDashboardResponseDTO.self, from: body)
        return map(dto)
    }

    // MARK: - DTO → presentation mapping
    //
    // ⚠️ These are invoked as `.map { mapPulse($0) }`, never `.map(mapPulse)`.
    //
    // An UNAPPLIED method reference is converted to a *nonisolated* function type, so
    // `dto.pulse.map(mapPulse)` calls a `@MainActor` helper from a nonisolated context and
    // warns (an error in Swift 6). A closure LITERAL formed here inherits this type's
    // MainActor isolation, and `map` is a synchronous `rethrows` call, so it is free to run
    // it. Wrapping is deliberately preferred over marking these `nonisolated`: they build
    // `MarketPulseItem` / `DailyScanner` and read `AppColors`, so making them nonisolated
    // only moves the same warning into the model and theme layers.

    private static func map(_ dto: HomeDashboardResponseDTO) -> HomeDashboardData {
        HomeDashboardData(
            marketStatusText: dto.marketStatusText,
            marketIsOpen: dto.marketIsOpen,
            pulse: dto.pulse.map { mapPulse($0) },
            scanners: mapScanners(dto.scanners),
            signals: mapSignals(dto.signals),
            themes: mapThemes(dto.themes),
            // Same tile shape as the pulse strip, so the same mapper. `spark` arrives
            // empty by design (a per-ticker intraday series would be one call each on
            // the most-visited screen), which the card already handles.
            watchlist: (dto.watchlist ?? []).map { mapWatchlistTile($0) },
            watchlistTitle: watchlistTitle(dto.watchlistTitle),
            watchlistIsGroup: dto.watchlistIsGroup ?? false,
            trillionClub: mapTrillionClub(dto.trillionClub)
        )
    }

    // MARK: - Trillion-Dollar Club Bets mapping

    /// The served group → the presentation group. All validation lives in
    /// `TrillionClubGroup(dto:)` (Foundation-only, so the backend suite can EXECUTE it):
    /// unknown card kinds, unsourced stakes, non-finite figures and duplicate slugs are
    /// dropped there and logged. An absent or unreadable group maps to `.empty`, which
    /// `HomeDashboardView` renders as nothing.
    ///
    /// Unlike the themes, nothing here carries a server colour, so there is no clamp to apply.
    static func mapTrillionClub(_ dto: TrillionClubGroupDTO?) -> TrillionClubGroup {
        guard let dto else { return .empty }
        return TrillionClubGroup(dto: dto)
    }

    /// The active group's name, or the label this section always showed.
    ///
    /// Two things land on the fallback: a backend that predates migration 126 (sends no
    /// key at all) and a name that is present but blank. The second matters because the
    /// header is the only text in that row — an empty string renders as a bare star icon
    /// floating over the cards, which reads as a layout bug rather than a missing name.
    private static func watchlistTitle(_ raw: String?) -> String {
        let trimmed = raw?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return trimmed.isEmpty ? HomeDashboardData.defaultWatchlistTitle : trimmed
    }

    /// Watchlist tiles are labelled with the SYMBOL ("ORCL"), not the company name
    /// ("Oracle Corporation").
    ///
    /// Market Pulse wants the opposite — "S&P 500 ETF" is what that instrument is called,
    /// and "SPY" would be noise — which is why this is a second mapper rather than a
    /// change to `mapPulse`. (The strip used to carry index symbols; FMP 402s those, so
    /// it now carries the entitled funds and names them accordingly.) The two strips share `MarketPulseCard`, so the choice has to be made
    /// here at the mapping boundary and not in the view: the card stays dumb and renders
    /// whatever `name` it is handed.
    ///
    /// Symbols also fit. Every tile in a strip takes the width of the WIDEST
    /// (`EqualWidthHStack`), so one long company name ("Oracle Corporation") would widen
    /// every holding in the row; a symbol keeps the row at the 88pt floor.
    private static func mapWatchlistTile(_ dto: MarketPulseItemDTO) -> MarketPulseItem {
        let tile = mapPulse(dto)
        return MarketPulseItem(
            name: dto.symbol,          // the ONLY difference from a pulse tile
            symbol: tile.symbol,
            type: tile.type,
            priceText: tile.priceText,
            changeText: tile.changeText,
            isPositive: tile.isPositive,
            spark: tile.spark,
            previousClose: tile.previousClose,
            sparkFrom: tile.sparkFrom,
            sparkTo: tile.sparkTo,
            changeKnown: tile.changeKnown,
            // Forwarded like every other field: today the backend sends none for a
            // watchlist tile, but a rebuild that dropped them would silently lose the chip
            // the day it does.
            extendedSession: tile.extendedSession,
            extendedChangePercent: tile.extendedChangePercent,
            extendedSparkline: tile.extendedSparkline,
            extendedRegularShare: tile.extendedRegularShare,
            extendedSpanTo: tile.extendedSpanTo,
            // The ONLY Home strip that can hold a delisted symbol: dropping this here would
            // show its stale last close as a live price (the init defaults it to nil).
            delisting: tile.delisting
        )
    }

    /// A wire Double rendered as a whole count. `Int(Double)` TRAPS on NaN/±inf and on
    /// anything past 2^53 — a fatalError, not a throw — so a decoded value is bounded
    /// before conversion. Counts are small; anything else is clamped, never crashed on.
    static func wholeCount(_ value: Double) -> Int {
        guard value.isFinite else { return 0 }
        let bounded = min(max(value, 0), 1_000_000_000)
        return Int(bounded.rounded())
    }

    private static func mapPulse(_ dto: MarketPulseItemDTO) -> MarketPulseItem {
        let type = MarketTickerType.resolve(dto.type, symbol: dto.symbol)
        // Collapse signed zero before BOTH the colour test and the format: `-0.0`
        // satisfies `>= 0` (so the tile paints green) while "%+.2f" preserves the
        // sign bit and prints "-0.00%". The backend now normalises too; this keeps
        // the client correct against any older/other producer.
        let change = dto.changePercent == 0 ? 0 : dto.changePercent
        // `?? true` — absent means the backend predates the flag, i.e. "measured".
        let changeKnown = dto.changeKnown ?? true
        // The pre-market / after-hours chip: a known session AND a finite move, and only
        // beside a MEASURED day change (a chip next to a "—" states a move from a number the
        // tile does not have). The backend applies the same rule; this holds against any
        // other producer. A tail rides only beside the chip, as on the Assets rows.
        // The night session's print takes the chip over while it is the newest trade.
        let overnightPercent = dto.overnightChangePercent.flatMap { $0.isFinite ? $0 : nil }
        let extendedSession = overnightPercent != nil
            ? ExtendedSession.overnight
            : dto.extendedSession.flatMap(ExtendedSession.init(rawValue:))
        let extendedPercent = overnightPercent
            ?? dto.extendedChangePercent.flatMap { $0.isFinite ? $0 : nil }
        let showsExtended = changeKnown && extendedSession != nil && extendedPercent != nil
        return MarketPulseItem(
            name: dto.name,
            symbol: dto.symbol,
            type: type,
            priceText: formatPrice(dto.price, type: type),
            // An unmeasured move renders as a dash in the neutral colour, never as a
            // green "+0.00%" — `isPositive` is what the tile colours off.
            changeText: changeKnown ? formatPercent(change) : "—",
            isPositive: changeKnown && change >= 0,
            // Backend sends the latest-session intraday closes oldest-first, and
            // `previousClose` is the dashed reference line — so the card colours
            // green ABOVE / red BELOW it, exactly like the Holdings cards.
            spark: dto.spark,
            previousClose: dto.previousClose,
            // Where that series sits in the session, so a half-traded day fills
            // half the tile instead of stretching edge to edge. `?? 0 / ?? 1` is
            // the full width — what the tile drew before the backend sent a span,
            // and what an older/degraded response still gets.
            sparkFrom: dto.sparkFrom ?? 0,
            sparkTo: dto.sparkTo ?? 1,
            // ON THE MODEL, not only in the two strings above. `MarketPulseCard` gates
            // THREE more readers on this flag — the change colour, the sparkline's
            // up/down tint, and whether `previousClose` is used as the chart baseline —
            // and the init defaults it to `true`, so omitting it here left all three
            // neutral branches dead. `isPositive` is deliberately `false` for an unknown
            // move, so the colour guard fell through to the bearish arm: the tile painted
            // a RED "—", i.e. a fabricated decline, which is the exact regression the
            // flag exists to prevent.
            changeKnown: changeKnown,
            extendedSession: showsExtended ? extendedSession : nil,
            // `== 0 ? 0`: the signed-zero collapse `change` gets above.
            extendedChangePercent: showsExtended ? extendedPercent.map { $0 == 0 ? 0 : $0 } : nil,
            extendedSparkline: showsExtended ? (dto.extendedSparkline ?? []).filter(\.isFinite) : [],
            extendedRegularShare: showsExtended ? dto.extendedRegularShare : nil,
            extendedSpanTo: showsExtended ? dto.extendedSpanTo : nil,
            // A confirmed delisting (all four keys set together by the backend), through the
            // one wire rule. Absent / null → nil → the tile renders as it always has.
            delisting: DelistedListing.from(status: dto.listingStatus, delistedDate: dto.delistedDate,
                                            exchange: dto.delistedExchange, lastTradeDate: dto.lastTradeDate)
        )
    }

    // MARK: - Number → display-string formatting

    /// Signed, 2-decimal percent: `0.62 → "+0.62%"`, `-1.85 → "-1.85%"`.
    private static func formatPercent(_ pct: Double) -> String {
        String(format: "%+.2f%%", pct)
    }

    /// Grouped price string matching the design: crypto at whole-dollar
    /// magnitudes (BTC ≈ 112,430) shows no decimals; indices and commodities
    /// show cents (6,952.40, 70.95).
    private static func formatPrice(_ price: Double, type: MarketTickerType) -> String {
        let decimals = (type == .crypto && abs(price) >= 100) ? 0 : 2
        let formatter = NumberFormatter()
        formatter.numberStyle = .decimal
        formatter.usesGroupingSeparator = true
        formatter.minimumFractionDigits = decimals
        formatter.maximumFractionDigits = decimals
        return formatter.string(from: NSNumber(value: price))
            ?? String(format: "%.\(decimals)f", price)
    }

    // MARK: - Daily Scanners mapping

    /// Build the three scanner cards. The presentation chrome (title / icon /
    /// accent / badge / CTA / infoNote) is FIXED per kind, so it's hardcoded here
    /// (matching the mock); the backend supplies only the ranked rows.
    private static func mapScanners(_ dto: ScannerGroupsDTO?) -> [DailyScanner] {
        guard let dto else { return [] }
        var out: [DailyScanner] = []

        if let m = dto.movers, !(m.gainers.isEmpty && m.losers.isEmpty) {
            out.append(DailyScanner(
                kind: .movers,
                title: "Today's Top Movers",
                subtitle: "",
                iconSystemName: "chart.line.uptrend.xyaxis",
                accent: AppColors.bullish,
                expandCTA: "See full leaderboard",
                gainers: m.gainers.map { mapMoverRow($0) },
                losers: m.losers.map { mapMoverRow($0) }
            ))
        }

        if let v = dto.volume, !v.entries.isEmpty {
            out.append(DailyScanner(
                kind: .volume,
                title: "Heavy Traffic",
                subtitle: "Unusual trading volume",
                iconSystemName: "chart.bar.fill",
                accent: AppColors.accentCyan,
                badgeText: "Volume",
                expandCTA: "See all unusual volume",
                entries: v.entries.map { mapVolumeRow($0) }
            ))
        }

        if let s = dto.shorts, !s.entries.isEmpty {
            out.append(DailyScanner(
                kind: .shorts,
                title: "Skeptical Money",
                subtitle: Self.shortsSubtitle(s.asOfDate),
                iconSystemName: "eye.fill",
                accent: AppColors.neutral,
                badgeText: "Shorts",
                expandCTA: "See all high short interest",
                infoNote: "High short interest reflects skepticism — and can fuel a short squeeze if the stock rallies.",
                entries: s.entries.map { mapShortRow($0) }
            ))
        }

        return out
    }

    // MOVERS: primary = signed % (colored), secondary = price · market cap.
    private static func mapMoverRow(_ r: ScannerRowDTO) -> ScannerEntry {
        ScannerEntry(
            rank: r.rank, symbol: r.symbol, name: r.name,
            primaryText: formatSignedPercent(r.changePercent),
            secondaryText: formatDollar(r.price) + capSuffix(r.marketCap),
            isPositive: r.changePercent >= 0,
            spark: r.spark,
            sparkFrom: r.sparkFrom ?? 0,
            sparkTo: r.sparkTo ?? 1
        )
    }

    // VOLUME: primary = RVOL "8.4×" (white), secondary = signed % (colored).
    private static func mapVolumeRow(_ r: ScannerRowDTO) -> ScannerEntry {
        ScannerEntry(
            rank: r.rank, symbol: r.symbol, name: r.name,
            primaryText: String(format: "%.1f×", r.volumeMultiple ?? 0),
            secondaryText: formatSignedPercent(r.changePercent),
            isPositive: r.changePercent >= 0,
            spark: r.spark,
            sparkFrom: r.sparkFrom ?? 0,
            sparkTo: r.sparkTo ?? 1
        )
    }

    // SHORTS: primary = % of float (amber), secondary = price · market cap; isPositive always false.
    private static func mapShortRow(_ r: ScannerRowDTO) -> ScannerEntry {
        ScannerEntry(
            rank: r.rank, symbol: r.symbol, name: r.name,
            primaryText: String(format: "%.1f%%", r.shortPercentOfFloat ?? 0),
            secondaryText: formatDollar(r.price) + capSuffix(r.marketCap),
            isPositive: false,
            spark: r.spark,
            sparkFrom: r.sparkFrom ?? 0,
            sparkTo: r.sparkTo ?? 1
        )
    }

    private static func formatSignedPercent(_ p: Double) -> String {
        String(format: "%+.1f%%", p)
    }

    private static func formatDollar(_ p: Double) -> String {
        let formatter = NumberFormatter()
        formatter.numberStyle = .decimal
        formatter.usesGroupingSeparator = true
        formatter.minimumFractionDigits = 2
        formatter.maximumFractionDigits = 2
        return "$" + (formatter.string(from: NSNumber(value: p)) ?? String(format: "%.2f", p))
    }

    /// " · 45.2B Cap" appended to a price, or "" when market cap is absent.
    private static func capSuffix(_ cap: Double?) -> String {
        let text = formatMarketCap(cap)
        return text.isEmpty ? "" : " · " + text
    }

    /// Market cap abbreviated as M / B / T with one decimal, e.g. "500.5M Cap",
    /// "45.2B Cap", "3.1T Cap". Empty when missing/non-finite.
    private static func formatMarketCap(_ cap: Double?) -> String {
        guard let cap, cap.isFinite, cap > 0 else { return "" }
        if cap >= 1_000_000_000_000 { return String(format: "%.1fT Cap", cap / 1_000_000_000_000) }
        if cap >= 1_000_000_000 { return String(format: "%.1fB Cap", cap / 1_000_000_000) }
        return String(format: "%.1fM Cap", cap / 1_000_000)
    }

    // MARK: - Skeptical Money "as of" subtitle

    /// Short interest is a bi-monthly FINRA settlement figure, not a live daily
    /// number — so the shorts card subtitles its as-of date ("As of Jun 15")
    /// instead of implying it's current. Falls back to the generic label when the
    /// backend sent no date (Yahoo-sourced rows, or all rows missing a settlement).
    /// Parses/renders in a fixed zone so the calendar date never shifts with the
    /// device timezone.
    private static let shortsAsOfParser: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        f.dateFormat = "yyyy-MM-dd"
        return f
    }()

    private static let shortsAsOfDisplay: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        f.dateFormat = "MMM d"
        return f
    }()

    private static func shortsSubtitle(_ asOfDate: String?) -> String {
        guard let asOfDate,
              let date = shortsAsOfParser.date(from: asOfDate) else {
            return "Highest short interest"
        }
        return "As of \(shortsAsOfDisplay.string(from: date))"
    }

    // MARK: - App-Exclusive Signals mapping

    /// Build the signal cards (four since CEO Buys). Like the scanners, the presentation chrome
    /// (title / icon / accent) is FIXED per kind — matching the mock —
    /// so it's hardcoded here; the backend supplies only the ranked rows + raw
    /// numbers, which we format into the display strings per kind.
    ///
    /// There is no per-row subtitle any more: next to the icon and the ticker column it
    /// truncated on every row (TestFlight, 2026-09-23). That included the earnings "As of"
    /// date, which only ever rendered inside the truncated text; `SignalGroupDTO.asOfDate`
    /// is still decoded, just not shown on the card.
    ///
    /// `SignalRowDTO.value` is polymorphic by kind: congress = # distinct members,
    /// whale = # distinct funds, earnings = SIGNED surprise %. The card headline
    /// is derived from `entries[0]`; an empty/absent group renders no card.
    private static func mapSignals(_ dto: SignalGroupsDTO?) -> [ExclusiveSignal] {
        guard let dto else { return [] }
        var out: [ExclusiveSignal] = []

        if let c = dto.congress {
            out.append(contentsOf: signal(
                from: c,
                kind: "congress",
                title: "Congressional Buys",
                iconSystemName: "building.columns.fill",
                accent: AppColors.primaryBlue,
                // The value counts members, and a disclosed buy can be years old: never "buying".
                headline: { "\(Self.wholeCount($0.value)) members disclosed buys" },
                leaderStat: { $0.value == 1 ? "1 member" : "\(Self.wholeCount($0.value)) members" }
            ))
        }

        if let w = dto.whale {
            out.append(contentsOf: signal(
                from: w,
                kind: "whale",
                title: "Whale Accumulation",
                iconSystemName: "square.3.layers.3d.down.right",
                accent: AppColors.alertOrange,
                // Honest fund COUNT (not a $ figure): 13F trade dollars are
                // implied-price estimates, so a precise "+$2.1B" would overstate
                // precision. See the plan's whale-source decision.
                headline: { "\(Self.wholeCount($0.value)) funds adding" },
                leaderStat: { "\(Self.wholeCount($0.value)) funds" }
            ))
        }

        if let e = dto.earnings {
            out.append(contentsOf: signal(
                from: e,
                kind: "earnings",
                title: "Earnings Shockers",
                iconSystemName: "bolt.fill",
                accent: AppColors.accentYellow,
                headline: { "\(formatSurprise($0.value)) surprise" },
                leaderStat: { "\(formatSurprise($0.value)) EPS" }
            ))
        }

        if let ceo = dto.ceo {
            out.append(contentsOf: signal(
                from: ceo,
                kind: "ceo",
                title: "CEO Buys",
                // Chief executives' open-market purchases of their OWN company's common
                // stock, last 30 days of Form 4 filings, ranked by dollars (one CEO per
                // company, so a buyer count would always read "1").
                iconSystemName: "briefcase.fill",
                // A TEXT-role token (IconTile inks the glyph with it and tints its tile at
                // 16%), and the one accent no other Home card uses.
                accent: AppColors.alertPurple,
                headline: { "\(SignalDollarFormat.compact($0.value)) bought" },
                leaderStat: { SignalDollarFormat.compact($0.value) }
            ))
        }

        return out
    }

    /// One signal card, or none when the group carries no rows to headline (`[]` so the
    /// caller can `append(contentsOf:)` without a second optional dance).
    ///
    /// The lock is a Pro/Max gate applied SERVER-side: a locked group arrives with its
    /// `symbol` already replaced by a bullet mask and only the headline row present, so
    /// nothing here needs to hide anything — it carries the flag through so the row can
    /// blur the mask and route the tap to the paywall. `value` survives redaction, which
    /// is why `headline` still produces a true "3 members disclosed buys" on a locked card.
    ///
    /// `leaders` is dropped when locked: the backend sent one masked row, and a list of
    /// bullets is worse than no list. The row never expands anyway.
    private static func signal(
        from group: SignalGroupDTO,
        kind: String,
        title: String,
        iconSystemName: String,
        accent: Color,
        headline: (SignalRowDTO) -> String,
        leaderStat: (SignalRowDTO) -> String
    ) -> [ExclusiveSignal] {
        guard let top = group.entries.first else { return [] }
        let isLocked = group.isLocked ?? false
        return [ExclusiveSignal(
            kind: kind,
            title: title,
            iconSystemName: iconSystemName,
            accent: accent,
            topSymbol: top.symbol,
            topStat: headline(top),
            leaders: isLocked ? [] : group.entries.map {
                SignalLeader(symbol: $0.symbol,
                             companyName: CompanyNameFormatter.clean($0.name ?? ""),
                             stat: leaderStat($0))
            },
            isLocked: isLocked,
            lockedCount: group.lockedCount ?? 0
        )]
    }

    /// Display cap for the surprise %: past ±200 the raw number (e.g. Nike +555% on a
    /// low $0.11 estimate) reads as broken, so it's shown bounded. The true value
    /// stays in the data; only the label is clamped.
    private static let earningsDisplayCap: Double = 200

    /// Signed integer-percent surprise: `22.0 → "+22%"`, `-25.4 → "-25%"`, and
    /// anything beyond ±200 → `"+200%+"` / `"-200%+"`.
    private static func formatSurprise(_ p: Double) -> String {
        if abs(p) > earningsDisplayCap {
            return String(format: "%@%.0f%%+", p < 0 ? "-" : "+", earningsDisplayCap)
        }
        return String(format: "%+.0f%%", p)
    }

    // MARK: - Emerging Frontiers (themes) mapping

    /// Map the served theme cards → presentation tiles. Count + signed percent are
    /// formatted HERE and the badge colour is picked by sign; the accent comes from
    /// the row's `accent_hex` (editable server-side). A nil `changePercent` → an
    /// empty `changeText`, so the tile hides the badge.
    private static func mapThemes(_ dto: ThemesGroupDTO?) -> [TrendingTheme] {
        guard let dto else { return [] }
        return dto.themes.map { t in
            TrendingTheme(
                slug: t.slug,
                title: t.title,
                subtitle: t.subtitle,
                count: "\(t.tickerCount) \(t.tickerCount == 1 ? "stock" : "stocks")",
                changeText: ThemeDayChange.text(t.changePercent),
                changeDay: t.changeDate,
                isPositive: ThemeDayChange.readsNonNegative(t.changePercent),
                imageUrl: t.imageUrl,
                accent: Color(themedHex: t.accentHex, role: .graphic, fallback: AppColors.primaryBlue),
                // The page's hero colour, clamped exactly as `ThemeDetailDTO.toDisplay()` clamps
                // it, so the hero painted from the card is the one the page lands with.
                heroAccent: Color(themedHex: t.accentHex, role: .fill, fallback: AppColors.primaryFill),
                reviewedOn: ThemeReviewDate.parse(t.updatedOn)
            )
        }
    }
}

// MARK: - Mock implementation (UI only)

/// Hard-coded, realistic dummy data mirroring the approved Caydex Home design.
/// Swap this for a backend-backed implementation later — the ViewModel never
/// needs to change.
final class MockHomeRepository: HomeRepositoryProtocol {

    func fetchHomeDashboard() async throws -> HomeDashboardFetch {
        // No body: the mock has no wire bytes, so nothing it returns is ever persisted.
        HomeDashboardFetch(data: Self.sampleDashboard, body: nil)
    }

    /// The whole mock dashboard, synchronously — previews seed an in-memory
    /// `HomeDashboardSnapshotStore` from it.
    static var sampleDashboard: HomeDashboardData {
        HomeDashboardData(
            marketStatusText: "Markets Open",
            marketIsOpen: true,
            pulse: Self.pulse,
            scanners: [Self.movers, Self.heavyTraffic, Self.skepticalMoney],
            signals: Self.signals,
            themes: Self.themes,
            // Mock/preview only — the live path fills this from the caller's active
            // group (or their master watchlist when they have none).
            watchlist: Array(Self.pulse.prefix(3)),
            watchlistTitle: "Holdings",
            watchlistIsGroup: true,
            trillionClub: Self.trillionClub
        )
    }

    // MARK: - Trillion-Dollar Club Bets
    //
    // Previews-only: NVIDIA (a 13F filer), Microsoft (no 13F), TSMC (non-U.S.) and Berkshire
    // (a link to its investor profile), with figures from their filings. DECODED from
    // wire-shaped JSON through `mapTrillionClub`, the same path the live repository takes.

    static let trillionClub: TrillionClubGroup = HomeRepository.mapTrillionClub(
        try? JSONDecoder().decode(TrillionClubGroupDTO.self,
                                  from: Data(TrillionClubSamples.groupJSON.utf8))
    )

    // MARK: - Sparkline helper

    /// The design encodes sparklines as SVG y-coordinates in a 0…36 box where a
    /// SMALLER y means a HIGHER price. Flip them so ascending = rising for the
    /// chart renderer.
    private static func spark(_ ys: [Double]) -> [Double] { ys.map { 36 - $0 } }

    // MARK: - Market Pulse

    static let pulse: [MarketPulseItem] = [
        // Mirrors the SHIPPED strip (`home_dashboard_service._PULSE_SYMBOLS`): entitled
        // ETFs, named after the fund whose price they show, because FMP 402s every `^`
        // index and `*USD` futures symbol. A preview that still showed "S&P 500 6,952"
        // would be the only place in the app asserting an index level we cannot serve.
        MarketPulseItem(name: "S&P 500 ETF", symbol: "SPY", type: .etf,
                        priceText: "765.96", changeText: "-0.55%", isPositive: false,
                        spark: spark([28, 24, 26, 18, 21, 13, 16, 8])),
        MarketPulseItem(name: "Nasdaq ETF", symbol: "ONEQ", type: .etf,
                        priceText: "104.12", changeText: "-0.33%", isPositive: false,
                        spark: spark([30, 27, 22, 24, 16, 18, 11, 6])),
        MarketPulseItem(name: "Dow Jones ETF", symbol: "DIA", type: .etf,
                        priceText: "528.03", changeText: "-1.13%", isPositive: false,
                        spark: spark([22, 24, 20, 22, 19, 21, 17, 15])),
        MarketPulseItem(name: "Russell 2000 ETF", symbol: "IWM", type: .etf,
                        priceText: "294.67", changeText: "-0.45%", isPositive: false,
                        spark: spark([9, 13, 11, 17, 15, 21, 19, 27])),
        MarketPulseItem(name: "Gold ETF", symbol: "GLD", type: .etf,
                        priceText: "399.72", changeText: "-1.73%", isPositive: false,
                        spark: spark([24, 22, 25, 19, 21, 17, 18, 13])),
        // The sixth tile. Served from a SEPARATE, longer-lived backend cache
        // (`_CRYPTO_PULSE_SYMBOL`, 600s) and priced from CoinGecko rather than FMP — see
        // the budget note in `home_dashboard_service`. `.crypto` is what selects the 24/7
        // sparkline window.
        MarketPulseItem(name: "Bitcoin", symbol: "BTCUSD", type: .crypto,
                        priceText: "78,045.00", changeText: "-0.47%", isPositive: false,
                        spark: spark([19, 23, 21, 26, 22, 25, 20, 18])),
    ]

    // MARK: - Scanner: Today's Top Movers

    static let movers = DailyScanner(
        kind: .movers,
        title: "Today's Top Movers",
        subtitle: "",  // no subtitle on the Top Movers card (toggle stands in for it)
        iconSystemName: "chart.line.uptrend.xyaxis",
        accent: AppColors.bullish,
        expandCTA: "See full leaderboard",
        gainers: [
            ScannerEntry(rank: 1, symbol: "SMCI", name: "Super Micro", primaryText: "+14.2%", secondaryText: "$58.30", isPositive: true,
                         spark: spark([31, 26, 28, 18, 20, 12, 14, 5])),
            ScannerEntry(rank: 2, symbol: "ARM", name: "Arm Holdings", primaryText: "+9.6%", secondaryText: "$198.70", isPositive: true),
            ScannerEntry(rank: 3, symbol: "AVGO", name: "Broadcom", primaryText: "+8.1%", secondaryText: "$312.40", isPositive: true),
            ScannerEntry(rank: 4, symbol: "PLTR", name: "Palantir", primaryText: "+6.7%", secondaryText: "$92.30", isPositive: true),
            ScannerEntry(rank: 5, symbol: "MU", name: "Micron", primaryText: "+5.9%", secondaryText: "$148.20", isPositive: true),
            ScannerEntry(rank: 6, symbol: "TSM", name: "Taiwan Semi", primaryText: "+5.2%", secondaryText: "$264.10", isPositive: true),
            ScannerEntry(rank: 7, symbol: "DELL", name: "Dell Tech", primaryText: "+4.8%", secondaryText: "$158.40", isPositive: true),
            ScannerEntry(rank: 8, symbol: "AMD", name: "Adv. Micro", primaryText: "+4.3%", secondaryText: "$214.60", isPositive: true),
        ],
        losers: [
            ScannerEntry(rank: 1, symbol: "WBD", name: "Warner Bros", primaryText: "-9.4%", secondaryText: "$9.10", isPositive: false,
                         spark: spark([7, 11, 9, 16, 14, 20, 22, 29])),
            ScannerEntry(rank: 2, symbol: "INTC", name: "Intel", primaryText: "-7.8%", secondaryText: "$24.30", isPositive: false),
            ScannerEntry(rank: 3, symbol: "PARA", name: "Paramount", primaryText: "-6.9%", secondaryText: "$13.40", isPositive: false),
            ScannerEntry(rank: 4, symbol: "F", name: "Ford Motor", primaryText: "-5.2%", secondaryText: "$11.80", isPositive: false),
            ScannerEntry(rank: 5, symbol: "PYPL", name: "PayPal", primaryText: "-4.7%", secondaryText: "$78.20", isPositive: false),
            ScannerEntry(rank: 6, symbol: "NKE", name: "Nike", primaryText: "-4.1%", secondaryText: "$74.60", isPositive: false),
            ScannerEntry(rank: 7, symbol: "SBUX", name: "Starbucks", primaryText: "-3.6%", secondaryText: "$96.30", isPositive: false),
            ScannerEntry(rank: 8, symbol: "T", name: "AT&T", primaryText: "-3.1%", secondaryText: "$27.40", isPositive: false),
        ]
    )

    // MARK: - Scanner: Heavy Traffic (volume)

    static let heavyTraffic = DailyScanner(
        kind: .volume,
        title: "Heavy Traffic",
        subtitle: "Unusual trading volume",
        iconSystemName: "chart.bar.fill",
        accent: AppColors.accentCyan,
        badgeText: "Volume",
        expandCTA: "See all unusual volume",
        entries: [
            ScannerEntry(rank: 1, symbol: "GME", name: "GameStop", primaryText: "8.4×", secondaryText: "+3.2%", isPositive: true,
                         spark: spark([24, 18, 26, 15, 22, 12, 20, 9])),
            ScannerEntry(rank: 2, symbol: "HOOD", name: "Robinhood", primaryText: "5.7×", secondaryText: "+4.6%", isPositive: true),
            ScannerEntry(rank: 3, symbol: "SOFI", name: "SoFi Tech", primaryText: "4.9×", secondaryText: "+2.1%", isPositive: true),
            ScannerEntry(rank: 4, symbol: "RIVN", name: "Rivian", primaryText: "4.2×", secondaryText: "-1.8%", isPositive: false),
            ScannerEntry(rank: 5, symbol: "AMC", name: "AMC Ent.", primaryText: "3.8×", secondaryText: "+6.8%", isPositive: true),
            ScannerEntry(rank: 6, symbol: "LCID", name: "Lucid", primaryText: "3.3×", secondaryText: "-2.4%", isPositive: false),
            ScannerEntry(rank: 7, symbol: "NIO", name: "NIO Inc", primaryText: "3.1×", secondaryText: "+1.2%", isPositive: true),
            ScannerEntry(rank: 8, symbol: "PLUG", name: "Plug Power", primaryText: "2.9×", secondaryText: "-3.1%", isPositive: false),
        ]
    )

    // MARK: - Scanner: Skeptical Money (short interest)

    static let skepticalMoney = DailyScanner(
        kind: .shorts,
        title: "Skeptical Money",
        subtitle: "Highest short interest",
        iconSystemName: "eye.fill",
        accent: AppColors.neutral,
        badgeText: "Shorts",
        expandCTA: "See all high short interest",
        infoNote: "High short interest reflects skepticism — and can fuel a short squeeze if the stock rallies.",
        entries: [
            ScannerEntry(rank: 1, symbol: "BYND", name: "Beyond Meat", primaryText: "41.2%", secondaryText: "$5.80", isPositive: false,
                         spark: spark([10, 13, 11, 16, 14, 19, 18, 24])),
            ScannerEntry(rank: 2, symbol: "WOLF", name: "Wolfspeed", primaryText: "35.7%", secondaryText: "$8.40", isPositive: false),
            ScannerEntry(rank: 3, symbol: "UPST", name: "Upstart", primaryText: "32.6%", secondaryText: "$62.40", isPositive: false),
            ScannerEntry(rank: 4, symbol: "RILY", name: "B. Riley", primaryText: "30.2%", secondaryText: "$4.70", isPositive: false),
            ScannerEntry(rank: 5, symbol: "AI", name: "C3.ai", primaryText: "28.4%", secondaryText: "$24.60", isPositive: false),
            ScannerEntry(rank: 6, symbol: "FUBO", name: "fuboTV", primaryText: "26.1%", secondaryText: "$1.90", isPositive: false),
            ScannerEntry(rank: 7, symbol: "BIGC", name: "BigCommerce", primaryText: "24.9%", secondaryText: "$6.10", isPositive: false),
            ScannerEntry(rank: 8, symbol: "CVNA", name: "Carvana", primaryText: "22.8%", secondaryText: "$244.10", isPositive: false),
        ]
    )

    // MARK: - App-Exclusive Signals

    static let signals: [ExclusiveSignal] = [
        ExclusiveSignal(
            kind: "congress",
            title: "Congressional Buys",
            iconSystemName: "building.columns.fill",
            accent: AppColors.primaryBlue,
            topSymbol: "NVDA",
            topStat: "7 members disclosed buys",
            leaders: [
                SignalLeader(symbol: "NVDA", companyName: "", stat: "7 members"),
                SignalLeader(symbol: "MSFT", companyName: "", stat: "3 members"),
                SignalLeader(symbol: "GOOGL", companyName: "", stat: "2 members"),
            ]
        ),
        ExclusiveSignal(
            kind: "whale",
            title: "Whale Accumulation",
            iconSystemName: "square.3.layers.3d.down.right",
            accent: AppColors.alertOrange,
            topSymbol: "MSFT",
            topStat: "14 funds adding",
            leaders: [
                SignalLeader(symbol: "MSFT", companyName: "", stat: "+$2.1B"),
                SignalLeader(symbol: "AMZN", companyName: "", stat: "+$1.4B"),
                SignalLeader(symbol: "META", companyName: "", stat: "+$0.9B"),
            ]
        ),
        ExclusiveSignal(
            kind: "earnings",
            title: "Earnings Shockers",
            iconSystemName: "bolt.fill",
            accent: AppColors.accentYellow,
            topSymbol: "AVGO",
            topStat: "+22% surprise",
            leaders: [
                SignalLeader(symbol: "AVGO", companyName: "Broadcom", stat: "+22% EPS"),
                SignalLeader(symbol: "CRM", companyName: "Salesforce", stat: "+15% EPS"),
                SignalLeader(symbol: "NOW", companyName: "ServiceNow", stat: "+12% EPS"),
            ]
        ),
        ExclusiveSignal(
            kind: "ceo",
            title: "CEO Buys",
            iconSystemName: "briefcase.fill",
            accent: AppColors.alertPurple,
            topSymbol: "GME",
            topStat: "$46.8M bought",
            leaders: [
                SignalLeader(symbol: "GME", companyName: "GameStop", stat: "$46.8M"),
                SignalLeader(symbol: "FOX", companyName: "Fox", stat: "$10.3M"),
                SignalLeader(symbol: "UBER", companyName: "Uber", stat: "$10M"),
            ]
        ),
    ]

    /// The same four cards as a FREE caller receives them: the backend has already
    /// replaced each symbol with a bullet mask and withheld the leaders, so the preview
    /// exercises the real locked shape rather than a client-side approximation of it.
    static let lockedSignals: [ExclusiveSignal] = signals.map {
        ExclusiveSignal(
            kind: $0.kind,
            title: $0.title,
            iconSystemName: $0.iconSystemName,
            accent: $0.accent,
            topSymbol: String(repeating: "•", count: min(max($0.topSymbol.count, 2), 5)),
            topStat: $0.topStat,
            leaders: [],
            isLocked: true,
            lockedCount: 10
        )
    }

    // MARK: - Emerging Frontiers (themes)
    //
    // Previews-only: mirrors the live shape (Next-Wave titles, an accent, and a
    // sign-coloured badge). `imageUrl: nil` exercises the accent-gradient fallback;
    // one entry is negative to preview the red badge.

    static let themes: [TrendingTheme] = [
        TrendingTheme(slug: "silicon-rush", title: "Silicon Rush", count: "8 stocks", changeText: "+3.4%",
                      isPositive: true, imageUrl: nil, accent: AppColors.accentCyan),
        TrendingTheme(slug: "modern-battlefield", title: "Modern Battlefield", count: "7 stocks", changeText: "+1.2%",
                      isPositive: true, imageUrl: nil, accent: AppColors.caution),
        TrendingTheme(slug: "the-new-oil", title: "The New Oil", count: "5 stocks", changeText: "-1.2%",
                      isPositive: false, imageUrl: nil, accent: Color(themedHex: "FB923C", role: .graphic)),
        TrendingTheme(slug: "robot-workforce", title: "Robot Workforce", count: "6 stocks", changeText: "+4.2%",
                      isPositive: true, imageUrl: nil, accent: Color(themedHex: "C084FC", role: .graphic)),
        TrendingTheme(slug: "hacking-health", title: "Hacking Human Health", count: "6 stocks", changeText: "+2.7%",
                      isPositive: true, imageUrl: nil, accent: Color(lightHex: "0F766E", darkHex: "2DD4BF")),
        TrendingTheme(slug: "cyber-wars", title: "Cyber Wars", count: "6 stocks", changeText: "+5.1%",
                      isPositive: true, imageUrl: nil, accent: Color(themedHex: "34D399", role: .graphic)),
    ]
}
