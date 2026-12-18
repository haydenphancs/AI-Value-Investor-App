//
//  CommodityPriceHeader.swift
//  ios
//
//  Molecule: Commodity price display with name, symbol, price and change
//

import SwiftUI

struct CommodityPriceHeader: View {
    let commodityName: String
    let symbol: String
    let price: String
    let priceChange: String
    let priceChangePercent: String
    let isPositive: Bool
    let marketStatus: CommodityMarketStatus
    /// `false` when the backend said the day change is UNKNOWN (`change_known`): the
    /// caller's `isPositive` is then a placeholder, so the header must not assert a
    /// direction — neutral colour, no arrow. Defaults `true` for callers without the flag.
    var changeKnown: Bool = true
    /// The pre-market / after-hours move of the fund this screen shows (GLD for gold), drawn
    /// under the day change (owner, 2026-12-08). Nil for a FRED daily series and in the
    /// regular session.
    var extendedMove: ExtendedHoursMove? = nil

    private var changeColor: Color {
        guard changeKnown else { return AppColors.textSecondary }
        return isPositive ? AppColors.bullish : AppColors.bearish
    }

    private var arrowIcon: String {
        isPositive ? "arrowtriangle.up.fill" : "arrowtriangle.down.fill"
    }

    var body: some View {
        HStack(alignment: .top) {
            // Left side - Commodity name and market status
            VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                Text(commodityName)
                    .font(AppTypography.label)
                    .foregroundColor(AppColors.textSecondary)

                CommodityMarketStatusBadge(
                    status: marketStatus,
                    isOvernight: extendedMove?.session == .overnight && MarketHoursUtil.isNightSessionOpen()
                )
            }

            Spacer()

            // Right side - Price info
            VStack(alignment: .trailing, spacing: AppSpacing.xxs) {
                Text(price)
                    .font(AppTypography.title)
                    .foregroundColor(AppColors.textPrimary)

                // Price change
                HStack(spacing: 4) {
                    if changeKnown {
                        Image(systemName: arrowIcon)
                            .font(AppTypography.iconTiny).fontWeight(.semibold)
                            .foregroundColor(changeColor)
                    }

                    Text("\(priceChange) \(priceChangePercent)")
                        .font(AppTypography.labelSmall)
                        .fontWeight(.semibold)
                        .foregroundColor(changeColor)
                }

                if let extendedMove {
                    ExtendedHoursPriceLine(move: extendedMove)
                }
            }
        }
        .padding(.horizontal, AppSpacing.lg)
    }
}

// MARK: - Commodity Market Status Badge
struct CommodityMarketStatusBadge: View {
    let status: CommodityMarketStatus
    /// The fund behind this screen trades overnight now (`MarketStatusBadge.isOvernight`).
    var isOvernight: Bool = false

    var body: some View {
        HStack(spacing: AppSpacing.xs) {
            Circle()
                .fill(statusColor)
                .frame(width: 6, height: 6)

            Text(isOvernight ? "Overnight" : status.displayText)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
        }
    }

    private var statusColor: Color {
        switch status {
        case .open:
            return AppColors.bullish
        case .closed:
            return AppColors.bearish
        case .preMarket:
            return AppColors.neutral
        case .afterHours:
            return AppColors.neutral
        }
    }
}

#Preview {
    VStack(spacing: AppSpacing.xl) {
        CommodityPriceHeader(
            commodityName: "Gold",
            symbol: "GCUSD",
            price: "$2,345.60",
            priceChange: "+18.40",
            priceChangePercent: "(+0.79%)",
            isPositive: true,
            marketStatus: .open
        )

        CommodityPriceHeader(
            commodityName: "Crude Oil WTI",
            symbol: "CLUSD",
            price: "$78.42",
            priceChange: "-1.23",
            priceChangePercent: "(-1.54%)",
            isPositive: false,
            // A fixed close (Wednesday Oct 28, 2026, 5:00 PM in New York), never `Date()`: a
            // weekend canvas would show a close that never happened.
            marketStatus: .closed(
                date: Calendar(identifier: .gregorian).date(from: DateComponents(
                    timeZone: TimeZone(identifier: "America/New_York"), year: 2026, month: 10, day: 28, hour: 17))!,
                time: "5:00 PM",
                timezone: "ET"
            )
        )
    }
    .padding(.vertical)
    .background(AppColors.background)
}
