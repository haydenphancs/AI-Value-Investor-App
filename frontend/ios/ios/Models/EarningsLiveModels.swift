//
//  EarningsLiveModels.swift
//  ios
//
//  Live earnings results — the Tracking card's LIVE state and the Alerts sheet's
//  estimate-vs-actual section (owner request 2026-10-29, INTC's report day).
//
//  Data: `GET /api/v1/tracking/earnings/{ticker}/live` (`EarningsLiveResponse`) for the sheet,
//  and the live fields on each `AlertDTO` of the Tracking feed for the card. The backend
//  (`earnings_live_service.py`) decides every status and every guard; this file only decodes
//  and formats, so the card, the sheet and the push can never disagree about a report.
//

import Foundation
import OSLog
import SwiftUI

// MARK: - Status

/// Where one report stands. Mirrors `earnings_live_service.STATUS_*`.
///
/// `.live` comes from the server alone, never from the device clock: the report day from 03:00 ET
/// (midnight on the US West Coast), or earlier once a figure is in, to midnight ET, until its
/// results are complete (`earnings_live_service.live_status`), so the red LIVE label says the
/// results come out today.
/// The server's own checks (SEC, FMP at the report-day pace) run 06:00–22:00 ET; a card or sheet
/// asked outside them still reads the shared calendar memo.
enum EarningsLiveStatus: String {
    case upcoming
    case live
    case reported
    case awaiting
    /// No report for this ticker in the window (a reschedule moved it out). Not named `none`:
    /// a case called `none` collides with `Optional.none` wherever the status is optional.
    case notScheduled = "none"

    /// Unknown or absent values read as `.upcoming`: an older backend that sends no status
    /// is describing exactly the card this build used to draw.
    init(wire: String?) {
        self = EarningsLiveStatus(rawValue: (wire ?? "").lowercased()) ?? .upcoming
    }
}

// MARK: - One metric's outcome

/// Beat / missed / in line / pending for ONE metric of ONE report, and the colour that goes
/// with it. Reuses the Financials tab's `EarningsQuarterResult` so a green "beat" means the
/// same thing on the card, the sheet and the earnings chart.
struct EarningsMetricOutcome: Equatable {
    let estimate: Double?
    let actual: Double?
    let surprisePct: Double?
    /// The figure is from the company's own release, not yet confirmed by FMP.
    let isPreliminary: Bool
    /// A GAAP EPS against an adjusted consensus: shown, never coloured beat/miss.
    let isGAAP: Bool
    /// A figure exists but a sanity guard holds it (a dropped-digit signature).
    let isChecking: Bool

    init(estimate: Double?, actual: Double?, surprisePct: Double?,
         isPreliminary: Bool = false, isGAAP: Bool = false, isChecking: Bool = false) {
        self.estimate = estimate
        self.actual = actual
        self.surprisePct = surprisePct
        self.isPreliminary = isPreliminary
        self.isGAAP = isGAAP
        self.isChecking = isChecking
    }

    var hasLanded: Bool { actual != nil }

    /// The server called the figure a beat or a miss, so it and its consensus are two different
    /// figures, and a row prints them apart (`EarningsFigureFormat.revenueRow` / `epsRow`).
    var isBeatOrMiss: Bool { result == .beat || result == .missed }

    /// `.pending` until the figure lands. `.noEstimate` when there is nothing comparable —
    /// no consensus, a GAAP figure against an adjusted one, or a figure the server sent with
    /// no surprise: it judges every figure, and that is its answer for a print whose rounding
    /// covers the consensus ("$17.1B" against $17.08B, which FMP's exact figure settles, or
    /// "$0.41" against 0.4134, which it does not) and for a consensus under a cent. Read here,
    /// not from the raw values, so the card, the sheet and the push give one verdict. A surprise
    /// of 0.0 is an answer.
    var result: EarningsQuarterResult {
        guard let actual else { return .pending }
        guard !isGAAP, let estimate else { return .noEstimate }
        if surprisePct == nil { return .noEstimate }
        if actual > estimate { return .beat }
        if actual < estimate { return .missed }
        return .matched
    }

    /// Text-safe tokens (`gain` / `loss`), never the chart-only graphic ones.
    var color: Color {
        switch result {
        case .beat: return AppColors.gain
        case .missed: return AppColors.loss
        case .matched: return AppColors.accentCyan
        case .pending, .noEstimate: return AppColors.textSecondary
        }
    }

    /// "Beat" / "Miss" / "In line" — the word, so the meaning never rests on colour alone.
    var word: String? {
        switch result {
        case .beat: return "Beat"
        case .missed: return "Miss"
        case .matched: return "In line"
        case .pending, .noEstimate: return nil
        }
    }

    /// "+7.3%" via the ONE surprise formatter the Financials tab uses.
    var surpriseText: String? {
        guard let pct = surprisePct, pct.isFinite, !isGAAP else { return nil }
        return EarningsQuarterData.surpriseText(pct, isMatch: result == .matched)
    }

    /// `arrowtriangle.up.fill` / `.down.fill` — the non-colour cue (`AppSentiment`).
    var arrowSymbol: String? {
        switch result {
        case .beat: return AppSentiment.symbolName(isPositive: true)
        case .missed: return AppSentiment.symbolName(isPositive: false)
        case .matched, .pending, .noEstimate: return nil
        }
    }
}

// MARK: - Formatting

/// Dollar figures for earnings. NOT `CompactNumberFormat`: that one drops to whole units at
/// 10+ for chart axes, which would print a $17.1B actual against a $16.6B estimate as
/// "17B vs 17B" — the one comparison this screen exists to make. `nonisolated`: pure string
/// formatting, and `eps` / `revenue` and each row's format are passed around as plain
/// `(Double) -> String` values.
enum EarningsFigureFormat {

    /// "$0.41", "-$0.25" (the sign before the dollar — "$-0.25" is how the old card read).
    nonisolated static func eps(_ value: Double) -> String {
        epsFigure(value, extraDecimals: 0)
    }

    /// "$17.1B", "$113.4B", "$523.4M", "$950K": one decimal from millions to billions, so a
    /// small pre-revenue estimate reads "$23.5M", not "$0.0B". Two figures of one row can still
    /// round alike at that: `revenueRow` prints those apart.
    nonisolated static func revenue(_ value: Double) -> String {
        revenueFigure(value, extraDecimals: 0)
    }

    /// The format for one EPS row's estimate and actual, as `revenueRow` decides it: FMP's
    /// $0.0523 against a $0.05 consensus is a beat that reads "$0.05" twice at two decimals.
    nonisolated static func epsRow(actual: Double?, estimate: Double?,
                                   beatOrMiss: Bool) -> (Double) -> String {
        let extra = decimalsApart(actual, estimate, beatOrMiss: beatOrMiss, epsFigure)
        return { EarningsFigureFormat.epsFigure($0, extraDecimals: extra) }
    }

    /// The format for one revenue row's estimate and actual, the card's and the sentence's. A
    /// figure the server called a beat or a miss is not its consensus and must not read as it:
    /// at one decimal FMP's $2.53B against a $2.47B estimate prints "$2.5B" twice. Such a pair
    /// takes the fewest extra decimals, two at most, that print the two apart ("$2.53B" against
    /// "$2.47B"). That never goes past a company's own print: the server judges its figure only
    /// where the print's rounding cannot cover the estimate, and there the two already differ at
    /// the print's own decimals. Any other pair, and a figure alone, keeps `revenue(_:)`.
    nonisolated static func revenueRow(actual: Double?, estimate: Double?,
                                       beatOrMiss: Bool) -> (Double) -> String {
        let extra = decimalsApart(actual, estimate, beatOrMiss: beatOrMiss, revenueFigure)
        return { EarningsFigureFormat.revenueFigure($0, extraDecimals: extra) }
    }

    /// "+24.8%" / "-3.1%" for a year-over-year change.
    nonisolated static func growth(_ pct: Double) -> String {
        guard pct.isFinite else { return "—" }
        let sign = pct > 0 ? "+" : (pct < 0 ? "-" : "")
        return sign + String(format: "%.1f%%", abs(pct))
    }

    /// How many decimals past a metric's own a judged pair needs before its two figures print
    /// differently: none for a pair nobody judged, two at most.
    private nonisolated static func decimalsApart(_ actual: Double?, _ estimate: Double?,
                                                  beatOrMiss: Bool,
                                                  _ figure: (Double, Int) -> String) -> Int {
        guard beatOrMiss, let actual, let estimate else { return 0 }
        var extra = 0
        while extra < 2, figure(actual, extra) == figure(estimate, extra) {
            extra += 1
        }
        return extra
    }

    private nonisolated static func epsFigure(_ value: Double, extraDecimals extra: Int) -> String {
        guard value.isFinite else { return "—" }
        let sign = value < 0 ? "-" : ""
        return sign + String(format: "$%.\(2 + extra)f", abs(value))
    }

    private nonisolated static func revenueFigure(_ value: Double, extraDecimals extra: Int) -> String {
        guard value.isFinite else { return "—" }
        let sign = value < 0 ? "-" : ""
        let v = abs(value)
        let body: String
        if v >= 1_000_000_000_000 {
            body = String(format: "$%.\(2 + extra)fT", v / 1_000_000_000_000)
        } else if v >= 1_000_000_000 {
            body = String(format: "$%.\(1 + extra)fB", v / 1_000_000_000)
        } else if v >= 1_000_000 {
            body = String(format: "$%.\(1 + extra)fM", v / 1_000_000)
        } else if v >= 1_000 {
            body = String(format: "$%.\(extra)fK", v / 1_000)
        } else {
            body = String(format: "$%.\(extra)f", v)
        }
        return sign + body
    }
}

// MARK: - Wire: GET /tracking/earnings/{ticker}/live
//
// Declared like the Tracking feed's own DTOs (`TrackingFeedResponse`, `AlertDTO`), with
// explicit snake_case CodingKeys — the decoder does not convert. Pinned against the backend's
// `EarningsLiveResponse` by `backend/tests/test_ios_earnings_live_guards.py`.

struct EarningsLiveMetricDTO: nonisolated Codable, Equatable {
    let estimate: Double?
    let actual: Double?
    let surprisePct: Double?
    let source: String?
    let basis: String?
    let checking: Bool?

    enum CodingKeys: String, CodingKey {
        case estimate, actual, source, basis, checking
        case surprisePct = "surprise_pct"
    }
}

struct EarningsLiveQuarterDTO: nonisolated Codable, Equatable {
    let quarter: String
    let result: String
    let surprisePct: Double?

    enum CodingKeys: String, CodingKey {
        case quarter, result
        case surprisePct = "surprise_pct"
    }
}

struct EarningsLiveYearAgoDTO: nonisolated Codable, Equatable {
    let quarter: String?
    let revenue: Double?
    let eps: Double?
    let revenueGrowthPct: Double?
    let epsGrowthPct: Double?

    enum CodingKeys: String, CodingKey {
        case quarter, revenue, eps
        case revenueGrowthPct = "revenue_growth_pct"
        case epsGrowthPct = "eps_growth_pct"
    }
}

struct EarningsLiveFilingDTO: nonisolated Codable, Equatable {
    let url: String?
    let acceptedAt: String?

    enum CodingKeys: String, CodingKey {
        case url
        case acceptedAt = "accepted_at"
    }
}

/// One guide line, as the backend's `EarningsOutlookRow` sends it. Every string the user reads
/// in it (`label`) is written by the server's code, never by a model; the figures were parsed by
/// code from the release's own words.
struct EarningsOutlookRowDTO: nonisolated Codable, Equatable {
    /// "revenue" | "eps_adjusted" | "eps_gaap".
    let metric: String
    /// "next_quarter" | "full_year".
    let period: String
    let label: String
    let low: Double
    let high: Double
    /// "raised" | "lowered" | "maintained" | "new", or nil (no tag).
    let change: String?
    let priorLow: Double?
    let priorHigh: Double?

    enum CodingKeys: String, CodingKey {
        case metric, period, label, low, high, change
        case priorLow = "prior_low"
        case priorHigh = "prior_high"
    }
}

/// The `outlook` list, decoded row by row: a row this build cannot read (a new metric, a missing
/// figure) is dropped and logged, and a value that is not a list reads as no rows. A strict
/// `[EarningsOutlookRowDTO]?` would fail the WHOLE live answer on one odd row, and the card would
/// lose the figures it exists to show.
struct EarningsOutlookRows: nonisolated Codable, Equatable {
    let rows: [EarningsOutlookRowDTO]

    nonisolated private static let log = Logger(subsystem: "com.phan.caydex", category: "earnings-live")

    init(rows: [EarningsOutlookRowDTO]) {
        self.rows = rows
    }

    nonisolated init(from decoder: Decoder) throws {
        guard var list = try? decoder.unkeyedContainer() else {
            Self.log.warning("earnings outlook: not a list, read as no rows")
            rows = []
            return
        }
        var kept: [EarningsOutlookRowDTO] = []
        var dropped = 0
        while !list.isAtEnd {
            guard let row = try? list.decode(EarningsOutlookRowDTO.self) else {
                dropped += 1
                // A refused decode does not move the cursor: step past that element, or the
                // loop never ends.
                if (try? list.decode(EarningsOutlookSkip.self)) == nil { break }
                continue
            }
            if row.low.isFinite, row.high.isFinite, row.low <= row.high,
               EarningsOutlookMetric(wire: row.metric) != nil {
                kept.append(row)
            } else {
                dropped += 1
            }
        }
        if dropped > 0 {
            Self.log.warning("earnings outlook: dropped \(dropped, privacy: .public) unreadable row(s)")
        }
        rows = kept
    }

    nonisolated func encode(to encoder: Encoder) throws {
        var list = encoder.unkeyedContainer()
        try list.encode(contentsOf: rows)
    }
}

/// Decodes any one element, so a refused row can be stepped over.
nonisolated private struct EarningsOutlookSkip: Decodable {
    init(from decoder: Decoder) throws {}
}

nonisolated enum EarningsOutlookMetric: Equatable {
    case revenue, epsAdjusted, epsGAAP

    init?(wire: String) {
        switch wire {
        case "revenue": self = .revenue
        case "eps_adjusted": self = .epsAdjusted
        case "eps_gaap": self = .epsGAAP
        default: return nil
        }
    }

    var isEPS: Bool { self != .revenue }
}

/// The tag beside a full-year line. An unknown wire value is no tag, never a guess.
enum EarningsOutlookChange: Equatable {
    case raised, lowered, maintained, new

    init?(wire: String?) {
        switch wire {
        case "raised": self = .raised
        case "lowered": self = .lowered
        case "maintained": self = .maintained
        case "new": self = .new
        default: return nil
        }
    }

    var text: String {
        switch self {
        case .raised: return "▲ Raised"
        case .lowered: return "▼ Lowered"
        case .maintained: return "Maintained"
        case .new: return "New"
        }
    }

    var spoken: String {
        switch self {
        case .raised: return "raised"
        case .lowered: return "lowered"
        case .maintained: return "maintained"
        case .new: return "new"
        }
    }
}

extension EarningsOutlookRowDTO {
    var metricKind: EarningsOutlookMetric? { EarningsOutlookMetric(wire: metric) }
    var changeKind: EarningsOutlookChange? { EarningsOutlookChange(wire: change) }

    /// "$12.14–12.29B", "$3.39–3.41", "$46.3B" for a single figure.
    var rangeText: String {
        EarningsOutlookFormat.range(low: low, high: high, isEPS: metricKind?.isEPS ?? false)
    }

    /// The last release's range, for a line that moved: what the "was …" line under it draws and
    /// VoiceOver's "raised from …" reads. Nil for a new, maintained or untagged line, and for a
    /// prior the server sent unusable.
    var priorRange: (low: Double, high: Double)? {
        guard changeKind == .raised || changeKind == .lowered, let priorLow, let priorHigh,
              priorLow.isFinite, priorHigh.isFinite, priorLow <= priorHigh else { return nil }
        return (priorLow, priorHigh)
    }

    /// "$46.10–46.40B": the prior range, drawn under a raised or lowered line.
    var priorRangeText: String? {
        priorRange.map { EarningsOutlookFormat.range(low: $0.low, high: $0.high,
                                                     isEPS: metricKind?.isEPS ?? false) }
    }

    /// What VoiceOver reads: "FY '27 revenue, 46.25 to 46.40 billion dollars, raised from 46.10
    /// to 46.40 billion dollars".
    var spokenText: String {
        let isEPS = metricKind?.isEPS ?? false
        var text = label + ", " + EarningsOutlookFormat.spoken(low: low, high: high, isEPS: isEPS)
        if let change = changeKind {
            text += ", " + change.spoken
            if let prior = priorRange {
                text += " from " + EarningsOutlookFormat.spoken(low: prior.low, high: prior.high,
                                                                 isEPS: isEPS)
            }
        }
        return text
    }
}

/// The figures of one guide line. Not `EarningsFigureFormat.revenue`: one decimal prints CRM's
/// $46.25–46.40B guide as "$46.3–46.4B" and a $12.14–12.29B quarter as "$12.1–12.3B", rounding
/// away the very move a raised or lowered tag points at.
enum EarningsOutlookFormat {

    nonisolated static func range(low: Double, high: Double, isEPS: Bool) -> String {
        guard let shown = layout(low: low, high: high, isEPS: isEPS) else { return "—" }
        let lowBody = "$" + shown.low + shown.suffix
        if shown.single { return signed(low, lowBody) }
        if low < 0 || high < 0 {
            return signed(low, lowBody) + " to " + signed(high, "$" + shown.high + shown.suffix)
        }
        return "$" + shown.low + "–" + shown.high + shown.suffix
    }

    /// The same digits `range` draws, in words: VoiceOver never reads a range the screen does
    /// not show ("120.1 to 120.1 million" under "$120.11–120.14M").
    nonisolated static func spoken(low: Double, high: Double, isEPS: Bool) -> String {
        guard let shown = layout(low: low, high: high, isEPS: isEPS) else { return "not available" }
        let unitWord: String
        switch shown.suffix {
        case "T": unitWord = " trillion dollars"
        case "B": unitWord = " billion dollars"
        case "M": unitWord = " million dollars"
        case "K": unitWord = " thousand dollars"
        default: unitWord = isEPS ? " dollars a share" : " dollars"
        }
        let lowText = (low < 0 ? "minus " : "") + shown.low
        let highText = (high < 0 ? "minus " : "") + shown.high
        return (shown.single ? lowText : lowText + " to " + highText) + unitWord
    }

    /// The digits of both ends, at ONE precision: the unit's own decimals, and more (two at most)
    /// until each end prints the release's figure exactly and the two ends print apart. One
    /// decimal drew a $41.25–41.75M guide as "$41.2–41.8M", wider than the guide at both ends.
    private nonisolated static func layout(low: Double, high: Double, isEPS: Bool)
        -> (low: String, high: String, suffix: String, single: Bool)? {
        guard low.isFinite, high.isFinite else { return nil }
        let (scale, suffix, minDecimals) = isEPS ? (1.0, "", 2) : unit(max(abs(low), abs(high)))
        let a: Double = abs(low) / scale
        let b: Double = abs(high) / scale
        var decimals = minDecimals
        while decimals < minDecimals + 2,
              !isExact(a, decimals) || !isExact(b, decimals)
                || (low != high && number(a, decimals) == number(b, decimals)) {
            decimals += 1
        }
        let lowText = number(a, decimals)
        let highText = number(b, decimals)
        let single: Bool = low == high || (lowText == highText && (low < 0) == (high < 0))
        return (lowText, highText, suffix, single)
    }

    private nonisolated static func isExact(_ value: Double, _ decimals: Int) -> Bool {
        let shifted: Double = value * pow(10, Double(decimals))
        return abs(shifted - shifted.rounded()) < 1e-6
    }

    private nonisolated static func unit(_ magnitude: Double) -> (Double, String, Int) {
        if magnitude >= 1_000_000_000_000 { return (1_000_000_000_000, "T", 2) }
        if magnitude >= 1_000_000_000 { return (1_000_000_000, "B", 2) }
        if magnitude >= 1_000_000 { return (1_000_000, "M", 1) }
        if magnitude >= 1_000 { return (1_000, "K", 0) }
        return (1, "", 0)
    }

    private nonisolated static func number(_ value: Double, _ decimals: Int) -> String {
        String(format: "%.\(decimals)f", abs(value))
    }

    private nonisolated static func signed(_ value: Double, _ body: String) -> String {
        value < 0 ? "-" + body : body
    }
}

struct EarningsLiveResponse: nonisolated Codable, Equatable {
    let ticker: String
    let companyName: String?
    let reportDate: String
    let status: String
    let checkedAt: String?
    let preliminary: Bool?
    let eps: EarningsLiveMetricDTO
    let revenue: EarningsLiveMetricDTO
    let filing: EarningsLiveFilingDTO?
    let guidance: String?
    let yearAgo: EarningsLiveYearAgoDTO?
    let lastQuarters: [EarningsLiveQuarterDTO]?
    let pollSeconds: Int?
    /// The LIVE label (2026-11-20): the report's own day, LIVE or in, to midnight ET. Optional:
    /// the route shipped without it, and nil reads as no label beyond the status.
    let liveLabel: Bool?
    /// The guide as numbers (2026-12-03): next quarter and full year, revenue and EPS, each
    /// tagged against the last release's guide. Optional (older backends never send it) and
    /// LOSSY: a row this build cannot read is dropped, never the answer it rides in.
    let outlook: EarningsOutlookRows?
    /// The release was read and holds no revenue or EPS outlook the sheet can show (2026-12-07):
    /// the sheet says so where the Outlook would be. The server decides, since only it knows a
    /// verified row that may still be drawn once FMP's figures are final. Optional: older backends
    /// never send it, and nil draws no note.
    let noOutlook: Bool?

    enum CodingKeys: String, CodingKey {
        case ticker, status, preliminary, eps, revenue, filing, guidance, outlook
        case noOutlook = "no_outlook"
        case companyName = "company_name"
        case reportDate = "report_date"
        case checkedAt = "checked_at"
        case yearAgo = "year_ago"
        case lastQuarters = "last_quarters"
        case pollSeconds = "poll_seconds"
        case liveLabel = "live_label"
    }
}

extension EarningsLiveResponse {
    var liveStatus: EarningsLiveStatus { EarningsLiveStatus(wire: status) }

    var epsOutcome: EarningsMetricOutcome {
        EarningsMetricOutcome(
            estimate: eps.estimate, actual: eps.actual, surprisePct: eps.surprisePct,
            isPreliminary: eps.source == "filing", isGAAP: eps.basis == "gaap",
            isChecking: eps.checking ?? false
        )
    }

    var revenueOutcome: EarningsMetricOutcome {
        EarningsMetricOutcome(
            estimate: revenue.estimate, actual: revenue.actual,
            surprisePct: revenue.surprisePct, isPreliminary: revenue.source == "filing",
            isChecking: revenue.checking ?? false
        )
    }

    /// A figure is in, or being checked: what `EarningsLiveDates.hasReported` reads.
    var resultsIn: Bool {
        eps.actual != nil || revenue.actual != nil || (eps.checking ?? false)
            || (revenue.checking ?? false)
    }

    var checkedDate: Date? { EarningsLiveDates.parse(checkedAt) }
    var acceptedDate: Date? { EarningsLiveDates.parse(filing?.acceptedAt) }
    var filingURL: URL? { filing?.url.flatMap(URL.init(string:)) }

    /// The Financials-tab outcome of each of the last quarters, oldest first.
    var quarterResults: [(quarter: String, result: EarningsQuarterResult, surprisePct: Double?)] {
        (lastQuarters ?? []).map { q in
            let result: EarningsQuarterResult
            switch q.result {
            case "beat": result = .beat
            case "missed": result = .missed
            case "matched": result = .matched
            default: result = .noEstimate
            }
            return (quarter: q.quarter, result: result, surprisePct: q.surprisePct)
        }
    }
}

#if DEBUG
extension EarningsLiveResponse {
    /// SAMPLE DATA for `#Preview` only: an invented company with invented figures. DEBUG-only,
    /// because sample market data must never reach a production path (`ios-swiftui.md`).
    static let sampleData = EarningsLiveResponse(
        ticker: "SMPL",
        companyName: "Sample Company (sample data)",
        reportDate: "2026-10-29",
        status: "live",
        checkedAt: "2026-10-29T20:05:00Z",
        preliminary: true,
        eps: EarningsLiveMetricDTO(estimate: 0.41, actual: nil, surprisePct: nil,
                                   source: nil, basis: nil, checking: nil),
        revenue: EarningsLiveMetricDTO(estimate: 16.6e9, actual: 17.1e9, surprisePct: 3.01,
                                       source: "filing", basis: nil, checking: false),
        filing: EarningsLiveFilingDTO(url: nil, acceptedAt: "2026-10-29T20:02:00Z"),
        guidance: nil,
        yearAgo: nil,
        lastQuarters: nil,
        pollSeconds: 30,
        liveLabel: true,
        outlook: nil,
        noOutlook: nil
    )

    /// SAMPLE DATA for `#Preview` only: the guide table with invented figures on an invented
    /// ticker — one line of each tag.
    static let sampleOutlook = EarningsLiveResponse(
        ticker: "SMPL",
        companyName: "Sample Company (sample data)",
        reportDate: "2026-12-02",
        status: "reported",
        checkedAt: "2026-12-02T21:30:00Z",
        preliminary: false,
        eps: EarningsLiveMetricDTO(estimate: 3.05, actual: 3.12, surprisePct: 2.3,
                                   source: "fmp", basis: nil, checking: false),
        revenue: EarningsLiveMetricDTO(estimate: 11.5e9, actual: 11.6e9, surprisePct: 0.9,
                                       source: "fmp", basis: nil, checking: false),
        filing: EarningsLiveFilingDTO(url: "https://www.sec.gov/", acceptedAt: "2026-12-02T21:05:00Z"),
        guidance: nil,
        yearAgo: nil,
        lastQuarters: nil,
        pollSeconds: 30,
        liveLabel: true,
        outlook: EarningsOutlookRows(rows: [
            EarningsOutlookRowDTO(metric: "revenue", period: "next_quarter", label: "Q4 '27 revenue",
                                  low: 12.14e9, high: 12.29e9, change: "new",
                                  priorLow: nil, priorHigh: nil),
            EarningsOutlookRowDTO(metric: "revenue", period: "full_year", label: "FY '27 revenue",
                                  low: 46.25e9, high: 46.40e9, change: "raised",
                                  priorLow: 46.1e9, priorHigh: 46.4e9),
            EarningsOutlookRowDTO(metric: "eps_adjusted", period: "next_quarter", label: "Q4 '27 EPS",
                                  low: 3.39, high: 3.41, change: "new",
                                  priorLow: nil, priorHigh: nil),
            EarningsOutlookRowDTO(metric: "eps_adjusted", period: "full_year", label: "FY '27 EPS",
                                  low: 17.31, high: 17.33, change: "lowered",
                                  priorLow: 17.40, priorHigh: 17.42),
        ]),
        noOutlook: false
    )

    /// SAMPLE DATA for `#Preview` only: a release read with no revenue or EPS outlook in it (a
    /// homebuilder that guides deliveries and margins) — the link stands, with the note above it.
    static let sampleLinkOnly = EarningsLiveResponse(
        ticker: "SMPL",
        companyName: "Sample Company (sample data)",
        reportDate: "2026-12-07",
        status: "reported",
        checkedAt: "2026-12-08T11:00:00Z",
        preliminary: false,
        eps: EarningsLiveMetricDTO(estimate: 4.80, actual: 4.95, surprisePct: 3.1,
                                   source: "fmp", basis: nil, checking: false),
        revenue: EarningsLiveMetricDTO(estimate: 3.5e9, actual: 3.6e9, surprisePct: 2.9,
                                       source: "fmp", basis: nil, checking: false),
        filing: EarningsLiveFilingDTO(url: "https://www.sec.gov/", acceptedAt: "2026-12-07T21:40:00Z"),
        guidance: nil,
        yearAgo: nil,
        lastQuarters: nil,
        pollSeconds: 30,
        liveLabel: true,
        outlook: nil,
        noOutlook: true
    )
}
#endif

// MARK: - The sheet's header

extension AppAlert.EarningsData {

    /// "Rev Est: $20.0B · EPS Est: $1.00", or empty when neither estimate is known. Revenue
    /// first, as on the results grid (owner, 2026-12-07).
    /// `EarningsFigureFormat`, not `%.2f` / `%.1fB`: those printed a loss estimate as "$-0.25"
    /// and a pre-revenue company's $23.5M consensus as "$0.0B".
    static func consensusText(epsEstimate: Double?, revenueEstimate: Double?) -> String {
        var parts: [String] = []
        if let revenue = revenueEstimate {
            parts.append("Rev Est: \(EarningsFigureFormat.revenue(revenue))")
        }
        if let eps = epsEstimate {
            parts.append("EPS Est: \(EarningsFigureFormat.eps(eps))")
        }
        return parts.joined(separator: " · ")
    }

    /// This card as the sheet's newest answer tells it (`AlertDetailView.headerAlert`), so the
    /// header cannot fall behind the results card under it: the card's fields are the copy taken
    /// at the tap. Every field `AppAlert.title` and `earningsDescription` read comes from here,
    /// but `liveCheckEnded`: that is no answer's to give, and the sheet sets it on the result.
    /// The Tracking card takes its own route's answer the same way when the poll asks about a
    /// LIVE card alone (`TrackingViewModel.refreshLiveEarningsCards`), once that answer settles
    /// the card's own report (`TrackingViewModel.liveCardStep`): a moved or unlisted report is
    /// the feed's to redraw there, since the list can already hold a card for the new date.
    ///
    /// Two answers do not describe the figures this card holds, and neither may take them back:
    /// `none` (the server has no such report right now), and an answer for another date (the
    /// sheet follows a report that moved). Without figures, each is the truth to show: `none`
    /// has its own sentence, and a moved report takes the new date with it, leaving behind the
    /// time of day, which belonged to the old one.
    func updated(with live: EarningsLiveResponse) -> AppAlert.EarningsData {
        let answer: EarningsLiveStatus = live.liveStatus
        let sameReport: Bool = live.reportDate == reportDate
        if hasResults, answer == .notScheduled || !sameReport { return self }
        if answer == .notScheduled {
            var unscheduled = self
            unscheduled.status = .notScheduled
            return unscheduled
        }

        var shownDay: Int = day
        var shownMonth: String = month
        if !sameReport {
            let moved = Self.dayAndMonth(of: live.reportDate)
            shownDay = moved?.day ?? 0
            shownMonth = moved?.month ?? ""
        }
        let eps: EarningsMetricOutcome = live.epsOutcome
        let revenue: EarningsMetricOutcome = live.revenueOutcome
        return AppAlert.EarningsData(
            ticker: ticker,
            companyName: live.companyName ?? companyName,
            reportTime: sameReport ? reportTime : nil,
            consensus: Self.consensusText(epsEstimate: eps.estimate,
                                          revenueEstimate: revenue.estimate),
            day: shownDay,
            month: shownMonth,
            status: answer,
            reportDate: live.reportDate,
            epsEstimate: eps.estimate,
            revenueEstimate: revenue.estimate,
            epsActual: eps.actual,
            revenueActual: revenue.actual,
            epsSurprisePct: eps.surprisePct,
            revenueSurprisePct: revenue.surprisePct,
            epsIsGAAP: eps.isGAAP,
            isPreliminary: live.preliminary ?? isPreliminary,
            checkedAt: live.checkedDate ?? checkedAt,
            epsChecking: eps.isChecking,
            revenueChecking: revenue.isChecking,
            liveLabel: live.liveLabel ?? false
        )
    }

    /// The feed's month words, also used by `EarningsLiveDates.reportedLine` so the sheet's line
    /// and its Date row never spell a month two ways.
    static let monthNames: [String] = [
        "JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC",
    ]

    /// "2026-11-09" as the feed's `day` and `month` (9, "NOV"), or nil for anything else.
    private static func dayAndMonth(of reportDate: String) -> (day: Int, month: String)? {
        let parts = reportDate.split(separator: "-")
        guard parts.count == 3, let month = Int(parts[1]), let day = Int(parts[2]),
              (1...12).contains(month), (1...31).contains(day) else { return nil }
        return (day: day, month: monthNames[month - 1])
    }
}

/// ISO-8601 instants from the live endpoints ("2026-10-29T20:05:00Z", with or without
/// fractional seconds).
enum EarningsLiveDates {

    /// Whether a header may say "<SYM> reported <date>": a reported report, or a live / awaiting
    /// one with a figure in (or being checked). ONE rule for the Tracking sheet
    /// (`AppAlert.sheetDescription`) and the screen a result push opens (`EarningsLiveScreen`), so
    /// neither says "reported" over a card that shows nothing out yet.
    static func hasReported(_ status: EarningsLiveStatus, resultsIn: Bool) -> Bool {
        switch status {
        case .reported: return true
        case .live, .awaiting: return resultsIn
        case .upcoming, .notScheduled: return false
        }
    }
    private static let plain: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    private static let fractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    static func parse(_ raw: String?) -> Date? {
        guard let raw, !raw.isEmpty else { return nil }
        return plain.date(from: raw) ?? fractional.date(from: raw)
    }

    private static let etClock: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(identifier: "America/New_York")
        f.dateFormat = "h:mm a"
        return f
    }()

    /// "4:02 PM ET" — earnings times are always quoted in New York time.
    static func etTime(_ date: Date) -> String {
        etClock.string(from: date) + " ET"
    }

    /// "CRM reported DEC 2, 2026": the headline under "Earnings Results" once a report's results
    /// are in. Owner 2026-12-03: the figures sit right below it, so the line names the day and
    /// nothing else. The year comes from `reportDate` ("YYYY-MM-DD"), and the month is the
    /// feed's own word (`AppAlert.EarningsData.monthNames`). No usable `reportDate` falls back
    /// to the feed's `month` and `day` without a year, and to "CRM reported" with neither.
    static func reportedLine(ticker: String, reportDate: String?, month: String, day: Int) -> String {
        if let reportDate {
            let parts = reportDate.split(separator: "-")
            if parts.count == 3, let year = Int(parts[0]), let m = Int(parts[1]), let d = Int(parts[2]),
               (1900...2999).contains(year), (1...12).contains(m), (1...31).contains(d) {
                return "\(ticker) reported \(AppAlert.EarningsData.monthNames[m - 1]) \(d), \(year)"
            }
        }
        let monthText = month.uppercased()
        guard !monthText.isEmpty, day > 0 else { return "\(ticker) reported" }
        return "\(ticker) reported \(monthText) \(day)"
    }
}
