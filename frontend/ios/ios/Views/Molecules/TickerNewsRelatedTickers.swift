//
//  TickerNewsRelatedTickers.swift
//  ios
//
//  Molecule: Row of related ticker chips for news card
//

import SwiftUI

struct TickerNewsRelatedTickers: View {
    let tickers: [String]
    /// The screen's own symbol, in `NewsTickerChip.ownChipSymbol`'s spelling (a coin or a
    /// commodity as its pair). Its chip is drawn highlighted and is NOT a button: tapping it
    /// pushed the screen the reader was already on. nil (the Updates feed) highlights nothing.
    var currentTicker: String?
    var onTickerTap: ((String) -> Void)?

    var body: some View {
        // Wrap onto new lines instead of an HStack that squeezes every chip onto
        // one row — with many related tickers the chips got so compressed the
        // symbols wrapped mid-text ("SC\nHW") and were unreadable.
        FlowLayout(spacing: AppSpacing.sm, lineSpacing: AppSpacing.sm) {
            ForEach(tickers, id: \.self) { ticker in
                let isOwn = NewsTickerChip.isOwnSymbol(ticker, ownChipSymbol: currentTicker)
                // Interactive only where a handler exists (the detail News tabs,
                // which navigate to that ticker) and never for the screen's own symbol.
                // On the Updates feed there is no ticker-nav path, so the chip renders
                // as a plain informative label rather than a Button that silently
                // swallows the tap.
                if let onTickerTap, !isOwn {
                    Button(action: { onTickerTap(ticker) }) {
                        RelatedTickerChip(symbol: ticker, isHighlighted: false)
                    }
                    .buttonStyle(PlainButtonStyle())
                } else {
                    RelatedTickerChip(symbol: ticker, isHighlighted: isOwn)
                        .accessibilityAddTraits(isOwn ? .isSelected : [])
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

#Preview {
    VStack(spacing: AppSpacing.lg) {
        // The own symbol is highlighted and not tappable; the others are buttons.
        TickerNewsRelatedTickers(
            tickers: ["AAPL", "MSFT"],
            currentTicker: "AAPL",
            onTickerTap: { _ in }
        )

        // A coin's pair matches its bare chip.
        TickerNewsRelatedTickers(
            tickers: ["BTC", "COIN", "MSTR"],
            currentTicker: "BTCUSD",
            onTickerTap: { _ in }
        )

        // The Updates feed: no own symbol, no taps.
        TickerNewsRelatedTickers(
            tickers: ["AAPL", "GOOGL"]
        )
    }
    .padding()
    .background(AppColors.background)
}
