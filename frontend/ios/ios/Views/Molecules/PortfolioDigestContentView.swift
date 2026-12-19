//
//  PortfolioDigestContentView.swift
//  ios
//
//  Molecules: one generated weekly summary (`PortfolioDigestBodyDTO`), drawn in two places since
//  2026-12-18 (owner: "move the Snapshot rating to the Snapshot card", "use one title only"):
//    * `PortfolioDigestContentView` — the movers, inside `PortfolioDigestSection`'s "Weekly Top
//      Movers" card;
//    * `PortfolioRatingChangesView` — the rating changes, "Recent changes", at the foot of
//      `PortfolioSnapshotsCard`.
//  No network, no app state.
//
//  What is drawn, and from where (contract: backend/app/schemas/portfolio_digest.py):
//    * each section's text — its Insight: the movers, one or two sentences Cay AI wrote about
//      the week's moves; the rating changes, sentences the server's code wrote, picked and ordered
//      by Cay AI; both shown as sent (the server checked them);
//    * each section's `ai_label` (`shownAILabel`) — the server's own label, "Insight", drawn
//      with the spark icon by `AIInsightLabel` at the top of the Insight box (owner 2026-12-13:
//      "the spark icon and "Insight" only ... for both");
//    * the headline — "" since the two-part summary (2026-12-12); an older cached body's one is
//      still marked by the label;
//    * the rows — values rendered by the server's CODE; a mover's reason line is Cay AI's
//      checked sentence, the server's sector line or its fixed "No news found …" line;
//    * the notes, and the older week a comparison used (`subtitle`) — code-owned server text;
//      the titles are the app's own (`PortfolioDigestCopy`), the server's are not drawn.
//  No disclaimer of its own (owner 2026-12-13: remove "educational only, ... Details", "we
//  already have it below it"): the host, `PortfolioInsightsSection`, draws its Data Disclaimer
//  (with the Details link) under both cards in the same branch, so a summary is never
//  shown without one. The body still decodes `disclaimer` (the schema's field). While the card
//  shows anything Cay AI wrote or chose (`showsAIWriting`) it says so through
//  `PortfolioDigestAIShownKey`, and the host adds "AI-written parts may contain errors." to
//  that Data Disclaimer (owner 2026-12-13: "yes. add it").
//  A mover's value is coloured ONLY by the sign of its `change_pct` as rendered to one decimal
//  (`PortfolioDigestRowDTO.renderedSign`); a Snapshot point's ONLY by its `trend`
//  (`PortfolioDigestInk`). Nothing is ever coloured, ranked or hidden from the model's picks.
//
//  Layout (owner 2026-12-18, "the UI is very boring" → the approved drawing):
//    * Both open with their Insight in its own inset box, right under the title.
//    * Movers: one row each — the company's logo (a plain icon when it has none, never letters:
//      "why "CW" or "PL" here?"), the ticker and the % on one line, the reason under them. No bar
//      ("seems not relate. we should remove it").
//    * Rating changes: every CHANGED rating is a full-width inset row with "Moderate → Solid" on
//      its right, so one change or five always line up. The unchanged ones are one quiet line of
//      names: their levels are the star rows just above.
//

import SwiftUI

struct PortfolioDigestContentView: View {
    let digest: PortfolioDigestBodyDTO

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xl) {
            if !digest.headline.isEmpty {
                headline
            }
            movers
            Text(digest.footerText)
                .font(AppTypography.labelSmall)
                .foregroundColor(AppColors.textMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .preference(key: PortfolioDigestAIShownKey.self, value: digest.showsAIWriting)
    }

    /// The movers' Insight, rows and note. Their title is the card's own ("Weekly Top Movers").
    @ViewBuilder
    private var movers: some View {
        if let section = digest.section(.movers), section.hasContent {
            let rows: [PortfolioDigestRowDTO] = section.shownRows
            VStack(alignment: .leading, spacing: AppSpacing.sm) {
                PortfolioDigestInsight(section: section)
                if !rows.isEmpty {
                    VStack(alignment: .leading, spacing: AppSpacing.md) {
                        ForEach(Array(rows.enumerated()), id: \.offset) { index, row in
                            if index > 0 {
                                Divider().overlay(AppColors.divider)
                            }
                            PortfolioDigestMoverRow(row: row)
                        }
                    }
                    .padding(.top, AppSpacing.xs)
                }
                if let note = section.note {
                    PortfolioDigestQuietText(note)
                }
            }
        } else {
            PortfolioDigestQuietText(PortfolioDigestCopy.noMovers)
        }
    }

    private var headline: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xs) {
            AIInsightLabel(
                text: PortfolioDigestCopy.aiLabel,
                font: AppTypography.captionEmphasis,
                iconFont: AppTypography.iconXS
            )
            Text(digest.headline)
                .font(AppTypography.bodyEmphasis)
                .foregroundColor(AppColors.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

/// True while a drawn summary shows something Cay AI wrote or chose. Read by
/// `PortfolioInsightsSection` to add the AI line to its Data Disclaimer; false (the default)
/// whenever no summary is drawn, so the line goes away with the card.
struct PortfolioDigestAIShownKey: PreferenceKey {
    static let defaultValue: Bool = false
    static func reduce(value: inout Bool, nextValue: () -> Bool) {
        value = value || nextValue()
    }
}

/// The card's ONLY gain / loss decisions. Each takes the fact it inks and nothing else, so no
/// text — a value, a reason, the Insight — can ever pick a colour.
private enum PortfolioDigestInk {
    /// A mover: the sign of its `change_pct` as rendered ("0.0%" is neither a gain nor a loss).
    static func mover(sign: Int) -> Color {
        if sign > 0 { return AppColors.gain }
        if sign < 0 { return AppColors.loss }
        return AppColors.textPrimary
    }

    /// A Snapshot point's new level: its direction since the last summary.
    static func rating(_ trend: PortfolioDigestTrend?) -> Color {
        switch trend {
        case .up: return AppColors.gain
        case .down: return AppColors.loss
        case .same, nil: return AppColors.textPrimary
        }
    }

    /// The same direction for the level marks (shapes, so the graphic tokens).
    static func mark(_ trend: PortfolioDigestTrend?) -> Color {
        switch trend {
        case .up: return AppColors.gainGraphic
        case .down: return AppColors.lossGraphic
        case .same, nil: return AppColors.textMuted
        }
    }
}

/// A title with a quiet line on its right ("Weekly Top Movers" … "Dec 7 – Dec 11"); the line drops
/// under the title when the two do not fit side by side (a long line, large text).
struct PortfolioDigestHeading: View {
    let title: String
    let trailing: String?
    var titleFont: Font = AppTypography.bodyEmphasis
    /// What VoiceOver says for the quiet line when its text alone is not enough.
    var trailingSpoken: String?

    var body: some View {
        Group {
            if let trailing {
                ViewThatFits(in: .horizontal) {
                    HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
                        titleText.fixedSize(horizontal: true, vertical: false)
                        Spacer(minLength: AppSpacing.sm)
                        trailingText(trailing).fixedSize(horizontal: true, vertical: false)
                    }
                    VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                        titleText
                        trailingText(trailing)
                    }
                }
            } else {
                titleText
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }

    private var titleText: some View {
        Text(title)
            .font(titleFont)
            .foregroundColor(AppColors.textPrimary)
    }

    private func trailingText(_ text: String) -> some View {
        Text(text)
            .font(AppTypography.labelSmall)
            .foregroundColor(AppColors.textMuted)
            .accessibilityLabel(trailingSpoken ?? text)
    }
}

/// "Recent changes": how the five ratings moved between the last two weekly summaries (owner
/// 2026-12-18), at the foot of `PortfolioSnapshotsCard`. The week sits beside the title because the
/// star rows above are read live, and a rating can move again before the next Saturday.
struct PortfolioRatingChangesView: View {
    let changes: PortfolioRatingChanges

    var body: some View {
        let section: PortfolioDigestSectionDTO = changes.section
        let uncompared: [PortfolioDigestRowDTO] = section.listedUncomparedRows
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            PortfolioDigestHeading(title: PortfolioDigestCopy.changesTitle, trailing: changes.periodText)
                .padding(.bottom, AppSpacing.xxs)
            if let stale = changes.staleNote {
                PortfolioDigestQuietText(stale)
            }
            PortfolioDigestInsight(section: section)
            ForEach(Array(section.changedRows.enumerated()), id: \.offset) { _, row in
                PortfolioDigestChangedRatingRow(row: row)
            }
            if let rest = section.unmovedText {
                PortfolioDigestQuietText(rest)
                    .padding(.top, AppSpacing.xs)
            }
            if !uncompared.isEmpty {
                PortfolioDigestUncomparedList(rows: uncompared)
            }
            if let note = changes.note {
                PortfolioDigestQuietText(note)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// The rating changes of the summary on screen, handed up to `PortfolioInsightsSection`, which
/// gives them to the Snapshots card; nil (the default) whenever no summary is drawn.
struct PortfolioRatingChangesKey: PreferenceKey {
    static let defaultValue: PortfolioRatingChanges? = nil
    static func reduce(value: inout PortfolioRatingChanges?, nextValue: () -> PortfolioRatingChanges?) {
        value = value ?? nextValue()
    }
}

/// A quiet line of small print: a note, a footnote, the names that did not move.
private struct PortfolioDigestQuietText: View {
    let text: String

    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text)
            .font(AppTypography.labelSmall)
            .foregroundColor(AppColors.textMuted)
            .fixedSize(horizontal: false, vertical: true)
    }
}

/// The section's Insight: the spark label over the text, in an inset box of its own. A section
/// with AI-written reasons but no text keeps the label alone, above its rows.
/// Text never comes without a label (`shownAILabel`), so the one test covers both.
private struct PortfolioDigestInsight: View {
    let section: PortfolioDigestSectionDTO

    var body: some View {
        if let label = section.shownAILabel {
            box(label: label, text: section.shownText)
        }
    }

    @ViewBuilder
    private func box(label: String, text: String?) -> some View {
        if let text {
            VStack(alignment: .leading, spacing: AppSpacing.xs) {
                mark(label)
                Text(text)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                    .lineSpacing(AppSpacing.xxs)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .portfolioDigestInset()
        } else {
            mark(label)
        }
    }

    private func mark(_ label: String) -> some View {
        AIInsightLabel(
            text: label,
            font: AppTypography.labelSmallEmphasis,
            iconFont: AppTypography.iconXS
        )
    }
}

/// One mover: the logo, the ticker and its move on one line, the reason under them.
private struct PortfolioDigestMoverRow: View {
    let row: PortfolioDigestRowDTO

    var body: some View {
        HStack(alignment: .top, spacing: AppSpacing.md) {
            CompanyLogoView(ticker: row.ticker ?? row.label, size: 36, fallbackSymbol: "building.2")
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
                    Text(row.label)
                        .foregroundColor(AppColors.textPrimary)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: AppSpacing.sm)
                    Text(row.value)
                        .foregroundColor(PortfolioDigestInk.mover(sign: row.renderedSign))
                        .fixedSize()
                }
                // The reason line's own size, in bold (owner 2026-12-18: "down a bit").
                .font(AppTypography.bodySmallEmphasis)
                if let detail = row.detail {
                    Text(detail)
                        .font(AppTypography.bodySmall)
                        .foregroundColor(AppColors.textSecondary)
                        .lineSpacing(AppSpacing.xxs)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .accessibilityElement(children: .combine)
    }
}

/// The rating rows' text: the sizes the Snapshots card's own rows use just above them (owner
/// 2026-12-18: "use the same font size as the snapshot").
private enum PortfolioDigestRatingFont {
    static var name: Font { AppTypography.bodySmall }
    static var level: Font { AppTypography.captionEmphasis }
    static var oldLevel: Font { AppTypography.caption }
}

/// One CHANGED Snapshot rating, the full width of the card: the direction, the name over its
/// five level marks, and "Moderate → Solid" on the right (the old level quiet, the new inked).
private struct PortfolioDigestChangedRatingRow: View {
    let row: PortfolioDigestRowDTO

    private static let arrowWidth: CGFloat = 14

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .center, spacing: AppSpacing.sm) {
                // Fixed: side by side only when both fit on ONE line each, else the stack below.
                nameAndMarks.fixedSize(horizontal: true, vertical: false)
                Spacer(minLength: AppSpacing.sm)
                levels.fixedSize(horizontal: true, vertical: false)
            }
            // Large text or a long name: the levels move under the name.
            VStack(alignment: .leading, spacing: AppSpacing.sm) {
                nameAndMarks
                levels
                    .padding(.leading, Self.arrowWidth + AppSpacing.xs)
            }
        }
        .portfolioDigestInset()
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(spoken)
    }

    private var ink: Color { PortfolioDigestInk.rating(row.trend) }

    private var nameAndMarks: some View {
        HStack(alignment: .firstTextBaseline, spacing: AppSpacing.xs) {
            Image(systemName: row.trend == .down ? "arrow.down" : "arrow.up")
                .font(AppTypography.iconXS)
                .fontWeight(.semibold)
                .foregroundColor(ink)
                .frame(width: Self.arrowWidth, alignment: .leading)
            VStack(alignment: .leading, spacing: AppSpacing.xs) {
                Text(row.label)
                    .font(PortfolioDigestRatingFont.name)
                    .foregroundColor(AppColors.textPrimary)
                if let step = row.ratingChange?.afterStep {
                    marks(step)
                }
            }
        }
    }

    /// Five short marks, filled up to the new level.
    private func marks(_ step: Int) -> some View {
        HStack(spacing: 3) {
            ForEach(1..<6, id: \.self) { mark in
                RoundedRectangle(cornerRadius: 2)
                    .fill(mark <= step ? PortfolioDigestInk.mark(row.trend) : AppColors.borderStrong)
                    .frame(width: 15, height: 4)
            }
        }
        .padding(.top, AppSpacing.xxs)
    }

    @ViewBuilder
    private var levels: some View {
        if let change = row.ratingChange {
            HStack(alignment: .firstTextBaseline, spacing: AppSpacing.xs) {
                Text(change.before)
                    .font(PortfolioDigestRatingFont.oldLevel)
                    .foregroundColor(AppColors.textMuted)
                Text("→")
                    .font(PortfolioDigestRatingFont.oldLevel)
                    .foregroundColor(AppColors.textMuted)
                Text(change.after)
                    .font(PortfolioDigestRatingFont.level)
                    .foregroundColor(ink)
            }
        } else {
            Text(row.value)
                .font(PortfolioDigestRatingFont.level)
                .foregroundColor(ink)
        }
    }

    private var spoken: String {
        guard let change = row.ratingChange else { return "\(row.label), \(row.value)" }
        let direction: String = row.trend == .down ? "down" : "up"
        return "\(row.label), \(direction) from \(change.before) to \(change.after)"
    }
}

/// The ratings one of the two summaries could not rate: the name, what it reads now, and its own
/// line ("Was Moderate") under the name.
private struct PortfolioDigestUncomparedList: View {
    let rows: [PortfolioDigestRowDTO]

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.sm) {
            PortfolioDigestQuietText(PortfolioDigestCopy.notCompared)
            ForEach(Array(rows.enumerated()), id: \.offset) { index, row in
                if index > 0 {
                    Divider().overlay(AppColors.divider)
                }
                line(row)
            }
        }
        .padding(.top, AppSpacing.xs)
    }

    private func line(_ row: PortfolioDigestRowDTO) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
            VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                Text(row.label)
                    .font(PortfolioDigestRatingFont.name)
                    .foregroundColor(AppColors.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)
                if let detail = row.detail {
                    PortfolioDigestQuietText(detail)
                }
            }
            Spacer(minLength: AppSpacing.sm)
            Text(row.value)
                .font(PortfolioDigestRatingFont.level)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.trailing)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
    }
}

private extension View {
    /// The soft inset box inside the card (the Insight, each changed rating).
    func portfolioDigestInset() -> some View {
        self
            .padding(AppSpacing.md)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: AppCornerRadius.medium, style: .continuous)
                    .fill(AppColors.cardBackgroundLight)
            )
    }
}

#Preview {
    ScrollView {
        VStack(spacing: AppSpacing.lg) {
            PortfolioDigestContentView(digest: PortfolioDigestResponseDTO.sampleBody)
                .padding(AppSpacing.lg)
                .cardSurface(cornerRadius: AppCornerRadius.large)
            if let changes = PortfolioRatingChanges.sample {
                PortfolioRatingChangesView(changes: changes)
                    .padding(AppSpacing.lg)
                    .cardSurface(cornerRadius: AppCornerRadius.large)
            }
        }
        .padding(AppSpacing.lg)
    }
    .background(AppColors.background)
    .environment(\.appState, AppState())
}
