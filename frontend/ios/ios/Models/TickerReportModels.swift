//
//  TickerReportModels.swift
//  ios
//
//  Data models for the Ticker Report screen (persona-styled analysis)
//

import Foundation
import SwiftUI

// MARK: - Navigation Helper

struct ReportTickerNavigation: Identifiable {
    let id = UUID()
    let ticker: String
}

// MARK: - Report Agent Persona

/// The persona a report was generated under.
///
/// The raw value is the backend `agent` CODE (`schemas/ticker_report.py`:
/// "buffett" | "wood" | "lynch" | "ackman" | "burry"), not display copy — it used to
/// be the badge string itself, which is how this surface kept printing real surnames
/// after the personas were renamed to style names. Display goes through `badgeLabel`.
///
/// `shortName` mirrors the backend `PersonaConfig.agent_label_text` and
/// `AnalysisPersona.shortName`; keep the three in sync.
enum ReportAgentPersona: String, CaseIterable {
    case buffett
    case wood
    case lynch
    case ackman
    case burry

    /// Resolve a report's backend `agent` tag to its persona — THE ONLY agent-tag table on iOS.
    ///
    /// `toTickerReportData()` (the badge, the lens) and the report chat's mode (via
    /// `AnalysisPersona.forPersonaToken`) both read it, so the screen and its chat cannot
    /// disagree about which method a report used. Mirrors the backend's
    /// `persona_config.AGENT_TAG_TO_KEY` plus `LEGACY_AGENT_TAGS`, and its
    /// `persona_key_from_tag` normalisation (over 64 code points → nil, then trimmed and
    /// lower-cased);
    /// `backend/tests/test_ios_report_chat_agent_mode.py` pins the table equal to the backend's.
    ///
    /// nil for anything else. A DISPLAY default for an unknown tag is the caller's decision
    /// (`toTickerReportData` keeps its `.buffett`), never this table's: the chat resolver must
    /// be able to say "no persona" rather than invent one.
    init?(agentTag raw: String) {
        guard raw.unicodeScalars.count <= 64 else { return nil }
        switch raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "buffett": self = .buffett
        case "wood":    self = .wood
        case "lynch":   self = .lynch
        case "ackman":  self = .ackman
        case "burry":   self = .burry
        // Legacy: cached/history reports tagged the Ackman persona "dalio" before the badge
        // was renamed. Every such report was an Ackman analysis (there was never a real Dalio
        // persona), so it maps to .ackman rather than to nothing.
        case "dalio":   self = .ackman
        default:        return nil
        }
    }

    /// The backend persona key (`PERSONA_KEYS`) this report was generated under — what a report
    /// chat's `reference_id` ("TICKER|<key>|<report_id>") carries in its second segment.
    ///
    /// Exhaustive on purpose (no `default:`): a sixth case must not compile until it names its
    /// key, or its report chat would silently borrow another method's mode.
    var personaKey: String {
        switch self {
        case .buffett: return "warren_buffett"
        case .wood:    return "cathie_wood"
        case .lynch:   return "peter_lynch"
        case .ackman:  return "bill_ackman"
        case .burry:   return "michael_burry"
        }
    }

    /// Style word for this persona, e.g. "Quality".
    var shortName: String {
        switch self {
        case .buffett: return "Quality"
        case .wood:    return "Disruption"
        case .lynch:   return "GARP"
        case .ackman:  return "Activist"
        case .burry:   return "Contrarian"
        }
    }

    /// Badge copy shown above the score, e.g. "ANALYZED BY QUALITY AGENT".
    var badgeLabel: String {
        "ANALYZED BY \(shortName.uppercased()) AGENT"
    }

    var starRating: Double {
        switch self {
        case .buffett: return 4.0
        case .wood: return 3.5
        case .lynch: return 4.5
        case .ackman: return 4.0
        case .burry: return 4.5
        }
    }

    /// Lens word for the persona-aware headline label ("Strong <lens> Profile").
    /// Single point to change if a persona is swapped.
    var lensWord: String {
        switch self {
        case .buffett: return "Value"
        case .wood:    return "Growth"
        case .lynch:   return "GARP"
        case .ackman:  return "Value"
        case .burry:   return "Contrarian"
        }
    }
}

// MARK: - Report Quality Rating

/// The five headline quality tiers. SINGLE SOURCE OF TRUTH for the label, the
/// gauge color, AND the band boundaries — all keyed off the SAME rounded
/// integer the gauge displays, so the number, label, and color can never
/// disagree. (Before this, the gauge printed `%.0f` (49.6 → "50") while the
/// label/color switched on the raw Double (49.6 → 30..<50 → "Weak"/orange),
/// producing the "50 shown under a Weak/orange arc" boundary bug at every cut
/// point.) Bands are integer ranges because the displayed score is an integer.
enum QualityBand {
    case excellent, strong, fair, weak, distressed

    /// Map an already-rounded 0–100 score to its band.
    ///
    /// Calibrated to the score's ACTUAL range. The headline score is a persona-
    /// weighted average of 10 vitals, and no real company maxes every dimension at
    /// once (cheap valuation AND high growth AND elite profitability AND insider
    /// buying AND benign macro never co-occur), so it tops out around ~85 in
    /// practice. Under the old 90/75/50/30 cutoffs the "excellent" tier fired for
    /// 0% of companies (even NVDA/DECK peaked ~82–86) and most quality names read
    /// "weak". These cutoffs map the real ~30–85 distribution onto the five bands so
    /// the label is meaningful. SINGLE source of truth — the research-list row
    /// label routes through here too (see ResearchModels).
    static func forScore(_ score: Int) -> QualityBand {
        switch score {
        case 80...:   return .excellent
        case 65...79: return .strong
        case 48...64: return .fair
        case 33...47: return .weak
        default:      return .distressed   // < 33
        }
    }

    var label: String {
        switch self {
        case .excellent:  return "Excellent Quality Business"
        case .strong:     return "Strong Quality Business"
        case .fair:       return "Fair Quality Business"
        case .weak:       return "Weak Quality Business"
        case .distressed: return "Distressed Quality Business"
        }
    }

    /// Persona-aware label: describes the company's profile THROUGH the active
    /// investor's lens — "Strong Growth Profile" for Wood, "Strong Value Profile"
    /// for Buffett. The headline score is persona-WEIGHTED, so it legitimately
    /// varies by persona; naming the lens makes that expected instead of a
    /// contradictory "Quality Business" that flips by persona (a hyper-growth name
    /// is a "Strong Growth Profile" for Wood, not a "Strong Quality Business").
    /// Stays DESCRIPTIVE — a profile, never a buy/sell/fit recommendation. Empty
    /// lens → the legacy "… Quality Business" wording.
    func profileLabel(lens: String) -> String {
        guard !lens.isEmpty else { return label }
        let adjective: String
        switch self {
        case .excellent:  adjective = "Excellent"
        case .strong:     adjective = "Strong"
        case .fair:       adjective = "Fair"
        case .weak:       adjective = "Weak"
        case .distressed: adjective = "Poor"
        }
        return "\(adjective) \(lens) Profile"
    }

    /// The band's hue as TEXT / a gauge arc, on a card. The shared default.
    var color: Color {
        switch self {
        case .excellent, .strong: return AppColors.bullish
        case .fair:               return AppColors.neutral
        case .weak:               return AppColors.alertOrange
        case .distressed:         return AppColors.bearish
        }
    }

    /// The same band as a SATURATED BADGE FILL carrying `AppColors.textOnAccent` ink.
    ///
    /// Split from `color` for the reason the palette states in its FILLS block: the two
    /// roles pull in OPPOSITE directions in dark. `RatingBadge` used `color` as a
    /// background under white text, and `bullish` is #22C55E in dark — **2.28:1**. Same
    /// pattern as `AnalysisPersona.accentColor`/`accentFill` and
    /// `LessonCategory.iconBackgroundColor`/`iconFillColor`; pair this with
    /// `textOnAccent`, never `.white` or `textPrimary`.
    var fillColor: Color {
        switch self {
        case .excellent, .strong: return AppColors.gainFill
        case .fair:               return AppColors.cautionFill
        case .weak:               return AppColors.alertOrangeFill
        case .distressed:         return AppColors.lossFill
        }
    }

    /// The ink `fillColor` requires, mirroring that switch CASE FOR CASE.
    /// `gainFill`/`lossFill` are ADAPTIVE (bright in dark) and need near-black
    /// `textOnFill`; the frozen fills need white `textOnAccent`. One ink cannot
    /// serve both — near-black on frozen `primaryFill` is 3.81:1 and white on the
    /// adaptive dark arms is 2.28/2.77.
    var fillInk: Color {
        switch self {
        case .excellent, .strong, .distressed: return AppColors.textOnFill
        case .fair, .weak:                     return AppColors.textOnAccent
        }
    }
}

struct ReportQualityRating {
    let score: Double       // raw 0-100 (continuous; drives the gauge arc fill)
    let maxScore: Double    // 100
    let lens: String        // persona lens word ("Growth"/"Value"/"GARP"); "" → legacy "… Quality Business"

    /// The integer actually shown in the gauge. Rounded ONCE here so the
    /// displayed number, the label, and the color all derive from this single
    /// value and stay mutually consistent.
    var displayScore: Int { Int(score.rounded()) }

    /// Band of the *displayed* (rounded) score — not the raw Double.
    var band: QualityBand { QualityBand.forScore(displayScore) }

    /// Auto-generated from `band` THROUGH the active persona's lens, so it always
    /// agrees with the shown number AND names the lens it was scored under.
    var label: String { band.profileLabel(lens: lens) }

    var formattedScore: String { "\(displayScore)" }
    var formattedMax: String { "/ \(Int(maxScore))" }

    init(score: Double, maxScore: Double = 100, lens: String = "") {
        self.score = score
        self.maxScore = maxScore
        self.lens = lens
    }
}

// MARK: - Executive Summary Bullet

struct ExecutiveSummaryBullet: Identifiable {
    let id = UUID()
    let category: String        // e.g. "Catalyst", "Valuation", "Risk"
    let text: String
    let sentiment: BulletSentiment

    enum BulletSentiment {
        case positive, neutral, negative

        var color: Color {
            switch self {
            case .positive: return AppColors.bullish
            case .neutral: return AppColors.neutral
            case .negative: return AppColors.bearish
            }
        }

        var iconName: String {
            switch self {
            case .positive: return "arrow.up.circle.fill"
            case .neutral: return "minus.circle.fill"
            case .negative: return "arrow.down.circle.fill"
            }
        }
    }
}

// MARK: - Core Thesis Bullet

struct CoreThesisBullet: Identifiable {
    let id = UUID()
    let text: String
}

// MARK: - Core Thesis Data

struct ReportCoreThesis {
    let bullCase: [CoreThesisBullet]
    let bearCase: [CoreThesisBullet]
}

// MARK: - Deep Dive Metric Card Data

struct DeepDiveMetricCard: Identifiable {
    // Stable identity = the (unique) card title. Using a fresh UUID per decode
    // would make `.sheet(item:)` dismiss the open drill-down whenever the
    // report re-decodes in the background.
    var id: String { title }
    let title: String           // "Profitability", "Valuation", "Growth", "Health"
    let starRating: Int         // 1-5
    let metrics: [DeepDiveMetric]
    let qualityLabel: String    // "A Cash Machine", "Priced for perfection", etc.
    /// Sentiment of `qualityLabel` ("positive" | "negative" | "neutral"),
    /// derived server-side. Drives the footer COLOR independently of the star
    /// rating (which mirrors the Financials tab and can disagree with the
    /// takeaway — e.g. a 4★ Health card whose footer is "Debt 4.21, Far Too High").
    let qualitySentiment: String
    /// "industry" / "sector" / nil — the peer group this card's benchmark
    /// comparisons use. Drives the "vs industry/sector" footnote + drill-down
    /// legend wording. nil (legacy reports) → treated as "sector".
    let peerGroupLevel: String?

    init(
        title: String,
        starRating: Int,
        metrics: [DeepDiveMetric],
        qualityLabel: String,
        qualitySentiment: String = "neutral",
        peerGroupLevel: String? = nil
    ) {
        self.title = title
        self.starRating = starRating
        self.metrics = metrics
        self.qualityLabel = qualityLabel
        self.qualitySentiment = qualitySentiment
        self.peerGroupLevel = peerGroupLevel
    }

    /// True when any metric in this card has been compared to the sector
    /// average (and therefore renders with a trailing " *"). Drives the
    /// asterisk footnote below the 2x2 grid.
    var hasSectorComparison: Bool {
        // Matches the non-breaking-space suffix `displayLabel` appends (U+00A0).
        metrics.contains { $0.displayLabel.hasSuffix("\u{00A0}*") }
    }

    /// Metrics in this card that carry a chartable time series — drives the
    /// drill-down's metric picker.
    var chartableMetrics: [DeepDiveMetric] { metrics.filter(\.hasHistory) }

    /// True when at least one metric has history → the card is tappable and
    /// opens the time-series drill-down. Legacy reports → false (inert card).
    var hasHistory: Bool { metrics.contains(where: \.hasHistory) }
}

// MARK: - Deep Dive Metric

/// One point in a fundamentals metric's time series (oldest→newest).
struct MetricHistoryPoint: Identifiable {
    let id = UUID()
    let period: String   // "2024" (annual) or "Q1 '24" (quarterly)
    let value: Double?    // nil = no datapoint for that period
}

struct DeepDiveMetric: Identifiable {
    let id = UUID()
    let label: String
    let value: String
    let trend: MetricTrend?
    // ── Tap-to-expand history (optional; baked into the frozen report) ──
    // Absent on legacy/cached reports → the metric simply isn't chartable.
    // `historyUnit` ∈ {"percent","x","score"} drives axis/value formatting.
    // Defaults keep the memberwise init backward-compatible (mocks call
    // `DeepDiveMetric(label:value:trend:)`).
    let historyKey: String?
    let historyUnit: String?
    let annualHistory: [MetricHistoryPoint]?
    let quarterlyHistory: [MetricHistoryPoint]?
    // Sector-average overlay (the "*" metrics), aligned to the company periods.
    let sectorAnnualHistory: [MetricHistoryPoint]?
    let sectorQuarterlyHistory: [MetricHistoryPoint]?
    // "industry" | "sector": the peer group each overlay line is drawn from. nil on
    // older reports → the drill-down uses the card's `peerGroupLevel`.
    let sectorAnnualLevel: String?
    let sectorQuarterlyLevel: String?
    // The card row's own comparison (2026-11-13), for the drill-down's "Current" legend
    // line: the value and the exact median the card printed, and the score it gave the row
    // (>= 4 good, <= 2 bad, else in line). `peerLevel` names that median's group. nil on
    // older reports → the drill-down shows the period line only.
    let currentValue: Double?
    let currentPeerMedian: Double?
    let currentScore: Int?
    let peerLevel: String?
    // The closed period `currentValue` covers ("FY2026"), set only for a closed period's
    // figure (the Growth card's fiscal-year rates); nil for TTM / today readings and on
    // older reports. The Growth drill-down names its card line by it and draws none without it.
    let currentPeriod: String?

    init(
        label: String,
        value: String,
        trend: MetricTrend?,
        historyKey: String? = nil,
        historyUnit: String? = nil,
        annualHistory: [MetricHistoryPoint]? = nil,
        quarterlyHistory: [MetricHistoryPoint]? = nil,
        sectorAnnualHistory: [MetricHistoryPoint]? = nil,
        sectorQuarterlyHistory: [MetricHistoryPoint]? = nil,
        sectorAnnualLevel: String? = nil,
        sectorQuarterlyLevel: String? = nil,
        currentValue: Double? = nil,
        currentPeerMedian: Double? = nil,
        currentScore: Int? = nil,
        peerLevel: String? = nil,
        currentPeriod: String? = nil
    ) {
        self.label = label
        self.value = value
        self.trend = trend
        self.historyKey = historyKey
        self.historyUnit = historyUnit
        self.annualHistory = annualHistory
        self.quarterlyHistory = quarterlyHistory
        self.sectorAnnualHistory = sectorAnnualHistory
        self.sectorQuarterlyHistory = sectorQuarterlyHistory
        self.sectorAnnualLevel = sectorAnnualLevel
        self.sectorQuarterlyLevel = sectorQuarterlyLevel
        self.currentValue = currentValue
        self.currentPeerMedian = currentPeerMedian
        self.currentScore = currentScore
        self.peerLevel = peerLevel
        self.currentPeriod = currentPeriod
    }

    /// True when a sector-average series exists for this metric (the "*"
    /// metrics with benchmark coverage) → the drill-down overlays a sector line.
    var hasSector: Bool {
        (sectorAnnualHistory?.contains { $0.value != nil } ?? false)
            || (sectorQuarterlyHistory?.contains { $0.value != nil } ?? false)
    }

    /// True when this metric has a chartable series (≥2 real points in EITHER
    /// granularity). Drives whether the parent card is tappable and whether this
    /// metric appears in the drill-down's metric picker. Quarterly is included so
    /// a metric with rich quarterly history but <2 annual points (e.g. P/FCF
    /// gated to None in most fiscal years, or a recently-IPO'd company) is still
    /// reachable rather than silently dropped from the drill-down.
    var hasHistory: Bool {
        (annualHistory?.compactMap(\.value).count ?? 0) >= 2
            || (quarterlyHistory?.compactMap(\.value).count ?? 0) >= 2
    }

    /// True when the metric is chartable at ANNUAL granularity (≥2 real annual
    /// points). Drives the initial A/Q toggle so a quarterly-only metric opens on
    /// Quarterly instead of an empty "Not enough history" annual chart.
    var hasAnnualHistory: Bool {
        (annualHistory?.compactMap(\.value).count ?? 0) >= 2
    }

    // Higher-is-better vs lower-is-better, keyed by the backend's canonical
    // `history_key`. Mirrors the backend's authoritative polarity
    // (health_check_service.py `METRIC_DEFS.lower_is_better` + the per-card
    // snapshot scoring). Drives the drill-down's green/red good-vs-benchmark band.
    private static let _higherIsBetterKeys: Set<String> = [
        // Profitability — all higher-is-better
        "gross_margin", "operating_margin", "net_margin", "fcf_margin", "roe", "roa",
        // Valuation — earnings yield is the inverse of a multiple (higher = cheaper)
        "earnings_yield",
        // Health — liquidity / coverage / solvency: higher = healthier
        "current_ratio", "quick_ratio", "interest_coverage", "altman_z",
    ]
    private static let _lowerIsBetterKeys: Set<String> = [
        // Valuation multiples — lower = cheaper = better
        "pe", "pb", "ps", "pfcf", "ev_ebitda",
        // Health — leverage: lower = safer
        "debt_to_equity",
    ]

    /// `true` = above the industry/sector average is GOOD, `false` = below is good,
    /// `nil` = unknown metric → the drill-down draws NO good/bad band (lines only).
    static func higherIsBetter(forHistoryKey key: String?) -> Bool? {
        guard let key else { return nil }
        if _higherIsBetterKeys.contains(key) { return true }
        if _lowerIsBetterKeys.contains(key) { return false }
        return nil
    }

    /// Clean metric title for the chart header / picker — strips the peer
    /// suffix and "(YoY)" but keeps full words (unlike the compact
    /// `displayLabel` used in the narrow card grid). "industry" as well as
    /// "sector" (2026-10-07): today's backend always writes "sector avg", but an
    /// industry wording on the wire must not render raw.
    var historyTitle: String {
        label
            .replacingOccurrences(
                of: #"\s*\([^)]*(?:sector|industry)[^)]*\)"#, with: "",
                options: .regularExpression)
            .replacingOccurrences(
                of: #"\s*\(YoY\)"#, with: "", options: .regularExpression)
            .trimmingCharacters(in: .whitespaces)
    }

    /// Compact label suitable for the narrow 2-column metric grid.
    /// Strips verbose peer-comparison suffix (e.g. "(0.98x sector avg 27)",
    /// "(vs sector 4.5)", or an "industry" twin of either), drops "(YoY)"
    /// boilerplate, and applies common abbreviations (ROE, ROA, FCF).
    var displayLabel: String {
        let withoutSector = label.replacingOccurrences(
            of: #"\s*\([^)]*(?:sector|industry)[^)]*\)"#,
            with: "",
            options: .regularExpression
        )

        var result = withoutSector.replacingOccurrences(
            of: #"\s*\(YoY\)"#,
            with: "",
            options: .regularExpression
        )

        let abbreviations: [(String, String)] = [
            ("Return on Equity (ROE)", "ROE"),
            ("Return on Assets (ROA)", "ROA"),
            ("Return on Equity", "ROE"),
            ("Return on Assets", "ROA"),
            ("Free Cash Flow", "FCF"),
            // "Operating" → "Op." covers both "Operating Margin" (Profitability
            // card) and "Operating Income Growth" (Growth card). The latter
            // still won't fit on one line, which is why the metric label uses
            // .lineLimit(2) — it wraps to "Op. Income" / "Growth".
            ("Operating", "Op."),
        ]
        for (long, short) in abbreviations {
            result = result.replacingOccurrences(of: long, with: short)
        }

        result = result.trimmingCharacters(in: .whitespaces)
        return result
    }

    enum MetricTrend {
        case up, down, flat

        var iconName: String {
            switch self {
            case .up: return "arrow.up"
            case .down: return "arrow.down"
            case .flat: return "minus"
            }
        }

        var color: Color {
            switch self {
            case .up: return AppColors.bullish
            case .down: return AppColors.bearish
            case .flat: return AppColors.textSecondary
            }
        }
    }
}

// MARK: - Overall Assessment

struct ReportOverallAssessment {
    let text: String
    let averageRating: Double
    let strongCount: Int
    let weakCount: Int
}

// MARK: - Revenue Forecast Data

/// A reported quarter's outcome against the analyst EPS estimate — the same three states
/// the Financials tab draws (`EarningsQuarterResult` .beat / .missed / .matched), plus
/// `.inLine` for an OLD report that cannot tell them apart (see `outcome`).
enum EarningsTrackRecordOutcome {
    case beat
    case miss
    case met
    /// Legacy only: a report written before `result` existed, whose quarter is not a beat
    /// and whose surprise rounded to 0.0. That stored pair covers an exact match (the
    /// common case at cent precision), a miss under 0.05% and a beat under 0.005%, so it
    /// is drawn neutral — neither the red miss it used to be nor a "met" it cannot prove.
    case inLine
}

struct EarningsTrackRecordPoint: Identifiable {
    let id = UUID()
    let period: String            // "Q1 '24"
    let surprisePercent: Double   // EPS surprise: signed beat (+) / miss (−), %
    let beat: Bool
    /// Wire `result`: "beat" | "miss" | "met", from the raw actual vs estimate. nil on a
    /// report generated before the field existed. `var` with a default so existing
    /// memberwise inits and previews still compile.
    var result: String? = nil

    /// Tri-state outcome. Reads `result`; an older report without it falls back to the
    /// two-state `beat` flag — except a non-beat whose stored surprise rounds to 0.0, which
    /// is `.inLine` (an exact match there used to render as a red "<0.1%" miss).
    var outcome: EarningsTrackRecordOutcome {
        switch result {
        case "beat": return .beat
        case "miss": return .miss
        case "met": return .met
        default:
            if beat { return .beat }
            let magnitude = abs(surprisePercent)
            if magnitude.isFinite && magnitude < 0.05 { return .inLine }
            return .miss
        }
    }

    /// EPS surprise for the cell. A met quarter reads "0%" (it used to read "+0.0%" in red
    /// under a down arrow). A real beat or miss that rounds to 0.0 reads "<0.1%" — the
    /// colour and arrow carry its direction — so "0%" stays reserved for an exact match,
    /// the Financials tab's rule. Whole percent at ≥ 100% so "+1100%" fits the cell.
    var surpriseText: String {
        let magnitude = abs(surprisePercent)
        if outcome == .inLine { return "0.0%" }
        if outcome == .met || !magnitude.isFinite {
            return outcome == .met ? "0%" : "—"
        }
        if magnitude < 0.05 {
            return "<0.1%"
        }
        let sign = outcome == .miss ? "-" : "+"
        if magnitude >= 99.95 {
            return sign + String(format: "%.0f%%", magnitude)
        }
        return sign + String(format: "%.1f%%", magnitude)
    }

    /// Text-role colour for the cell (arrow and percentage).
    var outcomeColor: Color {
        switch outcome {
        case .beat: return AppColors.gain
        case .miss: return AppColors.loss
        case .met: return AppColors.accentCyan
        case .inLine: return AppColors.textSecondary
        }
    }

    /// Spoken outcome for VoiceOver.
    var outcomeLabel: String {
        switch outcome {
        case .beat: return "beat the estimate"
        case .miss: return "missed the estimate"
        case .met: return "met the estimate"
        case .inLine: return "within 0.1% of the estimate"
        }
    }

    /// SF Symbol for the cell: up / down / equal, and a neutral dash for `.inLine`.
    var outcomeSymbol: String {
        switch outcome {
        case .beat: return "arrow.up"
        case .miss: return "arrow.down"
        case .met: return "equal"
        case .inLine: return "minus"
        }
    }
}

struct ReportRevenueForecast {
    let cagr: Double                    // revenue growth percentage
    let epsGrowth: Double               // EPS growth percentage
    /// nil when nothing measured it (no earnings-call transcript on file) — the
    /// Company Guidance block is hidden, never defaulted to a stance.
    let managementGuidance: ManagementGuidance?
    let projections: [RevenueProjection]
    let guidanceQuote: String?
    // Attribution metadata for `guidanceQuote` (PR 6 — verbatim from
    // earnings transcript). Both nil when no quote was extracted.
    let guidanceSpeaker: String?       // "CFO" | "CEO" | "IR"
    let guidancePeriod: String?        // "Q4 2025" | "FY 2026"
    // Stage-B narrative explaining WHY the forward trajectory looks the way
    // it does. nil on older cached reports / the fallback path — the view
    // hides the Insight card when nil or empty.
    let insight: String?
    // Earnings beat/miss track record — last ~6 reported quarters vs estimate.
    // `var` with defaults so sample/memberwise inits need no change.
    var earningsTrackRecord: [EarningsTrackRecordPoint] = []
    var beatSummary: String? = nil      // "Beat 6 of 8"
    // ONE gapless yearly series (historical actuals → all forward estimates)
    // for the Earnings Timeline sheet. Empty on older cached reports.
    var annualTimeline: [RevenueProjection] = []
    // Analysts behind the nearest forecast year — forecast attribution.
    var forecastAnalystCount: Int? = nil
    // Monthly close series (FROZEN at generation) for the Earnings Timeline
    // PRICE overlay — embedded in the report so the panel never fetches
    // /earnings live (which would show today's prices on an old report).
    var timelinePrices: [EarningsDailyPricePoint] = []

    var formattedCAGR: String {
        "+\(String(format: "%.0f", cagr))% CAGR"
    }

    var formattedEPSGrowth: String {
        "+\(String(format: "%.0f", epsGrowth))% CAGR"
    }

    /// Compose the iOS attribution caption shown beneath the quote bubble.
    /// Returns nil when neither speaker nor period is available — the
    /// view should hide the caption row entirely in that case.
    var formattedGuidanceAttribution: String? {
        switch (guidanceSpeaker, guidancePeriod) {
        case let (s?, p?): return "\(s), \(p)"
        case let (s?, nil): return s
        case let (nil, p?): return p
        case (nil, nil): return nil
        }
    }
}

struct RevenueProjection: Identifiable {
    let id = UUID()
    let period: String      // x-axis category e.g. "FY24", "FY25E"
    let revenue: Double     // revenue value (billions)
    let revenueLabel: String // display label e.g. "$120B"
    let revenueYoyPct: Double? // YoY %, nil for the first visible year when no anchor exists
    let eps: Double         // EPS value e.g. 4.50
    let epsLabel: String    // display label e.g. "$4.50"
    let epsYoyPct: Double?  // YoY %, nil for the first visible year when no anchor exists
    let revenueAnalystCount: Int? // analysts behind a forecast year; nil on actuals
    let epsAnalystCount: Int?     // analysts behind a forecast year; nil on actuals
    let isForecast: Bool
    /// Earnings Timeline rows: the fiscal period's END ("yyyy-MM-dd"). `period` is the
    /// FISCAL year (NVDA's "2025" runs Feb 2024 – Jan 2025), so the price overlay places
    /// each close by period window when every column has one. nil on `projections` rows
    /// and older reports. `var` with a default so existing memberwise inits compile.
    var periodEnd: String? = nil
    /// "adjusted" or "gaap" (a reported year) or "consensus" (analyst forecast); nil on
    /// older reports. "adjusted" (2026-11-14): the reported year is on the consensus's basis.
    var epsBasis: String? = nil
    /// The reported GAAP EPS label of an "adjusted" reported year ("$5.83"), sent only where
    /// the two figures differ (a GAAP-only reporter such as Apple has none); nil otherwise.
    /// Never displayed (owner, 2026-11-14: "we don't need to show GAAP anymore").
    var epsGaapLabel: String? = nil

    /// `epsGaapLabel` on an adjusted REPORTED year, when it is a real figure ("N/A" and "" are not).
    var adjustedYearGAAPLabel: String? {
        guard !isForecast, epsBasis == "adjusted",
              let label = epsGaapLabel, !label.isEmpty, label != "N/A" else { return nil }
        return label
    }

    /// True when the timeline's EPS line is ADJUSTED in a way the reader must be told: some
    /// reported year's adjusted figure differs from its GAAP one. The legend and the popup's
    /// "Adj. EPS" title key on this one rule, so they never disagree.
    static func showsAdjustedEPS(_ timeline: [RevenueProjection]) -> Bool {
        timeline.contains { $0.adjustedYearGAAPLabel != nil }
    }

    /// Compact YoY string for the bar/dot annotations. Returns nil when
    /// we have no anchor — the view should hide the row entirely.
    var revenueYoYText: String? {
        guard let pct = revenueYoyPct else { return nil }
        return Self.yoyChipText(pct)
    }

    var epsYoYText: String? {
        guard let pct = epsYoyPct else { return nil }
        return Self.yoyChipText(pct)
    }

    /// Color for the YoY chip: green for growth, red for decline, gray
    /// when missing (caller should also gate on the *Text property) or when it rounds to 0.
    var revenueYoYColor: Color { Self.yoyChipColor(revenueYoyPct) }

    var epsYoYColor: Color { Self.yoyChipColor(epsYoyPct) }

    /// A whole percent whose sign and colour come from the ROUNDED value, half-to-even like
    /// "%.0f": a -0.47% change read as a red "-0%" (INTC FY2025, 2026-11-14). It is "0%", gray.
    static func yoyChipText(_ pct: Double) -> String {
        let rounded: Double = pct.rounded(.toNearestOrEven)
        if rounded == 0 { return "0%" }
        return String(format: "%@%.0f%%", rounded > 0 ? "+" : "", rounded)
    }

    static func yoyChipColor(_ pct: Double?) -> Color {
        guard let pct = pct else { return AppColors.textMuted }
        let rounded: Double = pct.rounded(.toNearestOrEven)
        if rounded == 0 { return AppColors.textMuted }
        return rounded > 0 ? AppColors.bullish : AppColors.bearish
    }
}

/// Fiscal-year wording for the Earnings Timeline. Its columns are FISCAL years, so Planet
/// Labs' "2027" (Feb 2026 – Jan 2027) read as a calendar year still a quarter away while it
/// was the year in progress. A company whose year does not end in December gets "FY2027"
/// and its months; a December filer keeps the bare year. Everything derives from the
/// `periodEnd` the columns already carry, so no wire change and frozen reports work too.
enum FiscalYearLabel {
    private static let shortMonths = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                                      "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    private static let longMonths = ["January", "February", "March", "April", "May", "June",
                                     "July", "August", "September", "October", "November", "December"]

    /// The (year, month) a fiscal year is NAMED for ending in. A 52/53-week year that closes
    /// in a month's first week counts as the month before, as the companies describe it:
    /// Home Depot's 2026-02-01 is a January year end, a December filer's 2022-01-01 is
    /// December. nil when the "yyyy-MM-dd" prefix is missing or malformed.
    static func nominalEnd(of periodEnd: String?) -> (year: Int, month: Int)? {
        guard let s = periodEnd, s.count >= 10 else { return nil }
        let chars = Array(s.prefix(10))
        guard chars[4] == "-", chars[7] == "-",
              let year = Int(String(chars[0..<4])),
              let month = Int(String(chars[5..<7])),
              let day = Int(String(chars[8..<10])),
              (1...12).contains(month), (1...31).contains(day) else { return nil }
        if day > 7 { return (year, month) }
        return month == 1 ? (year - 1, 12) : (year, month - 1)
    }

    /// True when every column has a parseable period end and the LATEST one (a company that
    /// moved its year end is described by its current one) is not a December year end.
    /// Older reports without period ends → false: bare years, exactly as before.
    static func isOffCalendar(_ periodEnds: [String?]) -> Bool {
        guard !periodEnds.isEmpty else { return false }
        let ends = periodEnds.map { nominalEnd(of: $0) }
        guard ends.allSatisfy({ $0 != nil }), let latest = ends.last ?? nil else { return false }
        return latest.month != 12
    }

    /// "Feb 2026 – Jan 2027". The year opens the month after the previous column's end when
    /// that is 1–12 months earlier (so a year-end change's short transition year reads as
    /// its real months), else 12 months back (the first column, or a gap year).
    static func range(periodEnd: String?, previousPeriodEnd: String?) -> String? {
        guard let end = nominalEnd(of: periodEnd) else { return nil }
        let endIndex = end.year * 12 + (end.month - 1)
        var startIndex = endIndex - 11
        if let prev = nominalEnd(of: previousPeriodEnd) {
            let prevIndex = prev.year * 12 + (prev.month - 1)
            if (1...12).contains(endIndex - prevIndex) { startIndex = prevIndex + 1 }
        }
        let endText = "\(shortMonths[end.month - 1]) \(end.year)"
        if startIndex == endIndex { return endText }
        return "\(shortMonths[startIndex % 12]) \(startIndex / 12) – \(endText)"
    }

    /// "January" for a nominal end month; nil when unparseable.
    static func endMonthName(of periodEnd: String?) -> String? {
        nominalEnd(of: periodEnd).map { longMonths[$0.month - 1] }
    }
}

extension Array where Element == RevenueProjection {
    /// The caption under the Earnings Timeline for an off-calendar filer, anchored on the
    /// year in progress (the first forecast column, else the latest column):
    /// "Fiscal years end in January: FY2027 runs Feb 2026 – Jan 2027." nil for December
    /// filers and older reports without period ends.
    var fiscalYearNote: String? {
        guard FiscalYearLabel.isOffCalendar(map(\.periodEnd)),
              let i = firstIndex(where: { $0.isForecast }) ?? indices.last,
              Int(self[i].period) != nil,
              let month = FiscalYearLabel.endMonthName(of: last?.periodEnd),
              let range = FiscalYearLabel.range(
                periodEnd: self[i].periodEnd,
                previousPeriodEnd: i > 0 ? self[i - 1].periodEnd : nil
              ) else { return nil }
        return "Fiscal years end in \(month): FY\(self[i].period) runs \(range)."
    }
}

enum ManagementGuidance: String {
    case raised = "RAISED"
    case maintained = "MAINTAINED"
    case lowered = "LOWERED"

    var color: Color {
        switch self {
        case .raised: return AppColors.bullish
        case .maintained: return AppColors.neutral
        case .lowered: return AppColors.bearish
        }
    }
}

// MARK: - Insider Activity

enum InsiderSentiment: String {
    case positive = "Positive"
    case negative = "Negative"
    case neutral = "Neutral"

    var color: Color {
        switch self {
        case .positive: return AppColors.bullish
        case .negative: return AppColors.bearish
        case .neutral: return AppColors.neutral
        }
    }
}

struct InsiderTransaction: Identifiable {
    let id = UUID()
    let type: String        // "Buys" or "Sells"
    let count: Int
    let shares: String
    let value: String
}

struct ReportCapitalAllocation {
    let buybackStatus: String     // Diluting / … / Very High
    let dividendStatus: String    // Low / Fair / High / Very High
    let dividendYield: Double
    let buybackYield: Double
    let totalYield: Double
    let shareCountChange: Double  // % (negative = shrinking via buybacks)
    // Per-quarter series (same data as the Financials-tab chart). Empty when
    // Signal of Confidence is unavailable → the card renders numbers-only.
    let dataPoints: [SignalOfConfidenceDataPoint]
    /// False when fewer than two quarters report a share count: `shareCountChange` is then
    /// a 0.0 placeholder (the wire Double is non-Optional), not a measured "flat", and the
    /// Share Count cell reads "—" (the Financials tab says "not reported" for the same
    /// ticker). Defaulted so memberwise inits and previews keep compiling.
    var shareCountChangeKnown: Bool = true
    /// False when the yields could not be put in one currency (a foreign filer with no safe
    /// rate, 2026-12-20): they are then 0.0 placeholders (the wire Doubles are
    /// non-Optional), not "pays nothing". The cells read "—" and no verdict is drawn.
    /// Defaulted so memberwise inits keep compiling.
    var yieldsKnown: Bool = true
    /// 2026-12-21 (SOC-IOS-1): the ISO code the per-quarter AMOUNTS are in (the Signal of
    /// Confidence response's `reporting_currency`), never converted: TSM's TWD 130,000M read
    /// "$130B". The mapping falls back to the revenue engine's code when the block has none
    /// (2026-12-22); nil (neither code) keeps "$".
    /// Defaulted so memberwise inits keep compiling.
    var reportingCurrency: String? = nil
    /// 2026-12-22: the amounts are in two currencies (wire `currency_mixed`; `reportingCurrency`
    /// is then nil and the engine fallback skipped): the strip's buyback cell, the mini chart's
    /// toggle, axis and popup print no symbol, under `SignalOfConfidenceFormat.mixedCurrencyNote`.
    /// Defaulted so memberwise inits keep compiling.
    var currencyMixed: Bool = false
    /// 2026-12-21: the first and last quarters that REPORT a share count — the window
    /// `shareCountChange` spans ("Q4 '24" → "Q1 '26"; an estimated newest count never ends it).
    /// nil when the change is unknown and on every report built before 2026-12-21.
    var shareCountChangeFrom: String? = nil
    var shareCountChangeTo: String? = nil

    /// The SoC summary's own rule, applied to the points the report carries: a change is
    /// measured only between two quarters that REPORT a share count. nil points (a report
    /// written before the series existed) keep their figure.
    static func isShareCountChangeMeasured(points: [SignalOfConfidenceDataPoint]?) -> Bool {
        guard let points else { return true }
        let reported = points.filter { ($0.sharesOutstanding ?? 0) > 0 }.count
        return reported >= 2
    }

    /// Sentiment of the buyback status → drives the chip color (green/red).
    var buybackSentiment: String {
        // The status is graded from the buyback yield: unknown yield, no verdict.
        guard yieldsKnown else { return "neutral" }
        let s = buybackStatus.lowercased()
        if s.contains("dilut") { return "negative" }
        if s == "high" || s == "very high" || s == "moderate" { return "positive" }
        return "neutral"
    }

    var dividendYieldText: String { String(format: "%.2f%%", dividendYield) }
    /// The strip's Dividend Yield cell: "—" when the yield is unknown, "None" only for a
    /// measured zero.
    var dividendYieldCellText: String {
        guard yieldsKnown, dividendYield.isFinite else { return "—" }
        return dividendYield > 0 ? dividendYieldText : "None"
    }
    var shareCountChangeText: String { SignalOfConfidenceFormat.shareCountChange(shareCountChange) }

    /// ≥2 quarters available → the mini-chart can render.
    var hasTrend: Bool { dataPoints.count >= 2 }

    /// Names the quarter: a bare "Buybacks $0" read as "no buybacks" above a chart of two years
    /// of them, and beside a trailing yield (ENPH, 2026-12-20).
    var newestBuybackLabel: String {
        guard let period = dataPoints.last?.period.trimmingCharacters(in: .whitespaces),
              !period.isEmpty else { return "Buybacks" }
        return "Buybacks \(period)"
    }

    /// Newest quarter's gross buyback spend (data points are oldest→newest, so
    /// `.last` is the most recent). Green when the company bought back stock;
    /// "$0" white when it didn't — a plain spend figure, distinct from the
    /// net-dilution verdict (which lives on Share Count).
    var newestBuybackText: String {
        // No quarter at all: nothing was measured, so "—", never a measured "$0" (the PDF's
        // Buybacks cell prints the same dash, 2026-12-21).
        guard !dataPoints.isEmpty else { return "—" }
        // No cash-flow filing on record for the newest quarter: its 0.0 is a placeholder,
        // not "bought back nothing". Defensive — the server trims an unmeasured newest
        // quarter today, so this fires only if that ever changes.
        if dataPoints.last?.cashFlowReported == false { return "—" }
        // 2026-12-21 (SOC-IOS-1): a non-USD filer's amount carries its own currency ("TWD 4.2B",
        // "TWD 0"), never "$". US dollars and an unknown code take the lines below, unchanged.
        // 2026-12-22: amounts in two currencies carry no symbol ("4.2B", "0").
        if currencyMixed || ReportRevenueEngineData.moneyPrefix(reportingCurrency) != "$" {
            let raw: Double = dataPoints.last?.buybackAmount ?? 0
            let shown: Double = raw.isFinite && raw > 0 ? raw : 0
            return SignalOfConfidenceFormat.money(millions: shown, currency: reportingCurrency,
                                                  mixed: currencyMixed)
        }
        guard let amt = dataPoints.last?.buybackAmount, amt.isFinite, amt > 0 else { return "$0" }
        // amt is $ millions. One rule with both SoC charts (SignalOfConfidenceFormat), so
        // the report header and the Financials tab print the same figure for a quarter —
        // including under $1M, which the formatter now handles itself: a $30K buyback reads
        // "<$0.1M" everywhere, never this header's old "$0.0M" (review 2026-10-07).
        return SignalOfConfidenceFormat.money(millions: amt)
    }
    var newestBuybackColor: Color {
        // An unreported newest quarter reads a neutral "—", never the buyback green.
        if dataPoints.last?.cashFlowReported == false { return AppColors.textPrimary }
        return (dataPoints.last?.buybackAmount ?? 0) > 0
            ? AppColors.confidenceBuybacks   // green, matches the buyback bars
            : AppColors.textPrimary          // white "$0", like the dividend yield
    }

    /// Net share-count read: the % first, with a verdict in parens ONLY when the
    /// change is meaningful — beyond ±2%, the same threshold the backend uses to
    /// flag dilution. e.g. "+3.7% (Diluting)", "-4.1% (Reducing)", or just
    /// "+1.2%" inside the ±2% noise band. NET read: a company can spend on
    /// buybacks yet still read "Diluting" if stock-comp issuance outpaced them.
    // 2026-12-21 (SOC-IOS-5): graded on the PRINTED figure, as the server now grades its
    // verdicts: a +2.04% change prints "+2.0%" and must not read "(Diluting)" past a ±2% bar.
    private var _shareCountDiluting: Bool {
        shareCountChangeKnown && SignalOfConfidenceFormat.roundedShareCountChange(shareCountChange) > 2.0
    }
    private var _shareCountReducing: Bool {
        shareCountChangeKnown && SignalOfConfidenceFormat.roundedShareCountChange(shareCountChange) < -2.0
    }
    var shareCountVerdictText: String {
        // Unmeasured: "—", never the placeholder's "+0.0%".
        guard shareCountChangeKnown else { return "—" }
        if _shareCountDiluting { return "\(shareCountChangeText) (Diluting)" }
        if _shareCountReducing { return "\(shareCountChangeText) (Reducing)" }
        return shareCountChangeText
    }
    var shareCountVerdictColor: Color {
        if _shareCountDiluting { return AppColors.bearish }
        if _shareCountReducing { return AppColors.bullish }
        return AppColors.textSecondary
    }
}

struct ReportInsiderData {
    let sentiment: InsiderSentiment
    let timeframe: String           // "Last 12 Months"
    let transactions: [InsiderTransaction]
    let ownershipNote: String?      // "The stock is heavily sold off by insiders."
    var capitalAllocation: ReportCapitalAllocation? = nil
    // Insider trend chart + recent trades (reused from the Holders tab, same
    // numbers). nil / empty → those blocks hide. Compact, not the full tab.
    var insiderFlow: SmartMoneyData? = nil
    var recentTransactions: [InsiderActivity] = []
    /// The insider fetch failed for this report: say so, never "no insider trades".
    /// No default on purpose: every construction must decide it (a defaulted flag let the
    /// DTO mapping drop it without a compile error).
    let isUnavailable: Bool
}

// MARK: - Key Management

struct KeyManager: Identifiable {
    let id = UUID()
    let name: String
    let title: String
    let ownership: String       // e.g. "40.3%", "$2,025", etc.
    let ownershipValue: String  // dollar amount or additional info
    let percentOwnership: Double?  // 13G beneficial %, nil for non-5%-filers
    // Direct ownership % (shares / shares outstanding). Shown for OFFICERS in
    // the right column ("0.43% / 1.0M"); top holders use the 13G chip instead.
    var percentOwned: Double? = nil

    var percentOwnershipLabel: String? {
        // Whole percents only (2026-12-20): 0.4 printed "0% owner" and hid the direct
        // "0.40% / 1.0M" beside it, and nobody owns more than 100%. Outside 1-100 there is no
        // chip and `ownershipPrimaryText` shows the direct figure. NaN fails both bounds.
        guard let pct = percentOwnership, pct >= 1, pct <= 100 else { return nil }
        return String(format: "%.0f%% owner", pct)
    }

    /// Significant-figure % string for the direct-ownership figure (officers
    /// can be tiny, e.g. "0.0032%"); below 0.001% it collapses to "<0.001%".
    var formattedPercentOwned: String? {
        guard let pct = percentOwned, pct > 0 else { return nil }
        if pct < 0.001 { return "<0.001%" }
        let fmt: String
        switch pct {
        case 10...:       fmt = "%.1f%%"
        case 1..<10:      fmt = "%.2f%%"
        case 0.1..<1:     fmt = "%.2f%%"
        case 0.01..<0.1:  fmt = "%.3f%%"
        default:          fmt = "%.4f%%"   // 0.001 ..< 0.01
        }
        return String(format: fmt, pct)
    }

    /// Right-column primary text. Officers (no 13G chip) show "pct% / shares";
    /// top holders show just the share count (the chip carries their %).
    var ownershipPrimaryText: String {
        if let pctText = formattedPercentOwned, percentOwnershipLabel == nil {
            return "\(pctText) / \(ownership)"
        }
        return ownership
    }
}

struct ReportKeyManagement {
    let topHolders: [KeyManager]    // 10%+ owners (paired with 13G filings)
    let officers: [KeyManager]      // sorted CEO → CFO → COO → … → directors
    let ownershipInsight: String    // "Oracle's high ownership ensures long-term thinking..."
}

// MARK: - Wall Street Consensus

enum ConsensusRating: String {
    case strongBuy = "STRONG BUY"
    case buy = "BUY"
    case hold = "HOLD"
    case sell = "SELL"
    case strongSell = "STRONG SELL"

    var color: Color {
        switch self {
        case .strongBuy, .buy: return AppColors.bullish
        case .hold: return AppColors.neutral
        case .sell, .strongSell: return AppColors.bearish
        }
    }

    var backgroundColor: Color {
        color.opacity(0.15)
    }
}

// MARK: - Valuation Status (Wall Street Consensus)

enum ValuationStatus: String {
    case overpriced = "Overpriced"
    case fairValue = "Fair Value"
    case underpriced = "Underpriced"
    case deepUndervalued = "Deep Undervalued"

    var color: Color {
        switch self {
        case .overpriced: return AppColors.bearish
        case .fairValue: return AppColors.neutral
        case .underpriced: return AppColors.bullish
        case .deepUndervalued: return AppColors.bullish
        }
    }

    var backgroundColor: Color {
        color.opacity(0.15)
    }
}

/// The report's "Valuation & Institutions" section (wire key `wall_street_consensus`).
/// The analyst fields (rating, targets, momentum, rating counts) are still DECODED so old
/// reports keep parsing, but nothing draws them any more — analyst ratings and price
/// targets are outside the FMP licence. Only `insightWasWrittenForAnalystCard` reads them.
struct ReportWallStreetConsensus {
    let rating: ConsensusRating
    let currentPrice: Double
    // Analyst price targets — nil on every report written since the licence change.
    let targetPrice: Double?
    let lowTarget: Double?
    let highTarget: Double?
    let valuationStatus: ValuationStatus
    let discountPercent: Double         // decoded, never displayed (a verdict-shaped number)
    // AI "Insight": institutional (13F) positioning read against the estimate.
    let wallStreetInsight: String?
    // NAMING: `hedgeFund*` = FMP 13F institutional-ownership data, rendered in the
    // report's "Institutions" section (SmartMoneyTab.hedgeFunds = "Institutions").
    let hedgeFundPriceData: [StockPriceDataPoint]   // Price data for hedge fund chart
    let hedgeFundFlowData: [SmartMoneyFlowDataPoint] // Buy/sell volume data (legacy monthly fallback)
    // Quarterly institutional flow mirrored from the Holders tab. When
    // present, the Hedge Funds chart renders this (quarterly bars +
    // net-flow badge) instead of the monthly fallback above.
    let hedgeFundSmartMoney: SmartMoneyData?
    let momentumUpgrades: Int
    let momentumDowngrades: Int
    let momentumMaintains: Int  // analyst "maintain"/reiterate count (trailing 12mo)
    // Analyst rating distribution (one grade per firm) — decoded, never displayed.
    let analystStrongBuy: Int
    let analystBuy: Int
    let analystHold: Int
    let analystSell: Int
    let analystStrongSell: Int
    /// The Caydex Fair Value Estimate published with this report (nil on older reports).
    var caydexFairValue: CaydexFairValue? = nil

    /// True for a report written while analyst ratings were licensed. Its insight was
    /// written for the analyst card this section no longer draws ("Buy-rated with a $190
    /// target…"), so the view hides it. Mirrors the backend's
    /// `wall_street_has_analyst_coverage` — the predicate that chose that insight's prompt.
    var insightWasWrittenForAnalystCard: Bool {
        if let targetPrice, targetPrice > 0 { return true }
        let ratings = analystStrongBuy + analystBuy + analystHold + analystSell + analystStrongSell
        let actions = momentumUpgrades + momentumMaintains + momentumDowngrades
        return ratings > 0 || actions > 0
    }
}

// MARK: - Critical Factor

struct CriticalFactor: Identifiable {
    let id = UUID()
    let title: String
    let description: String          // short SIGNAL — what's notable + why
    let severity: CriticalSeverity   // priority to watch
    let watch: String?               // forward-looking action; nil → hide line

    enum CriticalSeverity {
        case high, medium, low

        // Calm, non-red "watch" palette — priority is conveyed by a subtle
        // color (high amber → medium gold → low blue) so the list reads as
        // "things to monitor" rather than "something is wrong".
        var color: Color {
            switch self {
            case .high: return AppColors.alertOrange
            case .medium: return AppColors.neutral
            case .low: return AppColors.primaryBlue
            }
        }

        // One calm "watch" symbol for every priority — no alarm triangles.
        var iconName: String { "eye.fill" }
    }
}

// MARK: - Price Action

struct PriceEvent {
    let tag: String           // "Earnings Miss", "FDA Approval", "Guidance Cut"
    let date: String          // "Feb 2"
    let index: Int            // position in prices array where event occurred
}

struct PriceActionData {
    let prices: [Double]      // daily closing prices (oldest → newest)
    let currentPrice: Double
    let event: PriceEvent?    // optional catalyst
    let narrative: String     // short explanation text
    let changePct: Double     // signed % over the chosen window (or since event)
    let direction: String     // "up" | "down" | "flat" — drives badge + AI grounding
    let windowLabel: String   // "Last {N} Days" (N dynamic) or "Since {event date}"
    let tag: String           // "Typical" / "Notable" / "Unusual" / "Extreme" / event tag

    // Volatility context — drives the sub-label "Normal range: ±X% (Y% daily σ)".
    // All optional so older cached reports decode and so we can render the
    // section honestly even when the baseline (<30 trading days) is too short
    // to compute a meaningful σ.
    let tier: String?            // "Typical" | "Notable" | "Unusual" | "Extreme"
    let zScore: Double?          // |move| / (σ_daily × √N)
    let sigmaDailyPct: Double?   // daily return σ, in percent (e.g. 1.52)
    let expectedBandPct: Double? // ±2σ band for the chosen window, in percent
}

// MARK: - Price Movement (Legacy)

enum PriceTimeframe: String, CaseIterable, Identifiable {
    case oneDay = "1D"
    case oneWeek = "1W"
    case oneMonth = "1M"

    var id: String { rawValue }
}

struct PricePoint: Identifiable {
    let id = UUID()
    let index: Int          // x-axis position
    let price: Double
    let volume: Double?
}

struct PriceMovementStats {
    let currentPrice: Double
    let priceChange: Double
    let percentChange: Double
    let periodHigh: Double
    let periodLow: Double
    let avgVolume: String

    var formattedPrice: String { String(format: "$%.2f", currentPrice) }
    var formattedChange: String {
        let sign = priceChange >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.2f", priceChange))"
    }
    var formattedPercent: String {
        let sign = percentChange >= 0 ? "+" : ""
        return "\(sign)\(String(format: "%.2f", percentChange))%"
    }
    var isPositive: Bool { priceChange >= 0 }
    var trendColor: Color { isPositive ? AppColors.bullish : AppColors.bearish }
}

struct ReportPriceMovementData {
    let stats: [PriceTimeframe: PriceMovementStats]
    let points: [PriceTimeframe: [PricePoint]]
}

// MARK: - Moat & Competition

// MARK: - Market Dynamics

enum MarketConcentration: String {
    case monopoly = "Monopoly"
    case duopoly = "Duopoly"
    case oligopoly = "Oligopoly"
    case fragmented = "Fragmented"
    /// Not measured — the backend's "unknown" (2026-10-22): too few listed constituents with
    /// revenue, or too little of the industry covered. Renders as "—", never a guessed label.
    case unknown = "—"
}

enum LifecyclePhase: String {
    case emerging = "Emerging"
    case secularGrowth = "Secular Growth"
    case mature = "Mature"
    case declining = "Declining"
}

/// The Moat card's market row (owner decisions 2026-10-22). Builds up to 1.1 re-anchored the
/// source year to the device year by compounding a backward Census rate (and read the year from
/// `Calendar.current`, so a Buddhist-calendar phone showed "(2569)"); this type reads no
/// calendar and never compounds. A measured row shows the SERVER's projection — the current
/// year and +5, from public BLS / CMS / GDP paths — when the report carries one, else the
/// measured value at its own year. The card shows no source line (owner: "no need to add
/// source lines at all"); the PDF export carries them.
struct MarketDynamics {
    let industry: String                    // "Aerospace & Defense"
    let concentration: MarketConcentration  // revenue shares of listed constituents
    // The industry's realized average yearly growth (cagrStartYear → cagrEndYear). Nil when
    // no source produced one; renders "—".
    let cagr5Yr: Double?
    let currentTAM: Double                  // billions, at its own year; 0 when unknown
    let futureTAM: Double                   // a company quote's target only; never shown for a measured row
    let currentYear: String                 // "2024"
    let futureYear: String                  // legacy (builds <= 1.1)
    let lifecyclePhase: LifecyclePhase
    // Verbatim quote from the earnings transcript the AI used for a company's TAM pair.
    let tamSourceQuote: String?
    // Source of the TAM: "Earnings call quote", or the Census / BEA source label — shown
    // as the row's caption.
    let tamSourceLabel: String?
    // Grain of the source data: "industry" | "sector" | "all_industry" (not rendered).
    let sourceGrain: String?
    // Scope of the TAM figure: "us" for a measured Census/FRED figure. Nil when TAM wasn't
    // populated or the figure is a company's quote.
    let tamScope: String?
    // Measured-only fields (backend 2026-10-22). `var` with defaults so the memberwise init
    // stays source-compatible; nil on a report stored before them.
    var tamBasis: String? = nil             // "measured" | "company_quote"
    var tamYear: Int? = nil                 // year currentTAM was measured / stated
    var tamTargetYear: Int? = nil           // a company quote's stated target year
    var cagrStartYear: Int? = nil
    var cagrEndYear: Int? = nil
    var growthSourceLabel: String? = nil    // source of cagr5Yr when it differs from the TAM's
    var concentrationBasis: String? = nil   // "revenue_share" | "market_cap"
    // Header, scope line and projection (backend 2026-10-22). The projection is computed on
    // the server; this type only formats it. Nil on a report stored before them.
    var marketSizeLabel: String? = nil      // "US industry revenue" / "US industry value added" / "Global chip market"
    var scopeNote: String? = nil            // the row's one-line scope
    var projectionYear: Int? = nil          // the current year at report build
    var projectionTAM: Double? = nil        // billions, current dollars
    var projectionTargetYear: Int? = nil    // projectionYear + 5
    var projectionTargetTAM: Double? = nil  // billions, current dollars
    // The server's year labels, marked as projected ("2026e"; owner 2026-10-22) — drawn as-is so
    // the mark can change without an app release. Nil → the plain year.
    var projectionYearLabel: String? = nil
    var projectionTargetYearLabel: String? = nil
    // A GLOBAL row (backend 2026-10-24, owner "Replace with global"): `projectionBasis` is
    // "global_estimate" for the worldwide market (chips, chip equipment, advertising, internet
    // content), whose header, scope line and pair are the world's and whose growth column shows
    // `projectionRatePct` ("Global rate") instead of the US history. Nil on older reports.
    var projectionBasis: String? = nil
    var projectionRatePct: Double? = nil
    // The row's credit. Never drawn on the card (owner: no source line) — read only so a global
    // row missing its credit falls back here exactly as it does in the PDF.
    var projectionSourceLabel: String? = nil

    /// "Global" / "US" scope label, or nil when scope is unknown.
    var scopeLabel: String? {
        switch tamScope?.lowercased() {
        case "global": return "Global"
        case "us": return "US"
        default: return nil
        }
    }

    /// Market-size column header: the server's "US industry revenue" for a measured row that
    /// carries it, else scope-prefixed when known ("US - Market Size (TAM)"). Plain
    /// "Market Size (TAM)" when no TAM is shown — persisted reports from before 2026-10-01
    /// carry `tam_scope = "us"` with a zero TAM, which would otherwise put a "US" header over
    /// "—" — and for a company quote (its own figure, usually worldwide).
    var tamHeaderLabel: String {
        guard tamIsAvailable else { return "Market Size (TAM)" }
        if basis == .measured, !isBrokenGlobalRow, let label = Self.trimmed(marketSizeLabel) { return label }
        guard let s = scopeLabel else { return "Market Size (TAM)" }
        return "\(s) - Market Size (TAM)"
    }

    private static func trimmed(_ text: String?) -> String? {
        guard let text = text?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty else {
            return nil
        }
        return text
    }

    /// True when no TAM source has populated either bound — view hides
    /// the entire "Market Size (TAM)" column in that case.
    var tamIsAvailable: Bool {
        currentTAM > 0 || futureTAM > 0
    }

    // MARK: - Basis

    private enum Basis { case measured, companyQuote, unknown }

    /// The stored `tamBasis`; for a report stored before it, the earnings-call label is a
    /// company quote, a "global" scope is a retired grounded figure whose basis cannot be
    /// stated (no caption, no year), anything else a Census/FRED measurement.
    private var basis: Basis {
        switch tamBasis {
        case "measured"?: return .measured
        case "company_quote"?: return .companyQuote
        case .some: return .unknown
        case nil:
            if tamSourceLabel == "Earnings call quote" { return .companyQuote }
            if tamScope?.lowercased() == "global" { return .unknown }
            return .measured
        }
    }

    var isCompanyQuote: Bool { basis == .companyQuote }

    // MARK: - Global row

    private var isGlobalBasis: Bool { tamBasis == "measured" && projectionBasis == "global_estimate" }

    /// The global row's rate, when the row is one and the rate is a real number within the
    /// bound the PDF draws (backend `GLOBAL_RATE_MAX_ABS`).
    private var globalRate: Double? {
        guard isGlobalBasis, let rate = projectionRatePct, rate.isFinite, abs(rate) <= 1000 else { return nil }
        return rate
    }

    /// A COMPLETE global row — its pair, its rate, its header and its credit: the same test as
    /// the backend's `is_complete_global_row` (PDF and chat). All-or-nothing: the card never puts
    /// the world's figures under a US header, nor the world's header over the US value.
    var showsGlobalRow: Bool {
        globalRate != nil && projectionPair != nil
            && Self.trimmed(marketSizeLabel) != nil && Self.trimmed(projectionSourceLabel) != nil
    }

    /// A row the server marked global that cannot be drawn whole (a damaged report): the card
    /// falls back to the measured US value under the legacy header, with no scope line.
    private var isBrokenGlobalRow: Bool { isGlobalBasis && !showsGlobalRow }

    private static func validYear(_ year: Int?) -> Int? {
        guard let year, (1990...2100).contains(year) else { return nil }
        return year
    }

    /// `year` only when the quote states it as a whole number ("2030", not "20301").
    private static func stated(_ year: Int?, in quote: String?) -> Int? {
        guard let year, let quote else { return nil }
        let pattern = "(?<![0-9])\(year)(?![0-9])"
        return quote.range(of: pattern, options: .regularExpression) == nil ? nil : year
    }

    // MARK: - Years

    private var measuredYear: Int? {
        switch basis {
        case .measured:
            return Self.validYear(tamYear) ?? Self.validYear(Int(currentYear))
        case .companyQuote:
            if tamBasis != nil { return Self.validYear(tamYear) }
            return Self.stated(Self.validYear(Int(currentYear)), in: tamSourceQuote)
        case .unknown:
            return nil
        }
    }

    /// A company quote's stated target year, later than its own year. Never for a measured
    /// row: its legacy future value is a projection the card no longer shows.
    private var targetYear: Int? {
        guard basis == .companyQuote, futureTAM > 0 else { return nil }
        let year: Int?
        if tamBasis != nil {
            year = Self.validYear(tamTargetYear)
        } else {
            year = Self.stated(Self.validYear(Int(futureYear)), in: tamSourceQuote)
        }
        guard let year else { return nil }
        if let measured = measuredYear, year <= measured { return nil }
        return year
    }

    /// "(2024)" under the market size; nil when the year is unknown.
    var measuredYearLabel: String? {
        guard let year = measuredYear else { return nil }
        return "(\(year))"
    }

    /// "(2035)" under a company quote's target; nil for every measured row.
    var targetYearLabel: String? {
        guard let year = targetYear else { return nil }
        return "(\(year))"
    }

    /// The rate the growth column shows: a global row's projected rate (owner 2026-10-24,
    /// "Global rate"), else the industry's measured history.
    var shownGrowthRate: Double? {
        showsGlobalRow ? globalRate : cagr5Yr
    }

    /// "(2026–31e)" under a global row's rate: its pair's own years, with the server's mark.
    private var globalWindowLabel: String? {
        guard showsGlobalRow,
              let start = Self.validYear(projectionYear),
              let target = Self.validYear(projectionTargetYear) else { return nil }
        let mark = String(Self.yearLabel(projectionTargetYearLabel, target).dropFirst(String(target).count))
        let end = start / 100 == target / 100 ? String(format: "%02d", target % 100) : String(target)
        return "(\(start)–\(end)\(mark))"
    }

    /// "(2017–24)" under the growth figure — only with a rate and a valid start < end. A global
    /// row's window is its projection's ("(2026–31e)").
    var growthWindowLabel: String? {
        if showsGlobalRow { return globalWindowLabel }
        guard cagr5Yr != nil,
              let start = Self.validYear(cagrStartYear),
              let end = Self.validYear(cagrEndYear),
              start < end else { return nil }
        if start / 100 == end / 100 {
            return "(\(start)–\(String(format: "%02d", end % 100)))"
        }
        return "(\(start)–\(end))"
    }

    // MARK: - Formatting

    /// "+0.9%" / "0.0%" / "-3.0%". Rounded to 1 dp BEFORE the sign is chosen, so -0.04
    /// never prints "+-0.0%".
    var formattedGrowth: String {
        guard let cagr = shownGrowthRate, cagr.isFinite else { return "—" }
        let rounded = (cagr * 10).rounded() / 10
        if rounded == 0 { return "0.0%" }
        return String(format: "%+.1f%%", rounded)
    }

    var growthAccessibilityLabel: String {
        guard let cagr = shownGrowthRate, cagr.isFinite else { return "Average yearly growth: not available" }
        let rounded = (cagr * 10).rounded() / 10
        let window: String
        if showsGlobalRow, let start = Self.validYear(projectionYear), let end = Self.validYear(projectionTargetYear) {
            window = ", projected, \(start) to \(end)"
        } else if !showsGlobalRow, let start = Self.validYear(cagrStartYear), let end = Self.validYear(cagrEndYear), start < end {
            window = ", \(start) to \(end)"
        } else {
            window = ""
        }
        let sign = rounded > 0 ? "plus " : (rounded < 0 ? "minus " : "")
        return "Average yearly growth\(window): \(sign)\(String(format: "%.1f", abs(rounded))) percent"
    }

    /// A TAM in billions as "$343B" / "$1.2T" / "$4.5B" / "<$0.1B"; "—" when not positive.
    /// The unit is chosen AFTER rounding, so 999.6 is "$1.0T", never "$1000B".
    static func formatTAM(_ billions: Double) -> String {
        guard billions.isFinite, billions > 0 else { return "—" }
        if billions >= 999.5 { return String(format: "$%.1fT", billions / 1000) }
        if billions >= 9.95 { return String(format: "$%.0fB", billions) }
        if billions >= 0.05 { return String(format: "$%.1fB", billions) }
        return "<$0.1B"
    }

    var formattedCurrentTAM: String { Self.formatTAM(currentTAM) }

    /// A company quote's stated target value; nil whenever `targetYearLabel` is nil.
    var formattedTargetTAM: String? {
        guard targetYear != nil else { return nil }
        return Self.formatTAM(futureTAM)
    }

    /// "$A → $B" over "(YYYY) (YYYY)": the two values the market-size column draws as a pair.
    struct MarketSizePair: Equatable {
        let fromValue: String
        let fromYear: String
        let toValue: String
        let toYear: String
        var isProjection: Bool = false
    }

    /// The pair the column draws, or nil for a single value. ONLY a company quote's stated
    /// target or the server's projection — a measured row's legacy `futureTAM` is a backward
    /// rate compounded forward and is never drawn.
    var marketSizePair: MarketSizePair? {
        switch basis {
        case .companyQuote:
            guard let target = formattedTargetTAM, let targetLabel = targetYearLabel else { return nil }
            return MarketSizePair(fromValue: formattedCurrentTAM, fromYear: measuredYearLabel ?? "",
                                  toValue: target, toYear: targetLabel)
        case .measured:
            return isBrokenGlobalRow ? nil : projectionPair
        case .unknown:
            return nil
        }
    }

    /// The server's projection, formatted — no arithmetic here. Only on a row stored as
    /// measured, all-or-nothing: valid years with measured < start < target, both values
    /// positive and finite. Anything else draws the measured value at its own year. A global
    /// row is the worldwide market, not the US figure moved forward, so the US measured year
    /// does not bound it (start < target only).
    private var projectionPair: MarketSizePair? {
        guard tamBasis == "measured",
              let start = Self.validYear(projectionYear),
              let target = Self.validYear(projectionTargetYear), start < target,
              let fromValue = projectionTAM, fromValue.isFinite, fromValue > 0,
              let toValue = projectionTargetTAM, toValue.isFinite, toValue > 0 else { return nil }
        if !isGlobalBasis {
            guard let measured = measuredYear, measured < start else { return nil }
        }
        return MarketSizePair(fromValue: Self.formatTAM(fromValue),
                              fromYear: "(\(Self.yearLabel(projectionYearLabel, start)))",
                              toValue: Self.formatTAM(toValue),
                              toYear: "(\(Self.yearLabel(projectionTargetYearLabel, target)))",
                              isProjection: true)
    }

    /// The server's projected-year label ("2026e") when it is that year plus a short mark, else
    /// the plain year — never a label for another year.
    private static func yearLabel(_ label: String?, _ year: Int) -> String {
        guard let text = trimmed(label), text.hasPrefix(String(year)), text.count <= 8 else {
            return String(year)
        }
        return text
    }

    /// The line under the columns: a company quote's "Company's own figure — scope as stated."
    /// only. A measured row (US or global) draws no scope line (owner 2026-10-25: "remove the
    /// line below 'Revenue of US-located....'"); its header says the scope, and the PDF keeps
    /// the full line. Nil when no TAM is shown.
    var scopeCaption: String? {
        guard tamIsAvailable, basis == .companyQuote else { return nil }
        return Self.trimmed(scopeNote)
    }

    /// VoiceOver text for the market-size column.
    var marketSizeAccessibilityLabel: String {
        guard tamIsAvailable else { return "\(tamHeaderLabel): not available" }
        if let pair = marketSizePair {
            let kind = pair.isProjection ? ", projected" : ""
            return "\(tamHeaderLabel)\(kind): \(pair.fromValue) \(pair.fromYear) to \(pair.toValue) \(pair.toYear)"
        }
        return "\(tamHeaderLabel): \(formattedCurrentTAM) \(measuredYearLabel ?? "")"
    }

    /// "By revenue" under a measured concentration label.
    var concentrationSubtitle: String? {
        guard concentration != .unknown else { return nil }
        switch concentrationBasis {
        case "revenue_share"?: return "By revenue"
        case "market_cap"?: return "By market cap"
        case "peer_revenue_share"?: return "By peer revenue"
        default: return nil
        }
    }

    /// A measured A&D-like row for previews.
    static let sampleMeasured = MarketDynamics(
        industry: "Aerospace & Defense",
        concentration: .fragmented,
        cagr5Yr: 0.9,
        currentTAM: 342.8,
        futureTAM: 359.3,
        currentYear: "2024",
        futureYear: "2029",
        lifecyclePhase: .mature,
        tamSourceQuote: nil,
        tamSourceLabel: "US Census AIES — Aerospace & defense manufacturing (NAICS 3364, 334511, 336992, 332992, 332993, 332994)",
        sourceGrain: "industry",
        tamScope: "us",
        tamBasis: "measured",
        tamYear: 2024,
        cagrStartYear: 2017,
        cagrEndYear: 2024,
        growthSourceLabel: "US Census AIES — Aerospace & defense manufacturing (NAICS 3364, 334511, 336992, 332992, 332993, 332994)",
        concentrationBasis: "revenue_share",
        marketSizeLabel: "US industry revenue",
        scopeNote: "Revenue of US-located businesses, incl. exports; excludes imports and foreign operations."
    )

    /// The same A&D row with the server's BLS projection (2026 → 2031), for previews.
    static let sampleProjected = MarketDynamics(
        industry: "Aerospace & Defense",
        concentration: .fragmented,
        cagr5Yr: 0.9,
        currentTAM: 342.8,
        futureTAM: 359.3,
        currentYear: "2024",
        futureYear: "2029",
        lifecyclePhase: .mature,
        tamSourceQuote: nil,
        tamSourceLabel: "US Census AIES — Aerospace & defense manufacturing (NAICS 3364, 334511, 336992, 332992, 332993, 332994)",
        sourceGrain: "industry",
        tamScope: "us",
        tamBasis: "measured",
        tamYear: 2024,
        cagrStartYear: 2017,
        cagrEndYear: 2024,
        concentrationBasis: "revenue_share",
        marketSizeLabel: "US industry revenue",
        scopeNote: "Revenue of US-located businesses, incl. exports; excludes imports and foreign operations.",
        projectionYear: 2026,
        projectionTAM: 400.0,
        projectionTargetYear: 2031,
        projectionTargetTAM: 494.6,
        projectionYearLabel: "2026e",
        projectionTargetYearLabel: "2031e"
    )

    /// A semiconductor row with the server's GLOBAL estimate (2026 → 2031), for previews: the
    /// legacy fields stay the measured US figure.
    static let sampleGlobalChips = MarketDynamics(
        industry: "Semiconductors",
        concentration: .oligopoly,
        cagr5Yr: 4.1,
        currentTAM: 116.2,
        futureTAM: 142.0,
        currentYear: "2024",
        futureYear: "2029",
        lifecyclePhase: .secularGrowth,
        tamSourceQuote: nil,
        tamSourceLabel: "US Census AIES — Semiconductor and other electronic component manufacturing (NAICS 3344)",
        sourceGrain: "industry",
        tamScope: "us",
        tamBasis: "measured",
        tamYear: 2024,
        cagrStartYear: 2017,
        cagrEndYear: 2024,
        concentrationBasis: "revenue_share",
        marketSizeLabel: "Global chip market",
        scopeNote: "Worldwide semiconductor sales, all regions.",
        projectionYear: 2026,
        projectionTAM: 1000.0,
        projectionTargetYear: 2031,
        projectionTargetTAM: 1799.5,
        projectionYearLabel: "2026e",
        projectionTargetYearLabel: "2031e",
        projectionBasis: "global_estimate",
        projectionRatePct: 12.5,
        projectionSourceLabel: "Global estimate: European Commission, Chips Act 2.0 proposal COM(2026) 504 (Jun 2026), citing SIA and McKinsey, +12.5%/yr; 2031 extends the 2026–30 rate"
    )

    /// A measured-only industry (no public path tracked it), for previews.
    static let sampleBanksMeasuredOnly = MarketDynamics(
        industry: "Banks - Diversified",
        concentration: .fragmented,
        cagr5Yr: 9.3,
        currentTAM: 867.0,
        futureTAM: 1354.0,
        currentYear: "2024",
        futureYear: "2029",
        lifecyclePhase: .mature,
        tamSourceQuote: nil,
        tamSourceLabel: "US Census AIES — Commercial banking (NAICS 522110)",
        sourceGrain: "industry",
        tamScope: "us",
        tamBasis: "measured",
        tamYear: 2024,
        cagrStartYear: 2017,
        cagrEndYear: 2024,
        concentrationBasis: "revenue_share",
        marketSizeLabel: "US industry revenue",
        scopeNote: "Revenue of US-located businesses, incl. exports; excludes imports and foreign operations."
    )
}

enum MoatOverallRating: String {
    case wide = "Wide Moat"
    case narrow = "Narrow Moat"
    case none = "No Moat"
    /// No pillar was scored from filings, so there is nothing to grade. Never shown as
    /// "No Moat", which would be a verdict on estimates.
    case notMeasured = "Moat Not Measured"

    var color: Color {
        switch self {
        case .wide: return AppColors.alertPurple      // Indigo-500 (Purple) - Elite defense
        case .narrow: return AppColors.accentYellow   // Yellow-500 - Strong but beatable
        case .none: return AppColors.textSecondary    // Gray-500 - No structural advantage
        case .notMeasured: return AppColors.textSecondary
        }
    }

    var iconName: String { "shield.lefthalf.filled" }

    // Max-Score Rule over the MEASURED pillars only (owner decision 2026-10-28, "Show it, but
    // exclude it from backend verdicts"): an AI-estimated pillar stays on the radar but never
    // sets the chip, matching the backend's `_derive_moat_vital`.
    static func from(dimensions: [MoatDimension]) -> MoatOverallRating {
        let measured = dimensions.filter(\.isMeasured)
        guard let maxScore = measured.map({ $0.score }).max() else {
            return .notMeasured
        }

        if maxScore >= 8.5 {
            return .wide    // Elite defense
        } else if maxScore >= 7.0 {
            return .narrow  // Strong but beatable
        } else {
            return .none    // No structural advantage
        }
    }
}

struct MoatDimension: Identifiable {
    let id = UUID()
    let name: String        // e.g. "Switching Costs"
    let score: Double       // 0.0 - 10.0
    let peerScore: Double   // competitor avg for comparison
    /// "deterministic" (scored from filings) or "ai_legacy" (an AI estimate). nil on reports
    /// stored before the tag existed.
    var source: String? = nil
    /// Where `peerScore` came from: "industry", "ai_estimate" or "baseline" (the 5.0
    /// placeholder). nil on reports stored before 2026-10-28.
    var peerSource: String? = nil

    /// Counts toward the chip and the Primary Driver. A report from before the tag keeps its
    /// old reading; any other tag — "ai_legacy", the retired "grounded", an unknown value — is
    /// an estimate and stays out (the backend grades on "deterministic" alone).
    var isMeasured: Bool { source == nil || source == "deterministic" }

    /// The 5.0 midpoint placeholder (no peer figure at all): the radar draws this peer point
    /// hollow and leaves it out of the peer fill. Every other tagged peer point — "industry"
    /// and "ai_estimate" alike (owner 2026-10-29: "no need to label AI") — draws filled; nil
    /// (an old report) keeps the old drawing, no point.
    var peerIsPlaceholder: Bool { peerSource == "baseline" }

    var normalizedScore: Double { score / 10.0 }
    var normalizedPeerScore: Double { peerScore / 10.0 }

    /// Preview sample: no pillar scored from filings, every peer on the 5.0 placeholder —
    /// the "Moat Not Measured" state.
    static let sampleAllEstimated: [MoatDimension] =
        TickerReportData.sampleOracle.moatCompetition.dimensions.map {
            MoatDimension(name: $0.name, score: $0.score, peerScore: 5.0,
                          source: "ai_legacy", peerSource: "baseline")
        }
}

enum CompetitorThreatLevel: String {
    case low = "Low"
    case moderate = "Moderate"
    case high = "High"

    var color: Color {
        switch self {
        case .low: return AppColors.bullish
        case .moderate: return AppColors.neutral
        case .high: return AppColors.bearish
        }
    }
}

struct CompetitorComparison: Identifiable {
    let id = UUID()
    let name: String
    let ticker: String
    let competitiveScore: Double       // 0-10
    let marketSharePercent: Double
    let threatLevel: CompetitorThreatLevel
    /// Short "competes in" label (≤ 48 chars). LAST and defaulted, so a row built
    /// without one — every report stored before 2026-10-01 — still compiles and renders.
    var segment: String? = nil
}

/// How the report ordered its competitor rows (`moat_competition.competitor_order`).
///
/// Only the exact wire value "direct" means the research list, most direct rival first.
/// Everything else — "threat", an unknown value, and the ABSENT key on every report
/// stored before 2026-10-01 — is threat-ordered, and must never be described as
/// "most direct": the tester's AVGO report is one of those.
enum CompetitorListOrder {
    case mostDirect
    case highestThreat

    init(wireValue: String?) {
        self = wireValue == "direct" ? .mostDirect : .highestThreat
    }

    /// The one-line legend under the "Competitors" title.
    var caption: String {
        switch self {
        case .mostDirect:
            return "Most direct first · badge and score = competitive threat (0–10)"
        case .highestThreat:
            return "Highest threat first · score 0–10"
        }
    }
}

struct ReportMoatCompetitionData {
    let marketDynamics: MarketDynamics
    let dimensions: [MoatDimension]
    let durabilityNote: String
    let competitors: [CompetitorComparison]
    let competitiveInsight: String
    /// LAST and defaulted to the safe reading (see `CompetitorListOrder`).
    var competitorOrder: CompetitorListOrder = .highestThreat

    // Computed: Overall rating based on Max-Score Rule (measured pillars only)
    var overallRating: MoatOverallRating {
        MoatOverallRating.from(dimensions: dimensions)
    }

    // Computed: Primary driver — the highest MEASURED pillar, the same set the chip grades.
    // nil when no pillar was scored from filings (the header then says "not measured").
    var primaryDriver: MoatDimension? {
        dimensions.filter(\.isMeasured).max(by: { $0.score < $1.score })
    }
}

// MARK: - Macro & Geopolitical

enum ThreatLevel: String, CaseIterable {
    case low = "LOW"
    case elevated = "ELEVATED"
    case high = "HIGH"
    case severe = "SEVERE"
    case critical = "CRITICAL"

    var color: Color {
        switch self {
        case .low: return AppColors.bullish
        case .elevated: return AppColors.caution     // lime
        case .high: return AppColors.neutral
        case .severe: return AppColors.alertOrange
        case .critical: return AppColors.bearish
        }
    }

    var numericLevel: Int {
        switch self {
        case .low: return 1
        case .elevated: return 2
        case .high: return 3
        case .severe: return 4
        case .critical: return 5
        }
    }
}

enum MacroRiskCategory: String {
    case inflation = "Inflation"
    case interestRates = "Interest Rates"
    case geopolitical = "Geopolitical"
    case currency = "Currency"
    case regulation = "Regulation"
    case supplyChain = "Supply Chain"
    case tariffs = "Trade & Tariffs"
    case energy = "Energy"
    case recession = "Recession"
    case credit = "Credit"
    case volatility = "Market Volatility"

    var iconName: String {
        switch self {
        case .inflation: return "chart.line.uptrend.xyaxis"
        case .interestRates: return "percent"
        case .geopolitical: return "globe.americas"
        case .currency: return "dollarsign.arrow.circlepath"
        case .regulation: return "building.columns"
        case .supplyChain: return "shippingbox"
        case .tariffs: return "arrow.left.arrow.right"
        case .energy: return "bolt.fill"
        case .recession: return "chart.line.downtrend.xyaxis"
        case .credit: return "creditcard.trianglebadge.exclamationmark"
        case .volatility: return "waveform.path.ecg"
        }
    }
}

enum RiskTrend: String {
    case improving = "Improving"
    case stable = "Stable"
    case worsening = "Worsening"

    var iconName: String {
        switch self {
        // "up = good, down = bad" convention (pairs with the green/red color):
        // improving trends up, worsening trends down.
        case .improving: return "arrow.up.right"
        case .stable: return "arrow.right"
        case .worsening: return "arrow.down.right"
        }
    }

    var color: Color {
        switch self {
        case .improving: return AppColors.bullish
        case .stable: return AppColors.textSecondary
        case .worsening: return AppColors.bearish
        }
    }
}

struct MacroRiskFactor: Identifiable {
    let id = UUID()
    let category: MacroRiskCategory
    let title: String
    let impact: Double          // 0.0 - 1.0
    let description: String
    let trend: RiskTrend
    let severity: ThreatLevel
}

struct ReportMacroData {
    let overallThreatLevel: ThreatLevel
    let headline: String            // "Elevated macro risk from rate policy and trade tensions"
    let riskFactors: [MacroRiskFactor]
    let intelligenceBrief: String   // AI summary paragraph
    let lastUpdated: String         // "Updated Feb 8, 2026"

    /// How the collector opens the headline when no economic indicator could be read —
    /// `MACRO_UNAVAILABLE_PREFIX` in `backend/app/utils/macro_threat.py`, pinned equal by
    /// `backend/tests/test_ios_macro_unmeasured_level.py`.
    static let unavailableHeadlinePrefix = "Macro data unavailable"

    /// False when nobody measured the threat level (2026-12-21). `overall_threat_level` is a
    /// required string with no "unknown" value, so such a report carries "low", and the card
    /// must not draw it as a measured LOW. Same rule as the backend's `macro_level_unmeasured`
    /// (the PDF and the chat leave the level out on it): no risk factor AND the collector's own
    /// "unavailable" headline.
    var levelMeasured: Bool {
        !(riskFactors.isEmpty && headline.hasPrefix(Self.unavailableHeadlinePrefix))
    }
}

// MARK: - Deep Dive Module

// MARK: - Hidden Market Signals (congress trades + short interest)

struct CongressSignal {
    let numBuyers: Int
    let numSellers: Int
    let totalBuysInMillions: Double
    let totalSellsInMillions: Double
    let netDirection: String   // "buy" | "sell" | "balanced"
    let period: String         // "Last 12 Months"
    let trades: [CongressActivity]   // individual trades (who traded), last 12 months
}

struct ShortInterestPoint: Identifiable {
    let id = UUID()
    let settlementDate: String?
    let sharesShort: Double?
    let daysToCover: Double?
}

struct ShortInterestSignal {
    let percentOfFloat: Double?
    let daysToCover: Double?
    let sharesShort: Double?
    let change3m: Double?       // % vs ~3 months ago
    let settlementDate: String?
    let history: [ShortInterestPoint]  // up to 24 points (~12 months biweekly); empty → no chart
}

struct ReportHiddenMarketSignals {
    let congress: CongressSignal?
    let shortInterest: ShortInterestSignal?
    let insight: String
    /// The congressional feed could not be read, in full or in part (2026-12-20): no rows
    /// means "unknown", never "none", and the rows shown may be incomplete. Defaulted:
    /// older reports carry no flag.
    var congressUnavailable: Bool = false
    /// Congress is Pro/Max (owner 2026-12-21, "Gate it like Holders"): the server withheld
    /// the block from this plan, so `congress` is nil by design. The section shows the
    /// Holders tab's lock card, never "no trades" or "couldn't be loaded". Defaulted (like
    /// `HoldersData.isCongressLocked`): a paid plan and an older report carry no flag.
    var congressLocked: Bool = false
    /// The plan that unlocks it ("pro"), carried as `HoldersData` carries it; nil = not locked.
    var congressTierRequired: String? = nil
}

struct DeepDiveModule: Identifiable {
    let id = UUID()
    let title: String
    let iconName: String
    let type: DeepDiveModuleType
}

enum DeepDiveModuleType {
    case recentPriceMovement
    case revenueEngine
    case fundamentalsGrowth
    case futureForecast
    case insiderManagement
    case moatCompetition
    case macroGeopolitical
    case wallStreetConsensus
    case hiddenMarketSignals
}

// MARK: - Full Report Data

struct TickerReportData: Identifiable {
    let id = UUID()
    let symbol: String
    let companyName: String
    let exchange: String
    let logoName: String?
    let liveDate: String
    /// ISO "yyyy-MM-dd" of the last completed market close the price reflects.
    /// The header formats "Previous Close · …" render-time from this; nil →
    /// falls back to `liveDate`. `var` with a default keeps it overridable in
    /// the memberwise init, so existing mocks compile unchanged.
    var priceCloseDate: String? = nil

    // Agent & Rating
    let agent: ReportAgentPersona
    let qualityRating: ReportQualityRating

    // Executive Summary
    let executiveSummaryText: String
    let executiveSummaryBullets: [ExecutiveSummaryBullet]

    // Core Thesis
    let coreThesis: ReportCoreThesis

    // Deep Dive: Fundamentals
    let fundamentalMetrics: [DeepDiveMetricCard]
    // Rich Growth chart (parity with the free Growth chart) — drives the
    // redesigned full-width Growth card. nil on legacy reports → falls back to
    // the compact grid card.
    var growthChart: GrowthSectionData? = nil
    // The 4 MARGIN series (gross/operating/net/fcf) for the Profitability drill-down,
    // built from the frozen `profit_power` so they match the free Profit Power chart.
    // ROE/ROA are added in the sheet from the Profitability card's baked history.
    // nil on legacy reports → the card falls back to FundamentalsHistorySheet.
    var profitabilityMarginSeries: [ProfitabilityMetricSeries]? = nil
    // 2026-12-21 (RPTFIN-3): what the frozen `growth_chart` / `profit_power` lost when the
    // report was collected (their `degraded`, read by `FinancialsDegradedReasons`, the tab's
    // own split). `…LostData`: a statement leg failed, so a series is missing (a Quarterly
    // toggle vanished); `…PeerLost`: the peer lookup failed, so no peer line. The report never
    // refreshes, so the sheets say so for THIS report rather than show an outage as the
    // company's record. Defaulted: legacy reports and every mock read as complete.
    var growthChartLostData: Bool = false
    var growthChartPeerLost: Bool = false
    var profitPowerLostData: Bool = false
    var profitPowerPeerLost: Bool = false
    let overallAssessment: ReportOverallAssessment

    // Deep Dive: Future Forecast
    let revenueForecast: ReportRevenueForecast

    // Deep Dive: Insider & Management
    let insiderData: ReportInsiderData
    let keyManagement: ReportKeyManagement

    // Deep Dive: Price Action
    let priceAction: PriceActionData

    // Deep Dive: Revenue Engine
    let revenueEngine: ReportRevenueEngineData

    // Deep Dive: Moat & Competition
    let moatCompetition: ReportMoatCompetitionData

    // Deep Dive: Macro & Geopolitical
    let macroData: ReportMacroData

    // Deep Dive: Wall Street
    let wallStreetConsensus: ReportWallStreetConsensus

    // Deep Dive: Hidden Market Signals (nil → module hidden)
    var hiddenMarketSignals: ReportHiddenMarketSignals? = nil

    // Critical Factors
    let criticalFactors: [CriticalFactor]

    // Disclaimer
    let disclaimerText: String
}

// MARK: - Sample Data

extension TickerReportData {
    static let sampleOracle = TickerReportData(
        symbol: "ORCL",
        companyName: "Oracle",
        exchange: "Nasdaq",
        logoName: nil,
        liveDate: "Live Data as of Feb 8, 8:04 AM ET",
        priceCloseDate: "2026-02-06",
        agent: .buffett,
        qualityRating: ReportQualityRating(
            score: 82,
            lens: ReportAgentPersona.buffett.lensWord
        ),
        executiveSummaryText: "Oracle is a legacy enterprise-software leader re-platforming its business around cloud infrastructure (OCI). Profitability stays strong, but the balance sheet is stretched and free cash flow has turned negative. Overall, this report weighs a credible cloud-growth story against real balance-sheet and valuation risk.",
        executiveSummaryBullets: [
            ExecutiveSummaryBullet(
                category: "Catalyst",
                text: "$12.5B RPO guarantees future revenue",
                sentiment: .positive
            ),
            ExecutiveSummaryBullet(
                category: "Valuation",
                text: "Trading at 15% discount to Fair Value",
                sentiment: .positive
            ),
            ExecutiveSummaryBullet(
                category: "Risk",
                text: "Negative Free Cash Flow in Q2",
                sentiment: .negative
            )
        ],
        coreThesis: ReportCoreThesis(
            bullCase: [
                CoreThesisBullet(text: "70.51% gross margin shows durable enterprise-software pricing power"),
                CoreThesisBullet(text: "Cloud infrastructure growing 66% YoY, capturing enterprise AI workloads"),
                CoreThesisBullet(text: "~30% operating margin funds the cloud buildout from core profits")
            ],
            bearCase: [
                CoreThesisBullet(text: "Free cash flow is negative (−$394M) as capex outpaces operating cash"),
                CoreThesisBullet(text: "Heavy leverage: 4.21 debt-to-equity against negative free cash flow"),
                CoreThesisBullet(text: "Rich valuation: 41.63 P/E prices in growth that isn't yet proven")
            ]
        ),
        fundamentalMetrics: [
            DeepDiveMetricCard(
                title: "Profitability",
                starRating: 5,
                metrics: [
                    DeepDiveMetric(label: "Operating Margin", value: "30.7%", trend: nil),
                    DeepDiveMetric(label: "Net Margin", value: "25.3%", trend: nil),
                    DeepDiveMetric(label: "Return on Equity (ROE)", value: "65.4%", trend: nil),
                    DeepDiveMetric(label: "Return on Assets (ROA)", value: "8.5%", trend: nil)
                ],
                qualityLabel: "A Cash Machine"
            ),
            DeepDiveMetricCard(
                title: "Growth",
                starRating: 4,
                metrics: [
                    DeepDiveMetric(label: "Revenue Growth (YoY)", value: "+18.0%", trend: .up),
                    DeepDiveMetric(label: "EPS Growth", value: "+22.0%", trend: .up),
                    DeepDiveMetric(label: "Free Cash Flow Growth (YoY)", value: "-8.2%", trend: .down),
                    DeepDiveMetric(label: "Operating Income Growth", value: "+11.4%", trend: .up)
                ],
                qualityLabel: "Accelerating"
            ),
            DeepDiveMetricCard(
                title: "Price",
                starRating: 3,
                metrics: [
                    DeepDiveMetric(label: "P/E", value: "25.1", trend: nil),
                    DeepDiveMetric(label: "P/S", value: "7.2", trend: nil),
                    DeepDiveMetric(label: "P/FCF", value: "24.0", trend: nil),
                    DeepDiveMetric(label: "EV/EBITDA", value: "18.4", trend: nil)
                ],
                qualityLabel: "Priced for perfection"
            ),
            DeepDiveMetricCard(
                title: "Financial Health",
                starRating: 2,
                metrics: [
                    DeepDiveMetric(label: "Altman Z-Score", value: "1.7", trend: nil),
                    DeepDiveMetric(label: "Interest Coverage", value: "3.2x", trend: nil),
                    DeepDiveMetric(label: "Cash to Debt", value: "0.18", trend: nil),
                    DeepDiveMetric(label: "Free Cash Flow Margin", value: "-2.1%", trend: nil),
                    DeepDiveMetric(label: "Asset Turnover", value: "0.45", trend: nil)
                ],
                qualityLabel: "Heavy Debt Load"
            )
        ],
        overallAssessment: ReportOverallAssessment(
            text: "Strong profitability and growth, but investor health concerns exist due to high leverage. Monitor debt levels closely.",
            averageRating: 3.5,
            strongCount: 2,
            weakCount: 1
        ),
        revenueForecast: ReportRevenueForecast(
            cagr: 15,
            epsGrowth: 18,
            managementGuidance: .raised,
            projections: [
                RevenueProjection(period: "2026", revenue: 67,  revenueLabel: "$67B",  revenueYoyPct: 18, eps: 7.48,  epsLabel: "$7.48",  epsYoyPct: 25, revenueAnalystCount: nil, epsAnalystCount: nil, isForecast: false),
                RevenueProjection(period: "2027", revenue: 89,  revenueLabel: "$89B",  revenueYoyPct: 32, eps: 7.99,  epsLabel: "$7.99",  epsYoyPct: 7,  revenueAnalystCount: 31, epsAnalystCount: 30, isForecast: true),
                RevenueProjection(period: "2028", revenue: 130, revenueLabel: "$130B", revenueYoyPct: 46, eps: 10.76, epsLabel: "$10.76", epsYoyPct: 35, revenueAnalystCount: 28, epsAnalystCount: 27, isForecast: true),
                RevenueProjection(period: "2029", revenue: 179, revenueLabel: "$179B", revenueYoyPct: 37, eps: 15.14, epsLabel: "$15.14", epsYoyPct: 41, revenueAnalystCount: 22, epsAnalystCount: 20, isForecast: true)
            ],
            guidanceQuote: "CFO expects accelerating cloud demand in Q3",
            guidanceSpeaker: "CFO",
            guidancePeriod: "Q3 2026",
            insight: "Revenue is projected to compound ~15% to $179B by 2029 as cloud demand outruns the maturing license base, with EPS growing faster (+18% CAGR) on operating leverage. Management raising guidance signals real confidence the backlog converts. The steepening 2028 ramp is the swing factor — execution risk concentrates there.",
            earningsTrackRecord: [
                EarningsTrackRecordPoint(period: "Q2 '24", surprisePercent: -1.8, beat: false),
                EarningsTrackRecordPoint(period: "Q3 '24", surprisePercent: 2.4, beat: true),
                EarningsTrackRecordPoint(period: "Q4 '24", surprisePercent: 5.1, beat: true),
                EarningsTrackRecordPoint(period: "Q1 '25", surprisePercent: -3.2, beat: false),
                EarningsTrackRecordPoint(period: "Q2 '25", surprisePercent: 1.2, beat: true),
                EarningsTrackRecordPoint(period: "Q3 '25", surprisePercent: 4.6, beat: true),
                EarningsTrackRecordPoint(period: "Q4 '25", surprisePercent: 3.0, beat: true),
                EarningsTrackRecordPoint(period: "Q1 '26", surprisePercent: 0.0, beat: false, result: "met"),
                EarningsTrackRecordPoint(period: "Q2 '26", surprisePercent: 6.3, beat: true),
                EarningsTrackRecordPoint(period: "Q3 '26", surprisePercent: 2.9, beat: true)
            ],
            beatSummary: "Beat 7 of 10 · 1 met",
            annualTimeline: [
                RevenueProjection(period: "2023", revenue: 50,  revenueLabel: "$50.0B",  revenueYoyPct: nil, eps: 5.10,  epsLabel: "$5.10",  epsYoyPct: nil, revenueAnalystCount: nil, epsAnalystCount: nil, isForecast: false, periodEnd: "2023-05-31", epsBasis: "adjusted", epsGaapLabel: "$3.07"),
                RevenueProjection(period: "2024", revenue: 53,  revenueLabel: "$53.0B",  revenueYoyPct: 6,   eps: 5.50,  epsLabel: "$5.50",  epsYoyPct: 8,   revenueAnalystCount: nil, epsAnalystCount: nil, isForecast: false, periodEnd: "2024-05-31", epsBasis: "adjusted", epsGaapLabel: "$3.71"),
                RevenueProjection(period: "2025", revenue: 57,  revenueLabel: "$57.4B",  revenueYoyPct: 8,   eps: 6.00,  epsLabel: "$6.00",  epsYoyPct: 9,   revenueAnalystCount: nil, epsAnalystCount: nil, isForecast: false, periodEnd: "2025-05-31", epsBasis: "adjusted", epsGaapLabel: "$4.34"),
                RevenueProjection(period: "2026", revenue: 67,  revenueLabel: "$67.3B",  revenueYoyPct: 17,  eps: 7.48,  epsLabel: "$7.48",  epsYoyPct: 25,  revenueAnalystCount: 31, epsAnalystCount: 30, isForecast: true, periodEnd: "2026-05-31", epsBasis: "consensus"),
                RevenueProjection(period: "2027", revenue: 89,  revenueLabel: "$88.8B",  revenueYoyPct: 32,  eps: 7.99,  epsLabel: "$7.99",  epsYoyPct: 7,   revenueAnalystCount: 28, epsAnalystCount: 27, isForecast: true, periodEnd: "2027-05-31", epsBasis: "consensus"),
                RevenueProjection(period: "2028", revenue: 130, revenueLabel: "$130.0B", revenueYoyPct: 46,  eps: 10.76, epsLabel: "$10.76", epsYoyPct: 35,  revenueAnalystCount: 22, epsAnalystCount: 20, isForecast: true, periodEnd: "2028-05-31", epsBasis: "consensus")
            ],
            forecastAnalystCount: 31,
            timelinePrices: [
                EarningsDailyPricePoint(date: "2023-06-30", price: 118.0),
                EarningsDailyPricePoint(date: "2023-12-29", price: 105.0),
                EarningsDailyPricePoint(date: "2024-06-28", price: 140.0),
                EarningsDailyPricePoint(date: "2024-12-31", price: 166.0),
                EarningsDailyPricePoint(date: "2025-06-30", price: 210.0),
                EarningsDailyPricePoint(date: "2025-12-31", price: 195.0)
            ]
        ),
        insiderData: ReportInsiderData(
            sentiment: .negative,
            timeframe: "Last 12 Months",
            transactions: [
                InsiderTransaction(type: "Buys", count: 3, shares: "12", value: "$1,234"),
                InsiderTransaction(type: "Sells", count: 12, shares: "45", value: "$4.1M")
            ],
            ownershipNote: "The stock is heavily sold off by insiders.",
            // Oracle's capital-allocation story: small dividend, modest buybacks,
            // but a share count rising +3.7% over the window → "Diluting".
            capitalAllocation: ReportCapitalAllocation(
                buybackStatus: "Diluting",
                dividendStatus: "Low",
                dividendYield: 0.93,
                buybackYield: 0.42,
                totalYield: 1.35,
                shareCountChange: 3.7,
                dataPoints: [
                    SignalOfConfidenceDataPoint(period: "Q3 '23", dividendYield: 0.90, buybackYield: 0.30, dividendAmount: 1100, buybackAmount: 360, sharesOutstanding: 1000),
                    SignalOfConfidenceDataPoint(period: "Q4 '23", dividendYield: 0.91, buybackYield: 0.35, dividendAmount: 1120, buybackAmount: 420, sharesOutstanding: 1006),
                    SignalOfConfidenceDataPoint(period: "Q1 '24", dividendYield: 0.92, buybackYield: 0.28, dividendAmount: 1130, buybackAmount: 340, sharesOutstanding: 1012),
                    SignalOfConfidenceDataPoint(period: "Q2 '24", dividendYield: 0.93, buybackYield: 0.45, dividendAmount: 1150, buybackAmount: 540, sharesOutstanding: 1019),
                    SignalOfConfidenceDataPoint(period: "Q3 '24", dividendYield: 0.92, buybackYield: 0.40, dividendAmount: 1160, buybackAmount: 480, sharesOutstanding: 1026),
                    SignalOfConfidenceDataPoint(period: "Q4 '24", dividendYield: 0.93, buybackYield: 0.50, dividendAmount: 1180, buybackAmount: 610, sharesOutstanding: 1031),
                    SignalOfConfidenceDataPoint(period: "Q1 '25", dividendYield: 0.93, buybackYield: 0.44, dividendAmount: 1190, buybackAmount: 560, sharesOutstanding: 1037)
                ]
            ),
            insiderFlow: SmartMoneyData(
                tab: .insider,
                priceData: [],
                dailyPrices: [],
                flowData: [
                    SmartMoneyFlowDataPoint(month: "08/2025", buyVolume: 0.0, sellVolume: 0.5),
                    SmartMoneyFlowDataPoint(month: "09/2025", buyVolume: 0.2, sellVolume: 0.0),
                    SmartMoneyFlowDataPoint(month: "10/2025", buyVolume: 0.0, sellVolume: 1.2),
                    SmartMoneyFlowDataPoint(month: "11/2025", buyVolume: 0.0, sellVolume: 0.8),
                    SmartMoneyFlowDataPoint(month: "12/2025", buyVolume: 0.1, sellVolume: 0.0),
                    SmartMoneyFlowDataPoint(month: "01/2026", buyVolume: 0.0, sellVolume: 0.015)
                ],
                summary: SmartMoneyFlowSummary(totalNetFlow: -2.2, totalBuy: 0.3, totalSell: 2.5, isPositive: false, periodDescription: "12-Month", unit: .shares)
            ),
            recentTransactions: Array(InsiderActivity.sampleData.prefix(5)),
            isUnavailable: false
        ),
        keyManagement: ReportKeyManagement(
            topHolders: [
                KeyManager(name: "Lawrence Joseph Ellison", title: "director, 10 percent owner, Executive Chairman", ownership: "1.16B", ownershipValue: "$214.5B", percentOwnership: 43)
            ],
            officers: [
                KeyManager(name: "Dietrich Niebuhr", title: "Chief Executive Officer", ownership: "1.0M", ownershipValue: "$192.3M", percentOwnership: nil, percentOwned: 0.037),
                KeyManager(name: "Marla Smith", title: "Chief Financial Officer", ownership: "224K", ownershipValue: "$41.6M", percentOwnership: nil, percentOwned: 0.0083),
                KeyManager(name: "Dania Caral", title: "Pres., Global Field Operations", ownership: "249K", ownershipValue: "$46.2M", percentOwnership: nil, percentOwned: 0.0092),
                KeyManager(name: "Jeffrey Henley", title: "director, Vice Chairman", ownership: "745K", ownershipValue: "$138.1M", percentOwnership: nil, percentOwned: 0.0276)
            ],
            ownershipInsight: "Oracle's high ownership ensures long-term thinking, though governance risk is high."
        ),
        priceAction: PriceActionData(
            prices: [
                163.20, 162.80, 164.10, 163.50, 162.90,
                161.40, 160.80, 159.20, 155.30, 150.10,
                148.60, 145.20, 143.80, 141.50, 140.20,
                142.10, 141.30, 143.50, 142.00, 142.82
            ],
            currentPrice: 142.82,
            event: PriceEvent(tag: "Earnings Miss", date: "Feb 2", index: 7),
            narrative: "Oracle dropped 12% after reporting Q3 earnings below consensus estimates. Revenue of $13.8B missed the $14.1B forecast, driven by slower-than-expected cloud migration deals. This reflects a fundamental concern about the pace of cloud migration — next quarter's bookings will decide whether the guidance reset is a one-off.",
            changePct: -10.3,
            direction: "down",
            windowLabel: "Since Feb 2",
            tag: "Earnings Miss",
            tier: "Unusual",
            zScore: 2.3,
            sigmaDailyPct: 1.52,
            expectedBandPct: 10.2
        ),
        revenueEngine: ReportRevenueEngineData.sampleOracle,
        moatCompetition: ReportMoatCompetitionData(
            marketDynamics: MarketDynamics(
                industry: "Cloud Computing",
                concentration: .oligopoly,
                cagr5Yr: 18.5,
                currentTAM: 900,
                futureTAM: 1600,
                currentYear: "2025",
                futureYear: "2030",
                lifecyclePhase: .secularGrowth,
                tamSourceQuote: "We see a $900B addressable cloud market today expanding to $1.6T by 2030.",
                tamSourceLabel: "Earnings call quote",
                sourceGrain: nil,
                tamScope: nil,
                tamBasis: "company_quote",
                tamTargetYear: 2030,
                growthSourceLabel: "US Census AIES — Software publishers (NAICS 5112)",
                scopeNote: "Company's own figure — scope as stated."
            ),
            dimensions: [
                // The live shape: Switching Costs is never scored from filings (it draws like
                // the rest but is not graded), and Intangible Assets often has no industry peer
                // row (the 5.0 placeholder).
                MoatDimension(name: "Switching Costs", score: 9.2, peerScore: 6.5,
                              source: "ai_legacy", peerSource: "ai_estimate"),
                MoatDimension(name: "Network Effects", score: 5.8, peerScore: 7.0,
                              source: "deterministic", peerSource: "industry"),
                MoatDimension(name: "Brand Power", score: 7.5, peerScore: 8.2,
                              source: "deterministic", peerSource: "industry"),
                MoatDimension(name: "Cost Advantage", score: 6.0, peerScore: 5.5,
                              source: "deterministic", peerSource: "industry"),
                MoatDimension(name: "Intangible Assets", score: 8.4, peerScore: 5.0,
                              source: "deterministic", peerSource: "baseline")
            ],
            durabilityNote: "Oracle's measured moat rests on its intangible assets, the strongest pillar scored from its filings.",
            competitors: [
                CompetitorComparison(name: "Amazon Web Services", ticker: "AMZN", competitiveScore: 9.0, marketSharePercent: 31.0, threatLevel: .high, segment: "Cloud infrastructure, databases and AI platforms"),
                CompetitorComparison(name: "Microsoft Azure", ticker: "MSFT", competitiveScore: 8.5, marketSharePercent: 25.0, threatLevel: .high, segment: "Enterprise cloud applications & ERP"),
                CompetitorComparison(name: "Google Cloud", ticker: "GOOGL", competitiveScore: 7.2, marketSharePercent: 11.0, threatLevel: .moderate),
                CompetitorComparison(name: "SAP", ticker: "SAP", competitiveScore: 7.0, marketSharePercent: 5.0, threatLevel: .low)
            ],
            competitiveInsight: "Oracle holds dominant position in enterprise databases but faces intense hyperscaler competition in cloud infrastructure. Switching cost moat remains the primary defensive asset."
        ),
        macroData: ReportMacroData(
            overallThreatLevel: .elevated,
            headline: "Elevated macro risk from rate policy and US-China trade tensions",
            riskFactors: [
                MacroRiskFactor(
                    category: .interestRates,
                    title: "Fed Rate Uncertainty",
                    impact: 0.72,
                    description: "Higher-for-longer rates pressure growth stock valuations and increase Oracle's debt servicing costs on $86B long-term debt.",
                    trend: .stable,
                    severity: .high
                ),
                MacroRiskFactor(
                    category: .tariffs,
                    title: "US-China Tech Restrictions",
                    impact: 0.65,
                    description: "Export controls on advanced chips may constrain Oracle's AI infrastructure buildout timeline and increase hardware costs.",
                    trend: .worsening,
                    severity: .severe
                ),
                MacroRiskFactor(
                    category: .currency,
                    title: "USD Strength",
                    impact: 0.40,
                    description: "Strong dollar headwind on international revenue (37% of total). Each 1% USD rise impacts revenue by ~$180M annually.",
                    trend: .stable,
                    severity: .elevated
                ),
                MacroRiskFactor(
                    category: .regulation,
                    title: "AI Regulation Wave",
                    impact: 0.55,
                    description: "EU AI Act and potential US frameworks could increase compliance costs for Oracle's AI cloud services.",
                    trend: .worsening,
                    severity: .high
                ),
                MacroRiskFactor(
                    category: .inflation,
                    title: "Data Center Cost Inflation",
                    impact: 0.58,
                    description: "Rising construction and energy costs inflating Capex per data center by an estimated 12-18% YoY.",
                    trend: .improving,
                    severity: .elevated
                ),
                MacroRiskFactor(
                    category: .energy,
                    title: "Power Grid Constraints",
                    impact: 0.45,
                    description: "Growing energy demand for AI data centers straining regional power grids, potentially delaying new facility deployments.",
                    trend: .worsening,
                    severity: .elevated
                )
            ],
            intelligenceBrief: "Oracle's macro exposure is concentrated in two vectors: debt sensitivity to rate policy (largest corporate bond issuer in tech) and supply chain vulnerability to US-China decoupling. The company's aggressive $80B+ Capex plan amplifies both risks. Mitigating factor: 72% of revenue is recurring subscription, providing cash flow resilience. Monitor the March Fed meeting and any escalation in semiconductor export controls.",
            lastUpdated: "Updated Feb 8, 2026"
        ),
        wallStreetConsensus: ReportWallStreetConsensus(
            rating: .hold,
            currentPrice: 142,
            targetPrice: nil,
            lowTarget: nil,
            highTarget: nil,
            valuationStatus: .fairValue,
            discountPercent: 0,
            wallStreetInsight: "Institutions added shares in five of the last eight quarters, a net build of about 14M shares, while the price sits 16% below the Caydex model estimate — positioning and the model point the same way, though the estimate's range is wide.",
            hedgeFundPriceData: [
                StockPriceDataPoint(month: "02/2025", price: 163.20),
                StockPriceDataPoint(month: "03/2025", price: 162.80),
                StockPriceDataPoint(month: "04/2025", price: 161.40),
                StockPriceDataPoint(month: "05/2025", price: 160.80),
                StockPriceDataPoint(month: "06/2025", price: 159.20),
                StockPriceDataPoint(month: "07/2025", price: 155.30),
                StockPriceDataPoint(month: "08/2025", price: 150.10),
                StockPriceDataPoint(month: "09/2025", price: 148.60),
                StockPriceDataPoint(month: "10/2025", price: 145.20),
                StockPriceDataPoint(month: "11/2025", price: 143.80),
                StockPriceDataPoint(month: "12/2025", price: 141.50),
                StockPriceDataPoint(month: "01/2026", price: 142.82)
            ],
            hedgeFundFlowData: [
                SmartMoneyFlowDataPoint(month: "02/2025", buyVolume: 42.1, sellVolume: 35.2),
                SmartMoneyFlowDataPoint(month: "03/2025", buyVolume: 38.5, sellVolume: 42.1),
                SmartMoneyFlowDataPoint(month: "04/2025", buyVolume: 35.2, sellVolume: 48.3),
                SmartMoneyFlowDataPoint(month: "05/2025", buyVolume: 48.9, sellVolume: 32.5),
                SmartMoneyFlowDataPoint(month: "06/2025", buyVolume: 45.2, sellVolume: 38.5),
                SmartMoneyFlowDataPoint(month: "07/2025", buyVolume: 39.8, sellVolume: 45.2),
                SmartMoneyFlowDataPoint(month: "08/2025", buyVolume: 52.1, sellVolume: 41.3),
                SmartMoneyFlowDataPoint(month: "09/2025", buyVolume: 44.5, sellVolume: 38.9),
                SmartMoneyFlowDataPoint(month: "10/2025", buyVolume: 38.9, sellVolume: 55.2),
                SmartMoneyFlowDataPoint(month: "11/2025", buyVolume: 51.2, sellVolume: 36.8),
                SmartMoneyFlowDataPoint(month: "12/2025", buyVolume: 48.5, sellVolume: 33.2),
                SmartMoneyFlowDataPoint(month: "01/2026", buyVolume: 55.8, sellVolume: 31.2)
            ],
            hedgeFundSmartMoney: SmartMoneyData.hedgeFundsSampleData,
            momentumUpgrades: 0,
            momentumDowngrades: 0,
            momentumMaintains: 0,
            analystStrongBuy: 0,
            analystBuy: 0,
            analystHold: 0,
            analystSell: 0,
            analystStrongSell: 0,
            caydexFairValue: CaydexFairValue(state: .estimate(value: 168.40, low: 139.10, high: 201.75),
                                             asOf: "2026-09-26")
        ),
        criticalFactors: [
            CriticalFactor(
                title: "Free Cash Flow",
                description: "FCF is negative (−$394M) on heavy cloud capex.",
                severity: .high,
                watch: "Next earnings — is operating cash flow catching up to capex spend?"
            ),
            CriticalFactor(
                title: "Debt & Capital Allocation",
                description: "Debt is elevated (D/E 4.21) against negative free cash flow.",
                severity: .medium,
                watch: "Track whether net debt falls as the cloud buildout slows."
            ),
            CriticalFactor(
                title: "Valuation",
                description: "Shares trade at 41.6× earnings — a rich multiple.",
                severity: .medium,
                watch: "Confirm earnings growth keeps pace, or the multiple compresses."
            )
        ],
        disclaimerText: "This analysis is for educational purposes only and does not constitute financial advice. AI-generated content may be inaccurate. Always conduct your own research and consult with a qualified financial advisor before making investment decisions."
    )
}
