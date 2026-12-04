//
//  EarningsLiveScreen.swift
//  ios
//
//  Screen: one report's live results on their own — where a tapped earnings-result push or
//  Alerts row opens straight away (`AlertDestination.liveResultsDestination`, owner 2026-12-03:
//  "it should open the Earnings Results right away"), and where "See live results" goes from any
//  other detail. Opened by `AlertDestinationCover` inside its own NavigationStack, like every other
//  destination, with the same `EarningsLiveResultsCard` the Tracking sheet shows, so the two never
//  disagree.
//
//  It opens on the sheet's own header (`AlertHeroHeader`): "Earnings Results" over "CRM reported
//  DEC 2, 2026", and the date follows the card's answer if the report moved.
//

import SwiftUI

struct EarningsLiveScreen: View {
    let ticker: String
    /// "YYYY-MM-DD" from the route — what the card asks about.
    private let reportDate: String?
    #if DEBUG
    /// Previews only: the card draws this answer and never calls the network.
    private var previewAnswer: EarningsLiveResponse? = nil
    #endif

    /// The card's newest answer: its date wins over the route's, and its status decides whether
    /// the header may say "reported".
    @State private var answer: EarningsLiveResponse?

    @Environment(\.dismiss) private var dismiss

    init(ticker: String, reportDate: String?) {
        self.ticker = ticker
        self.reportDate = reportDate
    }

    #if DEBUG
    /// Previews only: draws `answer` and never calls the network.
    init(previewing answer: EarningsLiveResponse) {
        self.ticker = answer.ticker
        self.reportDate = answer.reportDate
        self.previewAnswer = answer
    }
    #endif

    /// "CRM reported DEC 2, 2026". Until the first answer it reads the route's date (the push
    /// said the results are out); after it, only while the answer shows them in: a report
    /// still awaited, moved or not scheduled reads "CRM earnings", never "reported".
    private var subtitle: String {
        let symbol: String = ticker.uppercased()
        guard let answer else {
            return EarningsLiveDates.reportedLine(ticker: symbol, reportDate: reportDate,
                                                  month: "", day: 0)
        }
        guard EarningsLiveDates.hasReported(answer.liveStatus, resultsIn: answer.resultsIn) else {
            return "\(symbol) earnings"
        }
        return EarningsLiveDates.reportedLine(ticker: symbol, reportDate: answer.reportDate,
                                              month: "", day: 0)
    }

    var body: some View {
        ZStack {
            AppColors.background
                .ignoresSafeArea()

            ScrollView(showsIndicators: false) {
                VStack(spacing: AppSpacing.xl) {
                    // The earnings alert's own icon (`AppAlert.iconName` / `iconColor`).
                    AlertHeroHeader(iconName: "bell.fill", iconColor: AppColors.primaryBlue,
                                    title: "Earnings Results", subtitle: subtitle)
                        .padding(.top, AppSpacing.xxl)

                    card
                        .padding(.horizontal, AppSpacing.lg)
                }
                .padding(.bottom, AppSpacing.xl)
            }
        }
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .principal) {
                Text("Earnings Results")
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.textPrimary)
            }
            ToolbarItem(placement: .confirmationAction) {
                Button("Done") { dismiss() }
                    .font(AppTypography.bodyEmphasis)
                    .foregroundColor(AppColors.primaryBlue)
            }
        }
    }

    @ViewBuilder
    private var card: some View {
        #if DEBUG
        if let previewAnswer {
            EarningsLiveResultsCard(previewing: previewAnswer)
        } else {
            liveCard
        }
        #else
        liveCard
        #endif
    }

    private var liveCard: some View {
        EarningsLiveResultsCard(ticker: ticker, reportDate: reportDate,
                                onAnswer: { answer = $0 })
    }
}

#if DEBUG
#Preview {
    NavigationStack {
        EarningsLiveScreen(previewing: .sampleData)
    }
}
#endif
