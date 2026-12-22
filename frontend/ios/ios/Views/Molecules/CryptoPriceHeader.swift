//
//  CryptoPriceHeader.swift
//  ios
//
//  Molecule: Crypto price display with name, symbol, price and change
//

import SwiftUI

struct CryptoPriceHeader: View {
    let cryptoName: String
    let symbol: String
    let price: String
    let priceChange: String
    let priceChangePercent: String
    let isPositive: Bool
    let marketStatus: CryptoMarketStatus
    /// `false` when the backend said the 24h change is UNKNOWN (`change_known`): the
    /// caller's `isPositive` is then a placeholder, so the header must not assert a
    /// direction — neutral colour, no arrow. Defaults `true` for callers without the flag.
    var changeKnown: Bool = true

    /// The 24h change reads as zero where it is shown ("+0.00 (+0.00%)"): a flat day asserts
    /// no direction — neutral ink, no arrow. It wore a green ▲ before (`HeaderMoney.readsFlat`).
    private var readsFlat: Bool {
        HeaderMoney.readsFlat(change: priceChange, percent: priceChangePercent)
    }

    private var changeColor: Color {
        guard changeKnown else { return AppColors.textSecondary }
        guard !readsFlat else { return AppColors.textSecondary }
        return isPositive ? AppColors.bullish : AppColors.bearish
    }

    private var arrowIcon: String {
        isPositive ? "arrowtriangle.up.fill" : "arrowtriangle.down.fill"
    }

    var body: some View {
        HStack(alignment: .top) {
            // Left side - Crypto name and market status
            VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                Text(cryptoName)
                    .font(AppTypography.label)
                    .foregroundColor(AppColors.textSecondary)

                CryptoMarketStatusBadge(status: marketStatus)
            }

            Spacer()

            // Right side - Price info
            VStack(alignment: .trailing, spacing: AppSpacing.xxs) {
                Text(price)
                    .font(AppTypography.title)
                    .foregroundColor(AppColors.textPrimary)

                // Price change
                HStack(spacing: 4) {
                    // A flat day asserts no direction, and neither does an unknown change.
                    if !readsFlat {
                        if changeKnown {
                            Image(systemName: arrowIcon)
                                .font(AppTypography.iconTiny).fontWeight(.semibold)
                                .foregroundColor(changeColor)
                        }
                    }

                    Text(HeaderMoney.changeLine(change: priceChange, percent: priceChangePercent))
                        .font(AppTypography.labelSmall)
                        .fontWeight(.semibold)
                        .foregroundColor(changeColor)
                }
            }
        }
        .padding(.horizontal, AppSpacing.lg)
    }
}

// MARK: - Crypto Market Status Badge
struct CryptoMarketStatusBadge: View {
    let status: CryptoMarketStatus

    var body: some View {
        Text(status.displayText)
            .font(AppTypography.caption)
            .foregroundColor(AppColors.textSecondary)
    }
}

#Preview {
    VStack(spacing: AppSpacing.xl) {
        CryptoPriceHeader(
            cryptoName: "Bitcoin",
            symbol: "BTC",
            price: "$97,542.18",
            priceChange: "+$1,832.45",
            priceChangePercent: "(+1.91%)",
            isPositive: true,
            marketStatus: .trading
        )

        CryptoPriceHeader(
            cryptoName: "Ethereum",
            symbol: "ETH",
            price: "$3,456.78",
            priceChange: "-$45.23",
            priceChangePercent: "(-1.29%)",
            isPositive: false,
            marketStatus: .maintenance(resumeTime: "2:00 PM UTC")
        )
    }
    .padding(.vertical)
    .background(AppColors.background)
}
