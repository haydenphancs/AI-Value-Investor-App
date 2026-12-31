//
//  AIChatScreen.swift
//  ios
//
//  The unified full-screen "Ask Cay AI" chat. Presented as a `.fullScreenCover` from every
//  "Ask Cay AI" bar (asset detail / report / reading screens) and from the Wiser "Chat" tab.
//
//  Design goals:
//   • Maximum space for the conversation — NO bottom tab bar, NO top header/logo/profile.
//   • Close ✕ on the LEFT, history (past conversations) icon on the RIGHT.
//   • Dismiss by ✕ or by swiping DOWN on the top bar (`.fullScreenCover` has no native
//     interactive dismiss, so we drive it from a DragGesture on the top bar only — it must
//     not fight the messages ScrollView or the history panel's horizontal swipe).
//   • "Resume the last conversation": the CALLER owns the `@StateObject ChatViewModel` and
//     passes it in here as an `@ObservedObject`, so conversation state survives open/close.
//     This screen NEVER calls `resetConversation()`.
//   • Audio: the player is a small pill centred in the top bar, between history and ✕
//     (`AudioStatusIsland`) — tap to play/pause, press and hold for the full player. The input
//     bar opts out of its own audio square, so the screen has one player. `.globalAudioOverlay`
//     supplies the full-screen player and keeps the root's floating player stood down.
//

import SwiftUI

struct AIChatScreen: View {
    @ObservedObject var viewModel: ChatViewModel

    /// Daily-rotating starter questions. Shared with the five detail AI bars; the store decides
    /// when to fetch, however many screens ask.
    private var startersStore: ChatStartersStore { ChatStartersStore.shared }
    @Environment(\.dismiss) private var dismiss
    @Environment(\.appState) private var appState
    @Environment(\.scenePhase) private var scenePhase

    @State private var inputText: String = ""
    /// The input was filled with the question the last screen could not send, or with one that
    /// failed unsaved (`refusedQuestion`), so whatever it is edited into still goes out on that
    /// question's subject. Until the field is empty.
    @State private var inputIsRefusedQuestion = false
    /// Bumped to put the cursor in the Ask bar's field from here: a follow-up question under an
    /// answer FILLS the bar (it never sends — owner 2026-12-21), and the field takes focus so
    /// return sends it.
    @State private var inputFocusRequest = 0
    /// Starter chips for an empty chat. DERIVED, not stored: a book chat needs chips about
    /// that book, and deriving them means they are also right after a history reopen (which
    /// restores `currentContextType` / `currentReferenceId` but never touched a `@State`).
    /// The default set is stock-flavoured, which is wrong on a Learn screen.
    private var suggestions: [SuggestionChip] {
        // Chips the opening screen supplied win: they are about the exact thing the user was
        // looking at (the Updates feed and its news tone), which no rotation can know.
        if !viewModel.starterChips.isEmpty {
            return viewModel.starterChips
        }
        // A book chat keeps its own chips: they are derived from that book's actual cores,
        // which is a better-targeted set than anything a market rotation could offer.
        if viewModel.currentContextType == .book,
           let ref = viewModel.currentReferenceId,
           let order = Int(ref) {
            let forBook = SuggestionChip.forBook(curriculumOrder: order)
            if !forBook.isEmpty { return forBook }
        }
        if viewModel.currentContextType == .journeyLesson { return SuggestionChip.forLesson }
        // Read INSIDE the view body — that is what registers the dependency on the
        // `@Observable` store, so the row redraws when the day's fetch lands instead of
        // showing the bundled set for the whole visit.
        let rotating = startersStore.globalStarters
        if !rotating.isEmpty {
            return rotating.map { SuggestionChip(text: $0, type: SuggestionChip.inferType(from: $0)) }
        }
        // Last resort only. `sampleData` is frozen and names two tickers picked long ago;
        // it exists now purely so the row is never empty.
        return SuggestionChip.sampleData
    }
    @State private var showingHistory: Bool = false
    /// Search query for the history panel's bottom search bar.
    @State private var historySearchText: String = ""
    /// Horizontal drag for closing the history panel (matches the old ChatTabView panel).
    @State private var historyDragOffset: CGFloat = 0
    /// Vertical drag for swipe-down-to-dismiss (applied to the whole screen).
    @State private var dismissOffset: CGFloat = 0
    /// Stable token keying this screen's audio compact reason.
    @State private var chatToken = UUID().uuidString
    /// The history row whose Pin/Rename/Delete popup is open (nil = closed).
    @State private var menuItem: ChatHistoryItem?
    /// The history row being renamed (drives the rename alert) + its editable text.
    @State private var renamingItem: ChatHistoryItem?
    @State private var renameText: String = ""
    /// The history row waiting for a yes before it is deleted.
    @State private var deletingItem: ChatHistoryItem?
    /// The web source the user tapped, shown in the in-app browser SHEET. `@State`, not
    /// ViewModel state: the caller's ViewModel outlives this cover, so a link left on it would
    /// re-present the article the next time the chat opens.
    @State private var browserLink: BrowserLink?

    var body: some View {
        GeometryReader { geometry in
            ZStack {
                AppColors.background.ignoresSafeArea()

                // Futuristic aura — a single subtle, STATIC blue→cyan wash across the WHOLE screen
                // (one full-screen gradient, no localized blobs → no visible seam). Sibling/overlay
                // layer only (never wraps interactive content); hidden while history is shown.
                if !showingHistory {
                    ChatAuraGlow()
                        .ignoresSafeArea()
                        .allowsHitTesting(false)
                }

                // Chat content (hidden when history is shown)
                chatContent
                    .opacity(showingHistory ? 0 : 1)

                // History panel (slides in from the left)
                if showingHistory {
                    historyPanel(width: geometry.size.width)
                        .offset(x: historyDragOffset)
                        .transition(.move(edge: .leading))
                        .gesture(
                            DragGesture()
                                .onChanged { value in
                                    if value.translation.width < 0 {
                                        historyDragOffset = value.translation.width
                                    }
                                }
                                .onEnded { value in
                                    if value.translation.width < -100 {
                                        withAnimation(.easeInOut(duration: 0.15)) {
                                            showingHistory = false
                                            historyDragOffset = 0
                                        }
                                    } else {
                                        withAnimation(.easeInOut(duration: 0.15)) {
                                            historyDragOffset = 0
                                        }
                                    }
                                }
                        )
                }

                // Third-party AI consent gate (App Review 5.1.2(i)). Rendered as a sibling
                // layer INSIDE this ZStack rather than a nested .fullScreenCover/.sheet:
                // AIChatScreen is itself presented as a fullScreenCover, and nesting
                // presentations from here is exactly the failure this file already
                // documents at the top. The pending message is held in the ViewModel and
                // replayed on Allow; nothing has been transmitted at this point.
                if viewModel.needsAIConsent {
                    AIDataConsentView(
                        onAllow: { viewModel.grantAIConsentAndResume() },
                        onDecline: {
                            // The bar that sent it was already cleared: hand the question back.
                            let held: String? = viewModel.declineAIConsent()
                            if let held, inputText.isEmpty {
                                inputText = held
                                inputIsRefusedQuestion = viewModel.refusedQuestion != nil
                            }
                        }
                    )
                    .transition(.opacity)
                    .zIndex(500)
                    // The keyboard of the question just sent covered half of what gets sent where.
                    .onAppear(perform: hideKeyboard)
                }
            }
            .animation(.easeInOut(duration: 0.15), value: showingHistory)
        }
        .offset(y: dismissOffset)
        // The full-screen player above this cover (the top-bar pill expands into it). forceCompact
        // keeps the root's floating player stood down while the chat is up, so it cannot flash over
        // a pushed asset screen's Ask Cay AI bar as the cover closes. Released via onDisappear.
        .globalAudioOverlay(token: chatToken, forceCompact: true)
        .onAppear {
            // Clear any stale transient error from a prior failed send so a freshly reopened chat
            // doesn't show a leftover banner. Conversation/session/messages are intentionally
            // preserved (resume) — only the transient error resets. Not while the last question is
            // still unanswered: a question asked from a lesson offline failed BEFORE this ran, and
            // clearing it left that question alone on screen with no word that it had failed.
            if !viewModel.hasUnansweredQuestion { viewModel.errorMessage = nil }
            // Hand the ViewModel the global state. This is the ONE render site for all 15
            // hosts that present the chat, so injecting here covers every entry point without
            // touching a single `.aiChatCover` call site. Chat is the only metered surface
            // that never told AppState a credit had moved — this is what fixes that, and it
            // is also what lets a 402 reach the Upgrade route.
            viewModel.appState = appState
            // A question typed on the host screen while this chat's last answer was still running:
            // it was not sent, and the host's bar is already empty. Offer it here to send next. Also
            // one whose turn failed unsaved while the chat was closed. Only to the account that asked.
            viewModel.dropQuestionOfAnotherAccount()
            if inputText.isEmpty, let draft = viewModel.refusedQuestion {
                inputText = draft
                inputIsRefusedQuestion = true
            }
            // Load the history list so the top-left history icon is ready. Does NOT touch the
            // active conversation — reopening resumes whatever the caller's ViewModel holds.
            viewModel.loadHistory()
            // Today's starter questions. Cheap to call from every entry point: the store
            // joins an in-flight fetch and returns immediately while its set is current.
            Task { await ChatStartersStore.shared.prefetch() }
        }
        // Erased by the user, not by a send (`handleSend` clears the flag first): they do not want it.
        .onChange(of: inputText) { _, text in
            guard text.isEmpty, inputIsRefusedQuestion else { return }
            // Emptied by the send, and refilled with its returned question in the same update.
            guard inputText.isEmpty else { return }
            inputIsRefusedQuestion = false
            viewModel.dropRefusedSeed()
        }
        // Its subject is gone (a history row was opened, the chat was deleted), so its words go too:
        // sent now, they would be answered about whatever is on screen. Words the user typed over it
        // are theirs, and stay.
        .onChange(of: viewModel.refusedQuestion) { dropped, question in
            guard question == nil, inputIsRefusedQuestion else { return }
            inputIsRefusedQuestion = false
            if inputText == dropped { inputText = "" }
        }
        // A turn that was proven unsaved hands its question back: `handleSend` had emptied the field,
        // and the question was gone with the chat. Never over what was typed meanwhile, and never
        // sent from here.
        .onChange(of: viewModel.returnedQuestionId) { _, returned in
            guard returned != nil, inputText.isEmpty, let question = viewModel.refusedQuestion else { return }
            inputText = question
            inputIsRefusedQuestion = true
        }
        // Web source pills open here, as a SHEET. This screen is itself a full-screen cover: a
        // nested cover would take it off screen, and closing the browser would re-run the
        // `onAppear` above (a history reload) and collapse the thinking card the user opened.
        // Item-based, the form that presents reliably inside a cover (see `.aiChatCover`).
        // While it is up, the root's error/paywall presentation waits behind it.
        .inAppBrowser(link: $browserLink, style: .sheet)
    }

    // MARK: - Top Bar

    private var topBar: some View {
        HStack {
            // History (left)
            HistoryButton { handleHistoryTap() }

            Spacer()

            // Close (right)
            Button { dismiss() } label: {
                Image(systemName: "xmark")
                    .font(AppTypography.iconDefault).fontWeight(.semibold)
                    .foregroundColor(AppColors.textSecondary)
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, AppSpacing.lg)
        .padding(.vertical, AppSpacing.md)
        // The audio player, centred in the empty space between ☰ and ✕ while an episode is active
        // (it renders nothing otherwise). An overlay, so it never pushes either button: about
        // 200pt wide against ~275pt of free bar on a 375pt iPhone.
        .overlay {
            AudioStatusIsland()
        }
        .contentShape(Rectangle())
        // Swipe DOWN on the top bar to dismiss. Simultaneous so the ✕ / history buttons still
        // receive their taps. Only the top bar carries this — never the messages ScrollView.
        .simultaneousGesture(swipeDownToDismiss)
    }

    private var swipeDownToDismiss: some Gesture {
        DragGesture()
            .onChanged { value in
                // Only react to downward drags; ignore upward/diagonal noise.
                if value.translation.height > 0 && !showingHistory {
                    dismissOffset = value.translation.height
                }
            }
            .onEnded { value in
                if value.translation.height > 120 && !showingHistory {
                    // Animate the content back to rest as the cover dismisses, so it doesn't begin
                    // the system slide-down already translated ~130pt (a visible jump/over-travel).
                    withAnimation(.spring(response: 0.3, dampingFraction: 0.8)) {
                        dismissOffset = 0
                    }
                    dismiss()
                } else {
                    withAnimation(.spring(response: 0.3, dampingFraction: 0.8)) {
                        dismissOffset = 0
                    }
                }
            }
    }

    // MARK: - Chat Content

    private var chatContent: some View {
        VStack(spacing: 0) {
            topBar

            // "Grounded on …" chip — shows what Cay AI is reading for this chat.
            //
            // Lives HERE rather than inside `conversationArea` because the Learn "Ask the
            // Agent" buttons now open an EMPTY grounded chat: the conversation area does not
            // render until there is a message, so a chip nested inside it could never appear
            // on the one screen that most needs to say what it is reading.
            //
            // The claim follows the SERVER's verdict (`contextGrounded`), not the context type
            // alone: a report chat whose report could not be found runs ungrounded, and the chip
            // then says so instead of "Grounded on Research Report".
            //
            // A report chat with a known analysis style reads "Cay AI · Growth Hunter Agent ·
            // AAPL report" instead; its ticker is the mode's VALIDATED symbol, never the raw
            // reference segment.
            if let ctx = viewModel.currentContextType, ctx != .none {
                GroundedContextChip(
                    contextType: ctx,
                    referenceLabel: reportAgentMode?.ticker ?? groundingReferenceLabel,
                    groundingArrived: viewModel.contextGrounded,
                    agentModeLabel: reportAgentMode?.chatModeLabel
                )
                // A label too long for one line wraps inside this margin rather than running
                // its capsule into the screen's edges. 8 pt, not the screen's 16: a label that
                // fits one line today (a long book title, 353 pt on a 375-pt iPhone) keeps it.
                .padding(.horizontal, AppSpacing.sm)
                .padding(.top, AppSpacing.sm)
                .padding(.bottom, AppSpacing.xs)
            }

            if !viewModel.messages.isEmpty || viewModel.isAITyping {
                // Active conversation: show messages. Gating on `messages` (not `isInConversation`)
                // keeps a seeded/orphaned user bubble visible even before the session id lands, and
                // after a createSession failure (currentSessionId stays nil) — so the typed message
                // never silently vanishes into the empty state.
                conversationArea
            } else if viewModel.isLoadingSession {
                // Loading a conversation from history
                Spacer()
                ProgressView()
                    .tint(AppColors.primaryBlue)
                Spacer()
            } else {
                // Empty state: the mark, sunk into the background. Exactly ONE unbounded
                // Spacer may follow it, or the chat bar stops being pinned to the bottom.
                Spacer(minLength: 0)
                ChatBackdropLogo()
                Spacer()
            }

            // Error banner
            if let error = viewModel.errorMessage {
                errorBanner(error)
            }

            // Disclaimer. ONE form: the compact one-liner, and only once a conversation is
            // under way — it stays on screen WHILE an answer is being read, which is where
            // the reliance actually happens.
            //
            // The empty state deliberately shows NOTHING. It used to carry a four-line
            // paragraph that said, almost verbatim, what the user has already tapped through
            // TWICE: `DisclaimerAcknowledgementView` at first run ("I Understand", not
            // dismissible) and `AIDataConsentView` on the first send ("Allow and continue").
            // A third copy, on a screen with no analysis on it yet, bought nothing and taught
            // people to skip the notice that does matter.
            //
            // Same gate as the suggestion pills below, so the two can never disagree about
            // which state we're in.
            if !(viewModel.messages.isEmpty && !viewModel.isAITyping) {
                // No "Details" affordance here, unlike the report verdicts: the chat prints
                // this line under EVERY answer, so an underlined call-to-action repeated that
                // often reads as chrome and stops being read at all. The whole line stays
                // tappable and still opens the full disclaimers, and chat additionally gates
                // first use behind DisclaimerAcknowledgementView + AIDataConsentView.
                InlineDisclaimerNotice(
                    text: "AI-generated · may be wrong · not financial advice",
                    linkLabel: ""
                )
                .padding(.horizontal, AppSpacing.xl)
                .padding(.bottom, AppSpacing.xs)
            }

            // AI Chat Bar with suggestion pills (suggestions hidden once a conversation starts)
            CaydexAIChatBar(
                inputText: $inputText,
                // Show suggestion chips ONLY on a truly empty chat — hide them the instant a
                // conversation is seeded (messages non-empty) or the AI is replying, even before
                // the session id lands. Mirrors the conversation-area gate above.
                suggestions: (viewModel.messages.isEmpty && !viewModel.isAITyping && !viewModel.isLoadingSession)
                    ? suggestions.map(\.text) : [],
                // The global chat is the one surface that drifts; the detail bars leave
                // `marquee` at its default and stay still.
                marquee: true,
                onSuggestionTap: { text in
                    if let chip = suggestions.first(where: { $0.text == text }) {
                        handleSuggestionTap(chip)
                    }
                },
                onSend: handleSend,
                // Grey out / block send while a reply is in flight OR a history row is still
                // loading (matches the ViewModel guard — see `sendMessage`).
                isBusy: viewModel.isAITyping || viewModel.isLoadingSession,
                // The chat's player is the pill in its top bar — no second one down here.
                showsAudioControl: false,
                focusRequest: inputFocusRequest
            )
        }
        // A chat left open in the background comes back with chips about this morning's moves.
        .onChange(of: scenePhase) { _, phase in
            guard phase == .active else { return }
            Task { await ChatStartersStore.shared.prefetch() }
        }
    }

    // MARK: - Conversation Area

    private var conversationArea: some View {
        VStack(spacing: 0) {
            ChatMessagesList(
                messages: viewModel.messages,
                streamingMessageId: viewModel.streamingMessageId,
                onFollowUpTap: handleFollowUpTap,
                onOpenSource: openWebSource
            )

            // Brief "thinking" dots only in the tiny window BEFORE the assistant bubble appears
            // (its thinking card then conveys progress). This also covers the non-streaming
            // fallback path, which emits no thinking events.
            if viewModel.isAITyping && viewModel.messages.last?.role == .user {
                typingIndicator
            }
        }
    }

    /// Open a web source pill's article in the in-app browser — and ONLY there. The address is a
    /// third party's: it never goes to `openInSystem`, which would hand a custom scheme to the
    /// system (`caydex://` is this app's own sign-in scheme). `ChatSource.webURL` already admits
    /// https only, so the refusal below is unreachable today; it reports rather than failing
    /// silently, because the tap was the user's (auth.md §6).
    private func openWebSource(_ url: URL) {
        guard SafariView.canOpen(url) else {
            AppActions.shared.reportMutationFailure(
                AppError.noAppToOpenURL(what: "links like that"),
                action: "open that source"
            )
            return
        }
        browserLink = BrowserLink(url)
    }

    /// The report chat's analysis-style mode, or nil (any other chat, or a report reference
    /// naming no known style). The ONE source for the chip's mode label, built from the same two
    /// values the backend reads on every turn — so it is right after a history reopen too, and
    /// gone the moment the context is cleared. (No greeting card: the chip is the only surface.)
    private var reportAgentMode: ReportChatAgentMode? {
        ReportChatAgentMode(
            contextType: viewModel.currentContextType,
            referenceId: viewModel.currentReferenceId
        )
    }

    /// What this chat is about, for the grounding chip. The rule is the model's, so the chip and
    /// the history row name a chat the same way.
    private var groundingReferenceLabel: String? {
        viewModel.currentContextType?.subjectLabel(referenceId: viewModel.currentReferenceId)
    }

    private var typingIndicator: some View {
        HStack(spacing: AppSpacing.sm) {
            TypingDot(delay: 0.0)
            TypingDot(delay: 0.2)
            TypingDot(delay: 0.4)
            Text("Cay AI is thinking...")
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textMuted)
        }
        .padding(.horizontal, AppSpacing.lg)
        .padding(.vertical, AppSpacing.sm)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - Error Banner

    private func errorBanner(_ message: String) -> some View {
        HStack(spacing: AppSpacing.sm) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundColor(AppColors.bearish)
            Text(message)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textSecondary)
            Spacer()
            if viewModel.failedSessionId != nil {
                Button("Try Again") { viewModel.retryFailedLoad() }
                    .font(AppTypography.labelSmallEmphasis)
                    .foregroundColor(AppColors.textPrimary)
                    .buttonStyle(.plain)
            }
            Button {
                viewModel.errorMessage = nil
            } label: {
                Image(systemName: "xmark")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, AppSpacing.lg)
        .padding(.vertical, AppSpacing.sm)
        .background(AppColors.bearish.opacity(0.1))
    }

    // MARK: - History Panel

    private func historyPanel(width: CGFloat) -> some View {
        VStack(spacing: 0) {
            // Header with close button
            HStack {
                Text("Caydex")
                    .font(AppTypography.headingSmall)
                    .foregroundColor(AppColors.textPrimary)

                Spacer()

                Button {
                    handleHistoryTap()
                } label: {
                    Image(systemName: "chevron.right")
                        .font(AppTypography.iconDefault).fontWeight(.semibold)
                        .foregroundColor(AppColors.textSecondary)
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, AppSpacing.lg)
            .padding(.vertical, AppSpacing.md)

            // History list — connected to real data (filtered by the search bar below).
            ChatHistoryView(
                historyGroups: filteredHistoryGroups,
                isLoading: viewModel.isLoadingHistory,
                onItemTap: { item in
                    if let sessionId = item.sessionId {
                        viewModel.loadConversation(sessionId: sessionId)
                    }
                    withAnimation(.easeInOut(duration: 0.15)) {
                        showingHistory = false
                    }
                },
                onItemMoreOptions: { item in
                    menuItem = item
                },
                onDismiss: {
                    withAnimation(.easeInOut(duration: 0.15)) {
                        showingHistory = false
                    }
                },
                searchQuery: historySearchText,
                // A failed fetch must not masquerade as "no conversations yet".
                loadFailed: viewModel.historyLoadFailed,
                onRetry: { viewModel.loadHistory() }
            )

            // Transient error from a failed pin / rename / delete (dismissable).
            if let actionError = viewModel.historyActionError {
                historyActionBanner(actionError)
            }

            // Bottom bar: search the history (left) + start a new chat (right, accent box).
            historyBottomBar
        }
        .frame(width: width)
        .background(AppColors.background)
        // Floating Liquid-Glass options popup, anchored under the tapped row's 3-dot.
        .overlayPreferenceValue(ChatRowMenuAnchorKey.self) { anchors in
            chatRowMenuOverlay(anchors)
        }
        .alert("Rename chat", isPresented: renameAlertPresented) {
            TextField("Name", text: $renameText)
                .autocorrectionDisabled()
            Button("Cancel", role: .cancel) { renamingItem = nil }
            Button("Save") {
                if let item = renamingItem, let sid = item.sessionId {
                    viewModel.renameSession(sid, title: renameText)
                }
                renamingItem = nil
            }
            .disabled(renameText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        } message: {
            Text("Enter a new name for this conversation.")
        }
        .alert("Delete this chat?", isPresented: deleteAlertPresented, presenting: deletingItem) { item in
            Button("Cancel", role: .cancel) {}
            Button("Delete", role: .destructive) {
                if let sid = item.sessionId {
                    viewModel.deleteSession(sid)
                }
            }
        } message: { item in
            Text("\(item.titleForPrompt) will be permanently deleted.")
        }
    }

    // MARK: - History Row Options Menu (Liquid Glass)

    private let menuWidth: CGFloat = 200

    private var renameAlertPresented: Binding<Bool> {
        Binding(get: { renamingItem != nil }, set: { if !$0 { renamingItem = nil } })
    }

    private var deleteAlertPresented: Binding<Bool> {
        Binding(get: { deletingItem != nil }, set: { if !$0 { deletingItem = nil } })
    }

    @ViewBuilder
    private func chatRowMenuOverlay(_ anchors: [String: Anchor<CGRect>]) -> some View {
        // The open menu's anchor, looked up by STABLE sessionId.
        let activeAnchor: Anchor<CGRect>? = menuItem.flatMap { $0.sessionId }.flatMap { anchors[$0] }
        GeometryReader { proxy in
            if menuItem != nil {
                ZStack(alignment: .topLeading) {
                    // Dismiss scrim is drawn whenever a menu is logically open — even if its row
                    // scrolled out of the LazyVStack or got filtered out by search (anchor gone) — so
                    // the user can always tap to dismiss instead of being stuck with an invisible menu.
                    Color.black.opacity(0.001)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .contentShape(Rectangle())
                        .onTapGesture { menuItem = nil }

                    // The popup itself only renders while its row is on-screen (anchor resolvable).
                    if let item = menuItem, let anchor = activeAnchor {
                        let rect = proxy[anchor]
                        chatRowMenuPanel(for: item)
                            .frame(width: menuWidth, alignment: .leading)
                            .padding(.vertical, AppSpacing.xs)
                            // Same iOS Liquid Glass material as the portfolio header popup.
                            .glassPanel(cornerRadius: AppCornerRadius.large)
                            .offset(
                                x: menuXOffset(rect: rect, in: proxy.size.width),
                                y: menuYOffset(rect: rect, in: proxy.size.height)
                            )
                    }
                }
            }
        }
        // Intercept touches only while a menu is open — gated on menuItem (NOT the anchor) so the
        // dismiss scrim stays tappable after the popup's anchor is lost; closed => list interactive.
        .allowsHitTesting(menuItem != nil)
    }

    /// Trailing-align the popup to the 3-dot, clamped so it never spills past a panel edge.
    private func menuXOffset(rect: CGRect, in totalWidth: CGFloat) -> CGFloat {
        let edgeInset: CGFloat = 8
        let desired = rect.maxX - menuWidth
        let maxX = totalWidth - menuWidth - edgeInset
        return min(max(edgeInset, desired), max(edgeInset, maxX))
    }

    /// Estimated popup height (3 rows + divider + vertical padding).
    private let menuEstimatedHeight: CGFloat = 124

    /// Place the popup below the 3-dot, but flip it ABOVE the row when below would overflow the
    /// bottom (reserving room for the search / new-chat bar) so it never covers the bottom bar.
    private func menuYOffset(rect: CGRect, in totalHeight: CGFloat) -> CGFloat {
        let below = rect.maxY + AppSpacing.xs
        let bottomReserve: CGFloat = 96
        if below + menuEstimatedHeight > totalHeight - bottomReserve {
            return max(AppSpacing.xs, rect.minY - menuEstimatedHeight - AppSpacing.xs)
        }
        return below
    }

    private func chatRowMenuPanel(for item: ChatHistoryItem) -> some View {
        VStack(spacing: 0) {
            ChatMenuRow(
                title: item.isSaved ? "Unpin" : "Pin",
                systemImage: item.isSaved ? "pin.slash" : "pin"
            ) { handlePin(item) }

            ChatMenuRow(title: "Rename", systemImage: "pencil") { handleRename(item) }

            ChatMenuDivider()

            ChatMenuRow(title: "Delete", systemImage: "trash", isDestructive: true) { handleDelete(item) }
        }
    }

    private func handlePin(_ item: ChatHistoryItem) {
        menuItem = nil
        if let sid = item.sessionId {
            viewModel.setPinned(sid, pinned: !item.isSaved)
        }
    }

    private func handleRename(_ item: ChatHistoryItem) {
        menuItem = nil
        renameText = item.title
        renamingItem = item
    }

    private func handleDelete(_ item: ChatHistoryItem) {
        menuItem = nil
        deletingItem = item
    }

    private func historyActionBanner(_ message: String) -> some View {
        HStack(spacing: AppSpacing.sm) {
            Image(systemName: "exclamationmark.triangle.fill")
                .foregroundColor(AppColors.bearish)
            Text(message)
                .font(AppTypography.caption)
                .foregroundColor(AppColors.textSecondary)
            Spacer()
            Button {
                viewModel.historyActionError = nil
            } label: {
                Image(systemName: "xmark")
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textMuted)
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, AppSpacing.lg)
        .padding(.vertical, AppSpacing.sm)
        .background(AppColors.bearish.opacity(0.1))
    }

    /// Search history (left, fills the row) + a white-boxed "new chat" button (right).
    private var historyBottomBar: some View {
        HStack(spacing: AppSpacing.xxxl) {
            // Search field
            HStack(spacing: AppSpacing.sm) {
                Image(systemName: "magnifyingglass")
                    .font(AppTypography.iconSmall)
                    .foregroundColor(AppColors.textMuted)

                TextField("Search history", text: $historySearchText)
                    .font(AppTypography.body)
                    .foregroundColor(AppColors.textPrimary)
                    .submitLabel(.search)
                    // Tickers are not dictionary words: autocorrect turned one into another word.
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)

                if !historySearchText.isEmpty {
                    Button {
                        historySearchText = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(AppTypography.iconSmall)
                            .foregroundColor(AppColors.textMuted)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, AppSpacing.md)
            .padding(.vertical, AppSpacing.sm)
            .cardSurface(cornerRadius: AppCornerRadius.large)
            .frame(maxWidth: .infinity)

            // New chat — bigger icon in a smaller accent-filled box.
            Button {
                handleNewChat()
            } label: {
                Image(systemName: "square.and.pencil")
                    .font(AppTypography.iconLarge).fontWeight(.semibold)
                    .foregroundColor(AppColors.textOnAccent)
                    // `square.and.pencil`'s pencil tip extends the glyph box upward, so plain
                    // frame-centering renders it visually low. Nudge the icon up (box unchanged).
                    .offset(y: -2)
                    .frame(width: 36, height: 36)
                    // Was a hardcoded `Color.white` box with `.black` ink. This bar sits
                    // on the app page next to a `.cardSurface()` field, so in LIGHT a
                    // white box on a white card had nothing to separate it. `primaryFill`
                    // + `textOnAccent` is the palette's primary-action pairing (4.66:1)
                    // and reads as a button in both appearances.
                    .background(AppColors.primaryFill)
                    .cornerRadius(AppCornerRadius.medium)
                    .hitSlop(reaching: 36)
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, AppSpacing.lg)
        .padding(.vertical, AppSpacing.md)
    }

    /// One spelling for both sides of the search. The iOS keyboard types a curly apostrophe
    /// where our chip questions, and so the chats named after them, carry a straight one.
    /// No locale: Turkish case rules would stop "info" matching "Info".
    private static func searchKey(_ text: String) -> String {
        text.replacingOccurrences(of: "\u{2018}", with: "'")
            .replacingOccurrences(of: "\u{2019}", with: "'")
            .replacingOccurrences(of: "\u{201C}", with: "\"")
            .replacingOccurrences(of: "\u{201D}", with: "\"")
            .folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
    }

    /// The letters and digits alone, without "and": people type "coca cola", "mcdonalds",
    /// "jp morgan" and "johnson and johnson".
    private static func lettersAndDigits(_ key: String) -> String {
        key.split { !$0.isLetter && !$0.isNumber }.filter { $0 != "and" }.joined()
    }

    /// Whether a history row answers the search. `query` is already a `searchKey`.
    private static func historyItem(_ item: ChatHistoryItem, matches query: String) -> Bool {
        let texts: [String?] = [item.title, item.subject, item.subjectName, item.preview]
        let saysIt = texts.contains { text in
            guard let text else { return false }
            return searchKey(text).contains(query)
        }
        let typed = lettersAndDigits(query)
        guard !saysIt, !typed.isEmpty else { return saysIt }
        // From five letters on: with the spaces gone, "ko" is also in "Bank of America".
        if typed.count >= 5, let name = item.subjectName,
           lettersAndDigits(searchKey(name)).contains(typed) {
            return true
        }
        return item.subjectAliases.contains { lettersAndDigits(searchKey($0)).hasPrefix(typed) }
    }

    /// Search-filtered copy of the history groups (title, preview, and what the chat is about by
    /// ticker and by company name: "Oracle" finds an ORCL chat that never says the name;
    /// case-insensitive). Empty query returns the full list unchanged; empty groups are dropped.
    private var filteredHistoryGroups: [ChatHistoryGroup] {
        let query = Self.searchKey(historySearchText.trimmingCharacters(in: .whitespacesAndNewlines))
        guard !query.isEmpty else { return viewModel.historyGroups }
        return viewModel.historyGroups.compactMap { group in
            let items = group.items.filter { Self.historyItem($0, matches: query) }
            return items.isEmpty ? nil : ChatHistoryGroup(section: group.section, items: items)
        }
    }

    // MARK: - Action Handlers

    private func hideKeyboard() {
        UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder),
                                        to: nil, from: nil, for: nil)
    }

    private func handleHistoryTap() {
        if !showingHistory {
            // The chat stays mounted under the panel, and so would its keyboard focus: typing to
            // search went into the hidden message field, and Return sent it.
            hideKeyboard()
        }
        withAnimation(.easeInOut(duration: 0.15)) {
            showingHistory.toggle()
        }
        if showingHistory {
            // Fresh, unfiltered open every time — a stale search filter must not hide conversations.
            historySearchText = ""
            viewModel.historyActionError = nil
            viewModel.loadHistory()
        }
    }

    /// Start a fresh conversation: clear the current thread + inputs and close the history panel,
    /// returning to the empty state (suggestion chips). The backend session for the prior thread is
    /// preserved server-side and still reachable from the history list.
    private func handleNewChat() {
        viewModel.resetConversation()
        historySearchText = ""
        inputIsRefusedQuestion = false
        inputText = ""
        withAnimation(.easeInOut(duration: 0.15)) {
            showingHistory = false
        }
    }

    /// A starter chip: the bar has already put its question in the field and focused it. It is
    /// NOT sent — the user asks with return or the send arrow (owner 2026-12-21). The question
    /// is the chip's own, so it is no longer the refused draft's.
    private func handleSuggestionTap(_ chip: SuggestionChip) {
        inputIsRefusedQuestion = false
        inputText = chip.text
    }

    /// A follow-up question under the latest answer FILLS the Ask bar and focuses it, exactly
    /// like a starter chip; the user sends it (owner 2026-12-21). The one exception is a CUT
    /// answer's single "Continue your answer" chip: that is the answer's own repair action, not a
    /// question to edit, so it still goes at once. `sendMessage`'s `guard !isAITyping` keeps a
    /// double-tap from firing two requests.
    private func handleFollowUpTap(_ question: String) {
        if viewModel.messages.last?.truncated == true {
            viewModel.sendMessage(question)
            return
        }
        inputIsRefusedQuestion = false
        inputText = question
        inputFocusRequest &+= 1
    }

    private func handleSend() {
        // Never a paid message from behind the history panel, whatever has the keyboard.
        guard !showingHistory else { return }
        guard !inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }

        let message = inputText
        let fromRefusedQuestion = inputIsRefusedQuestion
        inputIsRefusedQuestion = false
        inputText = ""

        viewModel.sendMessage(message, fromRefusedQuestion: fromRefusedQuestion)
    }
}

// MARK: - Liquid Glass menu row / divider (mirrors the portfolio header popup style)

private struct ChatMenuRow: View {
    let title: String
    var systemImage: String? = nil
    var isDestructive: Bool = false
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: AppSpacing.sm) {
                // Reserved leading slot keeps every label aligned.
                ZStack {
                    if let systemImage {
                        Image(systemName: systemImage)
                            .font(.system(size: 13, weight: .medium))
                            .foregroundColor(isDestructive ? AppColors.bearish : AppColors.textSecondary)
                    }
                }
                .frame(width: 18)

                Text(title)
                    .font(.system(size: 14))
                    .foregroundColor(isDestructive ? AppColors.bearish : AppColors.textPrimary)

                Spacer(minLength: 0)
            }
            .padding(.horizontal, AppSpacing.md)
            .padding(.vertical, 8)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

private struct ChatMenuDivider: View {
    var body: some View {
        Rectangle()
            .fill(AppColors.textPrimary.opacity(0.08))
            .frame(height: 0.5)
            .padding(.vertical, AppSpacing.xxs)
    }
}

// MARK: - Presentation modifier

/// Identifiable token so the chat presents via `.fullScreenCover(item:)` rather than `(isPresented:)`.
/// This matters because the host screens (asset details, the report, the book/article readers) are
/// THEMSELVES presented as `.fullScreenCover`s, and SwiftUI's `.fullScreenCover(isPresented:)` silently
/// fails to present when nested inside another cover — while the `item:` variant presents reliably
/// (the book's "Read"/chapter covers are item-based and work). Hosts keep their simple `Bool` binding;
/// `AIChatCoverModifier` bridges it to a stable token internally.
private struct ChatCoverToken: Identifiable, Equatable {
    let id = UUID()
}

private struct AIChatCoverModifier: ViewModifier {
    @Binding var isPresented: Bool
    let viewModel: ChatViewModel
    @State private var token: ChatCoverToken?
    @Environment(\.appState) private var appState

    func body(content: Content) -> some View {
        content
            .fullScreenCover(item: $token) { _ in
                AIChatScreen(viewModel: viewModel)
                    // A fullScreenCover is its own presentation: the root's error toast and
                    // its `showPaywallFromError` sheet render BEHIND it and are never seen.
                    // Without this, routing a 402 to `appState.handleError` produces an
                    // invisible toast and an invisible Buy Credits sheet — i.e. decoding the
                    // 402 correctly would still leave the user with no way out.
                    .errorPresentationHost()
                    // Re-inject explicitly. `EnvironmentValues.appState` is declared with a
                    // default `AppState()`, so a broken inheritance chain across a
                    // presentation boundary FAILS SILENTLY into a throwaway instance — the
                    // balance would simply never update and the sheet would never open, with
                    // no crash and no log. Same defence ProfileView and iosApp use for theirs.
                    .environment(\.appState, appState)
            }
            .onChange(of: isPresented) { _, present in
                // Create a stable token on present (don't replace an existing one — that would
                // re-present/flicker); clear it on dismiss.
                if present {
                    if token == nil { token = ChatCoverToken() }
                } else {
                    token = nil
                }
            }
            .onChange(of: token) { _, newToken in
                // Cover dismissed itself (swipe / ✕ → item set to nil) → sync the host's Bool back.
                if newToken == nil && isPresented { isPresented = false }
            }
    }
}

extension View {
    /// Present the unified full-screen AI chat. The caller owns the `ChatViewModel` (as a
    /// `@StateObject`) so the conversation resumes when reopened. Audio is re-injected across
    /// the cover boundary by `AIChatScreen`'s `.globalAudioOverlay`.
    func aiChatCover(isPresented: Binding<Bool>, viewModel: ChatViewModel) -> some View {
        modifier(AIChatCoverModifier(isPresented: isPresented, viewModel: viewModel))
    }
}

#Preview {
    AIChatScreen(viewModel: ChatViewModel())
}
