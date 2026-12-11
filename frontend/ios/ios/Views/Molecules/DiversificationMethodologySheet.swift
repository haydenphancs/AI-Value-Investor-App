//
//  DiversificationMethodologySheet.swift
//  ios
//
//  Molecule: "How this score works" — the diversification score v2 in plain words (opened from
//  the info button under the Diversification card's bars; score v2 only).
//
//  What it says, and nothing more: full marks at about 20 equal-size holdings and about 6
//  equal-size sectors (owner 2026-12-10: "20 holdings / 6 sectors, 60/40"), company size is
//  shown but not scored, funds are looked through to their top holdings and sector weightings
//  where the data allows, and the score is descriptive only. The numbers are the server's
//  (`portfolio_breadth.py`: TARGET_EFFECTIVE_HOLDINGS, TARGET_EFFECTIVE_SECTORS,
//  POSITION_BUDGET, SECTOR_BUDGET) and pinned to them by tests/test_ios_insights_v2_ui_guards.py.
//  No word here tells anyone what to hold or change.
//

import SwiftUI

struct DiversificationMethodologySheet: View {
    @Environment(\.dismiss) private var dismiss

    /// One titled paragraph of the explanation.
    struct Point: Identifiable {
        var id: String { title }
        let title: String
        let body: String
    }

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

#Preview {
    DiversificationMethodologySheet()
}
