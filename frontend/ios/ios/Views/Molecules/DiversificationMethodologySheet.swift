//
//  DiversificationMethodologySheet.swift
//  ios
//
//  Molecule: "How this score works" (opened from the info button under the Diversification
//  card's bars; score v2 only). One `DiversificationScore` in — the card's own, so the sheet
//  always describes the answer on the card — and two parts out:
//
//    * "Your portfolio": the detail the 1.04-shaped card no longer draws (owner 2026-12-11:
//      "we can put all the detail like largest holding and inside technology 46%... inside the
//      how this score works"). Each bar's reason line (the server's `detail`, or the offline
//      estimate's identical line), where the value sits (Concentration), what could be seen
//      inside the funds (`LookThroughSummaryView`, a server answer only), and what the chart's
//      "Smaller sectors" / "Other" / "Funds" slices hold. Only what the answer carries is
//      drawn: the offline estimate has no concentration and no look-through, and an answer
//      with none of it shows no "Your portfolio" part at all.
//    * "The method", fixed: full marks at about 20 equal-size holdings and about 6 equal-size
//      sectors (owner 2026-12-10: "20 holdings / 6 sectors, 60/40"), company size is shown but
//      not scored, funds are looked through to their top holdings and sector weightings where
//      the data allows, and the score is descriptive only. The numbers are the server's
//      (`portfolio_breadth.py`: TARGET_EFFECTIVE_HOLDINGS, TARGET_EFFECTIVE_SECTORS,
//      POSITION_BUDGET, SECTOR_BUDGET), pinned to them by tests/test_ios_insights_v2_ui_guards.py.
//
//  Every percent goes through `DiversificationCard.shareText`, the card's one rounding rule.
//  No word here tells anyone what to hold or change.
//

import SwiftUI

struct DiversificationMethodologySheet: View {
    /// The card's CURRENT score (never a copy the card kept): a newer answer redraws the open
    /// sheet with it.
    let score: DiversificationScore

    @Environment(\.dismiss) private var dismiss

    /// One titled paragraph of the explanation.
    struct Point: Identifiable {
        var id: String { title }
        let title: String
        let body: String
    }

    static let portfolioTitle = "Your portfolio"
    static let methodTitle = "The method"
    static let barsTitle = "Score bars"
    static let chartNotesTitle = "On the chart"

    static let intro = "The score describes how the value you entered is spread. It runs from 0 to 100 and is the sum of the bars on the card."

    static let points: [Point] = [
        Point(
            title: "Holdings Spread · up to 60 points",
            body: "Measures how many holdings the value is spread across, weighting each one by its share of value. Full points at about 20 holdings of equal size."
        ),
        Point(
            title: "Sector Spread · up to 40 points",
            body: "Measures the same spread across sectors, with crypto counted as one group. Full points at about 6 sectors of equal size. Value whose sector is not known counts with the largest sector, and bond, commodity and currency funds are left out of this part. When no sector is known, Holdings Spread carries all 100 points."
        ),
        Point(
            title: "Company size",
            body: "Shown on the Size tab for reference only. It is not part of the score."
        ),
        Point(
            title: "Funds",
            body: "Where the data is available, a fund is looked through to its sector weightings and its top listed holdings. The rest of the fund counts as one more holding. A fund that cannot be broken down is shown whole and counts as one holding."
        ),
        Point(
            title: "Descriptive only",
            body: "The score describes the holdings you entered. It is educational and is not personalized investment advice."
        ),
    ]

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: AppSpacing.lg) {
                    if hasPortfolioPart {
                        portfolioPart
                    }
                    sectionTitle(Self.methodTitle)
                    Text(Self.intro)
                        .font(AppTypography.body)
                        .foregroundColor(AppColors.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                    ForEach(Self.points) { point in
                        pointView(point)
                    }
                }
                .padding(AppSpacing.lg)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .background(AppColors.background)
            .navigationTitle("How this score works")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") {
                        dismiss()
                    }
                    .foregroundColor(AppColors.primaryBlue)
                }
            }
        }
    }

    // MARK: - Your portfolio

    /// True when the answer carries anything for "Your portfolio" to show.
    private var hasPortfolioPart: Bool {
        if !Self.reasonRows(score.subScores).isEmpty { return true }
        if score.concentration != nil { return true }
        if shownLookThrough != nil { return true }
        return !shownChartNotes.isEmpty
    }

    @ViewBuilder
    private var portfolioPart: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xs) {
            sectionTitle(Self.portfolioTitle)
            if score.isOfflineEstimate {
                caption(DiversificationCard.offlineEstimateText)
            }
        }
        let reasons = Self.reasonRows(score.subScores)
        if !reasons.isEmpty {
            partCard {
                reasonsSection(reasons)
            }
        }
        if let concentration = score.concentration {
            partCard {
                concentrationSection(concentration)
            }
        }
        if let lookThrough = shownLookThrough {
            partCard {
                LookThroughSummaryView(lookThrough: lookThrough, holdingsCount: score.holdingsCount)
            }
        }
        let notes = shownChartNotes
        if !notes.isEmpty {
            partCard {
                chartNotesSection(notes)
            }
        }
    }

    /// The bars that carry a reason line, in the server's order. A bar with no line (an older
    /// server, the v1 offline estimate) or a blank one is left out, never drawn empty.
    static func reasonRows(_ subScores: [DiversificationSubScore]) -> [DiversificationSubScore] {
        subScores.filter { sub in
            guard let detail = sub.detail else { return false }
            return !detail.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
    }

    /// Each bar's name over its reason line ("Holdings Spread" / "Largest: NVDA 31% · weighted
    /// like 5 equal-size holdings"), the line the card's bar used to carry.
    private func reasonsSection(_ rows: [DiversificationSubScore]) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            partTitle(Self.barsTitle)
            ForEach(rows) { sub in
                VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                    Text(sub.label)
                        .font(AppTypography.bodySmallEmphasis)
                        .foregroundColor(AppColors.textPrimary)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(sub.detail ?? "")
                        .font(AppTypography.bodySmall)
                        .foregroundColor(AppColors.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .accessibilityElement(children: .combine)
            }
        }
    }

    /// The look-through block: a v2 answer about a book that holds a fund. Never offline (the
    /// estimate cannot see inside a fund) and never from a v1 answer.
    private var shownLookThrough: PortfolioLookThrough? {
        guard score.usesBreadthScale, !score.isOfflineEstimate,
              let lookThrough = score.lookThrough, !lookThrough.funds.isEmpty else { return nil }
        return lookThrough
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
            partTitle("Concentration")
            concentrationRow("Largest holding", "\(c.largestTicker) · \(DiversificationCard.shareText(c.largestPct, isWhole: count <= 1))")
            // A top-3 / top-5 line only says something when the book is bigger than that.
            if count > 3 {
                concentrationRow("Top 3 holdings", DiversificationCard.shareText(c.top3Pct, isWhole: false))
            }
            if count > 5 {
                concentrationRow("Top 5 holdings", DiversificationCard.shareText(c.top5Pct, isWhole: false))
            }
            if !c.topSectorIndustries.isEmpty {
                // An industry's share is of the WHOLE book (schemas/tracking.py), like the
                // sector's: it is "the whole" only when the sector is the whole book AND it is
                // the sector's one industry. Otherwise 99.7 would read "100%" under a sector
                // that reads ">99%".
                let industryIsWhole = sectorIsWhole && c.topSectorIndustries.count == 1
                // One line per industry (owner 2026-12-12), the largest first as the server
                // sorts them; past `industryRowLimit` the rest are counted, never dropped silently.
                let shownIndustries = Array(c.topSectorIndustries.prefix(Self.industryRowLimit))
                let hiddenIndustries = c.topSectorIndustries.count - shownIndustries.count
                VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                    Text("Inside \(c.topSector) (\(DiversificationCard.shareText(c.topSectorPct, isWhole: sectorIsWhole)) of value)")
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                    ForEach(Array(shownIndustries.enumerated()), id: \.offset) { _, industry in
                        industryRow(industry.name,
                                    DiversificationCard.shareText(industry.percentage, isWhole: industryIsWhole))
                    }
                    if hiddenIndustries > 0 {
                        Text("+\(hiddenIndustries) more")
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textMuted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if let scope = Self.industriesScopeNote(topSector: c.topSector,
                                                            lookThrough: shownLookThrough,
                                                            breadthScale: score.usesBreadthScale) {
                        Text(scope)
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textMuted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .accessibilityElement(children: .combine)
            }
        }
    }

    /// The most industries listed under the top sector, one per line.
    static let industryRowLimit = 5

    /// One industry under "Inside <sector>": a step quieter than the concentration rows above.
    private func industryRow(_ name: String, _ share: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
            Text(name)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: AppSpacing.sm)
            Text(share)
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.trailing)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func concentrationRow(_ label: String, _ value: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
            Text(label)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: AppSpacing.sm)
            Text(value)
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textPrimary)
                .multilineTextAlignment(.trailing)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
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

    // MARK: - On the chart (what the card's slices hold)

    private var shownChartNotes: [String] {
        Self.chartNotes(sectors: score.sectorAllocations, sizes: score.marketcapAllocations,
                        rollup: score.sectorRollup, breadthScale: score.usesBreadthScale)
    }

    /// What the card's donut slices hold, in plain words (score v2 only; a v1 answer gets
    /// none). Each note is said only when its slice is on the chart:
    ///   * Sector chart — what the "Smaller sectors" slice holds (`sector_rollup`), that "Other"
    ///     is value whose sector is NOT KNOWN (never the small sectors), and that a "Funds"
    ///     slice is funds shown whole.
    ///   * Size chart — that the "Funds" slice is every fund together (`_v2_size_bucket`: a
    ///     fund's own cap is not an equity size).
    /// "Company size is not scored" stays on the card, under the Size tab.
    static func chartNotes(
        sectors: [SectorAllocation], sizes: [SectorAllocation], rollup: [SectorAllocation],
        breadthScale: Bool
    ) -> [String] {
        guard breadthScale else { return [] }
        let sectorNames: Set<String> = Set(sectors.map(\.name))
        let sizeNames: Set<String> = Set(sizes.map(\.name))
        var notes: [String] = []
        if sectorNames.contains(DiversificationBreadth.smallerSectors),
           let line = smallerSectorsLine(rollup) {
            notes.append(line)
        }
        if sectorNames.contains(DiversificationBreadth.otherLabel) {
            notes.append("Other: value whose sector is not known.")
        }
        if sectorNames.contains(DiversificationBreadth.fundBucket) {
            notes.append("Funds: funds shown whole, not split by sector.")
        }
        if sizeNames.contains(DiversificationBreadth.fundBucket) {
            notes.append("Funds: all funds together, not sorted by company size.")
        }
        return notes
    }

    /// "Smaller sectors: Utilities 2% · Materials <1%" — the members of the rolled-up slice,
    /// each a share of the whole book (0…100), in the server's order. Nil when none is named.
    static func smallerSectorsLine(_ rollup: [SectorAllocation]) -> String? {
        let parts: [String] = rollup.compactMap { member in
            let name = member.name.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !name.isEmpty else { return nil }
            return "\(name) \(DiversificationCard.shareText(member.percentage, isWhole: false))"
        }
        guard !parts.isEmpty else { return nil }
        return "\(DiversificationBreadth.smallerSectors): " + parts.joined(separator: " · ")
    }

    private func chartNotesSection(_ notes: [String]) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.xs) {
            partTitle(Self.chartNotesTitle)
            ForEach(notes, id: \.self) { note in
                caption(note)
            }
        }
    }

    // MARK: - Building blocks

    private func sectionTitle(_ text: String) -> some View {
        Text(text)
            .font(AppTypography.headingSmall)
            .foregroundColor(AppColors.textPrimary)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityAddTraits(.isHeader)
    }

    /// A part's small heading inside its card, styled like the look-through block's own title.
    private func partTitle(_ text: String) -> some View {
        Text(text)
            .font(AppTypography.captionEmphasis)
            .foregroundColor(AppColors.textSecondary)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityAddTraits(.isHeader)
    }

    private func caption(_ text: String) -> some View {
        Text(text)
            .font(AppTypography.caption)
            .foregroundColor(AppColors.textMuted)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// One part of "Your portfolio" on its own card, like the method paragraphs below it.
    private func partCard<Content: View>(@ViewBuilder _ content: () -> Content) -> some View {
        content()
            .padding(AppSpacing.lg)
            .frame(maxWidth: .infinity, alignment: .leading)
            .cardSurface(cornerRadius: AppCornerRadius.large)
    }

    private func pointView(_ point: Point) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.xs) {
            Text(point.title)
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityAddTraits(.isHeader)
            Text(point.body)
                .font(AppTypography.bodySmall)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(AppSpacing.lg)
        .frame(maxWidth: .infinity, alignment: .leading)
        .cardSurface(cornerRadius: AppCornerRadius.large)
    }
}

#Preview("Server answer") {
    DiversificationMethodologySheet(score: DiversificationScore.sampleServerAnswer)
}

#Preview("Funds looked through") {
    // AAPL 20 / VOO 60 / BND 20: Technology's 44% is 20 direct + 24 through VOO, while its
    // industries list AAPL alone — the sheet says industries cover direct stocks only.
    var withFunds: DiversificationScore = DiversificationScore.sampleLookThrough
    withFunds.concentration = PortfolioConcentration(
        largestTicker: "VOO", largestPct: 60, top3Pct: 100, top5Pct: 100,
        topSector: "Technology", topSectorPct: 44,
        topSectorIndustries: [NamedShare(name: "Consumer Electronics", percentage: 20)]
    )
    return DiversificationMethodologySheet(score: withFunds)
}

#Preview("Offline estimate") {
    DiversificationMethodologySheet(score: DiversificationScore.sampleLopsided)
}
