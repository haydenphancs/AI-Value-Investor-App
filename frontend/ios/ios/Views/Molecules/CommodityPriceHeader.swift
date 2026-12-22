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

    /// The day change reads as zero where it is shown ("+0.00 (+0.00%)"): a flat day asserts
    /// no direction — neutral ink, no arrow — as the after-hours line under it treats a flat
    /// move. It wore a green ▲ before (`HeaderMoney.readsFlat`).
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
        HStack(alignment: .top, spacing: AppSpacing.xs) {
            Circle()
                .fill(statusColor)
                .frame(width: 6, height: 6)
                // Beside the first line's caption, not centred on the two-line stack.
                .padding(.top, AppSpacing.xs)

            VStack(alignment: .leading, spacing: 2) {
                Text(headline)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)

                if let closeLine {
                    Text(closeLine)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                }
            }
        }
    }

    /// With a dated close: "Market Closed" (or "Overnight") over the close line, the stock
    /// header's `MarketStatusBadge` layout. Without one — a FRED screen, an older backend —
    /// today's single line.
    private var headline: String {
        if isOvernight { return "Overnight" }
        return closeLine == nil ? status.displayText : "Market Closed"
    }

    /// "Dec 18, 4:00 PM EST" (overnight: "Closed Dec 18, 4:00 PM EST"): the close the price is
    /// from, through `MarketStatus.closeLine` — the New York date beside the server's New York
    /// clock and label. Nil unless the server named that close (`init(backend:closedDate:…)`).
    private var closeLine: String? {
        guard case .closed(let date?, let time, let timezone) = status,
              !time.isEmpty, !timezone.isEmpty else { return nil }
        let line = MarketStatus.closeLine(date: date, time: time, timezone: timezone)
        return isOvernight ? "Closed " + line : line
    }

    private var statusColor: Color {
        switch status {
        case .open:
            return AppColors.bullish
        case .closed:
            // Muted, as `MarketStatusBadge` colours a closed market: a closed session is not
            // a loss, and the bearish red read as one beside a green day change.
            return AppColors.textMuted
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

        // An ETF-backed metal after the bell: the fund's last close under the badge. A fixed
        // close (Wednesday Oct 28, 2026, 4:00 PM in New York), never `Date()`: a weekend
        // canvas would show a close that never happened.
        CommodityPriceHeader(
            commodityName: "Silver",
            symbol: "SIUSD",
            price: "$29.84",
            priceChange: "-0.46",
            priceChangePercent: "(-1.52%)",
            isPositive: false,
            marketStatus: .closed(
                date: Calendar(identifier: .gregorian).date(from: DateComponents(
                    timeZone: TimeZone(identifier: "America/New_York"), year: 2026, month: 10, day: 28, hour: 16))!,
                time: "4:00 PM",
                timezone: "EDT"
            )
        )

        // A FRED settlement: no session close on the wire, so none is drawn. A flat day:
        // neutral ink, no arrow.
        CommodityPriceHeader(
            commodityName: "Crude Oil WTI",
            symbol: "CLUSD",
            price: "$78.42",
            priceChange: "+0.00",
            priceChangePercent: "(+0.00%)",
            isPositive: true,
            marketStatus: .closed(date: nil, time: "", timezone: "")
        )
    }
    .padding(.vertical)
    .background(AppColors.background)
}
