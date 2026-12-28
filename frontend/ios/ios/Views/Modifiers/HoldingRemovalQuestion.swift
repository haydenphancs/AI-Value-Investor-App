//
//  HoldingRemovalQuestion.swift
//  ios
//
//  Asks before a ticker leaves a portfolio together with the shares or value the user typed for
//  it: nothing else keeps that number. Every screen that can remove a ticker asks with this.
//

import SwiftUI

struct HoldingRemoval {
    let message: String
    let remove: () -> Void

    /// Out of one portfolio. nil when no amount was typed for `tickers` there: nothing is lost, so
    /// nothing is asked. With `amountsAreKnown` false the portfolios could not be read: `portfolio`
    /// may miss an amount typed on another device, so it asks anyway.
    init?(
        of tickers: [String], from portfolio: Portfolio, amountsAreKnown: Bool = true,
        remove: @escaping () -> Void
    ) {
        let losing = tickers.filter(portfolio.hasAmount)
        if !losing.isEmpty {
            message = "The amount you entered for \(losing.formatted()) in “\(portfolio.name)” will be deleted too."
        } else if !amountsAreKnown {
            message = "Any amount you entered for \(tickers.formatted()) in “\(portfolio.name)” will be deleted too."
        } else {
            return nil
        }
        self.remove = remove
    }

    /// Out of every portfolio, and off the watchlist.
    init(everywhere ticker: String, remove: @escaping () -> Void) {
        message = "\(ticker) comes off your watchlist and out of every portfolio, with any amount you entered for it."
        self.remove = remove
    }
}

extension View {
    /// Shows `removal` as a question while it is set.
    func holdingRemovalQuestion(_ removal: Binding<HoldingRemoval?>) -> some View {
        alert(
            "Remove this ticker?",
            isPresented: Binding(
                get: { removal.wrappedValue != nil },
                set: { if !$0 { removal.wrappedValue = nil } }
            ),
            presenting: removal.wrappedValue
        ) { question in
            Button("Cancel", role: .cancel) {}
            Button("Remove", role: .destructive, action: question.remove)
        } message: { question in
            Text(question.message)
        }
    }
}

#Preview {
    AppColors.background
        .ignoresSafeArea()
        .holdingRemovalQuestion(.constant(HoldingRemoval(everywhere: "NVDA") {}))
}
