//
//  PortfolioInsightsSection.swift
//  ios
//
//  Organism: Portfolio Insights section with a toggle.
//
//  Hidden behind an opt-in `Toggle` because the diversification score is only
//  meaningful when the user has filled in shares / market value for at least
//  some of their watchlist tickers — first-run users see the toggle and an
//  inviting blurb instead of a misleading "0" score.
//
//  Under a server answer (never the offline estimate, never the account gate) it also mounts
//  the active portfolio's two Cay AI surfaces (batch 2, 2026-12-10): the weekly summary card
//  (`PortfolioDigestSection`) and "Ask Cay AI about this portfolio" (`PortfolioAskCayAIEntry`,
//  only while the LIVE answer says `ask_cay_ai: true`), each keyed by the portfolio id.
//

import SwiftUI

struct PortfolioInsightsSection: View {
    let score: DiversificationScore?
    var coverageNote: String? = nil
    /// See `DiversificationCard.hint`.
    var hint: String? = nil
    /// Number of tickers the user has actually entered shares / dollars for.
    /// When this is between 1 and `minimumHoldings - 1` the score is nil (you
    /// can't diversify a single position), so we show an explanatory hint
    /// instead of the first-run empty state.
    var enteredHoldingsCount: Int = 0
    /// The answer is not known yet (not "too few holdings", not a failure): a neutral loading
    /// card with no call to action. Never the first-run "Set up" card over an unknown answer.
    var isResolving: Bool = false
    /// The spinner inside the loading card — only while a request is actually on the wire, so
    /// a hidden, never-opened tab mounts no ProgressView.
    var showsProgress: Bool = true
    /// The answer could not be had: says so, with `onRetry`.
    var didFail: Bool = false
    /// The account gate is up for Holdings: a neutral line — no spinner, no Retry (a retry
    /// would re-send a request the client refuses before it leaves the device).
    var isGated: Bool = false
    /// False until the portfolio list is live: the holdings editors are shown but disabled
    /// (hiding them would shift the card when the list lands).
    var configureEnabled: Bool = true
    @Binding var isEnabled: Bool
    var onConfigureTapped: (() -> Void)?
    var onRetry: (() -> Void)? = nil
    /// "Not counted: AMD, SMCI +4" (see `DiversificationCard.uncountedLine`).
    var uncountedLine: String? = nil
    /// The on-demand portfolio Snapshots (`PortfolioSnapshotsCard`: the five-axis radar that
    /// replaced the quality mix on 2026-12-11). `onLoadQuality` nil hides the card.
    var quality: PortfolioQualityDTO? = nil
    var qualityPhase: PortfolioQualityPhase = .idle
    var onLoadQuality: (() -> Void)? = nil
    /// `TrackingViewModel.portfolioInsightsEveryHoldingCounted`: lets the Snapshots card say
    /// "All your stocks'" (false = it never does).
    var everyHoldingCounted: Bool = false
    /// The ACTIVE portfolio's server id while the screen shows its LIVE rows (nil over a
    /// snapshot or with no live list): mounts the weekly Cay AI summary card for it
    /// (`PortfolioDigestSection`, Pro / Max; it draws nothing while the feature is off).
    var digestPortfolioId: String? = nil
    /// `TrackingViewModel.refreshGeneration`: the summary card re-reads on every pull-to-refresh.
    var digestRefreshToken: Int = 0
    /// `TrackingViewModel.portfolioInsightsAskCayAIPortfolioId`: the portfolio a LIVE insights
    /// answer said `ask_cay_ai: true` about, while it is still the active one — never from a
    /// snapshot, a carried answer or the offline estimate. Nil hides the Ask Cay AI entry.
    var askCayAIPortfolioId: String? = nil
    /// True while the weekly summary card shows something Cay AI wrote or chose
    /// (`PortfolioDigestAIShownKey`): the Data Disclaimer then also says
    /// `PortfolioDigestCopy.aiMayContainErrors`. Written by the scored branch's
    /// `.onPreferenceChange`, and reset to false when that branch goes away
    /// (`showsScoredBranch`): a listener that is no longer on screen never reports false.
    @State private var aiSummaryShown: Bool = false
    /// The weekly summary's rating changes, handed up by the summary card
    /// (`PortfolioRatingChangesKey`) and drawn at the foot of the Snapshots card. Dropped with the
    /// scored branch like `aiSummaryShown`, and drawn only through `ratingChanges(_:for:)`.
    @State private var ratingChanges: PortfolioRatingChanges? = nil

    /// The handed-up changes, only while they are about the portfolio whose summary is mounted: a
    /// switch can draw one frame before the new portfolio's card reports.
    static func ratingChanges(_ published: PortfolioRatingChanges?,
                              for portfolioId: String?) -> PortfolioRatingChanges? {
        guard let published, published.portfolioId == portfolioId else { return nil }
        return published
    }

    /// True while `content` draws the scored branch — the only place the summary card, and so
    /// `PortfolioDigestAIShownKey`, lives. Mirrors `content`'s first three conditions.
    private var showsScoredBranch: Bool {
        isEnabled && !isGated && score != nil
    }

    /// The Data Disclaimer under the section. The weekly summary card draws no disclaimer of
    /// its own (owner 2026-12-13: "we already have it below it"), so while it shows AI-written
    /// parts this line also says they may contain errors (owner 2026-12-13: "yes. add it").
    static func dataDisclaimerText(aiSummaryShown: Bool) -> String {
        let base: String = "Data Disclaimer: A diversification measure of the holdings you entered — "
            + "not personalized investment advice or a recommendation to buy or sell. "
            + "For educational purposes only."
        guard aiSummaryShown else { return base }
        return base + " " + PortfolioDigestCopy.aiMayContainErrors
    }

    /// The id the Ask Cay AI entry is mounted for, or nil. Both halves must agree: the
    /// ViewModel's live-answer id AND the score on screen saying `askCayAI == true` (a kept
    /// snapshot never carries the cue — `TrackingSnapshot` strips it — and the offline
    /// estimate never has it), so the entry can never appear from a stored or guessed answer.
    static func askCayAIEntryId(_ liveAnswerId: String?, score: DiversificationScore) -> String? {
        guard let liveAnswerId, !score.isOfflineEstimate, score.askCayAI == true else { return nil }
        return liveAnswerId
    }

    var body: some View {
        VStack(alignment: .leading, spacing: AppSpacing.lg) {
            // Section Header — title + toggle, always visible.
            HStack {
                Text("Portfolio Insights")
                    .font(AppTypography.heading)
                    .foregroundColor(AppColors.textPrimary)

                Spacer()

                // Labelled for VoiceOver (it announced a bare "switch"), visually hidden: the
                // heading beside it already says what it turns on.
                Toggle("Show Portfolio Insights", isOn: $isEnabled)
                    .labelsHidden()
                    .tint(AppColors.primaryBlue)
            }
            .padding(.horizontal, AppSpacing.lg)

            content
        }
        .padding(.top, AppSpacing.lg)
        .padding(.bottom, AppSpacing.sm)
        // The flag outlives the branch that writes it (Insights off, the account gate, no
        // score): drop it then, so the Data Disclaimer never keeps the AI line with no summary.
        // Not `.onDisappear`: that also fires on a tab switch or a push, while the summary is
        // still the one on screen.
        .onChange(of: showsScoredBranch) { _, visible in
            if !visible {
                aiSummaryShown = false
                ratingChanges = nil
            }
        }
    }

    @ViewBuilder
    private var content: some View {
        if !isEnabled {
            collapsedHint
        } else if isGated {
            gatedHint
        } else if let score = score {
            // The order is the owner's (2026-12-18): "weekly top movers, Snapshots, then
            // diversification card". The first two are server reads that can be absent, so the
            // Diversification card is first over the offline estimate.
            VStack(alignment: .trailing, spacing: AppSpacing.xs) {
                weeklySummary(for: score)

                // Never over the offline estimate: the ratings are a server read.
                if let onLoadQuality, !score.isOfflineEstimate {
                    PortfolioSnapshotsCard(quality: quality, phase: qualityPhase, onLoad: onLoadQuality,
                                           everyHoldingCounted: everyHoldingCounted,
                                           changes: Self.ratingChanges(ratingChanges, for: digestPortfolioId),
                                           startsExpanded: true)
                        .padding(.top, AppSpacing.xs)
                }

                DiversificationCard(score: score, coverageNote: coverageNote, hint: hint,
                                    uncountedLine: uncountedLine)
                    .padding(.top, AppSpacing.xs)

                askCayAI(for: score)

                if onConfigureTapped != nil {
                    Button {
                        onConfigureTapped?()
                    } label: {
                        HStack(spacing: AppSpacing.xxs) {
                            Image(systemName: "pencil")
                                .font(AppTypography.iconXS)
                            Text("Edit holdings")
                                .font(AppTypography.bodySmallEmphasis)
                        }
                        .foregroundColor(AppColors.primaryBlue)
                    }
                    .buttonStyle(.plain)
                    .disabled(!configureEnabled)
                    .opacity(configureEnabled ? 1 : 0.5)
                }

                // Disclaimer — this is the one score computed from the user's OWN
                // holdings, so it is the surface most likely to read as personal
                // advice. It must say plainly that it isn't.
                AnalysisDisclaimerText(text: Self.dataDisclaimerText(aiSummaryShown: aiSummaryShown))
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(.horizontal, AppSpacing.lg)
            .onPreferenceChange(PortfolioDigestAIShownKey.self) { aiSummaryShown = $0 }
            .onPreferenceChange(PortfolioRatingChangesKey.self) { ratingChanges = $0 }
        } else if isResolving {
            resolvingState
        } else if didFail {
            failedState
        } else if enteredHoldingsCount > 0
                    && enteredHoldingsCount < DiversificationThresholds.minimumHoldings {
            needsMoreHoldingsState
        } else {
            emptyState
        }
    }

    /// The weekly summary card ("Weekly Top Movers") for the ACTIVE portfolio: a server read, so
    /// never over the offline estimate. Keyed `.id(portfolioId)`, like the Ask entry below: a
    /// portfolio switch tears the old one down (its ViewModel, its chat, any sheet it holds) and
    /// mounts a fresh one, so nothing of one portfolio is ever shown under another. It gets no
    /// padding here: it spaces itself like its siblings, and draws nothing while it is hidden.
    @ViewBuilder
    private func weeklySummary(for score: DiversificationScore) -> some View {
        if let digestId = digestPortfolioId, !score.isOfflineEstimate {
            PortfolioDigestSection(portfolioId: digestId, refreshToken: digestRefreshToken)
                .id(digestId)
        }
    }

    /// "Ask Cay AI about this portfolio", after the cards. No padding here either: the entry
    /// collapses to zero size when it steps aside, leaving no padded gap behind.
    @ViewBuilder
    private func askCayAI(for score: DiversificationScore) -> some View {
        if let askId = Self.askCayAIEntryId(askCayAIPortfolioId, score: score) {
            PortfolioAskCayAIEntry(portfolioId: askId)
                .id(askId)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var collapsedHint: some View {
        Text("Toggle on to score your portfolio's diversification.")
            .font(AppTypography.caption)
            .foregroundColor(AppColors.textSecondary)
            .padding(.horizontal, AppSpacing.lg)
            .padding(.bottom, AppSpacing.xs)
    }

    /// The account gate is up above (Reconnecting / Sign in): nothing here can load or retry
    /// until it clears, and "sign in" would be false during a reconnect — so a neutral line.
    private var gatedHint: some View {
        Text("Your diversification score appears here once your account is connected.")
            .font(AppTypography.caption)
            .foregroundColor(AppColors.textSecondary)
            .padding(.horizontal, AppSpacing.lg)
            .padding(.bottom, AppSpacing.xs)
    }

    /// Unknown yet. The same card frame as the empty state, so the answer replaces it in place.
    private var resolvingState: some View {
        VStack(spacing: AppSpacing.md) {
            ZStack {
                if showsProgress {
                    ProgressView()
                } else {
                    Image(systemName: "chart.pie")
                        .font(AppTypography.iconDisplay)
                        .foregroundColor(AppColors.textMuted)
                }
            }
            .frame(minHeight: 32)

            Text("Loading your diversification score…")
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.center)
                .padding(.horizontal, AppSpacing.lg)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, AppSpacing.xxl)
        .cardSurface(cornerRadius: AppCornerRadius.large)
        .padding(.horizontal, AppSpacing.lg)
        .accessibilityElement(children: .combine)
    }

    /// The answer could not be had. Says so, and offers one retry — never the "Set up" card,
    /// which would tell a user with entered holdings that they have none.
    private var failedState: some View {
        VStack(spacing: AppSpacing.md) {
            Image(systemName: "exclamationmark.triangle")
                .font(AppTypography.iconDisplay)
                .foregroundColor(AppColors.neutral)
                .accessibilityHidden(true)

            Text("Couldn't load your diversification score.")
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.center)
                .padding(.horizontal, AppSpacing.lg)

            if let onRetry {
                Button {
                    onRetry()
                } label: {
                    Text("Retry")
                        .font(AppTypography.labelEmphasis)
                        .foregroundColor(AppColors.textPrimary)
                        .padding(.horizontal, AppSpacing.lg)
                        .padding(.vertical, AppSpacing.sm)
                        .background(AppColors.cardBackgroundLight)
                        .clipShape(Capsule())
                }
                .buttonStyle(.plain)
                .accessibilityHint("Loads your diversification score again")
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, AppSpacing.xxl)
        .cardSurface(cornerRadius: AppCornerRadius.large)
        .padding(.horizontal, AppSpacing.lg)
    }

    /// Shown when the user has entered at least one holding but fewer than the
    /// minimum needed to score (a single position can't be "diversified"). This
    /// replaces the silent dead-end where one entered holding looked identical
    /// to having entered nothing.
    private var needsMoreHoldingsState: some View {
        let minimum = DiversificationThresholds.minimumHoldings
        return VStack(spacing: AppSpacing.md) {
            Image(systemName: "chart.pie")
                .font(AppTypography.iconDisplay)
                .foregroundColor(AppColors.textMuted)

            Text("Diversification needs at least \(minimum) holdings — you've entered \(enteredHoldingsCount). Add another ticker to this portfolio and enter its shares or amount to see your score.")
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.center)
                .padding(.horizontal, AppSpacing.lg)

            if let onConfigureTapped = onConfigureTapped {
                Button {
                    onConfigureTapped()
                } label: {
                    HStack(spacing: AppSpacing.xxs) {
                        Image(systemName: "pencil")
                            .font(AppTypography.iconXS)
                        Text("Edit holdings")
                            .font(AppTypography.bodySmallEmphasis)
                    }
                    .foregroundColor(AppColors.textOnAccent)
                    .padding(.horizontal, AppSpacing.xl)
                    .padding(.vertical, AppSpacing.sm)
                    .background(AppColors.primaryFill)
                    .cornerRadius(AppCornerRadius.pill)
                }
                .buttonStyle(.plain)
                .disabled(!configureEnabled)
                .opacity(configureEnabled ? 1 : 0.5)
                .padding(.top, AppSpacing.xs)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, AppSpacing.xxl)
        .cardSurface(cornerRadius: AppCornerRadius.large)
        .padding(.horizontal, AppSpacing.lg)
    }

    private var emptyState: some View {
        VStack(spacing: AppSpacing.md) {
            Image(systemName: "chart.pie")
                .font(AppTypography.iconDisplay)
                .foregroundColor(AppColors.textMuted)

            Text("Enter shares or amounts for the tickers you own to see your diversification score.")
                .font(AppTypography.body)
                .foregroundColor(AppColors.textSecondary)
                .multilineTextAlignment(.center)
                .padding(.horizontal, AppSpacing.lg)

            if let onConfigureTapped = onConfigureTapped {
                Button {
                    onConfigureTapped()
                } label: {
                    Text("Set up Portfolio Insights")
                        .font(AppTypography.bodySmallEmphasis)
                        .foregroundColor(AppColors.textOnAccent)
                        .padding(.horizontal, AppSpacing.xl)
                        .padding(.vertical, AppSpacing.sm)
                        .background(AppColors.primaryFill)
                        .cornerRadius(AppCornerRadius.pill)
                }
                .buttonStyle(.plain)
                .disabled(!configureEnabled)
                .opacity(configureEnabled ? 1 : 0.5)
                .padding(.top, AppSpacing.xs)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, AppSpacing.xxl)
        .cardSurface(cornerRadius: AppCornerRadius.large)
        .padding(.horizontal, AppSpacing.lg)
    }
}

#Preview {
    VStack(spacing: AppSpacing.xxl) {
        PortfolioInsightsSection(
            score: DiversificationScore.sampleData,
            coverageNote: "Based on 2 of 3 tickers",
            hint: DiversificationHint.make(scoredHoldings: 2, enteredTickers: 2, totalTickers: 3),
            isEnabled: .constant(true),
            onConfigureTapped: {}
        )
        PortfolioInsightsSection(
            score: nil,
            isEnabled: .constant(true),
            onConfigureTapped: {}
        )
        PortfolioInsightsSection(
            score: nil,
            enteredHoldingsCount: 1,
            isEnabled: .constant(true),
            onConfigureTapped: {}
        )
        PortfolioInsightsSection(
            score: nil,
            isEnabled: .constant(false),
            onConfigureTapped: {}
        )
    }
    .padding(.vertical)
    .background(AppColors.background)
}

#Preview("Server answer with analytics") {
    ScrollView {
        PortfolioInsightsSection(
            score: DiversificationScore.sampleServerAnswer,
            coverageNote: "Based on 7 of 9 tickers",
            hint: DiversificationHint.make(scoredHoldings: 7, enteredTickers: 8, totalTickers: 9),
            isEnabled: .constant(true),
            onConfigureTapped: {},
            uncountedLine: "Not counted: SMCI, AMD",
            onLoadQuality: {},
            askCayAIPortfolioId: "sample-portfolio"
        )
    }
    .background(AppColors.background)
    // The Ask Cay AI entry reads the app state (identity changes, the chat cover).
    .environment(AppState())
    .environment(\.appState, AppState())
}

#Preview("Score v2 with ETF look-through") {
    ScrollView {
        PortfolioInsightsSection(
            score: DiversificationScore.sampleLookThrough,
            coverageNote: "Based on 3 of 3 tickers",
            isEnabled: .constant(true),
            onConfigureTapped: {},
            askCayAIPortfolioId: "sample-portfolio"
        )
    }
    .background(AppColors.background)
    .environment(AppState())
    .environment(\.appState, AppState())
}

#Preview("Unknown, failed, gated") {
    VStack(spacing: AppSpacing.xxl) {
        PortfolioInsightsSection(
            score: nil,
            isResolving: true,
            isEnabled: .constant(true),
            onConfigureTapped: {}
        )
        PortfolioInsightsSection(
            score: nil,
            didFail: true,
            configureEnabled: false,
            isEnabled: .constant(true),
            onConfigureTapped: {},
            onRetry: {}
        )
        PortfolioInsightsSection(
            score: nil,
            isGated: true,
            isEnabled: .constant(true),
            onConfigureTapped: {}
        )
    }
    .padding(.vertical)
    .background(AppColors.background)
}
