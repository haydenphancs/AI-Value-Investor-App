//
//  DiversificationCalculator.swift
//  ios
//
//  OFFLINE FALLBACK for the diversification score. The server is the source of
//  truth (GET /portfolios/{id}/insights); this mirrors it so the card can still show
//  an estimate (labelled "Estimate · offline") when the network call fails.
//
//  Two scales, chosen by the `scoring_version` of the last LIVE answer:
//    • v2 (2026-12-10, owner: "20 holdings / 6 sectors, 60/40") — fixed-scale breadth.
//      `DiversificationBreadth` below is an EXACT mirror of
//      backend/app/services/portfolio_breadth.py: Holdings Spread (60) = ln(N)/ln(20) over
//      the effective number of positions, Sector Spread (40) = ln(S)/ln(6) over the effective
//      number of known sector groups, integer micro-units, integer half-up points, unknown
//      value folded into the largest known group. Market cap is display-only. A book that
//      holds a fund gets NO estimate: the server looks through a fund's holdings and sector
//      weightings (ETF look-through), which this device does not have — showing nothing beats
//      showing a wrong number.
//    • v1 (`calculateV1`, kept for an older server or the server's kill switch) — the
//      evenness score: position 40 / sector 40 / market-cap 20 when market cap is a
//      measurable signal (≥2 buckets, ≥half the book priced), else position 50 / sector 50.
//
//  Bucketing mirrors the backend too: a coin is one "Crypto" slice in BOTH donuts and
//  never enters the equity size mix (the Tracking feed hands this mirror CoinGecko's cap
//  for a coin, which would otherwise file Dogecoin under "Large Cap"), and a placeholder
//  sector such as "N/A" folds into "Other" instead of becoming a bucket of its own —
//  the literal "N/A 0%" legend row a tester saw in 1.0 (8). The literal set below is
//  pinned against the backend's `PLACEHOLDER_TEXT` by test_ios_diversification_guards.py.
//  FMP's sector aliases ("Information Technology" → "Technology") are applied like the
//  server's `_normalize_sector`, so one sector never reads as two.
//

import Foundation

/// Shared thresholds for the diversification feature.
enum DiversificationThresholds {
    /// Minimum holdings required for a meaningful score (matches the backend
    /// `MIN_HOLDINGS`). Below this the card shows the "add at least N" hint.
    static let minimumHoldings = 2
    /// Below this many SCORED holdings the card adds a one-line "add more tickers" hint: a
    /// small book's verdict alone ("Highly concentrated") told the user nothing they could
    /// act on as DATA ENTRY (TestFlight 1.0 (7)). Strictly above `minimumHoldings`, which is
    /// the floor the score needs at all.
    static let smallBookHoldings = 5
}

/// The one informational line under the Diversification verdict.
///
/// Derived on the client, not sent by the server: the server's `message` is a neutral
/// descriptor by decision (June 2026 — every nudge was removed from the card), and the
/// inputs this needs are all client-side. The copy is a DATA-ENTRY instruction — what to
/// enter or add to the tracker — never a buy/sell/sector recommendation, because the
/// disclaimer three rows down says the card is not personalised investment advice.
/// `test_ios_diversification_guards.py` pins the vocabulary.
enum DiversificationHint {
    /// First match wins; nil when the card needs no hint.
    ///
    /// - `scoredHoldings`: what the score was computed over (server `holdings_count`,
    ///   or the calculator's `n` offline).
    /// - `enteredTickers`: tickers in the active group with shares or an amount entered.
    /// - `totalTickers`: tickers in the active group.
    static func make(scoredHoldings: Int, enteredTickers: Int, totalTickers: Int) -> String? {
        let gap = max(0, totalTickers - enteredTickers)
        let small = scoredHoldings < DiversificationThresholds.smallBookHoldings
        let holdingsNoun = scoredHoldings == 1 ? "holding" : "holdings"
        if small && gap > 0 {
            let others = gap == 1 ? "your other ticker" : "your other \(gap) tickers"
            return "Scored on \(scoredHoldings) \(holdingsNoun) — enter shares or an amount for \(others), or add more, to give the score more to measure."
        }
        if small {
            return "Scored on \(scoredHoldings) \(holdingsNoun) — add more tickers with shares or an amount to give the score more to measure."
        }
        if gap > 0 {
            let subject = gap == 1 ? "1 ticker isn't" : "\(gap) tickers aren't"
            let object = gap == 1 ? "it" : "them"
            return "\(subject) counted yet — enter shares or an amount to include \(object)."
        }
        return nil
    }
}

struct DiversificationCalculator {

    /// The label a coin gets in both donuts (backend `CRYPTO_BUCKET`).
    static let cryptoBucket = "Crypto"
    /// Strings that mean "unknown" and must never become a bucket (backend
    /// `PLACEHOLDER_TEXT`, lower-cased, trimmed). Deliberately WITHOUT "unknown", which
    /// is the size label emitted for a capless equity.
    static let placeholderText: Set<String> = [
        "", "n/a", "na", "n.a.", "none", "null", "nan", "-", "\u{2014}", "\u{2013}",
    ]

    /// Sector-donut bucket for one holding (v1): coin → "Crypto"; missing/placeholder →
    /// "Other"; an FMP alias → its canonical name (the server's `_sector_bucket`).
    static func sectorBucket(_ h: PortfolioHolding) -> String {
        if h.assetType == .crypto { return cryptoBucket }
        let sector = (h.sector ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if placeholderText.contains(sector.lowercased()) { return "Other" }
        return DiversificationBreadth.sectorAliases[sector] ?? sector
    }

    /// The KNOWN breadth group of one holding (v2, the server's `_v2_group` + crypto), or nil
    /// for unknown: a missing or placeholder sector, or a stated label that names one of the
    /// server's own slices ("Other", "Funds", "Bonds" …).
    static func breadthGroup(_ h: PortfolioHolding) -> String? {
        DiversificationBreadth.group(
            sector: h.sector, isCrypto: h.assetType == .crypto, placeholders: placeholderText
        )
    }

    /// Size-donut bucket: coin → "Crypto"; else the cap bucket, or "Unknown".
    static func sizeBucket(_ h: PortfolioHolding) -> String {
        if h.assetType == .crypto { return cryptoBucket }
        return capBucket(h.marketCap) ?? "Unknown"
    }

    /// A 0...1 weight as the 1-decimal percent the server sends (`round(weight * 100, 1)`).
    /// The card rounds THIS number to a whole percent (`DiversificationCard.shareText`), so
    /// the offline estimate must hand it the same one: a raw 40.46 read "40%" offline while
    /// the server's 40.5 read "41%" for the same holdings. Python's `round` (the exact binary
    /// value, ties to even) — `DiversificationBreadth.roundTenth`.
    static func wirePercent(_ weight: Double) -> Double {
        DiversificationBreadth.roundTenth(weight * 100.0)
    }

    /// The offline estimate on the server's scale. `scoringVersion` is the last live answer's
    /// `scoring_version` (nil or 1 = the v1 evenness score of an older server).
    ///
    /// nil below the minimum holdings, for a non-positive total, for a v2 book that holds a
    /// fund (look-through needs the server), and for a scale newer than this build knows.
    static func calculate(
        holdings: [PortfolioHolding],
        scoringVersion: Int? = DiversificationBreadth.scoringVersion
    ) -> DiversificationScore? {
        let version = scoringVersion ?? 1
        if version < DiversificationBreadth.scoringVersion {
            return calculateV1(holdings: holdings)
        }
        // A newer server scale than this build can reproduce: no estimate, never a wrong one.
        guard version == DiversificationBreadth.scoringVersion else { return nil }
        return calculateV2(holdings: holdings)
    }

    // MARK: - v2: fixed-scale breadth (mirrors the server's `_score_holdings_v2`)

    private static func calculateV2(holdings rawHoldings: [PortfolioHolding]) -> DiversificationScore? {
        // A fund counts through its listed holdings and sector weightings, which only the
        // server reads (ETF look-through). This device would score it as one opaque position
        // with an unknown sector — a far lower, wrong number. Withheld instead. Checked on
        // EVERY entered row, before the value filter: a fund this device cannot price (shares
        // with no last price) still holds value on the server, so scoring the rest would be
        // the same fund-blind number.
        guard !rawHoldings.contains(where: { $0.assetType == .etf }) else { return nil }
        // Finite, positive values only — the server's filter.
        let holdings = rawHoldings.filter { $0.marketValue.isFinite && $0.marketValue > 0 }
        let n = holdings.count
        let total = DiversificationBreadth.sortedSum(holdings.map { $0.marketValue })
        guard n > 0, total.isFinite, total > 0 else { return nil }

        let rows: [DiversificationBreadthRow] = holdings.map { h in
            DiversificationBreadthRow(ticker: h.ticker, value: h.marketValue, group: breadthGroup(h))
        }
        let book = DiversificationBreadth.exposures(fromRows: rows)
        guard book.exposures.positions.count >= DiversificationThresholds.minimumHoldings,
              let largestTicker = book.largestTicker else { return nil }
        let result = DiversificationBreadth.score(book.exposures)
        let subScores = v2SubScores(result, book: book, largestTicker: largestTicker)

        let rollup = DiversificationBreadth.rollup(display: DiversificationBreadth.display(of: book.exposures))
        let sectorAllocations: [SectorAllocation] = rollup.slices.map {
            SectorAllocation(name: $0.name, percentage: wirePercent($0.share))
        }
        let sectorRollup: [SectorAllocation] = (rollup.rolled ?? []).map {
            SectorAllocation(name: $0.name, percentage: wirePercent($0.share))
        }

        // Size donut (display only): every holding by its size bucket, summed ascending.
        var sizeShares: [String: [Double]] = [:]
        for h in holdings {
            sizeShares[sizeBucket(h), default: []].append(h.marketValue / total)
        }
        var sizeMap: [String: Double] = [:]
        for (name, shares) in sizeShares {
            sizeMap[name] = DiversificationBreadth.sortedSum(shares)
        }
        let marketcapAllocations: [SectorAllocation] = DiversificationBreadth.ranked(sizeMap).map {
            SectorAllocation(name: $0.name, percentage: wirePercent($0.share))
        }

        return DiversificationScore(
            score: result.score,
            zone: result.zone,
            effectiveHoldings: DiversificationBreadth.roundTenth(result.effectiveHoldings),
            message: result.message,
            sectorCount: book.exposures.knownGroups.values.filter { $0 > 0 }.count,
            subScores: subScores,
            sectorAllocations: sectorAllocations,
            marketcapAllocations: marketcapAllocations,
            holdingsCount: n,
            scoringVersion: DiversificationBreadth.scoringVersion,
            sectorRollup: sectorRollup
        )
    }

    /// The two v2 bars (one when no sector group is known), with the server's own labels and
    /// its code-owned reason lines (facts only — `portfolio_breadth.position_detail` /
    /// `sector_detail`).
    private static func v2SubScores(
        _ result: DiversificationBreadthResult,
        book: DiversificationBreadthBook,
        largestTicker: String
    ) -> [DiversificationSubScore] {
        let positionDetail = DiversificationBreadth.positionDetail(
            largestTicker: largestTicker,
            largestWeight: book.largestWeight,
            enteredPositions: book.enteredPositions,
            effectiveHoldings: result.effectiveHoldings,
            countingFundHoldings: false
        )
        var subScores: [DiversificationSubScore] = [
            DiversificationSubScore(
                key: DiversificationBreadth.positionKey,
                label: DiversificationBreadth.positionLabel,
                points: result.positionPoints,
                maxPoints: result.positionMax,
                zone: result.positionZone,
                detail: positionDetail
            ),
        ]
        if let points = result.sectorPoints, let maxPoints = result.sectorMax {
            let e = book.exposures
            subScores.append(DiversificationSubScore(
                key: DiversificationBreadth.sectorKey,
                label: DiversificationBreadth.sectorLabel,
                points: points,
                maxPoints: maxPoints,
                zone: result.sectorZone ?? DiversificationBreadth.zoneFloor,
                detail: DiversificationBreadth.sectorDetail(
                    known: e.knownGroups, unknown: e.unknown, excluded: e.excluded
                )
            ))
        }
        return subScores
    }

    // MARK: - v1: the evenness score (an older server, or the server's kill switch)

    /// The v1 estimate, kept verbatim. Returns `nil` below the minimum holdings or when the
    /// total value is non-positive.
    private static func calculateV1(holdings rawHoldings: [PortfolioHolding]) -> DiversificationScore? {
        // Drop zero/negative-value positions before weighting (mirrors backend
        // score_holdings): a failed price lookup can leave marketValue == 0,
        // which would inflate n and deflate the normalized-HHI denominators.
        let holdings = rawHoldings.filter { $0.marketValue > 0 }
        guard holdings.count >= DiversificationThresholds.minimumHoldings else {
            return nil
        }

        let totalValue = holdings.reduce(0.0) { $0 + $1.marketValue }
        guard totalValue > 0 else { return nil }

        var weighted = holdings
        for i in weighted.indices {
            weighted[i].weight = weighted[i].marketValue / totalValue
        }
        let weights = weighted.map { $0.weight }
        let n = weights.count

        // ── Per-dimension quality (0–100) ──────────────────────────────
        let positionQ = normalizedHHI(weights, n)

        var sectorWeights: [String: Double] = [:]
        for h in weighted {
            sectorWeights[sectorBucket(h), default: 0] += h.weight
        }
        let sectorQ = normalizedHHI(Array(sectorWeights.values), sectorWeights.count)

        // Market-cap mix (scored only over holdings with a known cap).
        var capWeights: [String: Double] = [:]
        var knownCapWeight = 0.0
        for h in weighted {
            // A coin never enters the equity size mix, whatever cap the feed carried for it.
            guard h.assetType != .crypto else { continue }
            if let bucket = capBucket(h.marketCap) {
                capWeights[bucket, default: 0] += h.weight
                knownCapWeight += h.weight
            }
        }
        // Only score market-cap MIX when it's a measurable signal: at least two
        // distinct buckets AND at least half the book priced (mirrors backend).
        // Gating on "any single holding has a cap" was non-monotonic (one cap
        // datum could drop the score) and unfairly capped a single-bucket
        // blue-chip book at 80.
        let marketcapAvailable = capWeights.count >= 2 && knownCapWeight >= 0.5
        let marketcapQ = marketcapAvailable
            ? normalizedHHI(capWeights.values.map { $0 / knownCapWeight }, capWeights.count)
            : 0.0

        // ── Additive points (budgets sum to 100; bars add up to the score) ──
        // Position Balance (normalized HHI) already captures single-name
        // concentration, so there's no separate concentration bar. Cap present
        // → 40/40/20; absent → 50/50.
        var budgets: [(key: String, label: String, quality: Double, max: Int)] = [
            ("position", "Position Balance", positionQ, marketcapAvailable ? 40 : 50),
            ("sector", "Sector Spread", sectorQ, marketcapAvailable ? 40 : 50),
        ]
        if marketcapAvailable {
            budgets.append(("marketcap", "Market-Cap Mix", marketcapQ, 20))
        }

        var subScores: [DiversificationSubScore] = []
        var total = 0
        for b in budgets {
            let pts = max(0, min(b.max, Int((b.quality / 100.0 * Double(b.max)).rounded())))
            total += pts
            let ratio = b.max > 0 ? Int((Double(pts) / Double(b.max) * 100).rounded()) : 0
            subScores.append(DiversificationSubScore(
                key: b.key, label: b.label, points: pts, maxPoints: b.max, zone: zone(for: ratio)
            ))
        }
        total = max(0, min(100, total))

        let hhi = weights.reduce(0.0) { $0 + $1 * $1 }
        let effectiveHoldings = hhi > 0 ? 1.0 / hhi : 0.0

        let sectorAllocations = sectorWeights
            .sorted { $0.value > $1.value }
            .map { SectorAllocation(name: $0.key, percentage: wirePercent($0.value)) }

        // Size donut: bucket every holding (coins as "Crypto", unknown caps as "Unknown").
        var capAlloc: [String: Double] = [:]
        for h in weighted {
            capAlloc[sizeBucket(h), default: 0] += h.weight
        }
        let marketcapAllocations = capAlloc
            .sorted { $0.value > $1.value }
            .map { SectorAllocation(name: $0.key, percentage: wirePercent($0.value)) }

        return DiversificationScore(
            score: total,
            zone: zone(for: total),
            effectiveHoldings: effectiveHoldings,
            message: message(for: total),
            sectorCount: sectorAllocations.count,
            subScores: subScores,
            sectorAllocations: sectorAllocations,
            marketcapAllocations: marketcapAllocations,
            holdingsCount: n
        )
    }

    // MARK: - Math helpers (v1, mirror the backend)

    /// Normalized HHI quality: 100 = perfectly even across the `n` buckets,
    /// 0 = fully concentrated in one.
    private static func normalizedHHI(_ weights: [Double], _ n: Int) -> Double {
        guard n > 1 else { return 0 }
        let hhi = weights.reduce(0.0) { $0 + $1 * $1 }
        let minHHI = 1.0 / Double(n)
        guard 1.0 - minHHI > 0 else { return 100 }
        let norm = (hhi - minHHI) / (1.0 - minHHI)
        return max(0.0, min(100.0, (1.0 - norm) * 100.0))
    }

    /// Market-cap bucket (USD cutoffs mirror the backend).
    private static func capBucket(_ marketCap: Double?) -> String? {
        guard let mc = marketCap, mc > 0 else { return nil }
        if mc >= 200_000_000_000 { return "Mega Cap" }
        if mc >= 10_000_000_000 { return "Large Cap" }
        if mc >= 2_000_000_000 { return "Mid Cap" }
        return "Small Cap"
    }

    private static func zone(for ratio: Int) -> String {
        switch ratio {
        case 70...:   return "green"
        case 40..<70: return "yellow"
        default:      return "red"
        }
    }

    private static func message(for score: Int) -> String {
        switch score {
        case 85...:   return "Excellent diversification"
        case 70..<85: return "Well diversified"
        case 55..<70: return "Moderately diversified"
        case 40..<55: return "Somewhat concentrated"
        default:      return "Highly concentrated"
        }
    }
}

// ── BREADTH-V2-PURE-BEGIN ─────────────────────────────────────────────────────────────────
// Foundation only, no app type, no logger: tests/test_ios_breadth_v2_vectors.py cuts out the
// lines between this marker and BREADTH-V2-PURE-END and runs them under `xcrun swift -`
// against backend/tests/data/portfolio_breadth_vectors_v2.json (main session, build slot).

/// One entered holding as the offline mirror sees it (`portfolio_breadth.BreadthRow`).
/// `group` = a known group (a sector or "Crypto"), nil = unknown; `excluded` = a named
/// non-equity slice ("Bonds" …), which wins over `group`.
nonisolated struct DiversificationBreadthRow: Sendable {
    let ticker: String
    let value: Double
    var group: String? = nil
    var excluded: String? = nil
}

/// What the score reads (`portfolio_breadth.BreadthExposures`). Values are shares of the
/// book at any positive scale.
nonisolated struct DiversificationBreadthExposures: Sendable {
    var positions: [String: Double]
    var knownGroups: [String: Double] = [:]
    var unknown: Double = 0
    var excluded: [String: Double] = [:]
}

/// Direct rows → exposures, plus the largest entered holding (`portfolio_breadth.DirectBook`).
nonisolated struct DiversificationBreadthBook: Sendable {
    let exposures: DiversificationBreadthExposures
    let largestTicker: String?
    let largestWeight: Double
    let enteredPositions: Int
}

/// The v2 score for one set of exposures (`portfolio_breadth.BreadthResult`).
nonisolated struct DiversificationBreadthResult: Sendable {
    let effectiveHoldings: Double
    /// nil when no sector group is known (the Sector Spread bar is omitted).
    let effectiveSectors: Double?
    let positionQualityMicro: Int
    let sectorQualityMicro: Int?
    let positionPoints: Int
    let positionMax: Int
    let sectorPoints: Int?
    let sectorMax: Int?
    let score: Int
    let message: String
    let zone: String
    let positionZone: String
    let sectorZone: String?
}

/// One named share of a whole (a donut slice before it is turned into a 0…100 percent).
nonisolated struct DiversificationBreadthSlice: Sendable {
    let name: String
    let share: Double
}

/// The Sector donut's slices with the smallest sectors rolled into one "Smaller sectors"
/// slice (`portfolio_lookthrough.rollup`). `rolled` = the slices folded in, nil when nothing
/// was folded.
nonisolated struct DiversificationBreadthRollup: Sendable {
    let slices: [DiversificationBreadthSlice]
    let rolled: [DiversificationBreadthSlice]?
}

/// Portfolio breadth score v2 — the exact mirror of backend/app/services/portfolio_breadth.py
/// (owner 2026-12-10: "Fixed-scale breadth (Recommended)", "20 holdings / 6 sectors, 60/40").
///
/// Every sum runs in ASCENDING order (`sortedSum`, an explicit loop) and every quality is
/// snapped to integer micro-units before the integer half-up points, so the server (glibc
/// `log`) and this device (Apple's libm) land on the same integers whatever order the
/// holdings arrive in. Names tie-break in Python's `str` order (code point by code point).
nonisolated enum DiversificationBreadth {
    static let scoringVersion = 2

    static let targetEffectiveHoldings: Double = 20.0
    static let targetEffectiveSectors: Double = 6.0
    /// Qualities are integers in [0, qualityScale] ("micro-units").
    static let qualityScale = 1_000_000

    static let positionKey = "position"
    static let sectorKey = "sector"
    static let positionLabel = "Holdings Spread"
    static let sectorLabel = "Sector Spread"
    static let positionBudget = 60
    static let sectorBudget = 40
    /// Holdings Spread's budget when no sector group is known (the Sector Spread bar is omitted).
    static let positionBudgetAlone = 100

    /// The five verdict strings and their lower bounds (unchanged from v1).
    static let messageBands: [(floor: Int, text: String)] = [
        (floor: 85, text: "Excellent diversification"),
        (floor: 70, text: "Well diversified"),
        (floor: 55, text: "Moderately diversified"),
        (floor: 40, text: "Somewhat concentrated"),
    ]
    static let messageFloor = "Highly concentrated"
    static let zoneBands: [(floor: Int, name: String)] = [
        (floor: 70, name: "green"),
        (floor: 40, name: "yellow"),
    ]
    static let zoneFloor = "red"

    /// The asset-class group a coin joins (the server's `CRYPTO_GROUP` / `CRYPTO_BUCKET`).
    static let cryptoGroup = "Crypto"
    /// Donut labels of the server's look-through (`portfolio_lookthrough`).
    static let otherLabel = "Other"
    static let fundBucket = "Funds"
    static let smallerSectors = "Smaller sectors"
    static let excludedBuckets: [String] = ["Bonds", "Commodities", "Currencies"]
    /// Labels a stated stock sector may never take — they name the server's own slices
    /// (`portfolio_lookthrough.RESERVED_LABELS`, lower-cased).
    static let reservedLabels: Set<String> = [
        "other", "funds", "smaller sectors", "bonds", "commodities", "currencies",
    ]
    /// Display rollup of the Sector donut: keep this many slices; any sector below the share
    /// rolls up too.
    static let rollupKeepSlices = 6
    static let rollupMinShare: Double = 0.03

    /// FMP's sector names → the canonical ones (the server's `_FMP_SECTOR_MAP`).
    static let sectorAliases: [String: String] = [
        "Technology": "Technology",
        "Information Technology": "Technology",
        "Healthcare": "Healthcare",
        "Health Care": "Healthcare",
        "Financial Services": "Financial Services",
        "Financials": "Financial Services",
        "Consumer Cyclical": "Consumer Cyclical",
        "Consumer Discretionary": "Consumer Cyclical",
        "Communication Services": "Communication Services",
        "Telecommunication Services": "Communication Services",
        "Industrials": "Industrials",
        "Consumer Defensive": "Consumer Defensive",
        "Consumer Staples": "Consumer Defensive",
        "Energy": "Energy",
        "Real Estate": "Real Estate",
        "Utilities": "Utilities",
        "Basic Materials": "Basic Materials",
        "Materials": "Basic Materials",
    ]

    // MARK: Arithmetic

    /// Σ xs added in ascending order — the same order as the server's `sorted_sum`.
    static func sortedSum(_ xs: [Double]) -> Double {
        var total = 0.0
        for x in xs.sorted() {
            total += x
        }
        return total
    }

    /// Schoolbook rounding (.5 goes UP) for a non-negative number (`round_half_up`).
    static func roundHalfUp(_ x: Double) -> Int {
        guard x.isFinite, abs(x) < 1e15 else { return 0 }
        return Int((x + 0.5).rounded(.down))
    }

    /// Python's `round(x, 1)`: the 1-decimal value nearest to the EXACT binary value, ties to
    /// even — which is what printf's "%.1f" computes. `(x * 10).rounded() / 10` is not it:
    /// 0.15 is stored as 0.1499…, so Python says 0.1 while ×10 lands on 1.5 and rounds up.
    static func roundTenth(_ x: Double) -> Double {
        guard x.isFinite else { return x }
        let text = String(format: "%.1f", x)
        return Double(text) ?? x
    }

    static func isFinitePositive(_ x: Double) -> Bool {
        x.isFinite && x > 0
    }

    /// Herfindahl-Hirschman Index Σ wᵢ², summed in ascending order.
    static func hhi(_ weights: [Double]) -> Double {
        sortedSum(weights.map { $0 * $0 })
    }

    /// 1 / HHI — how many equal parts the weights behave like (0 for no weight).
    static func effectiveCount(_ weights: [Double]) -> Double {
        let h = hhi(weights)
        return h > 0 ? 1.0 / h : 0.0
    }

    /// ln(n) / ln(target) in micro-units, clamped to [0, qualityScale]; 0 for n <= 1 and for a
    /// non-finite n. Snapped with floor(q * scale + 0.5), as the server does.
    static func qualityMicro(_ n: Double, target: Double) -> Int {
        guard n.isFinite, n > 1.0 else { return 0 }
        let q: Double = log(n) / log(target)
        let micro: Double = (q * Double(qualityScale) + 0.5).rounded(.down)
        guard micro.isFinite else { return 0 }
        let clamped: Double = Swift.max(0.0, Swift.min(Double(qualityScale), micro))
        return Int(clamped)
    }

    /// Integer half-up: round(q / scale * budget) with no float in the step.
    static func points(_ qMicro: Int, budget: Int) -> Int {
        (qMicro * budget + qualityScale / 2) / qualityScale
    }

    /// round_half_up(earned / maxPoints * 100) in integers (0 when maxPoints is 0).
    static func ratioPct(_ earned: Int, of maxPoints: Int) -> Int {
        guard maxPoints > 0 else { return 0 }
        return (200 * earned + maxPoints) / (2 * maxPoints)
    }

    /// Colour band for a 0…100 ratio.
    static func zone(_ ratio: Int) -> String {
        for band in zoneBands where ratio >= band.floor {
            return band.name
        }
        return zoneFloor
    }

    /// The neutral verdict for a 0…100 score (no advice).
    static func message(_ score: Int) -> String {
        for band in messageBands where score >= band.floor {
            return band.text
        }
        return messageFloor
    }

    // MARK: Ordering (Python's)

    /// Python's `str` order: code point by code point.
    static func codepointLess(_ a: String, _ b: String) -> Bool {
        let left: [UInt32] = a.unicodeScalars.map { $0.value }
        let right: [UInt32] = b.unicodeScalars.map { $0.value }
        return left.lexicographicallyPrecedes(right)
    }

    /// Largest share first, ties by name — the server's `key=lambda kv: (-kv[1], kv[0])`.
    static func ranksBefore(_ a: DiversificationBreadthSlice, _ b: DiversificationBreadthSlice) -> Bool {
        if a.share != b.share { return a.share > b.share }
        return codepointLess(a.name, b.name)
    }

    /// The positive entries of a map, largest first, ties by name.
    static func ranked(_ map: [String: Double]) -> [DiversificationBreadthSlice] {
        var slices: [DiversificationBreadthSlice] = []
        for (name, share) in map where share > 0 {
            slices.append(DiversificationBreadthSlice(name: name, share: share))
        }
        slices.sort { ranksBefore($0, $1) }
        return slices
    }

    /// The known group weights with `unknown` added to the LARGEST known group (ties by name):
    /// the HHI maximum over every way the unknown value could really be split, so the sector
    /// score never overstates breadth. With no known group: [unknown] when positive, else [].
    static func pessimisticSectorWeights(known: [String: Double], unknown: Double) -> [Double] {
        var top: DiversificationBreadthSlice? = nil
        for (name, w) in known {
            let candidate = DiversificationBreadthSlice(name: name, share: w)
            if let current = top, !ranksBefore(candidate, current) { continue }
            top = candidate
        }
        guard let topName = top?.name else {
            return unknown > 0 ? [unknown] : []
        }
        var out: [Double] = []
        for (name, w) in known {
            out.append(name == topName ? w + unknown : w)
        }
        return out
    }

    /// The KNOWN group of a holding's stated sector (the server's `_v2_group`, plus "Crypto"
    /// for a coin), or nil for unknown: a missing or placeholder sector (`placeholders` =
    /// `DiversificationCalculator.placeholderText`), or a stated label naming one of the
    /// server's own slices ("Other", "Funds", "Bonds" …). FMP aliases map to one name.
    static func group(sector raw: String?, isCrypto: Bool, placeholders: Set<String>) -> String? {
        if isCrypto { return cryptoGroup }
        let sector = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if placeholders.contains(sector.lowercased()) { return nil }
        let name = sectorAliases[sector] ?? sector
        if name.isEmpty || reservedLabels.contains(name.lowercased()) { return nil }
        return name
    }

    /// The key a holding is merged under: upper-cased, class-share punctuation unified
    /// (BRK.B ↔ BRK-B, BRK/B).
    static func positionKey(_ ticker: String) -> String {
        ticker.trimmingCharacters(in: .whitespacesAndNewlines)
            .uppercased()
            .replacingOccurrences(of: ".", with: "-")
            .replacingOccurrences(of: "/", with: "-")
    }

    // MARK: Detail lines (facts only, never advice)

    /// A 0…1 weight as a whole-number percent that never overstates (`pct_text`).
    static func pctText(_ weight: Double, isWhole: Bool) -> String {
        let p = roundTenth(weight * 100.0)
        if p >= 99.5 && !isWhole { return ">99%" }
        if weight > 0 && p < 0.5 { return "<1%" }
        return "\(roundHalfUp(p))%"
    }

    /// "4.2" below 10, "27" from 10 (`effective_text`).
    static func effectiveText(_ eff: Double) -> String {
        var text = eff >= 10 ? String(format: "%.0f", eff) : String(format: "%.1f", eff)
        if text.hasSuffix(".0") {
            text.removeLast(2)
        }
        return text
    }

    /// "Largest: NVDA 31% · weighted like 4.2 equal-size holdings" (`position_detail`).
    static func positionDetail(
        largestTicker: String,
        largestWeight: Double,
        enteredPositions: Int,
        effectiveHoldings: Double,
        countingFundHoldings: Bool
    ) -> String {
        let eff = effectiveText(effectiveHoldings)
        let noun = eff == "1" ? "holding" : "holdings"
        let share = pctText(largestWeight, isWhole: enteredPositions <= 1)
        let tail = countingFundHoldings ? ", counting fund holdings" : ""
        return "Largest: \(largestTicker) \(share) · weighted like \(eff) equal-size \(noun)\(tail)"
    }

    static func joinNames(_ names: [String]) -> String {
        guard names.count > 1 else { return names.joined() }
        return names.dropLast().joined(separator: ", ") + " and " + (names.last ?? "")
    }

    /// The Sector Spread reason line, or nil when no group is known (`sector_detail`). The
    /// percent is the RAW share of the whole book — never the pessimistically folded one.
    static func sectorDetail(known rawKnown: [String: Double], unknown rawUnknown: Double,
                             excluded rawExcluded: [String: Double]) -> String? {
        let known = rawKnown.filter { isFinitePositive($0.value) }
        guard !known.isEmpty else { return nil }
        let unknown = isFinitePositive(rawUnknown) ? rawUnknown : 0.0
        let excluded = rawExcluded.filter { isFinitePositive($0.value) }
        var allValues: [Double] = Array(known.values)
        allValues.append(unknown)
        allValues.append(contentsOf: excluded.values)
        let total = sortedSum(allValues)
        let rankedKnown = ranked(known)
        guard let top = rankedKnown.first else { return nil }
        if rankedKnown.count == 1 && unknown == 0.0 && excluded.isEmpty {
            return "All of the value is in \(top.name)"
        }
        var parts: [String] = ["\(top.name) holds \(pctText(top.share / total, isWhole: false)) of value"]
        if rankedKnown.count >= 2 {
            let noun = known[cryptoGroup] != nil ? "groups" : "sectors"
            parts.append("\(rankedKnown.count) \(noun)")
        }
        if unknown > 0.0 {
            parts.append("sector unknown for \(pctText(unknown / total, isWhole: false))")
        }
        if !excluded.isEmpty {
            let names: [String] = ranked(excluded).map { $0.name }
            let share = sortedSum(Array(excluded.values)) / total
            parts.append("\(joinNames(names)) \(pctText(share, isWhole: false)) not counted")
        }
        return parts.joined(separator: " · ")
    }

    // MARK: Exposures → score

    /// The v2 score for one set of exposures (no I/O, order-independent) — `score_breadth`.
    static func score(_ e: DiversificationBreadthExposures) -> DiversificationBreadthResult {
        let pos: [Double] = e.positions.values.filter { isFinitePositive($0) }
        let pTotal = sortedSum(pos)
        let nEff: Double = pTotal > 0 ? effectiveCount(pos.map { $0 / pTotal }) : 0.0
        let qPos = qualityMicro(nEff, target: targetEffectiveHoldings)

        let known = e.knownGroups.filter { isFinitePositive($0.value) }
        let unknown = isFinitePositive(e.unknown) ? e.unknown : 0.0
        var qSec: Int? = nil
        var secPts: Int? = nil
        var secMax: Int? = nil
        var effSectors: Double? = nil
        var posMax = positionBudgetAlone
        if !known.isEmpty {
            let folded = pessimisticSectorWeights(known: known, unknown: unknown)
            let sTotal = sortedSum(folded)
            let sEff = effectiveCount(folded.map { $0 / sTotal })
            let q = qualityMicro(sEff, target: targetEffectiveSectors)
            qSec = q
            posMax = positionBudget
            secMax = sectorBudget
            secPts = points(q, budget: sectorBudget)
            effSectors = sEff
        }
        let posPts = points(qPos, budget: posMax)
        let total = posPts + (secPts ?? 0)
        var sectorZone: String? = nil
        if let s = secPts, let m = secMax, m != 0 {
            sectorZone = zone(ratioPct(s, of: m))
        }
        return DiversificationBreadthResult(
            effectiveHoldings: nEff,
            effectiveSectors: effSectors,
            positionQualityMicro: qPos,
            sectorQualityMicro: qSec,
            positionPoints: posPts,
            positionMax: posMax,
            sectorPoints: secPts,
            sectorMax: secMax,
            score: total,
            message: message(total),
            zone: zone(total),
            positionZone: zone(ratioPct(posPts, of: posMax)),
            sectorZone: sectorZone
        )
    }

    // MARK: Direct rows → exposures

    /// Rows of one position key merged into one (values summed ascending). The merged row
    /// keeps the display ticker and classification of its largest member (ties: the smaller
    /// ticker; full ties: the first) — `merge_rows`.
    static func mergeRows(_ rows: [DiversificationBreadthRow]) -> [DiversificationBreadthRow] {
        var byKey: [String: [DiversificationBreadthRow]] = [:]
        for r in rows where isFinitePositive(r.value) {
            byKey[positionKey(r.ticker), default: []].append(r)
        }
        let keys: [String] = byKey.keys.sorted { codepointLess($0, $1) }
        var merged: [DiversificationBreadthRow] = []
        for key in keys {
            let members = byKey[key] ?? []
            guard var lead = members.first else { continue }
            for m in members.dropFirst() where leadsBefore(m, lead) {
                lead = m
            }
            merged.append(DiversificationBreadthRow(
                ticker: displayTicker(lead.ticker),
                value: sortedSum(members.map { $0.value }),
                group: lead.group,
                excluded: lead.excluded
            ))
        }
        return merged
    }

    /// `(-value, ticker)` strictly before — the first of a full tie stays the lead.
    private static func leadsBefore(_ a: DiversificationBreadthRow, _ b: DiversificationBreadthRow) -> Bool {
        if a.value != b.value { return a.value > b.value }
        return codepointLess(displayTicker(a.ticker), displayTicker(b.ticker))
    }

    private static func displayTicker(_ ticker: String) -> String {
        ticker.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
    }

    /// Direct holdings → exposures + the largest entered holding (`exposures_from_rows`).
    static func exposures(fromRows rows: [DiversificationBreadthRow]) -> DiversificationBreadthBook {
        let merged = mergeRows(rows)
        let total = sortedSum(merged.map { $0.value })
        var positions: [String: [Double]] = [:]
        var known: [String: [Double]] = [:]
        var excluded: [String: [Double]] = [:]
        var unknown: [Double] = []
        for r in merged {
            let w = r.value / total
            positions[positionKey(r.ticker), default: []].append(w)
            if let slice = r.excluded, !slice.isEmpty {
                excluded[slice, default: []].append(w)
            } else if let group = r.group, !group.isEmpty {
                known[group, default: []].append(w)
            } else {
                unknown.append(w)
            }
        }
        var largest: DiversificationBreadthRow? = nil
        for r in merged {
            if let current = largest, !leadsBefore(r, current) { continue }
            largest = r
        }
        return DiversificationBreadthBook(
            exposures: DiversificationBreadthExposures(
                positions: positions.mapValues { sortedSum($0) },
                knownGroups: known.mapValues { sortedSum($0) },
                unknown: sortedSum(unknown),
                excluded: excluded.mapValues { sortedSum($0) }
            ),
            largestTicker: largest?.ticker,
            largestWeight: largest.map { $0.value / total } ?? 0.0,
            enteredPositions: merged.count
        )
    }

    // MARK: The Sector donut (display only — the score reads the full map)

    /// The full Sector map of a direct-only book: the known groups, "Other" for the unknown
    /// value, the named non-equity slices (`build_book`'s `display`).
    static func display(of e: DiversificationBreadthExposures) -> [String: Double] {
        var map: [String: Double] = [:]
        for (name, w) in e.knownGroups where isFinitePositive(w) {
            map[name] = w
        }
        if isFinitePositive(e.unknown) {
            map[otherLabel] = e.unknown
        }
        for (name, w) in e.excluded where isFinitePositive(w) {
            map[name] = w
        }
        return map
    }

    /// Every sector after the 6th slice, or under 3 %, rolls into one "Smaller sectors" slice
    /// — only when at least two would go. "Other", "Funds", "Crypto" and the non-equity
    /// slices never roll (they mean something else). `portfolio_lookthrough.rollup`.
    static func rollup(display: [String: Double]) -> DiversificationBreadthRollup {
        let rankedSlices = ranked(display)
        var rolled: [DiversificationBreadthSlice] = []
        let neverRolled: Set<String> = Set([otherLabel, fundBucket, cryptoGroup, smallerSectors] + excludedBuckets)
        for (index, slice) in rankedSlices.enumerated() {
            let small: Bool = index >= rollupKeepSlices || slice.share < rollupMinShare
            if small && !neverRolled.contains(slice.name) {
                rolled.append(slice)
            }
        }
        guard rolled.count >= 2 else {
            return DiversificationBreadthRollup(slices: rankedSlices, rolled: nil)
        }
        let gone: Set<String> = Set(rolled.map { $0.name })
        var kept: [DiversificationBreadthSlice] = rankedSlices.filter { !gone.contains($0.name) }
        kept.append(DiversificationBreadthSlice(name: smallerSectors, share: sortedSum(rolled.map { $0.share })))
        kept.sort { ranksBefore($0, $1) }
        return DiversificationBreadthRollup(slices: kept, rolled: rolled)
    }
}
// ── BREADTH-V2-PURE-END ───────────────────────────────────────────────────────────────────
