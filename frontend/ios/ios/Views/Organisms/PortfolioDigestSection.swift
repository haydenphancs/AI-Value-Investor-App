//
//  PortfolioDigestSection.swift
//  ios
//
//  Organism: the weekly Cay AI summary card for ONE portfolio, titled "Weekly Top Movers" (Pro /
//  Max; built switched off until counsel approves — the server answers `disabled` and this renders
//  nothing). The summary's other half, the rating changes, is drawn by the Snapshots card: this
//  view hands it up (`PortfolioRatingChangesKey`; owner 2026-12-18).
//
//  Placement (the Holdings tab, `PortfolioInsightsSection`): `PortfolioDigestSection(portfolioId:
//  refreshToken:)` with the ACTIVE portfolio's id and the screen's pull-to-refresh count (a
//  refresh re-reads), FIRST of the three cards (owner 2026-12-18), never over the offline
//  estimate or a gated state. It spaces itself like its sibling cards (`.padding(.top,
//  AppSpacing.xs)` on the visible card only, on top of the host stack's xs spacing), so the host
//  adds no padding of its own. Hidden, it is a zero-height view that keeps the `.task` alive, so
//  the host stack's spacing (xs, 4 pt) still applies; only the host can remove that.
//
//  Every state the server can answer has a card here (`PortfolioDigestDisplay`); `disabled`
//  draws nothing, and nothing is drawn before an answer proves the feature is on. The GET runs
//  on appear and whenever the load key changes. There is NO write button (owner 2026-12-13:
//  "Saturday morning, no button"): the server writes each summary on Saturday morning, and the
//  ViewModel writes only a week's first one on its own, or after Allow Cay AI
//  (`PortfolioDigestViewModel` — reads and writes, isolation gate, consent, polling).
//

import SwiftUI

struct PortfolioDigestSection: View {
    let portfolioId: String
    /// The host's pull-to-refresh count: each change re-reads this portfolio's summary (a GET,
    /// never a generate), so a card that failed or hid after a failed read comes back.
    let refreshToken: Int

    @StateObject private var viewModel: PortfolioDigestViewModel
    @Environment(\.appState) private var appState
    @State private var showPaywall = false
    private let loadsOnAppear: Bool

    /// The one entry point for the Holdings tab: the active portfolio's id, and the screen's
    /// pull-to-refresh count (`TrackingViewModel.refreshGeneration`).
    init(portfolioId: String, refreshToken: Int) {
        self.portfolioId = portfolioId
        self.refreshToken = refreshToken
        self._viewModel = StateObject(wrappedValue: PortfolioDigestViewModel())
        self.loadsOnAppear = true
    }

    /// Previews: a ViewModel frozen on one answer, and no request on appear.
    init(portfolioId: String, previewing viewModel: PortfolioDigestViewModel) {
        self.portfolioId = portfolioId
        self.refreshToken = 0
        self._viewModel = StateObject(wrappedValue: viewModel)
        self.loadsOnAppear = false
    }

    private var loadKey: String {
        viewModel.loadKey(
            portfolioId: portfolioId,
            tier: appState.user.tier.rawValue,
            isSignedIn: appState.auth.isAuthenticated,
            refreshToken: refreshToken
        )
    }

    var body: some View {
        // A persistent container: the `.task` lives on it, not on a state's card, so a state
        // change never restarts the read. A zero-height clear view keeps it on screen while the
        // card draws nothing (it adds no height).
        ZStack(alignment: .top) {
            Color.clear.frame(height: 0)
            stateView
        }
        .preference(key: PortfolioRatingChangesKey.self, value: viewModel.ratingChanges(for: portfolioId))
        .task(id: loadKey) {
            guard loadsOnAppear else { return }
            await viewModel.load(portfolioId: portfolioId)
        }
        .onDisappear { viewModel.stop() }
        .sheet(isPresented: $showPaywall) {
            PaywallView(context: .portfolioDigest)
                .environment(\.appState, appState)
                .environment(appState)
        }
        .fullScreenCover(isPresented: $viewModel.isConsentPresented, onDismiss: { viewModel.consentClosed() }) {
            AIDataConsentView(
                onAllow: { viewModel.consentAllowed() },
                onDecline: { viewModel.consentClosed() }
            )
            .environment(\.appState, appState)
            .environment(appState)
        }
        .onPresentationReset {
            showPaywall = false
            viewModel.isConsentPresented = false
        }
    }

    // MARK: - States

    @ViewBuilder
    private var stateView: some View {
        switch viewModel.display(for: portfolioId) {
        case .hidden:
            EmptyView()
        case .loading(let showsCard):
            if showsCard {
                card { progressLine(PortfolioDigestCopy.checking, detail: nil) }
            }
        case .working:
            card { progressLine(PortfolioDigestCopy.working, detail: PortfolioDigestCopy.workingDetail) }
        case .stillWorking:
            card { retryNotice(PortfolioDigestCopy.stillWorking, title: PortfolioDigestCopy.checkAgain) }
        case .locked:
            card { lockedContent }
        case .consentRequired(let canGrantHere):
            card { consentContent(canGrantHere: canGrantHere) }
        case .notGenerated:
            card { noticeText(PortfolioDigestCopy.notGenerated) }
        case .noSummaryThisWeek:
            card { noticeText(PortfolioDigestCopy.noSummaryThisWeek) }
        case .ready(let digest):
            card { PortfolioDigestContentView(digest: digest) }
        case .outdated(let digest, let reason):
            card { outdatedContent(digest, reason: reason) }
        case .notEnoughData:
            card { noticeText(PortfolioDigestCopy.notEnoughData) }
        case .unavailable:
            card { retryNotice(PortfolioDigestCopy.unavailable, title: PortfolioDigestCopy.retry) }
        }
    }

    private var lockedContent: some View {
        LockedSectionCard(
            title: PortfolioDigestCopy.lockedTitle,
            message: PortfolioDigestCopy.lockedMessage,
            nested: true,
            onTap: { showPaywall = true }
        )
    }

    @ViewBuilder
    private func consentContent(canGrantHere: Bool) -> some View {
        if canGrantHere {
            noticeText(PortfolioDigestCopy.consentNeeded)
            primaryButton(PortfolioDigestCopy.allowCayAI) { viewModel.allowCayAITapped() }
        } else {
            noticeText(PortfolioDigestCopy.consentNeedsUpdate)
        }
    }

    /// An older summary, shown as it is until Saturday's replaces it — with one quiet line when
    /// it says something the reader should know (a holdings change, an earlier week), and none
    /// for a format change. No button.
    private func outdatedContent(_ digest: PortfolioDigestBodyDTO,
                                 reason: PortfolioDigestStaleReason?) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            if let note = PortfolioDigestCopy.staleNote(reason) {
                HStack(alignment: .firstTextBaseline, spacing: AppSpacing.xs) {
                    Image(systemName: "clock.arrow.circlepath")
                        .font(AppTypography.iconXS)
                        .foregroundColor(AppColors.textMuted)
                        .accessibilityHidden(true)
                    noticeText(note)
                }
            }
            PortfolioDigestContentView(digest: digest)
        }
    }

    private func retryNotice(_ text: String, title: String) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            noticeText(text)
            secondaryButton(title) { viewModel.retryTapped() }
        }
    }

    // MARK: - Building blocks

    /// The card every visible state sits in: the title with the covered week on its right, then
    /// the state's content.
    private func card<Content: View>(@ViewBuilder _ content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            header
            content()
        }
        .padding(AppSpacing.lg)
        .frame(maxWidth: .infinity, alignment: .leading)
        .cardSurface(cornerRadius: AppCornerRadius.large)
        .padding(.top, AppSpacing.xs)
    }

    private var header: some View {
        let week: String? = viewModel.weekLine(for: portfolioId)
        return PortfolioDigestHeading(
            title: PortfolioDigestCopy.title, trailing: week,
            titleFont: AppTypography.headingSmall,
            trailingSpoken: week.map { "Week of \($0)" }
        )
    }

    private func noticeText(_ text: String) -> some View {
        Text(text)
            .font(AppTypography.bodySmall)
            .foregroundColor(AppColors.textSecondary)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func progressLine(_ text: String, detail: String?) -> some View {
        HStack(alignment: .center, spacing: AppSpacing.sm) {
            ProgressView()
                .controlSize(.small)
            VStack(alignment: .leading, spacing: AppSpacing.xxs) {
                noticeText(text)
                if let detail {
                    Text(detail)
                        .font(AppTypography.caption)
                        .foregroundColor(AppColors.textMuted)
                }
            }
        }
        .accessibilityElement(children: .combine)
    }

    /// The card's one primary action: `textOnAccent` on `primaryFill` (the frozen fill's ink).
    private func primaryButton(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(AppTypography.bodyEmphasis)
                .foregroundColor(AppColors.textOnAccent)
                .frame(maxWidth: .infinity)
                .padding(.vertical, AppSpacing.md)
                .background(
                    RoundedRectangle(cornerRadius: AppCornerRadius.medium)
                        .fill(AppColors.primaryFill)
                )
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    /// A re-read: the quality mix card's capsule (`textPrimary` on `cardBackgroundLight`).
    private func secondaryButton(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(AppTypography.labelEmphasis)
                .foregroundColor(AppColors.textPrimary)
                .padding(.horizontal, AppSpacing.md)
                .padding(.vertical, AppSpacing.xs)
                .background(AppColors.cardBackgroundLight)
                .clipShape(Capsule())
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
    }
}

#Preview("Ready") {
    ScrollView {
        PortfolioDigestSection(portfolioId: "sample-portfolio", previewing: .mockReady)
            .padding(.horizontal, AppSpacing.lg)
    }
    .background(AppColors.background)
    .environment(\.appState, AppState())
}

#Preview("Outdated") {
    ScrollView {
        PortfolioDigestSection(portfolioId: "sample-portfolio", previewing: .mockOutdated)
            .padding(.horizontal, AppSpacing.lg)
    }
    .background(AppColors.background)
    .environment(\.appState, AppState())
}

#Preview("Other states") {
    ScrollView {
        VStack(spacing: AppSpacing.md) {
            PortfolioDigestSection(portfolioId: "sample-portfolio", previewing: .mockNotGenerated)
            PortfolioDigestSection(portfolioId: "sample-portfolio", previewing: .mockCapped)
            PortfolioDigestSection(portfolioId: "sample-portfolio", previewing: .mockLocked)
            PortfolioDigestSection(portfolioId: "sample-portfolio", previewing: .mockWorking)
        }
        .padding(.horizontal, AppSpacing.lg)
    }
    .background(AppColors.background)
    .environment(\.appState, AppState())
}
