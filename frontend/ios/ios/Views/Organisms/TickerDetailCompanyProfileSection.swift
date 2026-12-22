//
//  TickerDetailCompanyProfileSection.swift
//  ios
//
//  Organism: Company Profile section for Ticker Detail with expandable content
//

import SwiftUI

struct TickerDetailCompanyProfileSection: View {
    let profile: CompanyProfile
    var onWebsiteTap: (() -> Void)?
    @State private var isExpanded: Bool = false

    // Number of lines to show when collapsed
    private let collapsedLineLimit: Int = 3

    /// False for a blank description and for the placeholder `stock_overview_service`
    /// (`_build_company_profile`) and `TickerDetailViewModel`'s fallback send when FMP has none.
    private var hasExpandableDescription: Bool {
        let text = profile.description.trimmingCharacters(in: .whitespacesAndNewlines)
        return !text.isEmpty
            && text.caseInsensitiveCompare("No description available.") != .orderedSame
    }

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Section title inside card styling
            Text("Company Profile")
                .font(AppTypography.heading)
                .foregroundColor(AppColors.textPrimary)

            // Profile content
            VStack(alignment: .leading, spacing: AppSpacing.md) {
                // Description with expandable text
                VStack(alignment: .leading, spacing: AppSpacing.sm) {
                    Text(profile.description)
                        .font(AppTypography.body)
                        .foregroundColor(AppColors.textSecondary)
                        .lineSpacing(4)
                        .lineLimit(isExpanded ? nil : collapsedLineLimit)
                        .fixedSize(horizontal: false, vertical: true)

                    // More/Less — only under a real description. The placeholder the backend
                    // (and the /overview-failed fallback) sends when FMP has no text is one
                    // line; a "more" under it toggled nothing.
                    if hasExpandableDescription {
                        Button(action: {
                            withAnimation(.easeInOut(duration: 0.2)) {
                                isExpanded.toggle()
                            }
                        }) {
                            Text(isExpanded ? "Show less" : "more")
                                .font(AppTypography.labelSmall)
                                .fontWeight(.semibold)
                                .foregroundColor(AppColors.primaryBlue)
                                // A bare Text label is a ~17pt target. Padding + a content shape is
                                // what actually grows it: hitSlop's trailing .padding(-inset)
                                // returns the frame and a Button clips its hit region to it, so
                                // slop alone moves nothing here (measured: 21 vs 117 hit points).
                                // The sites that use slop successfully set a .frame first.
                                // 8pt takes a ~17pt text run to ~33pt. Not the full 44:
                                // the remaining 11 would push "more" visibly away from the
                                // paragraph it belongs to, for a control that is already
                                // twice the size it was.
                                .padding(.vertical, AppSpacing.sm)
                                .padding(.trailing, AppSpacing.md)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(PlainButtonStyle())
                    }
                }

                // Divider
                Rectangle()
                    .fill(AppColors.cardBackgroundLight)
                    .frame(height: 1)

                // Info rows - show basic info always
                CompanyProfileRow(label: "CEO", value: profile.ceo)
                // `founded` is FMP's `ipoDate` (the wire key is kept for shipped builds):
                // /stable/profile carries no founding year, and a de-SPAC listing carries the
                // SPAC's IPO date. "Founded 1980-12-12" for Apple (founded 1976) was a wrong
                // company fact; chat already calls this value "IPO Date".
                CompanyProfileRow(label: "IPO Date", value: ProfileDateFormat.display(profile.founded))
                CompanyProfileRow(label: "Employees", value: profile.formattedEmployees)
                CompanyProfileRow(label: "Headquarters", value: profile.headquarters)
                CompanyProfileRow(label: "Sector", value: profile.sector)
                // Same-SESSION figure (the screener-derived sector mean) — the old
                // "(1Y)" suffix claimed a window the number never covered.
                CompanyProfileRow(
                    label: "Sector Performance",
                    value: profile.formattedSectorPerformance,
                    valueColor: profile.sectorPerformanceColor
                )
                CompanyProfileRow(label: "Industry", value: profile.industry)

                // Divider
                Rectangle()
                    .fill(AppColors.cardBackgroundLight)
                    .frame(height: 1)

                // Website — a link only when it is a real address ("N/A" stays plain text).
                CompanyProfileLinkRow(label: "Website", value: profile.website, onTap: onWebsiteTap)
            }
        }
        .padding(AppSpacing.lg)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.large)
                .cardFill()
        )
    }
}

#Preview {
    ScrollView {
        TickerDetailCompanyProfileSection(
            profile: CompanyProfile(
                description: "Apple Inc. designs, manufactures, and markets smartphones, personal computers, tablets, wearables, and accessories worldwide. The company offers iPhone, Mac, iPad, and Wearables, Home and Accessories products. Apple was founded by Steve Jobs, Steve Wozniak, and Ronald Wayne in April 1976 to develop and sell personal computers. The company has since grown to become one of the most valuable companies in the world.",
                ceo: "Tim Cook",
                founded: "1980-12-12",
                employees: 161000,
                headquarters: "Cupertino, CA",
                website: "www.apple.com",
                sector: "Technology",
                industry: "Consumer Electronics",
                sectorPerformance: 12.45
            )
        )
    }
    .background(AppColors.background)
}
