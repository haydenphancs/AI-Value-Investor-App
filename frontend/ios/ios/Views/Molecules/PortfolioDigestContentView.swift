//
//  PortfolioDigestContentView.swift
//  ios
//
//  Molecule: one generated weekly summary (`PortfolioDigestBodyDTO`), drawn inside
//  `PortfolioDigestSection`'s card. No network, no app state.
//
//  What is drawn, and from where (contract: backend/app/schemas/portfolio_digest.py):
//    * each section's text — its Insight: Top Movers, one or two sentences Cay AI wrote about
//      the week's moves; Snapshot ratings, sentences the server's code wrote, picked and ordered
//      by Cay AI; both shown as sent (the server checked them);
//    * each section's `ai_label` (`shownAILabel`) — the server's own label, "Insight", drawn
//      with the spark icon by `AIInsightLabel` under the section's title (owner 2026-12-13:
//      "the spark icon and "Insight" only ... for both");
//    * the headline — "" since the two-part summary (2026-12-12); an older cached body's one is
//      still marked by the label;
//    * the rows — values rendered by the server's CODE; a mover's reason line is Cay AI's
//      checked sentence, the server's sector line or its fixed "No news found …" line;
//    * the titles and notes — code-owned server text.
//  No disclaimer of its own (owner 2026-12-13: remove "educational only, ... Details", "we
//  already have it below it"): the host, `PortfolioInsightsSection`, draws its Data Disclaimer
//  (with the Details link) right under this card in the same branch, so a summary is never
//  shown without one. The body still decodes `disclaimer` (the schema's field). While the card
//  shows anything Cay AI wrote or chose (`showsAIWriting`) it says so through
//  `PortfolioDigestAIShownKey`, and the host adds "AI-written parts may contain errors." to
//  that Data Disclaimer (owner 2026-12-13: "yes. add it").
//  A mover's value is coloured ONLY by the sign of its `change_pct` as rendered to one decimal
//  (`PortfolioDigestRowDTO.renderedSign`); a Snapshot point's ONLY by its `trend`. Through the
//  gain / loss TEXT tokens. Nothing is ever coloured, ranked or hidden from the model's picks.
//

import SwiftUI

struct PortfolioDigestContentView: View {
    let digest: PortfolioDigestBodyDTO

    var body: some View {
        let sections: [PortfolioDigestSectionDTO] = digest.visibleSections
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            if !digest.headline.isEmpty {
                headline
            }
            ForEach(Array(sections.enumerated()), id: \.offset) { _, section in
                PortfolioDigestSectionBlock(section: section)
            }
            if let footerText = digest.footerText {
                Text(footerText)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .preference(key: PortfolioDigestAIShownKey.self, value: digest.showsAIWriting)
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

/// How a section's row values are inked.
private enum PortfolioDigestInk {
    /// Code-owned text with no direction: `textPrimary`.
    case plain
    /// Movers: the sign of `change_pct` as rendered.
    case bySign
    /// Snapshot points: the point's `trend`.
    case byTrend

    init(_ key: PortfolioDigestSectionKey?) {
        switch key {
        case .movers: self = .bySign
        case .snapshots: self = .byTrend
        case nil: self = .plain
        }
    }
}

/// One section: its title, the AI Insight (snapshots), the code-rendered rows, and the
/// code-owned note.
private struct PortfolioDigestSectionBlock: View {
    let section: PortfolioDigestSectionDTO

    var body: some View {
        let rows: [PortfolioDigestRowDTO] = section.shownRows
        let ink = PortfolioDigestInk(section.sectionKey)
        VStack(alignment: .leading, spacing: AppSpacing.xs) {
            Text(section.title)
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textPrimary)
            if let label = section.shownAILabel {
                AIInsightLabel(
                    text: label,
                    font: AppTypography.captionEmphasis,
                    iconFont: AppTypography.iconXS
                )
            }
            if let text = section.shownText {
                insight(text)
            }
            ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                PortfolioDigestRowLine(row: row, ink: ink)
            }
            if let note = section.note {
                Text(note)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// The section's text — Cay AI's choice (owner 2026-12-12: "add an AI Insight"), marked by
    /// `shownAILabel` drawn just above it.
    private func insight(_ text: String) -> some View {
        Text(text)
            .font(AppTypography.bodySmall)
            .foregroundColor(AppColors.textSecondary)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.bottom, AppSpacing.xxs)
    }
}

/// One code-rendered line: label (and its detail) on the left, the value on the right.
private struct PortfolioDigestRowLine: View {
    let row: PortfolioDigestRowDTO
    /// How the value is inked (`PortfolioDigestInk`).
    let ink: PortfolioDigestInk

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: AppSpacing.sm) {
            VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                Text(row.label)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)
                if let detail = row.detail {
                    Text(detail)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: AppSpacing.sm)
            Text(row.value)
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(valueColor)
                .multilineTextAlignment(.trailing)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
    }

    /// The ONLY colour decisions on the card: a mover's sign of `change_pct` as rendered
    /// ("0.0%" is neither a gain nor a loss) and a Snapshot point's `trend` — never the value
    /// text and never the model's picks.
    private var valueColor: Color {
        switch ink {
        case .plain:
            return AppColors.textPrimary
        case .bySign:
            let sign: Int = row.renderedSign
            if sign > 0 { return AppColors.gain }
            if sign < 0 { return AppColors.loss }
            return AppColors.textPrimary
        case .byTrend:
            switch row.trend {
            case .up: return AppColors.gain
            case .down: return AppColors.loss
            case .same, nil: return AppColors.textPrimary
            }
        }
    }
}

#Preview {
    ScrollView {
        PortfolioDigestContentView(digest: PortfolioDigestResponseDTO.sampleBody)
            .padding(AppSpacing.lg)
            .cardSurface(cornerRadius: AppCornerRadius.large)
            .padding(AppSpacing.lg)
    }
    .background(AppColors.background)
    .environment(\.appState, AppState())
}
