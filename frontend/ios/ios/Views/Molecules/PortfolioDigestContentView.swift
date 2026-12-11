//
//  PortfolioDigestContentView.swift
//  ios
//
//  Molecule: one generated weekly summary (`PortfolioDigestBodyDTO`), drawn inside
//  `PortfolioDigestSection`'s card. No network, no app state.
//
//  What is drawn, and from where (contract: backend/app/schemas/portfolio_digest.py):
//    * the headline and each section's text — Cay AI's, checked server-side; marked by the
//      `AIInsightLabel` above them and shown exactly as written;
//    * the rows — rendered by the server's CODE from deterministic facts;
//    * the titles, notes and the disclaimer — code-owned server text.
//  A mover's value is coloured ONLY by the sign of its `change_pct` as rendered to one decimal
//  (`PortfolioDigestRowDTO.renderedSign`), through the gain / loss TEXT tokens. Nothing is ever
//  coloured, ranked or hidden from the model's words.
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
            footer
        }
        .frame(maxWidth: .infinity, alignment: .leading)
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

    private var footer: some View {
        VStack(alignment: .leading, spacing: AppSpacing.xs) {
            if let footerText = digest.footerText {
                Text(footerText)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            }
            // The server's code-owned line ("Educational only, not a recommendation; …"),
            // tappable through to the full disclaimers.
            AnalysisDisclaimerText(text: digest.disclaimerText)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

/// One section: its title, Cay AI's text, the code-rendered rows, and the code-owned note.
private struct PortfolioDigestSectionBlock: View {
    let section: PortfolioDigestSectionDTO

    var body: some View {
        let rows: [PortfolioDigestRowDTO] = section.shownRows
        let colorsBySign: Bool = section.sectionKey == .movers
        VStack(alignment: .leading, spacing: AppSpacing.xs) {
            Text(section.title)
                .font(AppTypography.bodySmallEmphasis)
                .foregroundColor(AppColors.textPrimary)
            if let text = section.shownText {
                Text(text)
                    .font(AppTypography.bodySmall)
                    .foregroundColor(AppColors.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                PortfolioDigestRowLine(row: row, colorsBySign: colorsBySign)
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
}

/// One code-rendered line: label (and its detail) on the left, the value on the right.
private struct PortfolioDigestRowLine: View {
    let row: PortfolioDigestRowDTO
    /// Movers only: the value takes the gain / loss ink from the sign of `change_pct`.
    let colorsBySign: Bool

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

    /// The ONLY colour decision on the card: the sign of `change_pct` as rendered ("0.0%" is
    /// neither a gain nor a loss), never the value text and never the model's words.
    private var valueColor: Color {
        guard colorsBySign else { return AppColors.textPrimary }
        let sign: Int = row.renderedSign
        if sign > 0 { return AppColors.gain }
        if sign < 0 { return AppColors.loss }
        return AppColors.textPrimary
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
