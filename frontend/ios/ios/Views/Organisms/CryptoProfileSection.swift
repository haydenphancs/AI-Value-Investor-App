//
//  CryptoProfileSection.swift
//  ios
//
//  Organism: Crypto Profile section for Crypto Detail with expandable content
//

import SwiftUI

struct CryptoProfileSection: View {
    let profile: CryptoProfile
    var onWebsiteTap: (() -> Void)?
    var onWhitepaperTap: (() -> Void)?
    @State private var isExpanded: Bool = false

    // Number of lines to show when collapsed
    private let collapsedLineLimit: Int = 3

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Section title
            Text("Crypto Profile")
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
                CompanyProfileRow(label: "Symbol", value: profile.symbol)
                // A curated coin sends "January 3, 2009", a CoinGecko one the raw "2009-01-03":
                // one style either way (the formatter is idempotent, so a model-side pass is safe).
                CompanyProfileRow(label: "Launch Date", value: ProfileDateFormat.display(profile.formattedLaunchDate))
                CompanyProfileRow(label: "Consensus", value: profile.consensusMechanism)
                CompanyProfileRow(label: "Blockchain", value: profile.blockchain)

                // Divider
                Rectangle()
                    .fill(AppColors.cardBackgroundLight)
                    .frame(height: 1)

                // Website — a link only when it is a real address; a coin with no homepage
                // sends "", which is plain "—" rather than an arrow that opens `https://`.
                CompanyProfileLinkRow(label: "Website", value: profile.website, onTap: onWebsiteTap)

                // Whitepaper: an optional row, so one that is not a real address is hidden.
                if let whitepaper = profile.whitepaper, profileLinkURL(whitepaper) != nil {
                    CompanyProfileLinkRow(label: "Whitepaper", value: whitepaper, onTap: onWhitepaperTap)
                }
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
        CryptoProfileSection(
            profile: CryptoProfile(
                description: "Bitcoin is the first decentralized cryptocurrency, created in 2009 by an anonymous entity known as Satoshi Nakamoto. It introduced blockchain technology as a peer-to-peer electronic cash system, enabling trustless transactions without intermediaries. Bitcoin uses a Proof-of-Work consensus mechanism and has a fixed supply cap of 21 million coins, making it a deflationary digital asset often referred to as 'digital gold.'",
                symbol: "BTC",
                launchDate: "January 3, 2009",
                consensusMechanism: "Proof of Work (PoW)",
                blockchain: "Bitcoin",
                website: "bitcoin.org",
                whitepaper: "bitcoin.org/bitcoin.pdf"
            )
        )
    }
    .background(AppColors.background)
}
