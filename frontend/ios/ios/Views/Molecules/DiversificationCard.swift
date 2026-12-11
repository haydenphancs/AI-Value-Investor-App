//
//  DiversificationCard.swift
//  ios
//
//  Molecule: Portfolio diversification card.
//  One overall "Diversification" bar with its score → an optional one-line hint →
//  breakdown donut (Sector / Size; ranked bars when one bucket holds almost everything) →
//  where the value sits (concentration) → what could be seen inside the funds (score v2) →
//  additive point-bars whose points add up to the score, each with a factual line on why it
//  sits there.
//
//  Score v2 (`scoringVersion` 2, 2026-12-10): two bars, "Holdings Spread" (/60, or /100 when no
//  sector is known) and "Sector Spread" (/40); company size is a display-only donut tab. The
//  bars are drawn as the server sends them, so they always add up to the total. A v1 answer
//  (`scoringVersion` nil, three bars) renders exactly as before: every v2 line below is gated
//  on `usesBreadthScale`. v2 also brings the "Smaller sectors" slice (its members listed under
//  the donut — never "Other", which means a sector that is NOT KNOWN), the ETF look-through
//  lines and a short "How this score works" sheet.
//
//  Every line here DESCRIBES the holdings entered. None says what to buy, sell or change.
//

import SwiftUI

struct DiversificationCard: View {
    let score: DiversificationScore
    var coverageNote: String? = nil
    /// One informational line under the score row — "Scored on 2 holdings — add more
    /// tickers…" — derived on the client by `DiversificationHint` (TestFlight 1.0 (7):
    /// "add something like 'need to add new tickers'"). Nil when the book is large enough
    /// and fully entered. A plain caption, never advice and never a button: the "Edit
    /// holdings" link sits directly under the card.
    var hint: String? = nil
    /// "Not counted: AMD, SMCI +4" — the tickers the score left out, named (server statuses).
    var uncountedLine: String? = nil

    @State private var breakdown: Breakdown = .sector
    /// The "How this score works" sheet (score v2 only).
    @State private var showsMethodology = false

    /// Category colours for the breakdown. Deliberately NO gain/loss green or red: a sector is
    /// not good or bad, and a red "Crypto" slice read as a warning. Pairwise distinct in light
    /// AND dark (`neutral` is `caution`, the same #F59E0B as `cautionGraphic` in dark, so it is
    /// not here); test_ios_diversification_guards.py measures every pair in both modes.
    private static let palette: [Color] = [
        AppColors.primaryGraphic,
        AppColors.accentGraphic,
        AppColors.alertPurple,
        AppColors.cautionGraphic,
        AppColors.alertOrange,
        AppColors.accentYellow,
        AppColors.growthSectorGray,
    ]

    /// The colour of bucket `index` (largest first). Buckets past the palette share its last,
    /// gray entry — "the rest" — rather than wrapping round to a bigger bucket's hue, which
    /// would make two slices of the donut indistinguishable.
    static func paletteColor(_ index: Int) -> Color {
        palette[min(max(index, 0), palette.count - 1)]
    }

    /// Above this share one bucket is the whole picture: a donut of one ring and a hairline
    /// says nothing, so the buckets are listed as ranked bars instead.
    static let lopsidedShare: Double = 90

    enum Breakdown: String, CaseIterable {
        case sector = "Sector"
        case size = "Size"
    }

    /// Segment height of the Sector / Size picker: the height `RecentActivitiesTabSelector`'s
    /// segments come out at (a `bodyEmphasis` line ≈ 18pt + 2 × `AppSpacing.sm`), so the two
    /// in-card selectors read as one family. Pinned by test_ios_tap_target_guards.py.
    static let segmentMinHeight: CGFloat = 18 + 2 * AppSpacing.sm
    /// The picker's outer track: a segment plus the 2pt inset on each side (`.padding(2)`
    /// below). Pins the GeometryReader in `breakdownSection` to exactly that height.
    static let pickerTrackHeight: CGFloat = segmentMinHeight + 2 * 2

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            overallSection

            divider
            breakdownSection

            if let concentration = score.concentration {
                divider
                concentrationSection(concentration)
            }

            if let lookThrough = shownLookThrough {
                divider
                LookThroughSummaryView(lookThrough: lookThrough, holdingsCount: score.holdingsCount)
            }

            if !score.subScores.isEmpty {
                divider
                pointBars
            }
        }
        .padding(AppSpacing.lg)
        .cardSurface(cornerRadius: AppCornerRadius.large)
        .sheet(isPresented: $showsMethodology) {
            DiversificationMethodologySheet()
        }
        // A widget or push tap tears down what this card presented (PresentationReset).
        .onPresentationReset {
            showsMethodology = false
        }
    }

    /// The look-through block: a v2 answer about a book that holds a fund. Never offline (the
    /// estimate cannot see inside a fund) and never from a v1 answer.
    private var shownLookThrough: PortfolioLookThrough? {
        guard score.usesBreadthScale, !score.isOfflineEstimate,
              let lookThrough = score.lookThrough, !lookThrough.funds.isEmpty else { return nil }
        return lookThrough
    }

    // MARK: - Overall (bar + score + coverage + hint)

    private var overallSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            HStack(spacing: AppSpacing.sm) {
                Text("Diversification")
                    .font(AppTypography.headingSmall)
                    .foregroundColor(AppColors.textPrimary)
                Spacer()
                Text(score.message)
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundColor(zoneColor(score.zone))
            }

            GradientProgressBar(
                progress: score.progressValue,
                height: 10,
                gradientColors: [zoneColor(score.zone), zoneColor(score.zone).opacity(0.6)]
            )

            HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
                // Total = sum of the bars' points, colored by zone.
                // Matches the whale card's "$162K" amount (bodySmallEmphasis).
                Text("\(score.score)/100")
                    .font(AppTypography.bodySmallEmphasis)
                    .foregroundColor(zoneColor(score.zone))
                if let coverageNote {
                    Spacer(minLength: AppSpacing.sm)
                    Text(coverageNote)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                }
            }

            if let freshness = freshnessText {
                HStack(spacing: AppSpacing.xxs) {
                    if score.isOfflineEstimate {
                        Image(systemName: "wifi.slash")
                            .font(AppTypography.iconXS)
                            .accessibilityHidden(true)
                    }
                    Text(freshness)
                        .font(AppTypography.caption)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .foregroundColor(AppColors.textMuted)
            }

            if let hint {
                Text(hint)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }

            if let uncountedLine {
                Text(uncountedLine)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    /// "Estimate · offline" for the on-device stand-in; "As of 2:03 PM" for a server answer.
    private var freshnessText: String? {
        if score.isOfflineEstimate {
            return "Estimate · offline — from the last prices on this device"
        }
        guard let computedAt = score.computedAt else { return nil }
        let calendar = Calendar.current
        if calendar.isDateInToday(computedAt) {
            return "As of \(computedAt.formatted(date: .omitted, time: .shortened))"
        }
        return "As of \(computedAt.formatted(.dateTime.month(.abbreviated).day()))"
    }

    // MARK: - Breakdown (donut or ranked bars + switcher)

    private var breakdownSection: some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            if availableBreakdowns.count > 1 {
                // Half the card's content width, centred (developer's call: the full-width
                // track read as heavy for a two-word choice). A GeometryReader pinned to the
                // picker's own height so it reports the width without claiming the card's
                // remaining height; the inner frame spans the full width so the half-width
                // track centres inside it.
                GeometryReader { geo in
                    breakdownPicker
                        .frame(width: geo.size.width / 2)
                        .frame(maxWidth: .infinity)
                }
                .frame(height: Self.pickerTrackHeight)
            }
            let shown = allocations(for: activeBreakdown)
            let texts = Self.percentTexts(shown.map(\.percentage))
            if Self.isLopsided(shown) {
                rankedBars(shown, texts: texts)
            } else {
                DonutChartView(
                    segments: segments(for: shown),
                    lineWidth: 20,
                    showLabels: true,
                    valueTexts: texts
                )
                .frame(maxWidth: .infinity)
            }
            let notes: [String] = Self.breakdownNotes(
                activeBreakdown, shown: shown, rollup: score.sectorRollup,
                breadthScale: score.usesBreadthScale
            )
            if !notes.isEmpty {
                breakdownNotesList(notes)
            }
        }
    }

    /// The breakdown's plain-word footnotes (`breakdownNotes`), one caption line each.
    private func breakdownNotesList(_ notes: [String]) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.xxs) {
            ForEach(notes, id: \.self) { note in
                Text(note)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    private var breakdownPicker: some View {
        HStack(spacing: 0) {
            ForEach(availableBreakdowns, id: \.self) { option in
                let isActive = option == activeBreakdown
                Button {
                    breakdown = option
                } label: {
                    // A Button hit-tests its label's frame, and the 11pt caption plus 4pt
                    // of padding gave ~21pt to tap — reported from TestFlight 1.0 (6) as
                    // hard to hit. `.hitSlop()` cannot help on a Button (slop is clipped to
                    // the label frame), so the frame itself grows to the SAME height as the
                    // app's other in-card selectors (`RecentActivitiesTabSelector`: a
                    // bodyEmphasis line plus 2 × AppSpacing.sm) — the developer's call over
                    // the 44pt HIG figure, which read as oversized beside them. minHeight,
                    // never a fixed height, because captionEmphasis scales 1.4x with
                    // Dynamic Type. The fill comes AFTER the frame so the active pill spans
                    // the whole target, and the shape last so the whole segment, not just
                    // its glyphs, is live.
                    Text(option.rawValue)
                        .font(AppTypography.captionEmphasis)
                        .foregroundColor(isActive ? AppColors.textOnAccent : AppColors.textSecondary)
                        .frame(maxWidth: .infinity, minHeight: Self.segmentMinHeight)
                        .background(isActive ? AppColors.primaryFill : Color.clear)
                        .cornerRadius(AppCornerRadius.medium)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                // VoiceOver announced the active segment by colour only.
                .accessibilityAddTraits(isActive ? [.isSelected] : [])
            }
        }
        .padding(2)
        .background(AppColors.cardBackgroundLight)
        .cornerRadius(AppCornerRadius.medium)
    }

    /// One bucket holds more than `lopsidedShare`: each bucket as a labelled bar, largest first.
    private func rankedBars(_ allocations: [SectorAllocation], texts: [String]) -> some View {
        let total = allocations.reduce(0) { $0 + max(0, $1.percentage) }
        let ranked = allocations.indices.sorted {
            allocations[$0].percentage == allocations[$1].percentage
                ? $0 < $1 : allocations[$0].percentage > allocations[$1].percentage
        }
        return VStack(alignment: .leading, spacing: AppSpacing.sm) {
            ForEach(ranked, id: \.self) { index in
                let allocation = allocations[index]
                VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                    HStack(spacing: AppSpacing.sm) {
                        Text(allocation.name)
                            .font(AppTypography.bodySmall)
                            .foregroundColor(AppColors.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: AppSpacing.sm)
                        Text(index < texts.count ? texts[index] : "")
                            .font(AppTypography.bodySmallEmphasis)
                            .foregroundColor(AppColors.textPrimary)
                    }
                    GradientProgressBar(
                        progress: total > 0 ? max(0, allocation.percentage) / total : 0,
                        height: 6,
                        gradientColors: [Self.paletteColor(index),
                                         Self.paletteColor(index).opacity(0.6)]
                    )
                }
                .accessibilityElement(children: .combine)
            }
        }
    }

    // MARK: - Concentration (where the value sits)

    private func concentrationSection(_ c: PortfolioConcentration) -> some View {
        let count = score.holdingsCount ?? 0
        // "The whole" is decided by the donut's SLICE count, never `sectorCount`: on score v2
        // that counts KNOWN groups only, so Technology 99.7% beside a 0.3% "Other" slice has
        // sectorCount 1 and would read "100%" next to a donut showing two slices. (On v1 the
        // two counts were equal, so v1 reads exactly as before.)
        let sectorIsWhole = score.sectorAllocations.count <= 1
        return VStack(alignment: .leading, spacing: AppSpacing.sm) {
            Text("Concentration")
                .font(AppTypography.captionEmphasis)
                .foregroundColor(AppColors.textSecondary)
            concentrationRow("Largest holding", "\(c.largestTicker) · \(Self.shareText(c.largestPct, isWhole: count <= 1))")
            // A top-3 / top-5 line only says something when the book is bigger than that.
            if count > 3 {
                concentrationRow("Top 3 holdings", Self.shareText(c.top3Pct, isWhole: false))
            }
            if count > 5 {
                concentrationRow("Top 5 holdings", Self.shareText(c.top5Pct, isWhole: false))
            }
            if !c.topSectorIndustries.isEmpty {
                // An industry's share is of the WHOLE book (schemas/tracking.py), like the
                // sector's: it is "the whole" only when the sector is the whole book AND it is
                // the sector's one industry. Otherwise 99.7 would read "100%" under a sector
                // that reads ">99%".
                let industryIsWhole = sectorIsWhole && c.topSectorIndustries.count == 1
                let parts = c.topSectorIndustries.prefix(3).map {
                    "\($0.name) \(Self.shareText($0.percentage, isWhole: industryIsWhole))"
                }
                let more = c.topSectorIndustries.count > 3 ? " +\(c.topSectorIndustries.count - 3)" : ""
                VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                    Text("Inside \(c.topSector) (\(Self.shareText(c.topSectorPct, isWhole: sectorIsWhole)) of value)")
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                    Text(parts.joined(separator: " · ") + more)
                        .font(AppTypography.bodySmall)
                        .foregroundColor(AppColors.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                    if let scope = Self.industriesScopeNote(topSector: c.topSector,
                                                            lookThrough: shownLookThrough,
                                                            breadthScale: score.usesBreadthScale) {
                        Text(scope)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textMuted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .accessibilityElement(children: .combine)
            }
        }
    }

    private func concentrationRow(_ label: String, _ value: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
            Text(label)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
            Spacer(minLength: AppSpacing.sm)
            Text(value)
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textPrimary)
                .multilineTextAlignment(.trailing)
        }
        .accessibilityElement(children: .combine)
    }

    // MARK: - Point bars (each contributes points to the whole)

    /// The server's bars, as sent (v2: Holdings Spread and, when a sector is known, Sector
    /// Spread; v1: three), so they always add up to the total above.
    private var pointBars: some View {
        VStack(spacing: AppSpacing.md) {
            ForEach(score.subScores) { sub in
                PointBar(
                    label: sub.label,
                    progress: sub.progressValue,
                    pointsText: sub.pointsText,
                    color: zoneColor(sub.zone),
                    detail: sub.detail,
                    accessibilityPoints: "\(sub.points) of \(sub.maxPoints) points"
                )
            }
            if score.usesBreadthScale {
                methodologyButton
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    /// Opens `DiversificationMethodologySheet`. The hit frame is the in-card target height
    /// (`segmentMinHeight`), never a fixed height, so it grows with Dynamic Type.
    private var methodologyButton: some View {
        Button {
            showsMethodology = true
        } label: {
            HStack(spacing: AppSpacing.xxs) {
                Image(systemName: "info.circle")
                    .font(AppTypography.iconXS)
                    .accessibilityHidden(true)
                Text("How this score works")
                    .font(AppTypography.captionEmphasis)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .foregroundColor(AppColors.primaryBlue)
            .frame(minHeight: Self.segmentMinHeight)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityHint("Explains how the diversification score is worked out")
    }

    // MARK: - Helpers

    private var divider: some View {
        Rectangle()
            .fill(AppColors.textMuted.opacity(0.15))
            .frame(height: 1)
    }

    private func allocations(for breakdown: Breakdown) -> [SectorAllocation] {
        switch breakdown {
        case .sector: return score.sectorAllocations
        case .size:   return score.marketcapAllocations
        }
    }

    private var availableBreakdowns: [Breakdown] {
        Breakdown.allCases.filter { !allocations(for: $0).isEmpty }
    }

    /// The selected breakdown if it has data, else the first available one.
    private var activeBreakdown: Breakdown {
        availableBreakdowns.contains(breakdown) ? breakdown : (availableBreakdowns.first ?? .sector)
    }

    private func segments(for allocations: [SectorAllocation]) -> [DonutChartSegment] {
        allocations.enumerated().map { index, allocation in
            DonutChartSegment(
                value: allocation.percentage,
                color: Self.paletteColor(index),
                label: allocation.name
            )
        }
    }

    /// Ranked bars when one of two or more buckets holds more than `lopsidedShare` percent.
    static func isLopsided(_ allocations: [SectorAllocation]) -> Bool {
        let values = allocations.map { max(0, $0.percentage) }
        let total = values.reduce(0, +)
        guard allocations.count > 1, total > 0, total.isFinite,
              let top = values.max() else { return false }
        return top / total * 100 > lopsidedShare
    }

    /// Whole-percent labels for a set of shares that belong together. Each value is rounded
    /// ON ITS OWN by `shareText` — the same half-up rule as every other percent on the card
    /// and the server's reason lines — so a bucket never reads "41%" in the legend and "40%"
    /// in the line above it (largest-remainder rounding did exactly that; review round 2).
    /// The labels may add to 99 or 101; that is the honest cost of one rule everywhere.
    ///
    /// Every LISTED bucket holds value — the server lists a bucket only when its weight is
    /// above zero — so a 0 here is a sliver its 1-decimal rounding took to 0.0 (a $50 coin
    /// beside $300k of stock): it reads "<1%" and counts as a slice, so the big one reads
    /// ">99%". A malformed value (NaN, negative) reads "—"; a set with no value above zero
    /// is malformed as a whole and reads "—" throughout.
    static func percentTexts(_ values: [Double]) -> [String] {
        guard values.contains(where: { $0.isFinite && $0 > 0 }) else { return values.map { _ in "—" } }
        let slices = values.filter { $0.isFinite && $0 >= 0 }.count
        return values.map { shareText($0, isWhole: slices <= 1) }
    }

    /// One LISTED share (0…100) as text, half up like the server's `_pct_text`, which rounds
    /// the same 1-decimal number this receives: "<1%" for a sliver (0.0 included: a listed
    /// share holds value), ">99%" for anything short of the whole, "—" when malformed.
    ///
    /// 99.5 and up is decided BEFORE the `Int` conversion: it rounds to 100 either way, and a
    /// malformed huge value (1e300 from a bad row) must read ">99%", never trap in `Int(_:)`.
    static func shareText(_ pct: Double, isWhole: Bool) -> String {
        guard pct.isFinite, pct >= 0 else { return "—" }
        if pct < 0.5 { return "<1%" }
        if pct >= 99.5 { return isWhole ? "100%" : ">99%" }
        let rounded = Int((pct + 0.5).rounded(.down))
        if rounded >= 100 && !isWhole { return ">99%" }
        return "\(min(rounded, 100))%"
    }

    /// The plain-word footnotes under the breakdown (score v2 only; a v1 answer gets none, so
    /// it renders exactly as before):
    ///   * Sector tab — what the "Smaller sectors" slice holds (`sector_rollup`), that "Other"
    ///     is value whose sector is NOT KNOWN (never the small sectors), and that a "Funds"
    ///     slice is funds shown whole.
    ///   * Size tab — that size is shown but not scored, and that the "Funds" slice is every
    ///     fund together (`_v2_size_bucket`: a fund's own cap is not an equity size).
    static func breakdownNotes(
        _ breakdown: Breakdown, shown: [SectorAllocation], rollup: [SectorAllocation],
        breadthScale: Bool
    ) -> [String] {
        guard breadthScale else { return [] }
        let names: Set<String> = Set(shown.map(\.name))
        var notes: [String] = []
        switch breakdown {
        case .sector:
            if names.contains(DiversificationBreadth.smallerSectors),
               let line = smallerSectorsLine(rollup) {
                notes.append(line)
            }
            if names.contains(DiversificationBreadth.otherLabel) {
                notes.append("Other: value whose sector is not known.")
            }
            if names.contains(DiversificationBreadth.fundBucket) {
                notes.append("Funds: funds shown whole, not split by sector.")
            }
        case .size:
            notes.append("Company size is shown for reference and is not scored.")
            if names.contains(DiversificationBreadth.fundBucket) {
                notes.append("Funds: all funds together, not sorted by company size.")
            }
        }
        return notes
    }

    /// Score v2: the top sector's share counts value seen inside funds (look-through), but the
    /// industries listed under it come from directly held stocks only — a fund's holdings carry
    /// no industry here (`_concentration_v2`). Without this line, "Inside Technology (44% of
    /// value)" over "Consumer Electronics 20%" leaves the other 24 points unexplained. Said
    /// only when some of the TOP sector's share really came through a fund; nil on a v1
    /// answer, offline (no look-through) and when no fund was split by sector.
    static let industriesScopeText = "Industries cover directly held stocks only, not holdings inside funds."

    static func industriesScopeNote(
        topSector: String, lookThrough: PortfolioLookThrough?, breadthScale: Bool
    ) -> String? {
        guard breadthScale, let lookThrough, lookThrough.sectorsSplit else { return nil }
        let viaFunds: Bool = lookThrough.sectorViaFunds.contains { share in
            share.name == topSector && share.percentage.isFinite && share.percentage > 0
        }
        return viaFunds ? industriesScopeText : nil
    }

    /// "Smaller sectors: Utilities 2% · Materials <1%" — the members of the rolled-up slice,
    /// each a share of the whole book (0…100), in the server's order. Nil when none is named.
    static func smallerSectorsLine(_ rollup: [SectorAllocation]) -> String? {
        let parts: [String] = rollup.compactMap { member in
            let name = member.name.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !name.isEmpty else { return nil }
            return "\(name) \(shareText(member.percentage, isWhole: false))"
        }
        guard !parts.isEmpty else { return nil }
        return "\(DiversificationBreadth.smallerSectors): " + parts.joined(separator: " · ")
    }

    private func zoneColor(_ zone: String) -> Color {
        switch zone {
        case "green":  return AppColors.bullish
        case "yellow": return AppColors.alertOrange
        case "red":    return AppColors.bearish
        default:       return AppColors.neutral
        }
    }
}

// MARK: - Point Bar

private struct PointBar: View {
    let label: String
    let progress: Double
    let pointsText: String
    let color: Color
    var detail: String? = nil
    var accessibilityPoints: String = ""

    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xxs) {
            if dynamicTypeSize.isAccessibilitySize {
                // Fixed label / points columns cannot hold accessibility sizes: stack them.
                HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
                    labelText
                    Spacer(minLength: AppSpacing.sm)
                    pointsLabel
                }
                bar
            } else {
                // The points column is at LEAST 44 pt and grows to its text: score v2's
                // "57/100" / "100/100" (Holdings Spread alone) is wider than 44 pt from the
                // xLarge text size up, and a fixed column cut or wrapped it mid-number. The bar
                // is the flexible child, so it gives up the width.
                HStack(spacing: AppSpacing.sm) {
                    labelText
                        .frame(width: 120, alignment: .leading)
                    bar
                    pointsLabel
                        .frame(minWidth: 44, alignment: .trailing)
                }
            }
            if let detail {
                Text(detail)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label)
        .accessibilityValue([accessibilityPoints, detail ?? ""].filter { !$0.isEmpty }.joined(separator: ". "))
    }

    private var labelText: some View {
        Text(label)
            .font(AppTypography.caption)
            .foregroundColor(AppColors.textMuted)
    }

    /// "NN/MM" on ONE line at its full width, in both layouts: a number never wraps or
    /// truncates (the label column and the bar give way instead).
    private var pointsLabel: some View {
        Text(pointsText)
            .font(AppTypography.captionEmphasis)
            .foregroundColor(AppColors.textSecondary)
            .lineLimit(1)
            .fixedSize(horizontal: true, vertical: false)
    }

    private var bar: some View {
        GradientProgressBar(
            progress: progress,
            height: 6,
            gradientColors: [color, color.opacity(0.5)]
        )
    }
}

#Preview {
    ScrollView {
        VStack(spacing: AppSpacing.lg) {
            DiversificationCard(score: DiversificationScore.sampleData)
            DiversificationCard(
                score: DiversificationScore.sampleServerAnswer,
                coverageNote: "Based on 7 of 9 tickers",
                hint: DiversificationHint.make(scoredHoldings: 7, enteredTickers: 8, totalTickers: 9),
                uncountedLine: "Not counted: SMCI, AMD"
            )
            DiversificationCard(score: DiversificationScore.sampleLopsided)
        }
        .padding()
    }
    .background(AppColors.background)
}

#Preview("Score v2: look-through, smaller sectors, unknown sector") {
    let subScores: [DiversificationSubScore] = [
        DiversificationSubScore(key: "position", label: "Holdings Spread", points: 49, maxPoints: 60,
                                zone: "green", detail: "Largest: MSFT 12% · weighted like 11.8 equal-size holdings"),
        DiversificationSubScore(key: "sector", label: "Sector Spread", points: 33, maxPoints: 40,
                                zone: "green", detail: "Technology holds 30% of value · 8 sectors · sector unknown for 6%"),
    ]
    let sectors: [SectorAllocation] = [
        SectorAllocation(name: "Technology", percentage: 30),
        SectorAllocation(name: "Healthcare", percentage: 18),
        SectorAllocation(name: "Financial Services", percentage: 15),
        SectorAllocation(name: "Energy", percentage: 12),
        SectorAllocation(name: "Industrials", percentage: 11),
        SectorAllocation(name: "Smaller sectors", percentage: 8),
        SectorAllocation(name: "Other", percentage: 6),
    ]
    let rollup: [SectorAllocation] = [
        SectorAllocation(name: "Utilities", percentage: 4.1),
        SectorAllocation(name: "Real Estate", percentage: 2.6),
        SectorAllocation(name: "Basic Materials", percentage: 1.3),
    ]
    let score = DiversificationScore(
        score: 82, zone: "green", effectiveHoldings: 11.8, message: "Well diversified",
        sectorCount: 8, subScores: subScores, sectorAllocations: sectors,
        marketcapAllocations: [
            SectorAllocation(name: "Mega Cap", percentage: 64),
            SectorAllocation(name: "Large Cap", percentage: 36),
        ],
        holdingsCount: 14, computedAt: Date(), scoringVersion: 2, sectorRollup: rollup
    )
    // AAPL 20 / VOO 60 / BND 20: Technology's 44% is 20 direct + 24 through VOO, while its
    // industries list AAPL alone — the card says industries cover direct stocks only.
    var withFunds: DiversificationScore = DiversificationScore.sampleLookThrough
    withFunds.concentration = PortfolioConcentration(
        largestTicker: "VOO", largestPct: 60, top3Pct: 100, top5Pct: 100,
        topSector: "Technology", topSectorPct: 44,
        topSectorIndustries: [NamedShare(name: "Consumer Electronics", percentage: 20)]
    )
    return ScrollView {
        VStack(spacing: AppSpacing.lg) {
            DiversificationCard(score: score)
            DiversificationCard(score: withFunds)
        }
        .padding()
    }
    .background(AppColors.background)
}
