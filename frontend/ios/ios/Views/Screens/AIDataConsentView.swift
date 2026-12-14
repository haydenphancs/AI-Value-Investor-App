//
//  AIDataConsentView.swift
//  ios
//
//  Screen: the explicit consent step required before user-typed content is sent to a
//  third-party AI provider (App Review 5.1.2(i)).
//
//  Shown on the first chat send, and once more whenever its text gains a flow
//  (AIConsentStore.currentVersion; v4 added the portfolio row). Declining is a real option —
//  it leaves the rest of the app fully usable, because chat and the portfolio AI features
//  are the only ones that send user content to an AI provider.
//

import SwiftUI

struct AIDataConsentView: View {
    /// Called when the user allows. The caller resumes the pending message.
    let onAllow: () -> Void
    /// Called when the user declines. The caller discards the pending message.
    let onDecline: () -> Void

    private struct Row: Identifiable {
        let id = UUID()
        let text: String
    }

    private let whatWeSend: [Row] = [
        Row(text: "The message you type, and the recent messages in that conversation."),
        Row(text: "Market data for whatever you're looking at, so the answer is relevant."),
        // Web search (2026-10-02; every chat + automatic since consent v3, 2026-10-09): a query
        // DERIVED from what the user typed goes to a second third-party service, so the consent
        // gate says so (App Review 5.1.2(i)) — including the search Cay AI runs without being
        // asked, which is why this text bumped `AIConsentStore.currentVersion` to 3. Never name
        // the vendor here (CLAUDE.md invariant #7); the Privacy Policy §4 names it.
        // Only claims code enforces: the query's content is the model's, so the row gives
        // examples, and the removal sentence is `sanitize_web_query` (backend). No promise about
        // prices here: that rule is a model instruction, which the Privacy Policy states as one,
        // and this text ships in the binary, so a deploy cannot correct it.
        // (No quoted text in these comments: the legal-page tests read every string literal.)
        Row(text: "In any chat, when you ask Cay AI to search the web, or when Caydex's own data "
                + "can't answer your question, a short search query (such as the company, its "
                + "ticker and the topic) goes to a web search provider. Amounts, percentages and "
                + "email addresses are removed from it."),
        // Portfolio AI (consent v4, 2026-12-10): asking Cay AI about a portfolio sends a
        // description of that one portfolio (PORTFOLIO_AI_MIN_CONSENT_VERSION 4). Consent v5
        // (2026-12-13, "New wording, ask once more"): the weekly summary is written each Saturday
        // morning while Portfolio Insights is on, with nobody tapping, so this row says so; the
        // server writes it only for 5 or more (PORTFOLIO_DIGEST_MIN_CONSENT_VERSION). Weights,
        // never amounts or share counts or the portfolio name. No vendor name, no price promise.
        Row(text: "If you ask Cay AI about one of your portfolios, or turn on Portfolio Insights "
                + "(its weekly summary is written each Saturday morning while Insights is on, "
                + "and when you open a portfolio that has none for the week yet), a description "
                + "of that portfolio: its tickers, each holding's weight as a percentage, and "
                + "data, news and Caydex ratings about those holdings.")
    ]

    private let whatWeDont: [Row] = [
        Row(text: "Your name, email, or account identifier."),
        Row(text: "Your watchlist."),
        Row(text: "The dollar amounts or share counts in your portfolios, or their names.")
    ]

    /// The accuracy / not-advice half of the gate — headed "Before you act on it".
    ///
    /// This screen used to cover PRIVACY only — what gets sent, what doesn't — and said nothing
    /// about the answers being generated, fallible, or not advice. The first-run
    /// `DisclaimerAcknowledgementView` does say it, but that is accepted once, long before
    /// anyone reads an AI answer about a specific stock. A disclaimer carries weight where the
    /// user is actually relying on the output, so it belongs on the gate into chat as well.
    ///
    /// ⚠️ Never name the model or the vendor here (CLAUDE.md invariant #7) — "a third-party AI
    /// provider", matching the wording already used above.
    private let whatItIsNot: [Row] = [
        Row(text: "Cay AI can be wrong. It can misread data, miss context, or state something "
                + "confidently that is already out of date. Verify anything you act on."),
        // Portfolio chat (2026-12-10 review): the advice check on a chat answer only logs, so the
        // row says what Cay AI is told to do, never that it cannot happen.
        Row(text: "It isn't financial advice. Nothing Cay AI says is a recommendation to buy "
                + "or sell. Even about a portfolio you entered, it is instructed to describe "
                + "only the figures, not to judge whether anything suits you."),
        Row(text: "Caydex is not a registered investment adviser or broker-dealer. Investing "
                + "carries risk, including loss of principal.")
    ]

    var body: some View {
        ZStack {
            AppColors.background.ignoresSafeArea()

            VStack(spacing: 0) {
                ScrollView(showsIndicators: false) {
                    VStack(alignment: .leading, spacing: AppSpacing.xl) {
                        VStack(alignment: .leading, spacing: AppSpacing.sm) {
                            Image(systemName: AppSymbols.ai)
                                .font(AppTypography.iconXXL)
                                .foregroundColor(AppColors.primaryBlue)

                            Text("Before you chat with Cay AI")
                                .font(AppTypography.titleLarge)
                                .foregroundColor(AppColors.textPrimary)

                            Text("To answer your questions, Cay AI sends what you type to a "
                                 + "third-party AI provider for processing, and, if you ask "
                                 + "about one of your portfolios or turn on Portfolio "
                                 + "Insights, a description of that portfolio. We need your "
                                 + "permission first.")
                                .font(AppTypography.body)
                                .foregroundColor(AppColors.textSecondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .padding(.top, AppSpacing.xxl)

                        group(title: "What gets sent", rows: whatWeSend, tint: AppColors.primaryBlue)
                        group(title: "What never gets sent", rows: whatWeDont, tint: AppColors.bullish)
                        // `caution` is a TEXT-role token (4.5:1). NOT `cautionGraphic` — the
                        // graphic tokens are chart-only and fail AA as text (ios-swiftui.md).
                        // NOT "What this is not". Two of these three bullets are genuinely that
                        // ("isn't financial advice", "not a registered investment adviser"), but
                        // the first — Cay AI can be wrong — is about RELIABILITY, not identity,
                        // and it is the most useful line on the screen. Filing it under a heading
                        // that reads as legal boilerplate is how it gets skimmed past.
                        //
                        // It also deliberately breaks the "What …" grammar of the two above. Those
                        // are a matched pair about data flow; this section pivots to accuracy and
                        // legal status, and the heading should mark the change rather than
                        // camouflage it. All three bullets answer "before you act on it".
                        group(title: "Before you act on it", rows: whatItIsNot, tint: AppColors.caution)

                        Text("Your conversations are saved to your account so you can come "
                             + "back to them, and you can delete any conversation at any "
                             + "time. You can withdraw this permission in Settings — chat, "
                             + "portfolio questions and weekly summaries stop until you grant "
                             + "it again, and no new weekly summary is written unless "
                             + "Portfolio Insights is on with this permission on another of "
                             + "your devices. Everything else in Caydex works either way.")
                            .font(AppTypography.caption)
                            .foregroundColor(AppColors.textMuted)
                            .fixedSize(horizontal: false, vertical: true)

                        // The full disclaimers, one tap from the screen that gates chat.
                        // Self-contained: presents DisclaimersView in its own sheet with a Done
                        // button, so it works inside this cover with no extra plumbing.
                        InlineDisclaimerNotice(
                            text: "Full risk and AI disclaimers",
                            linkLabel: "Read"
                        )
                        .frame(maxWidth: .infinity, alignment: .leading)

                        Spacer(minLength: AppSpacing.xl)
                    }
                    .padding(.horizontal, AppSpacing.xl)
                }

                VStack(spacing: AppSpacing.sm) {
                    Button(action: onAllow) {
                        Text("Allow and continue")
                            .font(AppTypography.bodyEmphasis)
                            .foregroundColor(AppColors.textOnAccent)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, AppSpacing.lg)
                            .background(
                                RoundedRectangle(cornerRadius: AppCornerRadius.large)
                                    .fill(AppColors.primaryFill)
                            )
                    }
                    .buttonStyle(.plain)

                    Button(action: onDecline) {
                        Text("Not now")
                            .font(AppTypography.bodyEmphasis)
                            .foregroundColor(AppColors.textSecondary)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, AppSpacing.md)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
                .padding(.horizontal, AppSpacing.xl)
                .padding(.bottom, AppSpacing.xl)
            }
        }
        .interactiveDismissDisabled(true)
    }

    @ViewBuilder
    private func group(title: String, rows: [Row], tint: Color) -> some View {
        VStack(alignment: .leading, spacing: AppSpacing.md) {
            Text(title.uppercased())
                .font(AppTypography.captionEmphasis)
                .foregroundColor(AppColors.textMuted)

            ForEach(rows) { row in
                HStack(alignment: .top, spacing: AppSpacing.md) {
                    // A dot, not a glyph. Nine different icons across three groups read as
                    // decoration competing with the text, and the "what this is not" set in
                    // particular (warning triangle, raised hand, columns) made a consent screen
                    // look like a wall of alarms. The tint still carries the grouping; the dot
                    // just stops shouting. `width: 24` matches the old icon frame so the text
                    // column does not shift.
                    Circle()
                        .fill(tint)
                        .frame(width: 6, height: 6)
                        .frame(width: 24, alignment: .center)
                        .padding(.top, 7)
                        .accessibilityHidden(true)
                    Text(row.text)
                        .font(AppTypography.bodySmall)
                        .foregroundColor(AppColors.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }
}

#Preview {
    AIDataConsentView(onAllow: {}, onDecline: {})
}
