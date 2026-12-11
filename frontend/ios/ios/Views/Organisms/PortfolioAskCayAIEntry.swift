//
//  PortfolioAskCayAIEntry.swift
//  ios
//
//  Organism: "Ask Cay AI about this portfolio" — opens the full-screen Cay AI chat grounded on
//  ONE portfolio the user entered (batch 2, 2026-12-10).
//
//  What it sends: `context_type` PORTFOLIO and `reference_id` = the portfolio's server uuid.
//  Nothing else — no context text, no stock id, no name, no amounts. The backend builds the
//  description itself from the OWNER's rows (re-checked every turn), refuses an older AI consent
//  (`AI_CONSENT_REQUIRED`) or a switched-off feature (`PORTFOLIO_CHAT_UNAVAILABLE`) before any
//  charge, and pins the session to this portfolio.
//
//  It NEVER decides to show itself. The caller shows it only while a LIVE insights answer
//  for the ACTIVE portfolio says `askCayAI == true` — never from an on-disk snapshot, and never
//  for a portfolio that is no longer active. The one thing it decides is to STEP ASIDE: once the
//  server has refused THIS portfolio's chat as switched off (`PORTFOLIO_CHAT_UNAVAILABLE`) and
//  the chat is closed, the pill gives way to a zero-size placeholder until the conversation is
//  reset (another portfolio id, an identity change). Use it as:
//
//      PortfolioAskCayAIEntry(portfolioId: <the active portfolio's server id>)
//
//  Opening is free: `prepareGroundedConversation` makes no request and spends no credit; the
//  user's first send does, and the consent gate in `ChatViewModel` runs before it (consent v4).
//  Presented exactly like the Updates tab's grounded chat: the entry owns its `ChatViewModel`
//  as a `@StateObject` and opens it with `.aiChatCover`, whose modifier re-injects
//  `\.appState` (and the error host) on the presented content.
//

import SwiftUI

struct PortfolioAskCayAIEntry: View {
    /// The ACTIVE portfolio's server id — the same id the live insights answer was computed for.
    /// Sent as `reference_id`, never shown.
    let portfolioId: String

    /// Owned here so a reopened chat about the SAME portfolio resumes. A different portfolio id
    /// starts a fresh, empty chat (`prepareGroundedConversation` compares the reference).
    @StateObject private var chat = ChatViewModel()
    @State private var showChat = false

    /// The server's `PORTFOLIO_STARTER_QUESTIONS`, verbatim and in order
    /// (`backend/app/services/portfolio_chat_context.py`; pinned by
    /// `tests/test_ios_portfolio_chat_entry.py`). Descriptive only: no "should", no "my".
    static let starterQuestions: [String] = [
        "Where is this portfolio most concentrated?",
        "How is this portfolio spread across sectors?",
        "Which of these holdings have earnings dates in the next 7 days?",
        "What do Caydex's quality ratings say about these holdings?",
    ]

    static var starterChips: [SuggestionChip] {
        starterQuestions.map { SuggestionChip(text: $0, type: .question) }
    }

    var body: some View {
        entryControl
            .aiChatCover(isPresented: $showChat, viewModel: chat)
            // A widget / push deep link unwinds every cover first, or it lands under this chat.
            .onPresentationReset { showChat = false }
            // Another portfolio became active: the chat belongs to the previous one. Close it,
            // cancel any turn still in flight (`resetConversation` invalidates the seed, so a
            // late answer cannot land), and drop a send held for consent — it names the old id.
            .onChange(of: portfolioId) { _, _ in
                dropConversation()
            }
            // A chat about the previous account's portfolio must not survive a sign-out or an
            // account switch (auth.md §7): close it and drop the conversation and its history.
            .reloadOnIdentityChange { _ in
                await MainActor.run {
                    showChat = false
                    chat.declineAIConsent()
                    chat.resetForIdentityChange()
                }
            }
    }

    /// The pill — except once the server refused THIS portfolio's chat as switched off and the
    /// chat is closed: tapping again would only meet the same refusal (free, but a dead end).
    /// The placeholder is a real, zero-size view, so the presentation, portfolio-switch and
    /// identity modifiers above stay attached; `resetConversation` clears the refusal, which
    /// brings the pill back for the next portfolio. This only ever HIDES.
    @ViewBuilder
    private var entryControl: some View {
        if !showChat && chat.portfolioChatRefusedId == portfolioId {
            Color.clear.frame(width: 0, height: 0)
        } else {
            AskCayAIPill(title: "Ask Cay AI about this portfolio", action: { openChat() })
        }
    }

    private func openChat() {
        chat.prepareGroundedConversation(
            stockId: nil,
            context: nil,
            contextType: .portfolio,
            referenceId: portfolioId,
            starterChips: Self.starterChips
        )
        showChat = true
    }

    private func dropConversation() {
        showChat = false
        // Clears only the held send and the sheet; the permission itself is untouched.
        chat.declineAIConsent()
        chat.resetConversation()
    }
}

#Preview {
    PortfolioAskCayAIEntry(portfolioId: "3f2c8a9e-6b1d-4c7a-9e2f-5a8b1c0d4e6f")
        .padding()
        .cardSurface()
        .padding()
        .background(AppColors.background)
        .environment(AppState())
        .environment(\.appState, AppState())
}
