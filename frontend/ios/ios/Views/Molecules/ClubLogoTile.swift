//
//  ClubLogoTile.swift
//  ios
//
//  Molecule: the square at the left of every Trillion-Dollar Club row — the company's logo, or
//  a letter tile when the logo CDN has none (most private companies). Never a guessed symbol:
//  it can pull a DIFFERENT company's logo. Decorative: the row's own text names the company.
//

import SwiftUI

struct ClubLogoTile: View {
    /// A symbol the logo CDN keys on, already sanitised (`ClubSanitize.logoSymbol`).
    let symbol: String?
    let monogram: String
    var size: CGFloat = 40

    var body: some View {
        if let symbol {
            CompanyLogoView(ticker: symbol, size: size, fallbackText: monogram)
                .accessibilityHidden(true)
        } else {
            Text(monogram)
                .font(size > 60 ? .system(size: size * 0.4, weight: .bold) : AppTypography.bodyEmphasis)
                .foregroundColor(AppColors.textSecondary)
                .frame(width: size, height: size)
                .background(
                    RoundedRectangle(cornerRadius: size * 0.25, style: .continuous)
                        .fill(AppColors.cardBackgroundLight)
                )
                .accessibilityHidden(true)
        }
    }
}

#Preview {
    HStack(spacing: 12) {
        ClubLogoTile(symbol: "INTC", monogram: "I")
        ClubLogoTile(symbol: "NOK", monogram: "N")
        ClubLogoTile(symbol: nil, monogram: "A")
    }
    .padding()
    .cardSurface()
    .padding()
    .background(AppColors.background)
}
