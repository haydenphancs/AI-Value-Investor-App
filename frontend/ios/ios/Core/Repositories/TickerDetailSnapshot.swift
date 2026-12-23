//
//  TickerDetailSnapshot.swift
//  ios
//
//  The decoded side of `TickerDetailSnapshotStore`: what a live answer must be to be KEPT
//  (`TickerDetailSnapshotCapture.persistProblem`), how a part is STAMPED (min of capture time
//  and the server's build time), and the parts read back, decoded through the live DTOs.
//  No file-system call lives here.
//
//  Persist rules — the same rules apply again on read, so a file this build would not save
//  now is never shown:
//    overview   symbol matches; NOT `incomplete_sections`; no temporarily-unavailable Caydex
//               estimate; carries key statistics or snapshot cards.
//    financials `isCacheable` (not degraded, not empty — the repository's own rule); earnings
//               also before its next report day; Signal of Confidence also with its cash-flow
//               leg and at least one quarter.
//    holders    NOT `degraded`; carries something to draw.
//    analyst / technical   symbol matches; analyst's data source licensed.
//

import Foundation

/// One live answer offered to the snapshot store, with its decoded DTO for the persist rules.
enum TickerDetailSnapshotCapture {
    case overview(StockOverviewResponseDTO)
    case earnings(EarningsDTO)
    case growth(GrowthResponseDTO)
    case profitPower(ProfitPowerResponseDTO)
    case revenueBreakdown(RevenueBreakdownDTO)
    case healthCheck(HealthCheckResponseDTO)
    case signalOfConfidence(SignalOfConfidenceResponseDTO)
    case holders(HoldersResponseDTO)
    case analyst(AnalystAnalysisDTO)
    case technical(TechnicalAnalysisDTO)

    var part: TickerDetailSnapshotPart {
        switch self {
        case .overview: return .overview
        case .earnings: return .earnings
        case .growth: return .growth
        case .profitPower: return .profitPower
        case .revenueBreakdown: return .revenueBreakdown
        case .healthCheck: return .healthCheck
        case .signalOfConfidence: return .signalOfConfidence
        case .holders: return .holders
        case .analyst: return .analyst
        case .technical: return .technical
        }
    }

    /// The server's build time, for the parts that carry one.
    var asOf: String? {
        switch self {
        case .earnings(let d): return d.asOf
        case .growth(let d): return d.asOf
        case .profitPower(let d): return d.asOf
        case .revenueBreakdown(let d): return d.asOf
        case .healthCheck(let d): return d.asOf
        case .signalOfConfidence(let d): return d.asOf
        case .holders(let d): return d.asOf
        case .overview, .analyst, .technical: return nil
        }
    }

    /// Why this answer must NOT be kept (or shown back), or nil when it may.
    func persistProblem(ticker: String) -> String? {
        switch self {
        case .overview(let d):
            if !TickerDetailSnapshot.sameSymbol(d.symbol, ticker) { return "another symbol" }
            if d.isIncomplete { return "incomplete sections \(d.incompleteSections ?? [])" }
            if d.hasUnavailableCaydexEstimate { return "Caydex estimate temporarily unavailable" }
            if d.keyStatisticsGroups.isEmpty && d.snapshots.isEmpty { return "nothing to draw" }
            return nil
        case .earnings(let d):
            if !TickerDetailSnapshot.sameSymbol(d.symbol, ticker) { return "another symbol" }
            if !d.isCacheable { return "degraded or empty" }
            if d.nextEarningsDayHasArrived() { return "its next report day has arrived" }
            return nil
        case .growth(let d):
            return TickerDetailSnapshot.financialsProblem(d, symbol: d.symbol, ticker: ticker)
        case .profitPower(let d):
            return TickerDetailSnapshot.financialsProblem(d, symbol: d.symbol, ticker: ticker)
        case .revenueBreakdown(let d):
            return TickerDetailSnapshot.financialsProblem(d, symbol: d.symbol, ticker: ticker)
        case .healthCheck(let d):
            return TickerDetailSnapshot.financialsProblem(d, symbol: d.symbol, ticker: ticker)
        case .signalOfConfidence(let d):
            if let problem = TickerDetailSnapshot.financialsProblem(d, symbol: d.symbol, ticker: ticker) { return problem }
            if d.cashFlowLegFailed || d.dataPoints.isEmpty { return "no usable quarter" }
            return nil
        case .holders(let d):
            if !TickerDetailSnapshot.sameSymbol(d.symbol, ticker) { return "another symbol" }
            if d.isDegraded { return "degraded \(d.degraded ?? [])" }
            return nil
        case .analyst(let d):
            if !TickerDetailSnapshot.sameSymbol(d.symbol, ticker) { return "another symbol" }
            if d.sectionAvailable == false { return "section not available" }
            return nil
        case .technical(let d):
            if !TickerDetailSnapshot.sameSymbol(d.symbol, ticker) { return "another symbol" }
            return nil
        }
    }
}

/// A ticker's kept parts, decoded through the live DTOs. Every part carries its stamp (the
/// label's time) and, for a plan-shaped part, the plan it was fetched under.
struct TickerDetailSnapshot {

    struct Part<Value> {
        let value: Value
        /// min(capture time, server build time) — what "Updated <time>" says.
        let stampedAt: Date
        let entitlement: String?
    }

    let ticker: String
    var overview: Part<StockOverviewResponseDTO>?
    var earnings: Part<EarningsDTO>?
    var growth: Part<GrowthResponseDTO>?
    var profitPower: Part<ProfitPowerResponseDTO>?
    var revenueBreakdown: Part<RevenueBreakdownDTO>?
    var healthCheck: Part<HealthCheckResponseDTO>?
    var signalOfConfidence: Part<SignalOfConfidenceResponseDTO>?
    var holders: Part<HoldersResponseDTO>?
    var analyst: Part<AnalystAnalysisDTO>?
    var technical: Part<TechnicalAnalysisDTO>?

    /// The stamp of a part: the EARLIER of when this device received it and when the server
    /// built it. A stale-while-revalidate serve (built days ago) is never labelled "just now".
    static func stamp(capturedAt: Date, asOf: String?) -> Date {
        guard let built = ServerBuildTime.date(asOf) else { return capturedAt }
        return min(capturedAt, built)
    }

    /// Symbols compare uppercased, with "." and "-" as one share-class separator (BRK.B / BRK-B).
    static func sameSymbol(_ a: String, _ b: String) -> Bool {
        func norm(_ s: String) -> String { s.uppercased().replacingOccurrences(of: ".", with: "-") }
        return norm(a) == norm(b)
    }

    static func financialsProblem<T: FinancialsCacheable>(_ dto: T, symbol: String, ticker: String) -> String? {
        if !sameSymbol(symbol, ticker) { return "another symbol" }
        if !dto.isCacheable { return "degraded or empty" }
        return nil
    }

    /// Bytes → parts. Any part that no longer decodes throws: the caller discards the file.
    /// A part this build would not save now is left out.
    static func decode(
        ticker: String, records: [String: TickerDetailSnapshotPartRecord], apiClient: APIClient
    ) async throws -> TickerDetailSnapshot {
        var snap = TickerDetailSnapshot(ticker: ticker)
        func kept<T>(_ capture: TickerDetailSnapshotCapture, _ value: T, _ record: TickerDetailSnapshotPartRecord) -> Part<T>? {
            guard capture.persistProblem(ticker: ticker) == nil else { return nil }
            return Part(value: value, stampedAt: record.stampedAt, entitlement: record.entitlement)
        }
        for (name, record) in records {
            guard let part = TickerDetailSnapshotPart(rawValue: name) else { continue }
            switch part {
            case .overview:
                let v = try await apiClient.decodeBody(StockOverviewResponseDTO.self, from: record.body)
                snap.overview = kept(.overview(v), v, record)
            case .earnings:
                let v = try await apiClient.decodeBody(EarningsDTO.self, from: record.body)
                snap.earnings = kept(.earnings(v), v, record)
            case .growth:
                let v = try await apiClient.decodeBody(GrowthResponseDTO.self, from: record.body)
                snap.growth = kept(.growth(v), v, record)
            case .profitPower:
                let v = try await apiClient.decodeBody(ProfitPowerResponseDTO.self, from: record.body)
                snap.profitPower = kept(.profitPower(v), v, record)
            case .revenueBreakdown:
                let v = try await apiClient.decodeBody(RevenueBreakdownDTO.self, from: record.body)
                snap.revenueBreakdown = kept(.revenueBreakdown(v), v, record)
            case .healthCheck:
                let v = try await apiClient.decodeBody(HealthCheckResponseDTO.self, from: record.body)
                snap.healthCheck = kept(.healthCheck(v), v, record)
            case .signalOfConfidence:
                let v = try await apiClient.decodeBody(SignalOfConfidenceResponseDTO.self, from: record.body)
                snap.signalOfConfidence = kept(.signalOfConfidence(v), v, record)
            case .holders:
                let v = try await apiClient.decodeBody(HoldersResponseDTO.self, from: record.body)
                snap.holders = kept(.holders(v), v, record)
            case .analyst:
                let v = try await apiClient.decodeBody(AnalystAnalysisDTO.self, from: record.body)
                snap.analyst = kept(.analyst(v), v, record)
            case .technical:
                let v = try await apiClient.decodeBody(TechnicalAnalysisDTO.self, from: record.body)
                snap.technical = kept(.technical(v), v, record)
            }
        }
        return snap
    }

    /// This snapshot as one caller may see it: parts outside the 96 h window go, and a
    /// plan-shaped part goes unless it was fetched under `entitlement` (nil = plan unknown →
    /// none of them).
    func filteringTier(entitlement: String?, now: Date) -> TickerDetailSnapshot {
        func live<T>(_ p: Part<T>?) -> Part<T>? {
            guard let p, AccountSnapshotPolicy.isDisplayable(savedAt: p.stampedAt, now: now) else { return nil }
            return p
        }
        func tiered<T>(_ p: Part<T>?, _ capture: (T) -> TickerDetailSnapshotCapture) -> Part<T>? {
            guard let p = live(p), let entitlement, p.entitlement == entitlement else { return nil }
            // The stamp is the CLIENT's plan; the server shaped the answer by its own. A part
            // that shows what the current plan does not unlock is never painted under it.
            guard Self.tierShapeProblem(capture(p.value), entitlement: entitlement) == nil else { return nil }
            return p
        }
        var out = TickerDetailSnapshot(ticker: ticker)
        out.overview = tiered(overview) { .overview($0) }
        out.holders = tiered(holders) { .holders($0) }
        out.earnings = live(earnings).flatMap { Self.earningsWindowHolds($0, now: now) ? $0 : nil }
        out.growth = live(growth)
        out.profitPower = live(profitPower)
        out.revenueBreakdown = live(revenueBreakdown)
        out.healthCheck = live(healthCheck)
        out.signalOfConfidence = live(signalOfConfidence)
        out.analyst = live(analyst)
        out.technical = live(technical)
        return out
    }

    /// Why a plan-shaped answer must not be kept or painted under `entitlement`, or nil.
    /// Under Free (the plan that unlocks neither) the answer must carry the server's
    /// redaction: no real Caydex estimate unlocked (`caydex_estimate_locked` / status "ok"),
    /// and Congress locked (`congress_locked`). Catches a client plan stamp that disagrees
    /// with the plan the server used (a purchase or lapse the profile has not caught up
    /// with). A paid plan over a Free-shaped answer only paints a lock: allowed.
    static func tierShapeProblem(_ capture: TickerDetailSnapshotCapture, entitlement: String?) -> String? {
        guard entitlement == UserTier.free.rawValue else { return nil }
        switch capture {
        case .overview(let d):
            let unlocked = d.snapshots.contains { $0.caydexEstimate?.status == "ok" && $0.caydexEstimateLocked != true }
            return unlocked ? "a Caydex estimate unlocked under the Free plan" : nil
        case .holders(let d):
            return d.congressLocked == true ? nil : "Congress unlocked under the Free plan"
        default:
            return nil
        }
    }

    /// No part left to paint.
    var isEmpty: Bool {
        overview == nil && earnings == nil && growth == nil && profitPower == nil
            && revenueBreakdown == nil && healthCheck == nil && signalOfConfidence == nil
            && holders == nil && analyst == nil && technical == nil
    }

    /// May the five non-earnings Financials sections paint at all? Only when the EARNINGS part
    /// is present and its next report day has not arrived: a report day makes every section
    /// older than the quarter it reports, and without earnings that day cannot be checked.
    /// Each section must ALSO pass `financialPartMayPaint(stampedAt:)`.
    var financialSectionsMayPaint: Bool {
        guard let earnings else { return false }
        return !earnings.value.nextEarningsDayHasArrived()
    }

    /// May ONE of the five non-earnings Financials sections, stamped `stampedAt`, paint beside
    /// the kept earnings part? Only when it was stamped on a UTC day AFTER the latest report
    /// day that earnings part knows: a section kept before that report (its live refresh
    /// failed since, so the older copy stayed in the file) does not hold the reported quarter.
    /// No known report day → no check is possible → it does not paint.
    func financialPartMayPaint(stampedAt: Date) -> Bool {
        guard financialSectionsMayPaint, let earnings,
              let lastReport = Self.latestReportDay(earnings.value) else { return false }
        return Self.utcDay(stampedAt) > lastReport
    }

    /// The latest "yyyy-MM-dd" report day among the earnings part's REPORTED quarters, or nil.
    ///
    /// 2026-12-21 (FIN-STATE-5): nil — fail CLOSED — when the NEWEST reported quarter (by fiscal
    /// period end) has no report day on file. Its day is then unknown, and the latest KNOWN day
    /// is a quarter older: a section kept between the two (its live refresh failed since) would
    /// paint beside an Earnings card already showing the new quarter. A reported quarter with no
    /// period end leaves "newest" unknown too. nil → `financialPartMayPaint` refuses; the live
    /// fetch fills the section.
    static func latestReportDay(_ earnings: EarningsDTO) -> String? {
        let quarters = earnings.epsQuarters + earnings.revenueQuarters
        let reported = quarters.filter { $0.actualValue != nil }
        var newestPeriodEnd: String? = nil
        for q in reported {
            guard let fiscal = q.fiscalDate, fiscal.count >= 10 else { return nil }
            let periodEnd = String(fiscal.prefix(10))
            if newestPeriodEnd.map({ periodEnd > $0 }) ?? true { newestPeriodEnd = periodEnd }
        }
        if let newestPeriodEnd {
            let newestHasReportDay: Bool = reported.contains { q in
                q.fiscalDate.map { String($0.prefix(10)) } == newestPeriodEnd
                    && (q.reportDate?.count ?? 0) >= 10
            }
            guard newestHasReportDay else { return nil }
        }
        let days = quarters.compactMap { q -> String? in
            guard q.actualValue != nil, let raw = q.reportDate, raw.count >= 10 else { return nil }
            return String(raw.prefix(10))
        }
        return days.max()
    }

    /// An earnings part whose next report day is UNKNOWN (no date), or only PROJECTED and
    /// close (within `earningsProjectedSoonDays`), cannot rule out a report that has landed
    /// since: it is shown only within `earningsUncertainWindow` of its stamp, not the full
    /// 96 h. A confirmed or distant date keeps the full window (its arrival is checked by
    /// `nextEarningsDayHasArrived`).
    static func earningsWindowHolds(_ part: Part<EarningsDTO>, now: Date) -> Bool {
        let shortWindow = now.timeIntervalSince(part.stampedAt) <= earningsUncertainWindow
        guard let next = part.value.nextEarningsDate,
              let nextDay = utcDate(String(next.date.prefix(10))) else { return shortWindow }
        if next.isConfirmed { return true }
        let soon = nextDay.timeIntervalSince(now) <= earningsProjectedSoonDays * 24 * 60 * 60
        return soon ? shortWindow : true
    }

    static let earningsUncertainWindow: TimeInterval = 24 * 60 * 60
    static let earningsProjectedSoonDays: TimeInterval = 14

    static func utcDay(_ date: Date) -> String { utcDayFormatter.string(from: date) }

    static func utcDate(_ day: String) -> Date? {
        guard day.count == 10 else { return nil }
        return utcDayFormatter.date(from: day)
    }

    private static let utcDayFormatter: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "UTC")
        f.dateFormat = "yyyy-MM-dd"
        return f
    }()
}

// MARK: - Never a stale price as live

extension TickerDetailSnapshot {

    /// Key-statistic labels whose value moves with the live quote: the backend's
    /// `_KEY_FACTS_INTRADAY` + `_KEY_FACTS_NEEDS_PRICE` (`stock_overview_service.py`), plus
    /// "52-Week % Range" (where the price sits in the range). Painted from a snapshot they
    /// are "—" until the live overview answers. Pinned to the backend sets by
    /// `test_ios_ticker_detail_snapshot.py`.
    static let quoteDerivedKeyStatLabels: Set<String> = [
        "Open", "Previous Close", "Day High", "Day Low", "Volume", "Avg. Volume (3M)",
        "Market Cap", "52-Week High", "52-Week Low", "52-Week % Range", "P/E (TTM)", "P/E (FWD)",
        "Dividends",
    ]

    /// The overview as the snapshot may paint it: the fundamentals cards as kept, but EVERY
    /// quote-derived key statistic, EVERY performance period, every "People Also Check"
    /// price and move, and the sector's day move withheld ("—"), the benchmark row dropped,
    /// no chart and no delisting (both are live-only).
    static func blankingQuoteFields(_ data: TickerDetailData) -> TickerDetailData {
        let groups = data.keyStatisticsGroups.map { group in
            KeyStatisticsGroup(statistics: group.statistics.map { blankedIfQuoteDerived($0) })
        }
        let periods = data.performancePeriods.map { period -> PerformancePeriod in
            var withheld = PerformancePeriod(label: period.label, changePercent: 0)
            withheld.valueWithheld = true
            return withheld
        }
        // "People Also Check": each peer's price and day move are an old quote.
        let related = data.relatedTickers.map { ticker -> RelatedTicker in
            var withheld = ticker
            withheld.quoteWithheld = true
            return withheld
        }
        // "Sector Performance" is a same-session sector move: "—" until the live answer.
        var profile = data.companyProfile
        profile.sectorPerformanceKnown = false
        var sector = data.sectorIndustry
        sector.sectorPerformanceKnown = false
        return TickerDetailData(
            symbol: data.symbol,
            companyName: data.companyName,
            currentPrice: 0,
            priceChange: 0,
            priceChangePercent: 0,
            changeKnown: false,
            marketStatus: data.marketStatus,
            chartPricePoints: [],
            keyStatistics: data.keyStatistics.map { blankedIfQuoteDerived($0) },
            keyStatisticsGroups: groups,
            performancePeriods: periods,
            snapshots: data.snapshots,
            sectorIndustry: sector,
            companyProfile: profile,
            relatedTickers: related,
            benchmarkSummary: nil,
            delisting: nil
        )
    }

    private static func blankedIfQuoteDerived(_ stat: KeyStatistic) -> KeyStatistic {
        guard quoteDerivedKeyStatLabels.contains(stat.label) else { return stat }
        return KeyStatistic(label: stat.label, value: "—", isHighlighted: false, colorState: nil)
    }

    /// The analyst card as the snapshot may paint it: the street's targets as kept, the
    /// CURRENT price and the upside measured from it withheld until the live answer.
    static func blankingQuoteFields(_ data: AnalystRatingsData) -> AnalystRatingsData {
        var out = data
        out.quoteFieldsWithheld = true
        out.priceTarget.currentPriceWithheld = true
        return out
    }
}
