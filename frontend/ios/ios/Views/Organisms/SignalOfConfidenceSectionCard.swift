//
//  SignalOfConfidenceSectionCard.swift
//  ios
//
//  Organism: Complete Signal of Confidence Section card for the Financial tab
//  Displays dividends, buybacks, and shares outstanding over time
//

import SwiftUI

struct SignalOfConfidenceSectionCard: View {
    // MARK: - Properties

    let signalData: SignalOfConfidenceSectionData
    let onDetailTapped: () -> Void
    /// 2026-12-21 (FIN-STATE-2): the SEC check on FMP's buyback figure could not run for this
    /// build (`degraded` holds "buyback_check"). The figure can be employee tax withholding
    /// (INTC's "buybacks"), so everything built from it is withheld under one muted line: the
    /// chart's buyback bars and cells, the buyback / total yield and a yield-graded buyback
    /// status. The dividend figures never read it, and "Diluting" rests on the share count
    /// alone and still shows. Defaults to false.
    var buybacksUnchecked: Bool = false

    // MARK: - State

    /// The Yield % / Capital $ choice, saved on this device so the card opens the way the
    /// user last left it. It was `@State`: `TickerDetailView`'s tab switch tears the
    /// Financials tab down, so every tab switch, ticker and relaunch reset it to Yield
    /// (TestFlight 1.0 (9): "set up once and permanently keep them"). `@AppStorage` keeps
    /// every live card in step, so a screen further down the stack follows the change.
    /// A stable token, never the toggle wording ("Yield (%)"); "" or an unknown token reads
    /// as Yield and is not written back. A display preference of this phone, not account
    /// data: deliberately NOT cleared by `AppState.discardDataForEndedSession()`.
    @AppStorage("caydex_capital_return_view") private var storedViewToken: String = ""
    @State private var showInfoSheet: Bool = false

    /// The saved view (or Yield). Assigned only from a toggle tap, which saves it.
    private var selectedView: SignalOfConfidenceViewType {
        get { SignalOfConfidenceViewType(preferenceToken: storedViewToken) ?? .yield }
        nonmutating set { storedViewToken = newValue.preferenceToken }
    }

    // MARK: - Body

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Header with title, info icon, and detail link
            headerSection

            // 2026-12-21 (FIN-STATE-2): the buyback figure is unchecked — said, never silent.
            if buybacksUnchecked {
                buybacksUncheckedNote
            }

            // View toggle (Yield % / Capital $). 2026-12-21 (SOC-IOS-1): amounts are in the
            // filer's reporting currency, labelled, never converted ("Capital (TWD)", "TWD 130B");
            // nil or USD keeps "$" byte for byte, as the report's mini chart does. 2026-12-22:
            // amounts in two currencies carry no symbol at all ("Capital", "130B").
            SignalOfConfidenceViewToggle(selectedView: Binding(
                get: { selectedView },
                set: { selectedView = $0 }
            ), currency: signalData.reportingCurrency, currencyMixed: signalData.currencyMixed)
                .padding(.leading, AppSpacing.xs)

            // Main chart
            SignalOfConfidenceChartView(
                dataPoints: signalData.dataPoints,
                viewType: selectedView,
                yieldsKnown: signalData.summary.yieldsKnown,
                reportingCurrency: signalData.reportingCurrency,
                currencyMixed: signalData.currencyMixed,
                buybacksUnchecked: buybacksUnchecked
            )
            .padding(.top, AppSpacing.sm)

            // 2026-12-22: why the Capital view's amounts carry no symbol — the window mixes two
            // reporting currencies (a filer under four quarters past a change). Never "$".
            if signalData.currencyMixed && selectedView == .capital {
                Text(SignalOfConfidenceFormat.mixedCurrencyNote)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }

            // Say what a yield bar IS, truthfully for EVERY bar. A bar is a trailing twelve
            // months (it was the quarter x4, which turned payment timing into fake swings)
            // — except where four consecutive quarters of cash flow are not on file (a
            // recent listing's first bars, the three after a missing quarter), which the
            // server still builds as that quarter x4 (x2 for a six-month report). The wire does
            // not mark which bars those are, so the caption names both bases.
            if selectedView == .yield && !signalData.dataPoints.isEmpty {
                Text(signalData.yieldBasisCaption)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }

            // The key for an all-"—" Yield view (2026-12-20).
            if !signalData.summary.yieldsKnown && selectedView == .yield {
                Text("Yields couldn't be worked out for this company.")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }

            // The key for the chart's "—" dividend/buyback cells, in BOTH views (the label
            // rows print it in Yield and Capital alike) and only when some quarter has no
            // cash-flow figures — otherwise there is no dash to explain. It names its two
            // rows, because the shares row prints its own "—" for an unreported share
            // count, and it names no CAUSE: the flag is false both for a quarter missing
            // from the filing history and for a series whose cash-flow fetch failed, so
            // "no filing on record" would be a false claim about the company in the second.
            // While the buyback figures are unchecked EVERY buyback cell is "—" for that reason
            // (the note below says so), so the key then names the dividend row only.
            if signalData.hasUnreportedCashFlow {
                Text(buybacksUnchecked
                     ? "— in Dividends = cash-flow figures unavailable for that quarter"
                     : "— in Dividends/Buybacks = cash-flow figures unavailable for that quarter")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }

            // Legend
            SignalOfConfidenceLegendView()
                .frame(maxWidth: .infinity)
                .padding(.top, AppSpacing.sm)

            // Dividend Info — or, for a non-payer, the buyback half on its own.
            // `dividendInfo` is nil for every company that pays no dividend, so this
            // branch used to render nothing at all and the buyback verdict (which
            // never depended on dividends) was silently dropped.
            if let dividendInfo = signalData.dividendInfo {
                // `dividendYield` (dividend-only) sits beside the dividend-only average;
                // the total shareholder yield gets its own row. It used to pass
                // `totalYield` into the row above the average — apples to oranges.
                // 2026-12-21 (FIN-STATE-2): an unchecked buyback figure withholds the total
                // yield and a yield-graded buyback status (dilution still shows); the
                // dividend rows need no buyback figure and stay.
                DividendInfoCard(
                    dividendInfo: dividendInfo,
                    dividendYield: signalData.summary.dividendYield,
                    totalYield: signalData.summary.totalYield,
                    yieldsKnown: signalData.summary.yieldsKnown,
                    buybacksChecked: !buybacksUnchecked
                )
                    .padding(.top, AppSpacing.md)
            } else {
                BuybackOnlyInfoCard(
                    buybackStatus: signalData.summary.buybackStatus,
                    buybackYield: signalData.summary.buybackYield,
                    shareCountChange: signalData.summary.shareCountChange,
                    shareCountChangeKnown: signalData.summary.shareCountChangeKnown,
                    // "+36.3% since Q4 '24" — the span the change is measured over.
                    shareCountWindowStart: signalData.shareCountWindowStart,
                    // 2026-12-21 (FIN-STATE-2): as above — no buyback yield or status from an
                    // unchecked figure; the share count change is the filing's and stays.
                    yieldsKnown: signalData.summary.yieldsKnown,
                    buybacksChecked: !buybacksUnchecked
                )
                    .padding(.top, AppSpacing.md)
            }
        }
        .padding(.horizontal, AppSpacing.md)
        .padding(.vertical, AppSpacing.lg)
        .background(
            RoundedRectangle(cornerRadius: AppCornerRadius.large)
                .cardFill()
        )
        .sheet(isPresented: $showInfoSheet) {
            SignalOfConfidenceInfoSheet()
        }
    }

    // MARK: - Header Section

    private var headerSection: some View {
        HStack {
            Text("Signal of Confidence")
                .font(AppTypography.heading)
                .foregroundColor(AppColors.textPrimary)

            Spacer()

            SignalOfConfidenceInfoIcon {
                showInfoSheet = true
            }

            // The "Details" affordance is hidden: all six handlers in
            // TickerDetailViewModel are `print()` stubs — no detail screen
            // exists — so the button did nothing when tapped. The callback
            // parameter is intentionally kept so re-enabling is a one-line
            // change once the drill-down ships.
            // Button(action: onDetailTapped) {
            // Text("Details")
            // .font(AppTypography.bodySmallEmphasis)
            // .foregroundColor(AppColors.primaryBlue)
            // }
            // .buttonStyle(.plain)
        }
    }

    // MARK: - Buybacks Unchecked Note

    /// 2026-12-21 (FIN-STATE-2): Growth's partial-data line, worded for the unchecked buyback
    /// figure (the chat tool tells Cay AI the same: "could not be checked against the
    /// company's filing").
    private var buybacksUncheckedNote: some View {
        HStack(alignment: .firstTextBaseline, spacing: AppSpacing.xs) {
            Image(systemName: "exclamationmark.triangle")
                .font(AppTypography.iconXS)
                .foregroundColor(AppColors.caution)
                .accessibilityHidden(true)
            Text("Buyback figures couldn't be checked against the company's filing right now, so they're withheld (—) until they can be.")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}

// MARK: - Saved-choice token

/// What the saved view is stored as: the case name, never `rawValue` — that is the toggle's
/// wording ("Yield (%)"). An unknown token decodes to nil, so the card shows Yield and leaves
/// the store alone.
private extension SignalOfConfidenceViewType {
    var preferenceToken: String {
        switch self {
        case .yield: return "yield"
        case .capital: return "capital"
        }
    }

    init?(preferenceToken: String) {
        guard let match = Self.allCases.first(where: { $0.preferenceToken == preferenceToken }) else { return nil }
        self = match
    }
}

// MARK: - Preview

#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        ScrollView {
            VStack(spacing: AppSpacing.lg) {
                SignalOfConfidenceSectionCard(
                    signalData: SignalOfConfidenceSectionData.sampleData,
                    onDetailTapped: {}
                )

                // Interior cash-flow gap (Q4 '24): its cells read "—" and the card adds the
                // one-line key for that dash.
                SignalOfConfidenceSectionCard(
                    signalData: SignalOfConfidenceSectionData.sampleInteriorCashFlowGap,
                    onDetailTapped: {}
                )

                // Returns no capital and dilutes: an empty bar band with its note, no left
                // axis, "$0" cells, and "+37.5% since Q4 '24" in the buyback card.
                SignalOfConfidenceSectionCard(
                    signalData: SignalOfConfidenceSectionData.sampleNoCapitalReturnDiluting,
                    onDetailTapped: {}
                )

                // 2026-12-21: `degraded: ["buyback_check"]` — the note, and no yield summary or
                // buyback status from the unchecked figure.
                SignalOfConfidenceSectionCard(
                    signalData: SignalOfConfidenceSectionData.sampleData,
                    onDetailTapped: {},
                    buybacksUnchecked: true
                )
            }
            .padding()
        }
    }
}
