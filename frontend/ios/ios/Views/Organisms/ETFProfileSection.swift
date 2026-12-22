//
//  ETFProfileSection.swift
//  ios
//
//  Organism: ETF Profile section for ETF Detail with expandable content
//  Fetches from GET /api/v1/etfs/{symbol}/profile
//

import SwiftUI
import OSLog

struct ETFProfileSection: View {
    let profile: ETFProfile
    let symbol: String
    /// Called with the address the Website row DRAWS (see `websiteRow`), never a second copy.
    var onWebsiteTap: ((String) -> Void)?
    @State private var isExpanded: Bool = false
    @State private var liveProfile: ETFProfile?

    private let repository: StockRepository = .shared
    private static let log = Logger(subsystem: "com.phan.caydex", category: "etf-profile")

    /// The live `/profile` copy, unless it knows LESS than the detail's own copy.
    ///
    /// Both come from the same backend builder, but `/profile` could be built from a degraded
    /// fundamentals bundle (an FMP 429 on etf/info) and then cached for a day, server-side and
    /// on the device: Issuer "—", Inception "—", a blank description. Taken blindly it replaced
    /// the correct values the detail had already painted.
    private var displayProfile: ETFProfile {
        guard let live = liveProfile else { return profile }
        return Self.knownFieldCount(live) >= Self.knownFieldCount(profile) ? live : profile
    }

    /// How many of the card's text fields carry a value rather than a placeholder.
    private static func knownFieldCount(_ p: ETFProfile) -> Int {
        [p.description, p.etfCompany, p.assetClass, p.inceptionDate, p.domicile,
         p.indexTracked, p.website]
            .filter { field in
                let text = field.trimmingCharacters(in: .whitespacesAndNewlines)
                return !text.isEmpty && !["—", "-", "N/A", "n/a"].contains(text)
            }
            .count
    }

    /// The Website row's address: the displayed copy's, unless `profileLinkURL` refuses it while
    /// the OTHER loaded copy holds one it accepts.
    ///
    /// `displayProfile` ranks whole copies, so a live copy that knows as much but lost its website
    /// (or carries "N/A") beside a detail holding "ssga.com" drew a plain "—" over a working
    /// address the screen had already loaded. Both copies come from the same backend builder
    /// (`etf_info.website or profile.website`), so a blank one beside a usable one is a failed
    /// upstream leg on one build. When neither is usable the displayed copy's value is kept as
    /// sent, so the row still prints it plainly.
    private var displayWebsite: String {
        let shown = displayProfile.website
        if profileLinkURL(shown) != nil { return shown }
        let usable = [liveProfile?.website, profile.website]
            .compactMap { $0 }
            .first { profileLinkURL($0) != nil }
        return usable ?? shown
    }

    /// The Website row. What it draws and what its tap hands back are ONE string, `shown`
    /// (`displayWebsite`), so the link decision (`profileLinkURL(shown)` inside
    /// `CompanyProfileLinkRow`) and the address the handler opens cannot disagree.
    ///
    /// The tap used to be a bare `() -> Void` whose handler read the DETAIL's copy
    /// (`etfData.etfProfile.website`) while the row drew `displayProfile` — the live `/profile`
    /// copy whenever it knows as much. A healthy `/profile` beside a detail built from a degraded
    /// fundamentals bundle (website "") drew a blue link whose tap opened nothing; the reverse
    /// drew a plain "—" beside a working address.
    private func websiteRow(_ shown: String) -> some View {
        let tap: (() -> Void)?
        if let onWebsiteTap {
            tap = { onWebsiteTap(shown) }
        } else {
            tap = nil
        }
        return CompanyProfileLinkRow(label: "Website", value: shown, onTap: tap)
    }

    // Number of lines to show when collapsed
    private let collapsedLineLimit: Int = 3

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Section title
            Text("\(symbol) Profile")
                .font(AppTypography.heading)
                .foregroundColor(AppColors.textPrimary)

            // Profile content
            VStack(alignment: .leading, spacing: AppSpacing.md) {
                // Description with expandable text
                VStack(alignment: .leading, spacing: AppSpacing.sm) {
                    Text(displayProfile.description)
                        .font(AppTypography.body)
                        .foregroundColor(AppColors.textSecondary)
                        .lineSpacing(4)
                        .lineLimit(isExpanded ? nil : collapsedLineLimit)
                        .fixedSize(horizontal: false, vertical: true)

                    // More/Less button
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

                // Divider
                Rectangle()
                    .fill(AppColors.cardBackgroundLight)
                    .frame(height: 1)

                // Info rows
                CompanyProfileRow(label: "Issuer", value: displayProfile.etfCompany)
                CompanyProfileRow(label: "Asset Class", value: displayProfile.assetClass)
                CompanyProfileRow(
                    label: "Inception Date",
                    value: ProfileDateFormat.display(displayProfile.inceptionDate)
                )
                CompanyProfileRow(label: "Domicile", value: displayProfile.domicile)
                CompanyProfileRow(label: "Index Tracked", value: displayProfile.indexTracked)

                // Divider
                Rectangle()
                    .fill(AppColors.cardBackgroundLight)
                    .frame(height: 1)

                // Website — a link only when it is a real address; an empty one is plain "—".
                websiteRow(displayWebsite)
            }
        }
        .padding(AppSpacing.lg)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.large)
                .cardFill()
        )
        .task {
            await fetchLiveProfile()
        }
    }

    private func fetchLiveProfile() async {
        do {
            let dto = try await repository.getETFProfile(symbol: symbol)
            await MainActor.run {
                self.liveProfile = dto.toDisplayModel()
            }
            Self.log.info("[ETFProfile] live /profile loaded for \(symbol, privacy: .public)")
        } catch {
            // `.task` is cancelled when the card leaves the screen, and APIClient wraps that into
            // a network error, so check the task rather than the error type: a cancel is no failure.
            guard !Task.isCancelled else { return }
            // Degraded, not silent: the card keeps the detail's own copy. `print` never reached
            // the device log, so a failing `/profile` was invisible in the field.
            Self.log.warning("[ETFProfile] live /profile failed for \(symbol, privacy: .public), keeping the detail's copy: \(String(describing: error), privacy: .public)")
        }
    }
}

#Preview {
    ScrollView {
        ETFProfileSection(
            profile: ETFProfile(
                description: "The SPDR S&P 500 ETF Trust is the oldest and most well-known exchange-traded fund in the world. Launched in 1993 by State Street Global Advisors, SPY tracks the S&P 500 Index, providing broad exposure to 500 of the largest U.S. companies across all major sectors.",
                symbol: "SPY",
                etfCompany: "State Street Global Advisors",
                assetClass: "Equity",
                inceptionDate: "January 22, 1993",
                domicile: "United States",
                indexTracked: "S&P 500",
                website: "ssga.com"
            ),
            symbol: "SPY"
        )
    }
    .background(AppColors.background)
}
