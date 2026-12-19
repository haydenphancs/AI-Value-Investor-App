//
//  PriceChangeLabel.swift
//  ios
//
//  Atom: Price change label with arrow indicator
//

import SwiftUI

struct PriceChangeLabel: View {
    let changePercent: Double
    /// The same move in dollars, when the caller can supply it. Only ever affects the
    /// rendered STRING — never the sign, the colour or the arrow (see below).
    var changeAmount: Double? = nil
    var mode: ChangeDisplayMode = .percent
    var showArrow: Bool = true
    /// An SF Symbol drawn where the arrow goes, in the same colour: the Tracking row's
    /// pre-market / after-hours chip (`ExtendedSession.symbolName`). Direction then reads
    /// from the sign and the colour alone. Nil keeps the up/down arrow.
    var leadingSymbol: String? = nil
    /// The day change in a portfolio row: what a caller gets unless it asks for a size.
    static let dayChangeSize: CGFloat = 13
    var fontSize: CGFloat = PriceChangeLabel.dayChangeSize
    /// `false` when the caller's backend row said the move is UNKNOWN (`change_known`),
    /// in which case `changePercent` is the wire's non-Optional placeholder `0` and must
    /// not be read as "+0.00%". Renders exactly like a NaN: em dash, no arrow, neutral.
    var isKnown: Bool = true

    /// The label's own text font, for a figure that must look like it but is not this label (the
    /// weekly movers' % is the server's one-decimal text).
    static func textFont(size: CGFloat = PriceChangeLabel.dayChangeSize) -> Font {
        .system(size: size, weight: .semibold)
    }

    /// Signed zero collapsed to +0. `-0.0` is the value any barely-negative move
    /// rounds to server-side, and it breaks BOTH readers below in opposite
    /// directions: `-0.0 >= 0` is `true` (so the arrow and colour say "up") while
    /// `String(format: "%.2f", -0.0)` preserves the sign bit and prints "-0.00" —
    /// the label rendered the literal string "+-0.00%". Normalising once here
    /// keeps the arrow, the colour and the text agreeing on one sign.
    private var normalizedChange: Double {
        changePercent == 0 ? 0 : changePercent
    }

    /// The signed-zero normalisation above cannot help a NaN (`nan == 0` is false), and
    /// `nan >= 0` is false, so an unguarded NaN rendered a red DOWN arrow next to the
    /// literal text "nan%" — indistinguishable from a real decline.
    private var isFinite: Bool { isKnown && changePercent.isFinite }

    private var isPositive: Bool {
        normalizedChange >= 0
    }

    /// ⚠️ `mode` switches the STRING ONLY. `isPositive`, `color` and the arrow above keep
    /// reading `changePercent`, because that path carries the two guards this file exists
    /// for — the signed-zero normalisation and the NaN check — and both were real shipped
    /// bugs. Deriving direction from `changeAmount` instead would reintroduce them on a
    /// second, unguarded input.
    private var formattedChange: String {
        guard isFinite else { return "—" }
        if mode == .amount {
            // No computable dollar value degrades to the same em dash rather than falling
            // back to the percentage: an unlabelled percent sitting in a column of dollars
            // is a wrong number, not a degraded one.
            guard let amount = changeAmount, amount.isFinite else { return "—" }
            return TrackedAsset.formatSignedCurrency(amount)
        }
        let sign = isPositive ? "+" : ""
        return "\(sign)\(String(format: "%.2f", normalizedChange))%"
    }

    private var color: Color {
        guard isFinite else { return AppColors.textSecondary }
        return isPositive ? AppColors.gain : AppColors.loss
    }

    var body: some View {
        HStack(spacing: 2) {
            // Suppressed for non-finite input: an arrow asserts a direction, and there
            // isn't one to assert.
            if showArrow, isFinite {
                Image(systemName: leadingSymbol
                      ?? (isPositive ? "arrowtriangle.up.fill" : "arrowtriangle.down.fill"))
                    .font(.system(size: fontSize * 0.7))
            }

            Text(formattedChange)
                .font(Self.textFont(size: fontSize))
                // One line, always. A dollar string is far longer than a percent, and at the
                // largest Dynamic Type sizes a wrap here would change the row's intrinsic
                // height — which AssetsListSection measures to size the whole List.
                .lineLimit(1)
                .minimumScaleFactor(0.8)
        }
        .foregroundColor(color)
    }
}

#Preview {
    VStack(spacing: 12) {
        PriceChangeLabel(changePercent: 2.34)
        PriceChangeLabel(changePercent: -1.23)
        PriceChangeLabel(changePercent: 5.67, showArrow: false)
        PriceChangeLabel(changePercent: -0.45, fontSize: 16)
        // Degradation cases — every one of these reached a user as a wrong-looking
        // number before it was guarded. Expected: "+0.00%" up, then three em dashes
        // with NO arrow and neutral (never red) colour.
        PriceChangeLabel(changePercent: -0.0)
        PriceChangeLabel(changePercent: .nan)
        PriceChangeLabel(changePercent: .infinity)
        PriceChangeLabel(changePercent: -.infinity)
        PriceChangeLabel(changePercent: 0, isKnown: false)

        // Amount mode. Last one has no computable dollar value -> "—", NOT the percent.
        PriceChangeLabel(changePercent: 2.34, changeAmount: 3.41, mode: .amount)
        PriceChangeLabel(changePercent: -1.23, changeAmount: -0.05, mode: .amount)
        PriceChangeLabel(changePercent: -0.0, changeAmount: -0.0, mode: .amount)
        PriceChangeLabel(changePercent: 1.5, changeAmount: nil, mode: .amount)

        // The extended-hours chip: a moon / sun in place of the arrow.
        PriceChangeLabel(changePercent: 0.08, leadingSymbol: "moon.fill", fontSize: 10)
        PriceChangeLabel(changePercent: -0.35, leadingSymbol: "sun.max.fill", fontSize: 10)
    }
    .padding()
    .background(AppColors.background)
}
