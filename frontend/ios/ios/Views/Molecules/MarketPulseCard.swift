//
//  MarketPulseCard.swift
//  ios
//
//  Molecule: one compact tile in the Home "Markets Open" pulse strip —
//  name, price, mini sparkline, and change %. Both strips that use it (Market Pulse,
//  Holdings) lay tiles out with `EqualWidthHStack`, so a tile FILLS the cell it is given.
//

import SwiftUI

struct MarketPulseCard: View {
    let item: MarketPulseItem
    var onTap: (() -> Void)? = nil

    private var changeColor: Color {
        // NEUTRAL when the move was never measured. `isPositive` is false for an unknown
        // change, and without this branch the tile would paint a RED "—" — a fabricated
        // decline, which is the same trap a `*_known` flag introduced on the index header
        // in the 2026-09-11 pass: the flag needs a neutral state in EVERY reader, not just
        // the one that formats the text.
        guard item.changeKnown else { return AppColors.textSecondary }
        return item.isPositive ? AppColors.bullish : AppColors.bearish
    }

    var body: some View {
        Button { onTap?() } label: {
            VStack(alignment: .leading, spacing: 3) {
                Text(item.name)
                    .font(AppTypography.captionSmall)
                    .foregroundColor(AppColors.textSecondary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.85)

                // Delisted (owner decision 2026-11-13, D1): a grey pill in place of the
                // price, which is a stale last close. No height reservation is needed:
                // `EqualWidthHStack` gives every tile the tallest tile's cell.
                if item.isDelisted {
                    delistedPill
                } else {
                    // A `lineLimit(1)` with no `minimumScaleFactor` TRUNCATES, and the real
                    // values are 9 characters ("23,840.10"). At `dataMedium` × dataCap that
                    // is ~88pt of monospaced digits in a 68pt box, which is why index prices
                    // clipped. 0.75 is derived, not felt: 88 × 0.75 = 66pt, just inside.
                    Text(item.priceText)
                        .font(AppTypography.dataMedium)
                        .foregroundColor(AppColors.textPrimary)
                        .lineLimit(1)
                        .minimumScaleFactor(0.75)
                        .allowsTightening(true)
                }

                // Dual-tone sparkline with a dashed previous-close reference
                // line — green above / red below — matching the Holdings cards.
                //
                // COLLAPSED when there's no series, rather than reserving 22pt of
                // empty space. Two callers rely on this: Market Pulse when the
                // intraday series is briefly unavailable, and the Your Watchlist
                // strip, which never fetches one (a per-ticker series would be one
                // API call each on the most-visited screen). Reserving the gap made
                // those tiles look like a failed render.
                if !item.spark.isEmpty, !item.isDelisted {
                    SparklineView(
                        data: item.spark,
                        // Direction of the SERIES when today's change is unknown, so the
                        // line is not painted red under a dash. Same rule as
                        // `IndexHeaderRenderable.chartIsPositive`.
                        isPositive: item.changeKnown
                            ? item.isPositive
                            : ((item.spark.last ?? 0) >= (item.spark.first ?? 0)),
                        // No dashed reference either: it is the line the colour is judged
                        // against, and an unknown change means we cannot say which side of
                        // it today sits on. `showReference: false` is what removes it —
                        // `referencePrice: nil` alone means "anchor to the first point".
                        referencePrice: item.changeKnown ? item.previousClose : nil,
                        showReference: item.changeKnown,
                        // Bitcoin and the S&P fill different fractions at the same
                        // instant — their sessions are 00:00-24:00 and 09:30-16:00.
                        spanFrom: item.sparkFrom,
                        spanTo: item.sparkTo,
                        // After the bell the session's after-hours trading continues the
                        // line in gray — the Assets rows' tail (owner, 2026-12-10: "just
                        // like how we did for the assets portfolio"). Never for Bitcoin:
                        // it has no extended session, so the backend sends no tail.
                        tail: afterHoursTail
                    )
                    .frame(height: 22)
                }

                // Had NO line limit at all, so it wrapped instead of truncating and grew
                // the tile vertically rather than clipping — a different symptom of the
                // same 68pt squeeze. None for a delisted tile: it has no day change.
                //
                // The day change sits on the RIGHT and the pre-market / after-hours chip
                // just LEFT of it, on the same line — the Assets rows' layout (`AssetRow`),
                // so the tile is no taller. The line FILLS the tile, trailing.
                if !item.isDelisted {
                    HStack(spacing: 0) {
                        extendedMoveChip
                        Text(item.changeText)
                            .font(AppTypography.dataSmall)
                            .foregroundColor(changeColor)
                            .lineLimit(1)
                            .minimumScaleFactor(0.8)
                    }
                    .frame(maxWidth: .infinity, alignment: .trailing)
                }
            }
            // `minWidth: 88` is a FLOOR, never a hard width: the strip is a horizontal
            // ScrollView that constrains nothing, so larger text costs a little scroll
            // rather than shrinking every glyph (the scale factors above are the backstop).
            //
            // `maxWidth`/`maxHeight: .infinity` make the tile take the WHOLE cell
            // `EqualWidthHStack` gives it — the widest/tallest tile in the row — which is
            // what makes every tile the same size (TestFlight 2026-09-23). A flexible frame
            // reports clamp(proposed, min ?? child, max ?? child): with `minWidth` alone a
            // tile with narrower content stays narrower than the cell. Tiles WITH a
            // sparkline looked fine without it only because `SparklineView` is a
            // GeometryReader that takes any width offered; Holdings tiles have no series.
            // `.topLeading` keeps a shorter tile's text on the same lines as its
            // neighbours. With no proposal (how the layout measures) both maxima are inert.
            .frame(minWidth: 88, maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .padding(.horizontal, 10)
            .padding(.vertical, 9)
            .background(AppColors.cardBackground)
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            // Home built its cards before `cardSurface` existed, so it was the one
            // screen with no edge in light — a #FFFFFF card on the #F4F5F8 page is
            // 1.09:1. The clip stays (it bounds the sparkline's gradient fill), so the
            // edge goes on as an overlay. `cardEdge` means light only; dark is
            // untouched, which is the look this screen already had.
            .cardBorder(cornerRadius: 12)
            // A Button hit-tests what its label DRAWS; declare the shape so the whole
            // tile stays tappable whatever the background becomes.
            .contentShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
        .buttonStyle(.plain)
        // The chip is read whether or not it found room on screen.
        .accessibilityValue(extendedAccessibilityValue)
    }

    /// The pre-market / after-hours move this tile shows NOW, or nil — `AssetRow`'s rule.
    ///
    /// The backend sends a print only outside the regular session, but a saved Home
    /// snapshot (`HomeDashboardSnapshotStore`, up to 96 h old) can still paint this
    /// morning's pre-market print after the bell — so the bell decides here too, on New
    /// York's clock (owner rule 2026-10-29, "ET for markets"), never the phone's.
    private var extendedMove: (session: ExtendedSession, percent: Double)? {
        guard !item.isDelisted, item.changeKnown,
              let session = item.extendedSession,
              let percent = item.extendedChangePercent, percent.isFinite else { return nil }
        if case .open? = MarketHoursUtil.liveSessionStatus() { return nil }
        return (session, percent)
    }

    /// `☾ +0.08%` (after hours) or `☀ -0.35%` (pre-market), left of the day change.
    ///
    /// Shown WHOLE or not at all: when it does not fit beside the day change (two
    /// double-digit moves, a large text size), `ViewThatFits` falls back to the zero-size
    /// view instead of squeezing a number into "…". `.layoutPriority(-1)` lets the day
    /// change take its full width first.
    ///
    /// ⚠️ `idealWidth: 0` is what keeps it from WIDENING the strip. `EqualWidthHStack`
    /// sizes every tile from the widest tile's IDEAL width, so a slot that reported the
    /// chip's width would make every tile in the row wider instead of letting the chip
    /// drop. At ideal size the slot is zero wide; placed in the real cell it takes what the
    /// day change leaves, and the chip shows only if it fits there.
    @ViewBuilder
    private var extendedMoveChip: some View {
        if let move = extendedMove {
            ViewThatFits(in: .horizontal) {
                PriceChangeLabel(
                    changePercent: move.percent,
                    leadingSymbol: move.session.symbolName,
                    fontSize: 9
                )
                .padding(.trailing, AppSpacing.xs)
                Color.clear.frame(width: 0, height: 0)
            }
            .frame(minWidth: 0, idealWidth: 0, maxWidth: .infinity, alignment: .trailing)
            .layoutPriority(-1)
        }
    }

    /// The gray after-hours tail, outside New York's regular session only — the chip's own
    /// clock rule, so a saved snapshot painted after the bell never draws yesterday's
    /// after-hours over the new day's line, and only beside a chip.
    private var afterHoursTail: SparklineTail? {
        guard extendedMove != nil else { return nil }
        return item.afterHoursTail
    }

    /// "After hours +0.08%" — VoiceOver hears the move whether or not the chip had room.
    private var extendedAccessibilityValue: String {
        guard let move = extendedMove else { return "" }
        let normalized = move.percent == 0 ? 0 : move.percent
        return "\(move.session.spokenName) \(normalized >= 0 ? "+" : "")\(String(format: "%.2f", normalized))%"
    }

    /// The "Delisted" pill: `textSecondary` ink on the pill's own opaque surface (never
    /// `neutral`, which is amber). VoiceOver reads the whole headline.
    private var delistedPill: some View {
        TintedTagBadge(text: DelistedListing.pillText, color: AppColors.textSecondary)
            .accessibilityLabel(item.delisting?.spokenHeadline ?? DelistedListing.pillText)
    }
}

#Preview {
    // The tile fills whatever it is offered, so preview it in the layout that ships.
    // The third tile has no sparkline: it must still match the others' height.
    EqualWidthHStack(spacing: 10) {
        MarketPulseCard(item: MockHomeRepository.pulse[0])
        MarketPulseCard(item: MockHomeRepository.pulse[3])
        MarketPulseCard(item: MarketPulseItem(
            name: "ORCL", symbol: "ORCL", type: .stock,
            priceText: "229.87", changeText: "+0.41%", isPositive: true, spark: []
        ))
    }
    .padding()
    .background(AppColors.background)
}

// Outside New York's regular session: the ☾ / ☀ chip sits left of the day change and the
// line continues in gray. The third tile's two double-digit moves cannot both fit, so its
// chip drops whole (the tile must NOT widen the row); Bitcoin never gets one. During the
// regular session the chips correctly vanish (they follow New York's clock).
#Preview("Extended hours") {
    @MainActor func tile(_ name: String, _ symbol: String, _ price: String, _ change: Double,
              session: ExtendedSession?, extended: Double?) -> MarketPulseItem {
        MarketPulseItem(
            name: name, symbol: symbol, type: .etf,
            priceText: price, changeText: String(format: "%+.2f%%", change),
            isPositive: change >= 0,
            spark: [100, 100.4, 99.8, 100.2, 100.9, 101.1, 100.8, 101.3],
            previousClose: 100.2,
            sparkFrom: 0, sparkTo: 1,
            extendedSession: session,
            extendedChangePercent: extended,
            extendedSparkline: extended == nil ? [] : [101.3, 101.4, 101.2, 101.6],
            extendedRegularShare: extended == nil ? nil : 0.619,
            extendedSpanTo: extended == nil ? nil : 0.9
        )
    }
    return ScrollView(.horizontal) {
        EqualWidthHStack(spacing: 10) {
            MarketPulseCard(item: tile("S&P 500 ETF", "SPY", "724.36", 0.45,
                                       session: .afterHours, extended: 0.12))
            MarketPulseCard(item: tile("Nasdaq ETF", "ONEQ", "94.86", -0.84,
                                       session: .preMarket, extended: -0.35))
            MarketPulseCard(item: tile("Russell 2000 ETF", "IWM", "250.10", -12.37,
                                       session: .afterHours, extended: -10.25))
            MarketPulseCard(item: MockHomeRepository.pulse[5])   // Bitcoin: never a chip
        }
        .padding()
    }
    .background(AppColors.background)
}

// A confirmed delisting in the Your Watchlist strip: the pill replaces the price, with no
// sparkline and no change; the strip still gives every tile one cell size.
#Preview("Delisted") {
    EqualWidthHStack(spacing: 10) {
        MarketPulseCard(item: MarketPulseItem(
            name: "ORCL", symbol: "ORCL", type: .stock,
            priceText: "229.87", changeText: "+0.41%", isPositive: true, spark: []
        ))
        MarketPulseCard(item: MarketPulseItem(
            name: "ROKU", symbol: "ROKU", type: .stock,
            priceText: "160.52", changeText: "—", isPositive: false, spark: [],
            changeKnown: false, delisting: .sample
        ))
    }
    .padding()
    .background(AppColors.background)
}
