//
//  ChatViewModel.swift
//  ios
//
//  ViewModel for Chat — MVVM Architecture
//
//  Manages:
//  - Session creation (POST /chat/sessions)
//  - Sending messages & receiving AI responses (POST /chat/sessions/{id}/messages)
//  - Loading session history (GET /chat/sessions/{id})
//  - Listing all sessions for the history panel (GET /chat/sessions)
//  - Session deletion (DELETE /chat/sessions/{id})
//  - Mapping backend DTOs → UI-facing RichChatMessage
//  - Loading, typing-indicator, and error states
//

import Foundation
import Combine

/// Failure modes of the SSE streaming path — each triggers the non-streaming fallback.
private enum ChatStreamError: LocalizedError {
    case serverError    // server emitted an `error` frame
    case incomplete     // stream ended without a terminal `done` frame
    case malformedDone  // the `done` frame payload didn't decode
    /// The turn may have been saved and charged, but history could not be read to confirm
    /// it — so it was neither adopted nor regenerated. The user should reload, not resend.
    case unconfirmed
    /// The stream door answered 404: the conversation no longer exists server-side (deleted
    /// from another device, or purged). Nothing was charged; the row is dropped locally.
    case sessionGone

    /// `AppError.from` renders an unmapped error as `.unknown(localizedDescription)`, and a
    /// bare enum's description is "The operation couldn't be completed. (… error 3.)".
    var errorDescription: String? {
        switch self {
        case .serverError: return "Cay AI couldn't respond right now. Please try again."
        case .incomplete, .malformedDone:
            return "The answer was cut off. Please try again."
        case .unconfirmed:
            return "We couldn't confirm whether your answer was saved. "
                + "Reopen this chat from your history before sending it again."
        case .sessionGone:
            return "This conversation no longer exists — start a new one."
        }
    }
}

@MainActor
class ChatViewModel: ObservableObject {

    /// Master switch for SSE streaming. The non-streaming endpoint is always the
    /// fallback, so flipping this to false disables streaming app-wide instantly.
    static var streamingEnabled = true

    /// Global state, injected by `AIChatScreen` on appear.
    ///
    /// `weak` and optional because the ViewModel is owned by whichever screen presented the
    /// chat (that ownership is what makes "resume last conversation" work), and it outlives
    /// any single presentation. Chat is the one metered surface that never told AppState a
    /// credit had moved, so its balance went stale the moment a user sent a message.
    weak var appState: AppState?

    /// Backend refusals that happen BEFORE any generation starts, and cannot be retried
    /// into a different answer.
    ///
    /// The distinction matters because every other stream failure is recoverable by the
    /// non-streaming fallback — but these three re-fail identically, and re-POSTing one is
    /// at best a wasted round trip and at worst a second charge.
    ///
    /// Matched on the backend's `ErrorCode` values (see `error_response.py`), not on the
    /// HTTP status: 402/403/409 all carry codes, and the code is the contract.
    private static let terminalPreflightCodes: Set<String> = [
        "INSUFFICIENT_CREDITS",       // 402 — no credits; the user must top up
        "CHAT_DAILY_LIMIT_REACHED",   // 409 — the guest daily-turn budget
        "SYSTEM_BUSY",                // 409 — admission gate; retrying now re-fails
        "CHAT_MESSAGE_TOO_LONG",      // 400 — the message itself is the problem
        "INVALID_INPUT",              // 400/422 — blank after normalisation, or past the hard cap
        // The two Gemini outage codes arrive on the SSE `error` frame AFTER the stream door
        // has already refunded the turn (`refund_once`). The non-streaming fallback would
        // precharge again, hit the same open quota circuit, and refund again — two Gemini
        // attempts and twice the wait, on the path EVERY user takes during an outage.
        "GEMINI_QUOTA_EXCEEDED",
        "GEMINI_UNAVAILABLE",
        // The two portfolio-chat refusals (403, batch 2). Both are decided BEFORE the charge
        // and re-fail identically on the non-streaming door.
        "AI_CONSENT_REQUIRED",
        "PORTFOLIO_CHAT_UNAVAILABLE",
    ]

    /// A failure of the TRANSPORT, not a verdict from the server: the request may have
    /// completed server-side. Matched on the `AppError` the client would render, since that
    /// is where `URLError.timedOut` / `.networkConnectionLost` land after `AppError.from`.
    static func isTransportFailure(_ error: Error) -> Bool {
        switch AppError.from(error) {
        case .timeout, .noConnection: return true
        default: return false
        }
    }

    /// The request provably never left this phone, so nothing was generated, saved or charged,
    /// and there is nothing to look for in history. NOT `.networkConnectionLost` or `.timedOut`:
    /// those can strike after the server received the question.
    ///
    /// Returns the error to show: a phone with no usable network is told so, whichever of the
    /// codes it failed with.
    static func errorIfNeverSent(_ error: Error) -> Error? {
        guard let code = (error as? URLError)?.code else { return nil }
        switch code {
        case .notConnectedToInternet, .dataNotAllowed, .internationalRoamingOff, .dnsLookupFailed:
            return AppError.noConnection
        case .cannotFindHost, .cannotConnectToHost:
            return error
        default:
            return nil
        }
    }

    static func isTerminalPreflightRefusal(_ error: Error) -> Bool {
        if case APIError.businessError(let code, _) = error {
            return terminalPreflightCodes.contains(code)
        }
        // A 429 carries no ErrorCode (the limiter raises a plain 429 with Retry-After), so
        // it is matched on the transport error. It is terminal for the same reason as the
        // codes above: POST /messages shares the SAME `chat` limiter bucket as the stream,
        // so the fallback would re-429 and merely spend two extra round trips.
        if case APIError.rateLimited = error {
            return true
        }
        // Status-line refusals that arrive BEFORE the handler runs, so nothing was charged
        // and nothing can be in history: a 404 (the session is gone), any 401 (the token was
        // refused — `authRequired` never left the client; `unauthorized` / `authError` are the
        // bearer being rejected at the door), and the auth service being down. Reconciling
        // these spent a history GET that failed the same way and then laundered the real
        // reason into "couldn't confirm" — a user with an expired session was told to
        // refresh a conversation instead of being signed back in.
        switch error {
        case APIError.notFound, APIError.authRequired, APIError.unauthorized, APIError.authError:
            return true
        case APIError.businessError(let code, _) where code == "AUTH_UNAVAILABLE":
            return true
        default:
            return false
        }
    }

    /// Say that a turn failed ONCE, and always log it.
    ///
    /// The chat's own banner explains it, next to the conversation it belongs to. An error whose
    /// button opens something goes to the global host instead, which draws that button:
    /// `.insufficientCredits` carries `.upgrade`, the way to Buy Credits, and in the banner it was
    /// a dead end with an ✕. Every failure used to be shown in both places (2026-12-28).
    private func reportTurnFailure(_ error: Error) {
        let appError = AppError.from(error)
        guard !appError.isCancellation else { return }
        print("⚠️ [ChatVM] Turn failed: \(appError.analyticsCode) — \(appError.message)")
        // The consent sheet IS the explanation and the action for this one: no banner asking
        // for a permission the user may grant a second later, and no global toast over it.
        if offerConsentAgainAfterServerRefusal(appError) { return }
        notePortfolioChatRefusal(appError)
        // Refused for want of a session while the account is reconnecting (`.restoring`), or
        // reconnected by the refusal's own restore: the user is signed in, so the banner must not
        // say "Sign in" (AppState.handleError keeps the same rule for its prompt). The restore
        // starts from here, because `handleError` would add a "Reconnecting" toast of its own.
        if case .signInRequired = appError, let appState,
           appState.hasUnusedStoredCredential || appState.auth.status == .authenticated {
            errorMessage = "Reconnecting your account. Send your question again in a moment."
            Task { await appState.restoreSessionIfNeeded(trigger: "chatTurn") }
            return
        }
        switch appError.suggestedAction {
        case .upgrade, .signIn:
            appState?.handleError(error)
            // It keeps some sign-in errors to itself (while a sign-in runs, for one). Those are
            // said here: a question that failed without a word is worse than one said twice.
            if let appState, appState.currentError == appError { return }
        default:
            break
        }
        errorMessage = appError.message
    }

    /// The portfolio whose chat the server refused as switched off (403
    /// `PORTFOLIO_CHAT_UNAVAILABLE`) in THIS conversation. `PortfolioAskCayAIEntry` reads it and
    /// steps aside for that id once the chat is closed — tapping again would only meet the same
    /// refusal. Keyed by the portfolio id, and cleared whenever the conversation is reset or a
    /// different subject is prepared, so it never outlives its portfolio or its account.
    @Published private(set) var portfolioChatRefusedId: String?

    private func notePortfolioChatRefusal(_ appError: AppError) {
        guard case .portfolioChatUnavailable = appError,
              currentContextType == .portfolio,
              let portfolioId = currentReferenceId else { return }
        portfolioChatRefusedId = portfolioId
    }

    /// 403 `AI_CONSENT_REQUIRED`: the server wants a newer AI data permission than this device
    /// sent (a portfolio chat needs consent v4). Refused before any charge, and never a session
    /// problem — nothing here touches the session or the conversation.
    ///
    /// Brings the consent sheet back ONLY while this build's consent is not held (withdrawn or
    /// reset between the local gate and the request); the user sends again once it is allowed.
    /// When it IS held, the server needs a NEWER text than this build can show, so asking again
    /// would loop: the banner shows the server's sentence, which says to update the app. Returns
    /// true when the sheet was presented.
    private func offerConsentAgainAfterServerRefusal(_ appError: AppError) -> Bool {
        guard case .aiConsentRequired = appError else { return false }
        guard !AIConsentStore.shared.hasConsented else { return false }
        // Nothing is replayed automatically: the refused message stays on screen, and sending
        // it again is the user's choice once the newer permission is given.
        pendingConsentSend = nil
        needsAIConsent = true
        return true
    }

    /// Pull a fresh balance after a turn that MOVED credits.
    ///
    /// Skipped when nothing moved (a free follow-up, a guest turn) so the answer path does
    /// not pay for a request that cannot change anything. `refreshCredits` single-flights
    /// internally, and this is deliberately fire-and-forget: a balance refresh must never
    /// delay the answer the user is reading.
    private func refreshCreditsIfMoved(_ cost: ChatTurnCostDTO?) {
        guard cost?.movedCredits ?? true else { return }
        Task { [weak appState] in await appState?.refreshCredits() }
    }

    /// A turn this screen STOPPED listening to — the user switched or reset the conversation
    /// mid-turn. The server may still persist and charge it, or refund it, AFTER we dropped it,
    /// so one delayed, coalesced re-read (identity-fenced in AppState) instead of an immediate
    /// one that would race the settlement.
    private func refreshCreditsAfterAbandonedTurn() {
        appState?.refreshCreditsAfterSettle()
    }

    // MARK: - Published State

    /// Messages in the current conversation (UI-facing)
    @Published var messages: [RichChatMessage] = []

    /// All user sessions for the history panel
    @Published var historySessions: [ChatSessionDTO] = []

    /// Grouped history for the history panel UI
    @Published var historyGroups: [ChatHistoryGroup] = []

    /// Current active session ID
    @Published var currentSessionId: String?

    /// Whether a message is being sent and AI is generating
    @Published var isAITyping: Bool = false

    /// Whether sessions are loading
    @Published var isLoadingHistory: Bool = false
    /// The history fetch failed, as distinct from "this account has no chats".
    /// Separate from `errorMessage`, which drives the MAIN chat's banner — a failure
    /// in the history sheet must not paint an error over a healthy conversation.
    @Published var historyLoadFailed: Bool = false

    /// Whether the initial session is loading
    @Published var isLoadingSession: Bool = false

    /// Error message (nil if no error)
    @Published var errorMessage: String? {
        // The retry belongs to the banner: whatever clears one clears the other.
        didSet { if errorMessage == nil, failedSessionId != nil { failedSessionId = nil } }
    }

    /// The history chat that failed to load, for the banner's "Try Again". Never
    /// `currentSessionId`: kept there, the next question was sent into that unseen chat.
    @Published private(set) var failedSessionId: String?

    /// Transient error for history-row actions (pin / rename / delete). Kept separate from
    /// `errorMessage` so a failed row action never disturbs the main chat surface.
    @Published var historyActionError: String?

    /// True once the first streamed token arrives (hides the "thinking" dots and shows
    /// the live streaming text). Distinct from `isAITyping`, which stays true for the
    /// WHOLE response so the one-in-flight guard still blocks a second send.
    @Published var isStreaming: Bool = false

    /// Id of the assistant message currently streaming — drives the blinking caret.
    @Published var streamingMessageId: UUID?

    /// Whether we're in an active conversation (vs. empty state)
    var isInConversation: Bool {
        currentSessionId != nil && !messages.isEmpty
    }

    // MARK: - Private

    private var currentSessionType: String = "NORMAL"
    private var currentStockId: String?
    /// Client-sent context string — used only for BOOK grounding (book text is
    /// bundled in the app, not on the backend) and legacy callers. Re-sent on
    /// every message so a BOOK chat stays grounded across turns.
    private var currentContext: String?

    /// The screen this chat is grounded on + its reference id. Persisted on the
    /// session server-side (so a history reload re-grounds) and surfaced in the
    /// "Grounded on …" chip. @Published so the chip updates on start/load.
    @Published var currentContextType: ChatContextType?
    @Published private(set) var currentReferenceId: String?
    /// The SERVER's verdict on whether the screen's grounding actually reached the latest
    /// turn (the `grounding` frame, then `done` / the non-stream reply / history). The chip
    /// used to key on `currentContextType` alone, so a report chat whose report could not be
    /// found still read "Grounded on Research Report". nil = no verdict yet (or an old
    /// server): the chip stays as it was. Cleared wherever the context type is (re)assigned.
    @Published private(set) var contextGrounded: Bool?
    /// Starter chips supplied by the screen that opened this chat (the Updates tab passes
    /// questions about the feed it is showing). Shown only while the chat is empty; empty
    /// means `AIChatScreen` falls back to its own derived set. Cleared with the conversation.
    @Published private(set) var starterChips: [SuggestionChip] = []

    // MARK: - Third-party AI consent (App Review 5.1.2(i))

    /// A send that was held back pending consent, captured so it can be replayed verbatim.
    ///
    /// BOTH entry points have to be captured. `sendMessage` is NOT a single funnel:
    /// `startNewConversation(firstMessage:)` creates the session and sends directly
    /// without re-entering `sendMessage`, and it is the primary path (Deep Research,
    /// AI Analyst, report chat, suggestion chips). Gating only `sendMessage` would leave
    /// the gate bypassed on almost every real entry point.
    struct PendingChatSend {
        let message: String
        /// true → replay via startNewConversation, false → replay via sendMessage.
        let startsNewConversation: Bool
        let stockId: String?
        let context: String?
        let contextType: ChatContextType?
        let referenceId: String?
        /// See `sendMessage(_:fromRefusedQuestion:)`.
        var fromRefusedQuestion = false
        /// The bubble of a turn that failed unsaved (`returnToInput`). Sending its question again
        /// replaces that bubble, or the question would stand in the chat twice.
        var failedBubbleId: UUID? = nil
        /// Whose question it is, read the moment it is kept.
        let accountId: String? = ChatViewModel.askingAccountId

        /// Only a FAILED question: one that was refused while another answer ran may ask the same
        /// words about another subject ("Explain this", a chapter later).
        func isTypedAgain(as text: String) -> Bool {
            failedBubbleId != nil && message.trimmingCharacters(in: .whitespacesAndNewlines)
                == text.trimmingCharacters(in: .whitespacesAndNewlines)
        }
    }

    /// The signed-in account, or the one whose credential is reconnecting. Lowercased: the profile
    /// and the credential need not spell one id alike.
    private static var askingAccountId: String? {
        (AppActions.shared.currentAccountId ?? AppActions.shared.restoringAccountId)?.lowercased()
    }

    /// Set when a send is blocked awaiting consent; the view presents the consent sheet.
    @Published var needsAIConsent: Bool = false
    private var pendingConsentSend: PendingChatSend?

    /// Consent granted → replay the held send exactly as it was issued.
    func grantAIConsentAndResume() {
        AIConsentStore.shared.grant()
        PortfolioDigestScheduleSync.shared.permissionGranted()
        needsAIConsent = false
        guard let pending = pendingConsentSend else { return }
        pendingConsentSend = nil
        if pending.startsNewConversation {
            startNewConversation(
                firstMessage: pending.message,
                stockId: pending.stockId,
                context: pending.context,
                contextType: pending.contextType,
                referenceId: pending.referenceId
            )
        } else {
            sendMessage(pending.message, fromRefusedQuestion: pending.fromRefusedQuestion)
        }
    }

    /// Consent declined → discard the held send. Nothing was transmitted.
    ///
    /// A held NEW conversation keeps its SUBJECT: that subject lived only in the pending send,
    /// so dropping it whole left an ungrounded chat, and the next question typed there (allowed
    /// this time) went out with no book or stock attached. Returns the question, so the screen
    /// can put it back in the input.
    @discardableResult
    func declineAIConsent() -> String? {
        needsAIConsent = false
        guard let pending = pendingConsentSend else { return nil }
        pendingConsentSend = nil
        if pending.startsNewConversation {
            prepareGroundedConversation(
                stockId: pending.stockId,
                context: pending.context,
                contextType: pending.contextType,
                referenceId: pending.referenceId
            )
        }
        return pending.message
    }

    /// Records a blocked send. Returns true when the caller must stop.
    private func holdForConsent(_ pending: PendingChatSend) -> Bool {
        guard !AIConsentStore.shared.hasConsented else { return false }
        pendingConsentSend = pending
        needsAIConsent = true
        return true
    }

    /// The chat is being prepared for something else, so a question still waiting on the permission
    /// screen goes. It used to stay: a widget tap closed the chat with the screen up, and Allow in
    /// the NEXT chat sent that old question, replaced the new subject with its own, and charged for it.
    private func dropHeldSend() {
        pendingConsentSend = nil
        needsAIConsent = false
    }

    // MARK: - A question refused while an earlier answer is running

    /// The question `startNewConversation` last refused because a turn was in flight, with its
    /// own subject. The reading screens clear their bar and present the chat whatever the answer
    /// was, so without this the typed question vanished.
    @Published private var refusedSeed: PendingChatSend?

    /// Keep a refused question, unless it is the one being answered right now: a double-tap on a
    /// canned-question button must not leave that question in the input as a draft. The same WORDS
    /// about another subject ("Explain this", one core later) are a different question.
    private func keepRefusedSeed(_ seed: PendingChatSend) {
        let inFlight: String? = messages.last(where: { $0.role == .user })?.plainText
        let isSameSubject = seed.contextType == currentContextType
            && seed.referenceId == currentReferenceId
            && seed.context == currentContext
        guard inFlight != seed.message || !isSameSubject else { return }
        refusedSeed = seed
    }

    /// Forget the refused question: it was sent, or the user erased it from the input.
    func dropRefusedSeed() {
        refusedSeed = nil
    }

    /// The refused question, for the input of the chat being opened. It stays until it is sent,
    /// erased, or replaced by a newer question or another conversation, so closing the chat before
    /// its turn came does not lose it.
    var refusedQuestion: String? { refusedSeed?.message }

    /// Some hosts keep this view model through an account switch without resetting it (the pushed
    /// detail pages). A question waiting for the input must not reach the next account there.
    func dropQuestionOfAnotherAccount() {
        guard let waiting = refusedSeed, waiting.accountId != Self.askingAccountId else { return }
        dropRefusedSeed()
    }

    // MARK: - A question whose turn failed

    /// The question of the turn that just failed, on the subject it was asked about. Read it BEFORE
    /// anything resets the conversation.
    private func failedQuestion(_ message: String) -> PendingChatSend {
        PendingChatSend(
            message: message, startsNewConversation: false,
            stockId: currentStockId, context: currentContext,
            contextType: currentContextType, referenceId: currentReferenceId,
            failedBubbleId: messages.last(where: { $0.role == .user })?.id
        )
    }

    /// Hand a failed question back to the chat input, for the user to send again. ONLY when the
    /// turn is PROVEN unsaved: refused before it ran, or its credit already returned. An
    /// unconfirmed turn may be saved and charged, and sending that one again would pay twice.
    private func returnToInput(_ question: PendingChatSend) {
        // Refused while this one was running, so asked after it: the newer question keeps its place.
        if let waiting = refusedSeed, waiting.failedBubbleId == nil { return }
        refusedSeed = question
    }

    /// Changes each time a question is handed back, which is when the open chat fills its input.
    var returnedQuestionId: UUID? { refusedSeed?.failedBubbleId }

    /// The last thing in the thread is a question nobody answered, so the error about it still
    /// matters. A seeded question can fail before this screen is even up (offline, at once).
    var hasUnansweredQuestion: Bool {
        !isAITyping && messages.last?.role == .user
    }

    /// This thread already answered, or is answering, a question about that subject.
    func isAnswering(contextType: ChatContextType, referenceId: String) -> Bool {
        currentContextType == contextType && currentReferenceId == referenceId
            && (isAITyping || messages.contains { $0.role == .assistant })
    }

    // MARK: - Line-by-line reveal buffer
    //
    // Gemini streams a FEW LARGE chunks (not per-token), so appending each chunk verbatim makes
    // the answer jump in big blocks. We buffer the raw network text and meter it out one line at
    // a time on a timer for a smooth reveal. `revealShown` is what's visible; `revealPending` is
    // received-but-not-yet-shown. On `done` the reveal drains, then the authoritative content
    // replaces it (so no text is ever lost).
    private var revealPending = ""
    private var revealShown = ""
    private var revealFinished = false            // network stream ended → drain the rest, then stop
    private var revealTask: Task<Void, Never>?
    private static let revealStepNanos: UInt64 = 45_000_000  // ~45ms per revealed line

    // Second reveal channel for the streamed REASONING preamble → meters into the thinking card.
    private var reasonPending = ""
    private var reasonShown = ""
    private var reasonFinished = false
    private var reasonTask: Task<Void, Never>?

    /// The in-flight turn Task (create-session + stream/non-stream response). Stored so navigating
    /// away, resetting, or deleting the current session can CANCEL it. Without this the abandoned SSE
    /// stream keeps running and its late resume/error clobbers the now-active session's shared reveal
    /// buffers + `isAITyping` one-in-flight guard (mid-stream bubble collapse + duplicate persisted turn).
    private var respondTask: Task<Void, Never>?

    /// Monotonic seed counter — the staleness test for `startNewConversation`.
    ///
    /// Bumped by every operation that makes an in-flight seed obsolete: starting a new one,
    /// resetting, and loading a conversation from history. The seed captures it before its
    /// `createChatSession` await and compares afterwards. A history load is fenced by the same
    /// counter (`loadConversation`), for the same reason.
    ///
    /// It exists because `currentSessionId == nil` cannot express "is this seed still the
    /// current one" once ANY conversation has been created. This view model is owned by the
    /// host screen as a `@StateObject` and survives dismissal, so from the second "Ask Cay AI"
    /// onward that test was always false and the seed aborted after already setting
    /// `isAITyping = true` and clearing `messages` — a chat stuck typing forever, with no way
    /// out but killing the app. `&+=` because wrap-around is harmless: only equality is ever
    /// tested, and a collision needs 2^64 seeds in one view-model lifetime.
    private var seedGeneration: UInt64 = 0

    // MARK: - Session Management

    /// Ground a chat on a subject and OPEN IT EMPTY — no session, no message, no credit.
    ///
    /// The Learn "Ask the Agent" buttons used to call the seeding path with a synthesised
    /// first message ("Tell me about ..."), so tapping the card spent a turn the user never
    /// typed and dropped them into a wall of text instead of an invitation to ask. A
    /// TestFlight tester reported exactly that: "should open the chat only".
    ///
    /// This is a pure state setter — deliberately no network. The session is created lazily
    /// on the user's first real send: `sendMessage` finds no session id and re-issues the
    /// grounding fields retained here, which is the case its own fallback was written for.
    /// So the backend still receives `context_type` and `reference_id` on turn one and the
    /// book voice fires normally.
    ///
    /// No consent gate here either, and that is a fix rather than an omission: nothing is
    /// transmitted, so there is nothing to consent to. The gate still fires on the first
    /// send. Previously the consent sheet appeared the instant a book card was tapped.
    func prepareGroundedConversation(
        stockId: String? = nil,
        context: String? = nil,
        contextType: ChatContextType? = nil,
        referenceId: String? = nil,
        starterChips: [SuggestionChip] = []
    ) {
        dropRefusedSeed()
        dropHeldSend()
        // Re-tapping the SAME subject resumes the conversation rather than destroying it —
        // the host owns this view model as a @StateObject precisely so a chat survives
        // dismissal. Only the grounding text is refreshed (the digest can change as the
        // reader moves through the guide). A DIFFERENT subject starts clean.
        if !messages.isEmpty,
           currentContextType == contextType,
           currentReferenceId == referenceId {
            currentContext = context
            self.starterChips = starterChips
            return
        }

        // Cancel any in-flight turn AND invalidate its seed: cancellation is cooperative, so
        // a seed already past its await would otherwise adopt this screen and paint the
        // previous subject's answer into the chat we are about to present as empty.
        respondTask?.cancel()
        seedGeneration &+= 1
        cancelReveal()

        currentSessionId = nil
        messages = []
        isLoadingSession = false
        isAITyping = false
        isStreaming = false
        streamingMessageId = nil
        errorMessage = nil
        portfolioChatRefusedId = nil

        currentStockId = stockId
        currentSessionType = stockId != nil ? "STOCK" : "NORMAL"
        currentContext = context
        currentContextType = contextType
        currentReferenceId = referenceId
        contextGrounded = nil
        self.starterChips = starterChips
    }

    /// Create a new chat session and optionally send the first message.
    ///
    /// Returns whether the caller should PRESENT the chat. Every caller used to set
    /// `showChat = true` on the next line unconditionally, which is wrong for the one path
    /// that leaves the conversation untouched: the in-flight guard below. Abandoning a
    /// streaming answer (swipe down) does not clear `isAITyping` — `AIChatScreen` never
    /// calls `resetConversation()`, by design, so it can resume — so a seed attempted while
    /// that answer was still generating silently did nothing and then presented the PREVIOUS
    /// conversation, complete with its grounding chip. On the Journey screen, where the book
    /// card and the lesson action share one view model, tapping "Ask Cay AI about this
    /// lesson" would open the book chat and discard the lesson entirely.
    ///
    /// A refused question is kept with its subject until a newer one replaces it (`keepRefusedSeed`). A caller
    /// may therefore ignore the result, clear its bar and present — the chat then opens on the
    /// running answer with the question in its input — or check it and keep the text itself.
    @discardableResult
    func startNewConversation(
        firstMessage: String,
        stockId: String? = nil,
        context: String? = nil,
        contextType: ChatContextType? = nil,
        referenceId: String? = nil
    ) -> Bool {
        // One seed in flight at a time: block a second synchronous seed (rapid double-tap on the
        // Deep Research / AI Analyst / report-chat buttons, which have no text-field empty-guard)
        // from creating a duplicate backend session and overwriting `messages`. isAITyping is reset
        // by resetConversation()/loadConversation(), so a genuine new chat from a settled state passes.
        // FALSE: nothing was seeded, so presenting would show the previous conversation.
        guard !isAITyping else {
            keepRefusedSeed(PendingChatSend(
                message: firstMessage, startsNewConversation: true,
                stockId: stockId, context: context,
                contextType: contextType, referenceId: referenceId
            ))
            return false
        }

        // Third-party AI consent gate (App Review 5.1.2(i)). Placed AFTER the in-flight
        // guard but BEFORE any state mutation or network call, so a held send leaves the
        // conversation exactly as it was.
        // TRUE: the send is held, but the chat must still present — that is where the
        // consent prompt lives, and the pending send replays once it is granted.
        if holdForConsent(PendingChatSend(
            message: firstMessage, startsNewConversation: true,
            stockId: stockId, context: context,
            contextType: contextType, referenceId: referenceId
        )) { return true }

        dropRefusedSeed()
        errorMessage = nil
        // A history row still loading is superseded (the bump below fences it), and only the
        // current load clears this flag: left set, it would refuse every later send.
        isLoadingSession = false
        // Not the previous conversation's id: if the create below fails, the retry must open a
        // new session, not post this question into the old one.
        currentSessionId = nil
        currentStockId = stockId
        currentSessionType = stockId != nil ? "STOCK" : "NORMAL"
        currentContext = context
        currentContextType = contextType
        currentReferenceId = referenceId
        contextGrounded = nil
        // A seeded chat is never empty, and another screen's chips must not outlive it.
        starterChips = []

        // Add user message immediately for instant feedback
        let userMessage = RichChatMessage(
            role: .user,
            content: [.text(firstMessage)],
            timestamp: Date()
        )
        messages = [userMessage]
        isAITyping = true

        // Claim this seed. Everything after the `createChatSession` await compares against
        // this snapshot, so a newer seed (or a reset / history load) invalidates it.
        seedGeneration &+= 1
        let seed = seedGeneration

        respondTask?.cancel()
        respondTask = Task {
            do {
                // Step 1: Create session (persists context_type + reference_id so a
                // history reload re-grounds on the same cached data).
                print("📡 [ChatVM] Creating chat session (stockId: \(stockId ?? "nil"), context: \(contextType?.rawValue ?? "none"))...")
                let session = try await APIClient.shared.request(
                    endpoint: .createChatSession(
                        stockId: stockId,
                        contextType: contextType?.rawValue,
                        referenceId: referenceId
                    ),
                    responseType: ChatSessionDTO.self
                )
                // Abandon this seed if the turn Task was cancelled (New chat / reset / navigate
                // away during createSession) OR a NEWER seed has since started.
                //
                // ⚠️ This used to read `currentSessionId == nil`, which permanently STRANDED
                // every conversation after the first. The host screen owns this view model as
                // a `@StateObject` and `AIChatScreen` never resets it, so on the second and
                // every later "Ask Cay AI" from the same screen `currentSessionId` was still
                // set from the previous conversation — the guard failed, the seed returned
                // early, and `isAITyping` (set to true just above, at line ~212) was never
                // cleared. Result: messages wiped, spinner forever, send bar dead, on the
                // app's flagship surface with ten entry points into it.
                //
                // A generation token separates the two questions the old test conflated:
                // "am I still the newest seed?" (this) versus "is there a session?" (which
                // says nothing about staleness once one already exists).
                guard !Task.isCancelled, seed == seedGeneration else {
                    print("⚠️ [ChatVM] Abandoning stale/cancelled seed \(seed); current generation is \(seedGeneration)")
                    return
                }
                currentSessionId = session.id
                print("✅ [ChatVM] Session created: \(session.id)")

                // Step 2: Send the first message (streams when enabled; context
                // type/ref are read from instance state).
                await respond(sessionId: session.id, message: firstMessage,
                              userMessageId: userMessage.id)

            } catch {
                print("❌ [ChatVM] Failed to start conversation: \(error)")
                // A cancelled seed (reset / New chat / navigate mid-createSession — cancelling the Task
                // makes the in-flight request throw) must NOT paint an error on the now-cleared chat.
                // Mirror the streaming catch's `!Task.isCancelled` guard; only surface a genuine failure
                // that happened while this seed is still the active, un-cancelled context.
                // Same generation test as the success path — a cancelled or superseded seed
                // must not paint an error onto a chat that has already moved on. (`isAITyping`
                // is cleared by whichever seed IS current.)
                guard !Task.isCancelled, seed == seedGeneration else { return }
                // Only the create can fail here, so the question itself was never sent. A cancelled
                // create means the account changed: its question is not for the next one.
                if !AppError.from(error).isCancellation { returnToInput(failedQuestion(firstMessage)) }
                isAITyping = false
                // Every cause says WHY (offline, the rate limit, a busy server, a refused
                // portfolio chat), with its action, like a failed later turn does.
                reportTurnFailure(error)
            }
        }
        // Seeded: `messages` now holds this conversation's first turn, so presenting shows
        // what the caller asked for. (The network work above is detached — a later failure
        // surfaces inside the chat, which is the right place for it.)
        return true
    }

    /// Send a message in the current conversation.
    ///
    /// - Parameter fromRefusedQuestion: the text was written from `refusedQuestion`, even if it was
    ///   edited since, so it goes out on that question's subject.
    func sendMessage(_ text: String, fromRefusedQuestion: Bool = false) {
        guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }

        // Third-party AI consent gate (App Review 5.1.2(i)). Note startNewConversation
        // carries its own gate — this is not a funnel.
        if holdForConsent(PendingChatSend(
            message: text, startsNewConversation: false,
            stockId: nil, context: nil, contextType: nil, referenceId: nil,
            fromRefusedQuestion: fromRefusedQuestion
        )) { return }

        // One message in flight at a time. `isAITyping` is true both while the AI is replying AND
        // during the createSession round-trip of a freshly seeded conversation (when currentSessionId
        // is still nil). Guarding here prevents (a) a second send firing a parallel AI request and
        // (b) re-entering startNewConversation mid-seed, which would double-create a session and wipe
        // the seeded first message. The UI also greys the send button while busy; this is the
        // load-bearing guard.
        //
        // `isLoadingSession` too: a send while a history row is still loading appended the
        // optimistic bubble, the load then REPLACED `messages` with the fetched history
        // (bubble gone), and this turn's `meta` frame rewrote the last user bubble it could
        // find — the PREVIOUS question, now showing the new text above the old answer, with
        // the new question absent. The load's catch resets the flag, so the gate releases.
        guard !isAITyping, !isLoadingSession else { return }

        // The refused question, now sent from the chat input (or typed again by hand while a failed
        // one still waited: left there, it would come back after its answer and be paid for twice).
        // It keeps the subject it was typed on. Same subject → this conversation, on the passage now on screen; another one → its
        // own conversation, or a question about article B would be answered from article A.
        if let held = refusedSeed, fromRefusedQuestion || held.isTypedAgain(as: text) {
            dropRefusedSeed()
            // It failed in this chat and is asked again: the new bubble replaces the failed one.
            if let failed = held.failedBubbleId { messages.removeAll { $0.id == failed } }
            if held.contextType == currentContextType, held.referenceId == currentReferenceId {
                currentContext = held.context
            } else {
                startNewConversation(
                    firstMessage: text,
                    stockId: held.stockId,
                    context: held.context,
                    contextType: held.contextType,
                    referenceId: held.referenceId
                )
                return
            }
        }

        guard let sessionId = currentSessionId else {
            // No session yet — start a new conversation.
            //
            // Re-pass the grounding we are still holding. `createChatSession` failing
            // leaves `currentSessionId` nil but the grounding fields intact, so a bare
            // `startNewConversation(firstMessage:)` did not merely omit them — it let
            // their `nil` DEFAULTS overwrite the retained values and flipped
            // `currentSessionType` to "NORMAL". Retrying a failed "Ask Cay AI" about a
            // ticker therefore silently produced a generic chat about nothing.
            startNewConversation(
                firstMessage: text,
                stockId: currentStockId,
                context: currentContext,
                contextType: currentContextType,
                referenceId: currentReferenceId
            )
            return
        }
        errorMessage = nil

        // Add user message immediately
        let userMessage = RichChatMessage(
            role: .user,
            content: [.text(text)],
            timestamp: Date()
        )
        messages.append(userMessage)
        isAITyping = true

        respondTask?.cancel()
        respondTask = Task {
            await respond(sessionId: sessionId, message: text, userMessageId: userMessage.id)
        }
    }

    /// Load a previous conversation from the history panel.
    func loadConversation(sessionId: String) {
        // The chat that is answering right now: the user is going BACK to it. Reloading would
        // cancel the answer, and the server has saved neither the question nor the reply yet.
        guard !(isAITyping && sessionId == currentSessionId) else { return }
        // Cancel any in-flight turn for the PREVIOUS session so its abandoned SSE stream actually
        // stops (cancelling the consumer trips APIClient.stream's onTermination → the byte-task
        // cancels) and can't later resume to clobber this session's reveal/typing state. The
        // stream's for-await throws CancellationError, which its catch drops via the stale guard.
        respondTask?.cancel()
        // Invalidate any in-flight seed: the user has navigated into a different conversation,
        // so a late-returning createChatSession must not adopt this screen.
        seedGeneration &+= 1
        // This load's own ticket: whatever supersedes it bumps the counter again.
        let load = seedGeneration
        dropRefusedSeed()
        currentSessionId = sessionId
        // Clear the OUTGOING conversation's grounding here, not in the success branch.
        // `currentSessionId` moves to the new session immediately, but these six fields
        // were only ever rewritten on success — so a failed history load left session B
        // selected while still carrying session A's stock/context/reference. The next
        // message then went out grounded to the PREVIOUS conversation's ticker.
        // Mirrors the reset in `resetConversation()`.
        currentSessionType = "NORMAL"
        currentStockId = nil
        currentContext = nil
        currentContextType = nil
        currentReferenceId = nil
        contextGrounded = nil
        starterChips = []
        messages = []
        isLoadingSession = true
        isAITyping = false
        isStreaming = false
        streamingMessageId = nil
        errorMessage = nil
        cancelReveal()

        Task {
            do {
                print("📡 [ChatVM] Loading conversation \(sessionId)...")
                let history = try await APIClient.shared.request(
                    endpoint: .getChatHistory(sessionId: sessionId),
                    responseType: ChatHistoryDTO.self
                )
                // Superseded (another row, New chat, a new question, sign-out): writing now would
                // put this transcript and its grounding under whatever is open, and the next paid
                // question would go out about the wrong subject. The GENERATION, not
                // `currentSessionId`, decides: two taps on one row share the id. The flag is left
                // alone, because a newer load may own it.
                guard load == seedGeneration else {
                    print("⚠️ [ChatVM] Discarding superseded history load for \(sessionId)")
                    return
                }

                messages = history.messages.map { $0.toRichChatMessage() }
                currentSessionType = history.session.sessionType ?? "NORMAL"
                currentStockId = history.session.stockId
                currentContextType = history.session.chatContextType
                currentReferenceId = history.session.referenceId
                // The last answered turn's verdict, so a reopened report chat whose report
                // was already gone does not open claiming it.
                contextGrounded = ChatMessageDTO.latestGroundingVerdict(in: history.messages)
                // The BOOK client-context string isn't persisted server-side; a
                // resumed book chat stays grounded via its message history instead.
                currentContext = nil
                isLoadingSession = false

                print("✅ [ChatVM] Loaded \(messages.count) messages for session \(sessionId)")

            } catch {
                print("❌ [ChatVM] Failed to load conversation \(sessionId): \(error)")
                guard load == seedGeneration else { return }
                isLoadingSession = false
                if case APIError.notFound = error {
                    // Deleted on another device. The reset inside clears the banner, so it
                    // is set after.
                    removeSessionLocally(sessionId)
                    errorMessage = AppError.from(ChatStreamError.sessionGone).message
                    return
                }
                // The screen now reads as a new chat, so a question asked here must open one.
                currentSessionId = nil
                errorMessage = AppError.from(error).message
                failedSessionId = sessionId
            }
        }
    }

    /// The banner's "Try Again" after a history chat failed to load.
    func retryFailedLoad() {
        guard let sessionId = failedSessionId else { return }
        loadConversation(sessionId: sessionId)
    }

    /// Page size for the history walk. The server caps `limit` at 100.
    static let historyPageSize = 50
    /// Hard ceiling on the walk (pages × `historyPageSize` rows) so a runaway `has_more`
    /// can never loop forever; 20 pages = 1,000 sessions, far past any real account.
    static let historyMaxPages = 20
    /// The walk in flight. `loadHistory()` is called from `onAppear`, the history tap and
    /// the retry notice, often back to back; a superseded walk must not publish over the
    /// newer one or leave a stale failure flag on a fresh list (review finding).
    private var historyLoadTask: Task<Void, Never>?

    /// Load ALL of the user's sessions for the history panel, page by page.
    ///
    /// One `limit: 50` page used to be the whole fetch, so an account that grew past 50
    /// sessions silently lost its oldest chats from the list (TestFlight 2026-09-16, E6:
    /// the tester's account had 57). The walk continues while the server says `has_more`
    /// (or, from an older backend that omits it, while a page comes back full), dedupes
    /// by id (a chat that gets a message between two pages shifts the order), re-reads
    /// page 0 after a multi-page walk (a session bumped to the top mid-walk would
    /// otherwise be skipped), and publishes ONCE at the end so the panel never flickers
    /// through partial lists.
    ///
    /// On failure the list already on screen is kept — stale beats blank — and
    /// `historyLoadFailed` makes the panel SAY it is stale (`ChatHistoryView` renders a
    /// retry notice above the list; it used to show the failed state only when the
    /// list was empty, so a list that loaded once and then failed every refresh read
    /// as the truth). A failure on page 2+ publishes the pages already fetched under
    /// that same notice rather than discarding them.
    func loadHistory() {
        isLoadingHistory = true
        // Clear any previous failure so a retry can show the spinner, not the error.
        historyLoadFailed = false
        historyLoadTask?.cancel()

        historyLoadTask = Task { [weak self] in
            guard let self else { return }
            var all: [ChatSessionDTO] = []
            var seen = Set<String>()
            func absorb(_ page: [ChatSessionDTO]) {
                for session in page where !seen.contains(session.id) {
                    seen.insert(session.id)
                    all.append(session)
                }
            }
            do {
                print("📡 [ChatVM] Loading chat history...")
                var offset = 0
                var pages = 0
                while pages < Self.historyMaxPages {
                    let response = try await APIClient.shared.request(
                        endpoint: .listChatSessions(limit: Self.historyPageSize, offset: offset),
                        responseType: ChatSessionListDTO.self
                    )
                    if Task.isCancelled { return }
                    pages += 1
                    absorb(response.sessions)
                    let more = response.hasMore ?? (response.sessions.count >= Self.historyPageSize)
                    if !more || response.sessions.isEmpty { break }
                    offset += response.sessions.count
                }
                if pages > 1 {
                    // A session that received a message during the walk moved UP into
                    // page 0 after page 0 was read; the id dedup only covers the other
                    // direction. One more read of the head closes it.
                    let head = try await APIClient.shared.request(
                        endpoint: .listChatSessions(limit: Self.historyPageSize, offset: 0),
                        responseType: ChatSessionListDTO.self
                    )
                    if Task.isCancelled { return }
                    absorb(head.sessions)
                }

                historySessions = all
                historyGroups = groupSessionsByDate(all)
                historyLoadFailed = false
                isLoadingHistory = false

                print("✅ [ChatVM] Loaded \(all.count) sessions over \(pages) page(s)")

            } catch {
                if Task.isCancelled { return }
                print("❌ [ChatVM] Failed to load history: \(error)")
                // Pages that DID arrive are worth showing: a stale-or-partial list under
                // the notice beats the last list, or a blank.
                if !all.isEmpty {
                    historySessions = all
                    historyGroups = groupSessionsByDate(all)
                }
                isLoadingHistory = false
                // A FAILED load is not an empty account. Leaving both flags false
                // rendered the "No conversations yet" empty state, which is
                // indistinguishable from a genuinely new user and offers no retry —
                // the user simply believed their chat history was gone.
                //
                // Deliberately NOT `errorMessage`: that drives the main chat's error
                // banner, and a history-sheet failure must not paint an error over an
                // otherwise-healthy conversation. Hence a separate flag. `historyGroups`
                // is deliberately NOT cleared: the last good list stays visible under
                // the stale-list notice.
                historyLoadFailed = true
            }
        }
    }

    /// Delete a chat session.
    func deleteSession(_ sessionId: String) {
        Task {
            do {
                print("📡 [ChatVM] Deleting session \(sessionId)...")
                try await APIClient.shared.request(
                    endpoint: .deleteChatSession(sessionId: sessionId)
                )

                // Remove from local state
                historySessions.removeAll { $0.id == sessionId }
                historyGroups = groupSessionsByDate(historySessions)
                historyActionError = nil
                restartHistoryWalkIfRunning()

                // If we deleted the current session, clear the conversation
                if currentSessionId == sessionId {
                    resetConversation()
                }

                print("✅ [ChatVM] Deleted session \(sessionId)")

            } catch {
                print("❌ [ChatVM] Failed to delete session: \(error)")
                // A 404 means it's already gone server-side — that IS the desired end state, so
                // reconcile locally (no error banner) rather than nagging the user to retry.
                if case APIError.notFound = error {
                    removeSessionLocally(sessionId)
                    historyActionError = nil
                } else {
                    historyActionError = "Couldn't delete chat — please try again."
                }
            }
        }
    }

    /// Pin / unpin a session (persists `is_saved`). Replaces the local row with the server's
    /// authoritative updated session so the history list reflects the change immediately.
    func setPinned(_ sessionId: String, pinned: Bool) {
        Task {
            do {
                print("📡 [ChatVM] \(pinned ? "Pinning" : "Unpinning") session \(sessionId)...")
                let updated = try await APIClient.shared.request(
                    endpoint: .updateChatSession(sessionId: sessionId, title: nil, isSaved: pinned),
                    responseType: ChatSessionDTO.self
                )
                if let idx = historySessions.firstIndex(where: { $0.id == sessionId }) {
                    historySessions[idx] = updated
                    historyGroups = groupSessionsByDate(historySessions)
                }
                historyActionError = nil
                restartHistoryWalkIfRunning()
                print("✅ [ChatVM] \(pinned ? "Pinned" : "Unpinned") session \(sessionId)")
            } catch {
                print("❌ [ChatVM] Failed to set pin on \(sessionId): \(error)")
                reconcileHistoryActionError(error, sessionId: sessionId, message: "Couldn't update chat — please try again.")
            }
        }
    }

    /// Rename a session's title (persists `title`). No-op on empty input. Updates the local row
    /// from the server's authoritative response.
    func renameSession(_ sessionId: String, title: String) {
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        Task {
            do {
                print("📡 [ChatVM] Renaming session \(sessionId)...")
                let updated = try await APIClient.shared.request(
                    endpoint: .updateChatSession(sessionId: sessionId, title: trimmed, isSaved: nil),
                    responseType: ChatSessionDTO.self
                )
                if let idx = historySessions.firstIndex(where: { $0.id == sessionId }) {
                    historySessions[idx] = updated
                    historyGroups = groupSessionsByDate(historySessions)
                }
                historyActionError = nil
                restartHistoryWalkIfRunning()
                print("✅ [ChatVM] Renamed session \(sessionId)")
            } catch {
                print("❌ [ChatVM] Failed to rename \(sessionId): \(error)")
                reconcileHistoryActionError(error, sessionId: sessionId, message: "Couldn't rename chat — please try again.")
            }
        }
    }

    /// Reset to the initial empty state (new chat).
    func resetConversation() {
        // Cancel any in-flight turn so a stream from the session being cleared (e.g. deleteSession of
        // the current chat) can't resume and mutate the reset state.
        respondTask?.cancel()
        // Invalidate any in-flight seed so it cannot revive the chat we are clearing.
        // `respondTask.cancel()` alone is not enough: cancellation is cooperative, and the
        // seed can already be past its await when this runs.
        seedGeneration &+= 1
        dropRefusedSeed()
        dropHeldSend()
        currentSessionId = nil
        currentStockId = nil
        currentSessionType = "NORMAL"
        currentContext = nil
        currentContextType = nil
        currentReferenceId = nil
        contextGrounded = nil
        starterChips = []
        messages = []
        // A history load in flight was just superseded, so nothing else will clear this.
        isLoadingSession = false
        isAITyping = false
        isStreaming = false
        streamingMessageId = nil
        errorMessage = nil
        portfolioChatRefusedId = nil
        cancelReveal()
    }

    /// Clear EVERYTHING this view model holds for the ended session — the thread *and* the
    /// history list.
    ///
    /// `resetConversation()` alone is not enough: it leaves `historySessions` / `historyGroups`
    /// populated, so the next account to open the history panel sees the previous user's
    /// conversation titles until `loadHistory()` returns. That is the auth.md §7 leak class
    /// (`AppState.discardDataForEndedSession`) — a device-global store outliving its session —
    /// and a fetch landing later does not excuse showing it in the meantime.
    ///
    /// Called from `ContentView` on a real identity change while it stays mounted (`.restoring`,
    /// an account switch that never shows the sign-in wall). It matters more since the chat view
    /// model was hoisted there: it is a `@StateObject` on an opacity-mounted view, so such a
    /// switch does not tear it down. The wall removes ContentView first, so this never runs for a
    /// sign-out: the view model is dropped instead, and a turn still in flight finishes on it
    /// unseen (review 2026-12-25 #4, A5).
    func resetForIdentityChange() {
        resetConversation()
        // A send held for the consent sheet belongs to the account that typed it. Left in place,
        // the next account to open this chat would see the stale sheet, and "Allow" would
        // replay the previous account's text under the new one (`grantAIConsentAndResume`).
        needsAIConsent = false
        pendingConsentSend = nil
        // A walk still in flight would publish the ended account's chat titles into the lists
        // cleared below.
        historyLoadTask?.cancel()
        historyLoadTask = nil
        isLoadingHistory = false
        historySessions = []
        historyGroups = []
        historyLoadFailed = false
        historyActionError = nil
    }

    /// Drop a session from the local history list + regroup, resetting the conversation if it was active.
    private func removeSessionLocally(_ sessionId: String) {
        historySessions.removeAll { $0.id == sessionId }
        historyGroups = groupSessionsByDate(historySessions)
        if currentSessionId == sessionId {
            resetConversation()
        }
        restartHistoryWalkIfRunning()
    }

    /// A walk in flight read its pages BEFORE the row just changed, and would publish the old
    /// copy over it: a deleted chat back on the list, a new pin or name undone.
    private func restartHistoryWalkIfRunning() {
        if isLoadingHistory { loadHistory() }
    }

    /// On a pin/rename failure: if the session is gone server-side (404), drop the ghost row and stay
    /// silent (its state can't be updated); otherwise surface a transient, retryable banner.
    private func reconcileHistoryActionError(_ error: Error, sessionId: String, message: String) {
        if case APIError.notFound = error {
            removeSessionLocally(sessionId)
            historyActionError = nil
        } else {
            historyActionError = message
        }
    }

    // MARK: - Private Helpers

    /// Send a message to an existing session and handle the AI response.
    private func sendMessageToSession(sessionId: String, message: String) async {
        let startTime = CFAbsoluteTimeGetCurrent()
        // The question itself never goes to the console: a user's words are theirs (2026-12-21).
        print("📡 [ChatVM] Sending message to session \(sessionId) (\(message.count) chars)")

        do {
            let response = try await APIClient.shared.request(
                endpoint: .sendChatMessage(
                    sessionId: sessionId, message: message,
                    context: currentContext,
                    contextType: currentContextType?.rawValue,
                    referenceId: currentReferenceId
                ),
                responseType: ChatMessageDTO.self
            )

            let elapsed = String(format: "%.2f", CFAbsoluteTimeGetCurrent() - startTime)
            // If the user navigated to another conversation (or reset) while this was in flight,
            // drop the result so it doesn't append into / clear the typing state of the wrong session.
            guard sessionId == currentSessionId else {
                print("⚠️ [ChatVM] Discarding stale response for \(sessionId); active is \(currentSessionId ?? "nil")")
                // Dropped from the screen, but persisted and charged all the same.
                refreshCreditsIfMoved(response.credit)
                return
            }
            let richMessage = response.toRichChatMessage()
            messages.append(richMessage)
            adoptGroundingVerdict(response.contextGrounded)
            isAITyping = false

            let hasWidget = response.widget != nil
            print("✅ [ChatVM] AI response received in \(elapsed)s (widget: \(hasWidget), tokens: \(response.tokensUsed ?? 0))")
            // The non-streaming response carries the PERSISTED cost (no `balance`), so this
            // always refreshes rather than trusting a number that isn't there.
            refreshCreditsIfMoved(response.credit)

        } catch {
            let elapsed = String(format: "%.2f", CFAbsoluteTimeGetCurrent() - startTime)
            print("❌ [ChatVM] Send failed after \(elapsed)s: \(error)")
            // Only surface the error on the conversation that is still active.
            guard sessionId == currentSessionId else {
                refreshCreditsAfterAbandonedTurn()
                return
            }
            // A timeout or a dropped connection says nothing about the SERVER: the door
            // persists and charges the turn as soon as generation finishes, so the answer
            // may already be in history. Adopt it if it is — never re-POST from here — and
            // only report when the read PROVES the turn absent or cannot be made.
            if Self.isTransportFailure(error) {
                let known = knownAssistantServerIds()
                switch await fetchHistoryForReconcile(sessionId: sessionId) {
                case .fetched(let history):
                    guard sessionId == currentSessionId else { return }
                    if Self.historyContainsTurn(history.messages, userMessage: message,
                                                knownAssistantServerIds: known) {
                        print("✅ [ChatVM] Send timed out but the turn was persisted — adopting history")
                        messages = history.messages.map { $0.toRichChatMessage() }.keepingRowIds(of: messages)
                        adoptGroundingVerdict(ChatMessageDTO.latestGroundingVerdict(in: history.messages))
                        isAITyping = false
                        refreshCreditsIfMoved(nil)
                        return
                    }
                case .unavailable:
                    // `!Task.isCancelled` too: a same-session reload cancels this Task and
                    // the read comes back `.unavailable(CancellationError)` — painting
                    // "couldn't confirm" over a conversation that just reloaded fine.
                    guard sessionId == currentSessionId, !Task.isCancelled else { return }
                    isAITyping = false
                    reportTurnFailure(ChatStreamError.unconfirmed)
                    return
                }
                guard sessionId == currentSessionId else { return }
            }
            isAITyping = false
            // Route through AppError so backend business codes (CHAT_MESSAGE_TOO_LONG,
            // CHAT_DAILY_LIMIT_REACHED, rate limits, …) surface their SPECIFIC user_message
            // instead of a generic string. Without this the typed AppError branches added for
            // chat are dead — this catch is also the terminus of the stream→non-stream fallback,
            // so it's where those backend messages actually reach the user.
            //
            // `reportTurnFailure` also picks the place: `.insufficientCredits` goes to the GLOBAL
            // error host, which draws its button, i.e. the route to Buy Credits. Setting only
            // `errorMessage`, as this did, left a user who had run out of credits staring at a
            // red banner with an ✕ and no way to fix it.
            //
            // Refused before it ran, or refunded: the question goes back to the input. Any other
            // failure here proves nothing, since this door saves and charges on its own.
            let question: PendingChatSend? = Self.isTerminalPreflightRefusal(error)
                ? failedQuestion(message) : nil
            if case APIError.notFound = error {
                // Parity with the stream door: the ghost row goes FIRST (its reset clears
                // `errorMessage`), then the chat copy.
                removeSessionLocally(sessionId)
                reportTurnFailure(ChatStreamError.sessionGone)
            } else {
                reportTurnFailure(error)
            }
            if let question { returnToInput(question) }
            // A 402 means our local balance was already stale — that is exactly what the
            // server just corrected us on. Only the 402: the classifier now also covers
            // 401/404 refusals, on which a balance read would fail the same way.
            if case APIError.businessError(let code, _) = error, code == "INSUFFICIENT_CREDITS" {
                Task { [weak appState] in await appState?.refreshCredits() }
            }
        }
    }

    // MARK: - Streaming (SSE)

    /// Route a send to the streaming or non-streaming path. Streaming falls back
    /// to the non-streaming endpoint automatically on any error.
    ///
    /// `userMessageId` is the optimistic bubble THIS turn appended, so the `meta` frame can
    /// rewrite that bubble by identity rather than "the last user row" — which, after a
    /// history load or a reconcile replaced `messages`, was a different question.
    private func respond(sessionId: String, message: String, userMessageId: UUID? = nil) async {
        // HERE, the one place every real send passes exactly once. In `sendMessage` it missed every
        // question seeded by another screen and counted a send that the permission screen held twice.
        // Count only — the message body is user-typed text and must NEVER become
        // an analytics prop. `contextType` is a fixed enum, so it is safe.
        Analytics.shared.track(.chatSent, [
            "context": .string(currentContextType?.rawValue ?? "none"),
        ])
        if Self.streamingEnabled {
            await streamMessageToSession(sessionId: sessionId, message: message,
                                         userMessageId: userMessageId)
        } else {
            await sendMessageToSession(sessionId: sessionId, message: message)
        }
    }

    /// Stream the AI response token-by-token over SSE. On ANY failure (server
    /// `error` frame, transport error, incomplete stream, malformed `done`) the
    /// partial live message is removed and we fall back to the non-streaming
    /// endpoint, which regenerates + persists the turn (the stream persists nothing
    /// on failure, so there's no duplication).
    private func streamMessageToSession(sessionId: String, message: String,
                                        userMessageId: UUID? = nil) async {
        let liveTimestamp = Date()
        var liveId: UUID?
        /// The server's NORMALIZED copy of this turn's user message, from the `meta`
        /// frame. Used instead of the raw typed text when reconciling a failed stream —
        /// see the `case "meta"` handler below.
        var serverNormalizedMessage: String?
        /// This turn's cost, from the `credits` frame. Held until `done` so the chip and
        /// the answer appear together rather than the chip flashing in a beat early.
        var turnCost: ChatTurnCostDTO?
        /// The server answered this turn's POST: at least one frame arrived.
        var receivedFrame = false

        // Fresh reveal buffer for this turn.
        cancelReveal()

        // Create (or reuse) the assistant bubble. It's created on the FIRST thinking/sources/token
        // event so the thinking card can render at the top of the bubble immediately (empty text
        // until tokens flow). Same id throughout → the row never re-inserts.
        func ensureBubble() -> UUID {
            if let id = liveId { return id }
            let id = UUID()
            liveId = id
            messages.append(RichChatMessage(
                id: id, role: .assistant, content: [], timestamp: liveTimestamp,
                thinking: ChatThinking(stages: [], sourceCount: 0, elapsedMs: nil)
            ))
            return id
        }

        do {
            let events = APIClient.shared.stream(
                endpoint: .streamChatMessage(
                    sessionId: sessionId, message: message,
                    context: currentContext,
                    contextType: currentContextType?.rawValue,
                    referenceId: currentReferenceId
                )
            )

            for try await event in events {
                // Drop the stream if the user navigated to another conversation. Do NOT touch shared
                // reveal state here — it now belongs to the active session (navigation already reset
                // it); cancelReveal() would wipe the CURRENT session's live reveal.
                guard sessionId == currentSessionId else {
                    refreshCreditsAfterAbandonedTurn()
                    return
                }
                receivedFrame = true

                switch event.event {
                case "thinking":
                    // Synthesized progress stage → grow the active thinking card.
                    //
                    // NOTE: the backend does not currently emit `thinking` — kept because it is
                    // the generic shape, and because `routing` / `tool_step` below feed the same
                    // sink. The two events the backend ACTUALLY sends were unhandled, so this
                    // branch never ran and `ChatThinking.stages` was empty for every message.
                    guard let stage = Self.decodeThinkingStage(event.data), !stage.isEmpty else { continue }
                    appendThinkingStage(id: ensureBubble(), stage: stage)

                case "routing":
                    // Which specialist(s) the router picked — the first real progress the user
                    // can see, and the reason the thinking card exists.
                    struct Routing: Decodable { let labels: [String]?; let mode: String? }
                    guard
                        let data = event.data.data(using: .utf8),
                        let routing = try? JSONDecoder().decode(Routing.self, from: data),
                        let labels = routing.labels, !labels.isEmpty
                    else { continue }
                    appendThinkingStage(
                        id: ensureBubble(),
                        stage: labels.count == 1
                            ? "Consulting \(labels[0])"
                            : "Consulting \(labels.joined(separator: ", "))"
                    )

                case "tool_start":
                    // A tool is about to run. The server forwards this for the web search only
                    // (every chat tier, not report chat alone) — the one tool slow enough, and
                    // visible enough, to need its own status — and the card then reads
                    // "Searching the web…" until its step lands. Caydex's own tools announce
                    // themselves through `status` instead.
                    guard let start = Self.decodeToolFrame(event.data),
                          start.name == "web_search"
                    else { continue }
                    setWebSearchState(id: ensureBubble(), state: .searching)
                    // Whatever step the card named before the search is over: once the search
                    // settles, the header must not fall back to a stale "Checking …" line.
                    setLiveStatus(id: ensureBubble(), status: nil)

                case "tool_step":
                    // A real tool call completing — genuine progress, not a synthesized label.
                    guard let step = Self.decodeToolFrame(event.data) else { continue }
                    if step.name == "web_search" {
                        let settled: ChatThinking.WebSearchState = step.skipped ? .skipped : .done
                        setWebSearchState(id: ensureBubble(), state: settled)
                    } else {
                        // A Caydex data step landed: its "Checking …" line is no longer true.
                        // Only ITS line — a second tool still running keeps the one it set.
                        clearLiveDataStatus(id: ensureBubble(), tool: step.name)
                    }
                    // A skipped step never ran (the day's web-search limit, or unavailable on
                    // this turn), so it claims no progress on the card.
                    if step.skipped { continue }
                    appendThinkingStage(id: ensureBubble(), stage: Self.thinkingLabel(forTool: step.name))

                case "grounding":
                    // The server's verdict on whether this screen's grounding reached the
                    // turn, sent right after it resolved — so the chip stops claiming a
                    // report while the answer streams, not after it. `done` carries the
                    // final one (a fallback re-resolves). Not a bubble event: no ensureBubble.
                    adoptGroundingVerdict(Self.decodeGroundingVerdict(event.data))

                case "sources":
                    // Grounded-context source pills for the thinking card.
                    guard let srcs = Self.decodeSources(event.data), !srcs.isEmpty else { continue }
                    applyLiveSources(id: ensureBubble(), sources: srcs)

                case "reasoning":
                    // The model's REAL streamed reasoning (thought parts) → meter it into the thinking
                    // card. It now arrives as MULTIPLE incremental frames, so DON'T mark reasoning
                    // finished here — it's complete once the answer tokens begin (see "token").
                    guard let delta = Self.decodeDelta(event.data), !delta.isEmpty else { continue }
                    let id = ensureBubble()
                    reasonPending += delta
                    ensureReasonRevealRunning(id: id)

                case "token":
                    guard let delta = Self.decodeDelta(event.data), !delta.isEmpty else { continue }
                    let id = ensureBubble()
                    // The answer cannot resume until the search's round has ended, so a token
                    // while the card still says "Searching the web…" means that step's frame was
                    // lost. Drop the status rather than show it over a streaming answer; `done`
                    // carries the server's own verdict for the badge.
                    if webSearchState(id: id) == .searching {
                        setWebSearchState(id: id, state: nil)
                    }
                    // Answer text is on screen: the live step is "Writing the answer…". Set on
                    // every token, not the first only, so a tool round between two runs of text
                    // hands the line back when the text resumes (a no-op once it reads writing).
                    setLiveStatus(id: id, status: .writing)
                    if streamingMessageId == nil {
                        // First token: show the caret + start metering the reveal. Thoughts precede
                        // the answer, so reasoning is complete now — let its reveal drain + stop.
                        streamingMessageId = id
                        isStreaming = true
                        reasonFinished = true
                    }
                    revealPending += delta
                    ensureRevealRunning(id: id)

                case "reset":
                    // Server fell back to full generation — discard partial tokens + both reveal buffers.
                    revealTask?.cancel(); revealTask = nil
                    revealPending = ""; revealShown = ""; revealFinished = false
                    reasonTask?.cancel(); reasonTask = nil
                    reasonPending = ""; reasonShown = ""; reasonFinished = false
                    if let id = liveId {
                        setMessageText(id: id, text: "")
                        // The reasoning already on the card belongs to the discarded stream: for the
                        // whole fallback generation (seconds) it stayed on screen above an empty
                        // bubble. `done` replaces thinking wholesale, so this only closes the gap.
                        setMessageReasoning(id: id, text: "")
                        // Same for the web-search status: the fallback emits no tool frames, so a
                        // "Searching the web…" left here would sit over the whole regeneration.
                        setWebSearchState(id: id, state: nil)
                        // And the live step ("Writing the answer…" over an emptied bubble).
                        setLiveStatus(id: id, status: nil)
                    }

                case "done":
                    guard let dto = Self.decodeDoneMessage(event.data) else {
                        throw ChatStreamError.malformedDone
                    }
                    let base = dto.toRichChatMessage()
                    // Let the reveal drain any remaining buffered lines smoothly (bounded), THEN
                    // finalize with the authoritative content + thinking/sources/suggestions so no
                    // text is ever lost even if the reveal lagged the network.
                    revealFinished = true
                    reasonFinished = true
                    await revealTask?.value
                    await reasonTask?.value
                    revealTask = nil
                    reasonTask = nil
                    // User navigated away DURING the drain await → the active session owns the reveal
                    // state now; return without cancelReveal (which would wipe the active session's).
                    // The turn itself is done and settled, so its cost still re-reads the wallet.
                    guard sessionId == currentSessionId else {
                        refreshCreditsIfMoved(turnCost)
                        return
                    }
                    if let id = liveId, let idx = messages.firstIndex(where: { $0.id == id }) {
                        // Same id → the row updates in place (no ForEach tear-down/flicker).
                        // `base.thinking` is decoded, so its `liveStatus` is nil: the finished
                        // card names no live step.
                        messages[idx] = RichChatMessage(
                            id: id, role: base.role, content: base.content, timestamp: base.timestamp,
                            thinking: base.thinking, sources: base.sources, suggestions: base.suggestions,
                            // Prefer the live frame: the `done` message carries the PERSISTED
                            // copy, which deliberately omits `balance`.
                            credit: turnCost ?? base.credit,
                            // The explicit rebuild must carry the cut mark, or the live turn
                            // renders complete while a history reload shows it cut short.
                            truncated: base.truncated,
                            serverId: base.serverId
                        )
                    } else {
                        messages.append(base)
                    }
                    // The PERSISTED verdict: on a stream→non-stream fallback it can differ
                    // from the early `grounding` frame, and this is the one history replays.
                    adoptGroundingVerdict(dto.contextGrounded)
                    finishStreaming()
                    // After the answer is on screen, never before — a balance refresh must
                    // not delay what the user is reading.
                    refreshCreditsIfMoved(turnCost)
                    return

                case "error":
                    // The frame carries the backend's `{error_code, user_message}` (the
                    // stream door emits it after `refund_once`). Decoded into the SAME
                    // `APIError.businessError` shape a refused pre-flight produces, so the
                    // catch below can tell a terminal outage code (report it, keep the
                    // refund) from a recoverable one (INTERNAL_ERROR "couldn't be saved",
                    // which reconcile exists for). It used to throw a bare
                    // `ChatStreamError.serverError`, discarding the code and the copy.
                    // The live step stops being true here, whatever the catch does next.
                    if let id = liveId { setLiveStatus(id: id, status: nil) }
                    if let data = event.data.data(using: .utf8),
                       let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                       let code = obj["error_code"] as? String, !code.isEmpty {
                        let copy = (obj["user_message"] as? String)
                            ?? (obj["message"] as? String) ?? ""
                        throw APIError.businessError(code: code, message: copy)
                    }
                    throw ChatStreamError.serverError

                case "meta":
                    // Capture the server's own NORMALIZED copy of the message. The
                    // backend persists `normalize_text(raw)` — NFKC, invisible/bidi and
                    // control stripping — so reconciling a failed stream against the RAW
                    // typed string never matched for anything normalisation touched (a
                    // smart quote from the iOS keyboard, an emoji variation selector, a
                    // full-width character). The reconcile then concluded the turn had
                    // NOT persisted and re-sent it: a duplicated Q+A in history AND a
                    // second credit charged for one message.
                    if let data = event.data.data(using: .utf8),
                       let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                       let serverMessage = obj["user_message"] as? String,
                       !serverMessage.isEmpty {
                        serverNormalizedMessage = serverMessage
                        // Rewrite the optimistic user bubble to the server's copy, so local
                        // and server compare like-with-like. `reconcileAfterStreamFailure`
                        // counts LOCAL bubbles equal to the target: with the target
                        // normalised and the bubble raw ("hold…" vs "hold..."), that count
                        // was 0, and a zero expectation adopted the PREVIOUS turn's history
                        // as if this one had persisted — the question vanished, unanswered.
                        // It also matches what a history reload will show.
                        //
                        // By IDENTITY, never "the last user row": with `messages` replaced
                        // underneath this turn (a history load that raced the send), the
                        // last user row was the PREVIOUS question, and it took this turn's
                        // text. A bubble that is no longer on screen is simply not rewritten.
                        if serverMessage != message {
                            let idx: Int?
                            if let userMessageId {
                                idx = messages.firstIndex(where: { $0.id == userMessageId })
                            } else {
                                idx = messages.lastIndex(where: { $0.role == .user })
                            }
                            if let idx {
                                messages[idx].content = [.text(serverMessage)]
                            }
                        }
                    }
                    continue

                case "credits":
                    // What this turn cost + the balance it left behind. Arrives immediately
                    // before `done` on the delivered path only. Held here and attached to the
                    // message in the `done` arm, so the chip and the answer land together.
                    if let data = event.data.data(using: .utf8) {
                        turnCost = try? JSONDecoder().decode(ChatTurnCostDTO.self, from: data)
                    }
                    continue

                case "status":
                    // The live step the thinking card names: a Caydex data tool started
                    // ("Checking company financials…") or web results reached the answer
                    // ("Reading 3 sources…"). A closed vocabulary — any other phase, or a
                    // malformed frame, is ignored. `none` clears the line (the server sends it
                    // when it falls back to the non-stream path), and never creates a bubble.
                    guard let frame = Self.decodeLiveStatus(event.data) else { continue }
                    switch frame {
                    case .show(let status):
                        setLiveStatus(id: ensureBubble(), status: status)
                    case .clear:
                        if let id = liveId { setLiveStatus(id: id, status: nil) }
                    }
                    continue

                default:
                    continue  // "suggestions" and any unknown frames — final state lands on `done`
                }
            }
            // Stream ended without a terminal `done` frame.
            throw ChatStreamError.incomplete

        } catch {
            // If this stream belongs to a session the user already navigated away from — or the turn
            // Task was cancelled (navigation/reset cancels respondTask, which surfaces here as a
            // CancellationError) — do NOT touch any shared reveal/typing state: it belongs to the
            // now-active session. Just stop; the active session owns its own lifecycle — but the
            // abandoned turn may still settle server-side.
            guard sessionId == currentSessionId, !Task.isCancelled else {
                refreshCreditsAfterAbandonedTurn()
                return
            }
            cancelReveal()
            if let id = liveId { messages.removeAll { $0.id == id } }  // drop the partial bubble
            streamingMessageId = nil
            isStreaming = false

            // A cancellation this Task did not see: the client refused to send or re-send the turn
            // across an account change (`APIClient.ensureSameAccount`), or judged a refusal to be
            // about a session that is gone. Nothing went out for the new account, and nobody is
            // waiting: this view model belongs to the ended session (the sign-in wall removes
            // ContentView before its identity reset can cancel the turn). Reconciling read the
            // old session's history with the new account's token (a 404) and told the new account
            // its answer might not have been saved (review 2026-12-25 #4, A5).
            if AppError.from(error).isCancellation {
                isAITyping = false
                return
            }

            // A PRE-FLIGHT refusal is terminal: the server rejected the turn before starting
            // generation, so nothing was persisted and nothing is recoverable. Reconciling
            // would spend a history GET and then re-POST to the non-streaming endpoint, which
            // fails identically — and on any code where it did NOT, it would charge a second
            // time. This is the path a user out of credits actually takes, and until the SSE
            // reader learned to decode 402 it ended as a bare red banner with no way out.
            if Self.isTerminalPreflightRefusal(error) {
                isAITyping = false
                let question = failedQuestion(message)
                if case APIError.notFound = error {
                    // `AppError.from` renders a bare 404 as a generic "not found"; drop the
                    // ghost row FIRST (resets the conversation when it is the current one,
                    // which also clears the optimistic bubble — and `errorMessage`, so the
                    // banner has to be set AFTER it or it never renders; W2 E-4), then say
                    // what happened.
                    removeSessionLocally(sessionId)
                    reportTurnFailure(ChatStreamError.sessionGone)
                } else {
                    reportTurnFailure(error)
                }
                // After the reset above, which forgets a waiting question.
                returnToInput(question)
                // Same as the non-streaming door: a 402 means the local balance was already
                // stale — the server just corrected us. Only the 402 (a 401/404 read would
                // fail the same way).
                if case APIError.businessError(let code, _) = error, code == "INSUFFICIENT_CREDITS" {
                    Task { [weak appState] in await appState?.refreshCredits() }
                }
                return
            }

            print("⚠️ [ChatVM] Stream failed (\(error)), frames received: \(receivedFrame)")
            // Offline: nothing was sent, so say that, at once. Reconciling spent seconds on
            // history reads that failed the same way and then claimed an answer might exist.
            if !receivedFrame, let unsent = Self.errorIfNeverSent(error) {
                isAITyping = false
                reportTurnFailure(unsent)
                returnToInput(failedQuestion(message))
                return
            }
            // A 5xx instead of a stream: generation runs inside the stream body, so there is
            // nothing to wait for.
            if !receivedFrame, case APIError.serverError = error {
                await settleFailedOpen(
                    sessionId: sessionId, message: serverNormalizedMessage ?? message, error: error
                )
                return
            }

            // Show the thinking indicator again while we reconcile / regenerate.
            isAITyping = true
            // Prefer the server's normalized copy when the meta frame arrived; fall back
            // to the raw text when the stream failed before it.
            //
            // WHICH failures may regenerate: only an explicit SERVER VERDICT — the
            // `error` frame, decoded into `APIError.businessError`, which the server
            // emits after it has settled the turn (refunded, nothing persisted, or
            // "couldn't be saved"). A transport failure or a stream that simply ended
            // says nothing: the server generator is cancelled only when the TCP path
            // actually closes, and a phone whose radio dropped is silent to the origin
            // behind the edge — the turn is still being generated, persisted and
            // charged. One "not there yet" read used to be taken as "will never be
            // there", and the re-POST stored and billed the same question twice.
            let serverVerdict: Bool
            if case APIError.businessError = error { serverVerdict = true } else { serverVerdict = false }
            await reconcileAfterStreamFailure(
                sessionId: sessionId, message: serverNormalizedMessage ?? message,
                mayRegenerate: serverVerdict
            )
        }
    }

    /// The stream door answered a plain 5xx and no frame ever arrived. ONE look at history, not
    /// the reconcile's 47 s poll, because an edge 5xx does not strictly prove the origin did
    /// nothing; then the real error. Never regenerates.
    private func settleFailedOpen(sessionId: String, message: String, error: Error) async {
        let known = knownAssistantServerIds()
        let read = await fetchHistoryForReconcile(sessionId: sessionId)
        guard sessionId == currentSessionId, !Task.isCancelled else {
            refreshCreditsAfterAbandonedTurn()
            return
        }
        isAITyping = false
        let target = message.trimmingCharacters(in: .whitespacesAndNewlines)
        if case .fetched(let history) = read,
           Self.historyContainsTurn(history.messages, userMessage: target, knownAssistantServerIds: known) {
            messages = history.messages.map { $0.toRichChatMessage() }.keepingRowIds(of: messages)
            adoptGroundingVerdict(ChatMessageDTO.latestGroundingVerdict(in: history.messages))
            refreshCreditsIfMoved(nil)
            return
        }
        // The history was read and the turn is not in it. A history nobody could read proves nothing.
        if case .fetched = read { returnToInput(failedQuestion(message)) }
        reportTurnFailure(error)
        refreshCreditsAfterAbandonedTurn()
    }

    /// After a stream failure, reconcile with server truth BEFORE re-sending. The
    /// backend persists the turn immediately before the terminal `done` frame, so a
    /// transport drop in that window has already saved it — re-POSTing would store
    /// the turn twice (visible as a duplicated Q+A on the next history reload). So:
    /// reload history; if the turn is already there, adopt it; only regenerate when
    /// it is genuinely absent (the common early-failure case).
    private func reconcileAfterStreamFailure(
        sessionId: String, message: String, mayRegenerate: Bool = true
    ) async {
        // The oracle is IDENTITY, not a count: the assistant rows we already hold carry
        // their server ids, so "the server's last row is an assistant we have not seen,
        // answering a user row with this text" proves the turn persisted — exactly,
        // however many rows the server's history page holds. A count of matching user
        // texts broke in two ways: the server page is the newest 400 rows while the
        // local list is the whole conversation (a long session made a saved, charged
        // turn "absent" → re-POST), and a stale bubble from an earlier failed send
        // inflated the expectation the same way.
        let known = knownAssistantServerIds()
        let target = message.trimmingCharacters(in: .whitespacesAndNewlines)
        // The GET is the ONLY oracle that the turn was not persisted — and the stream
        // persists and charges BEFORE its `credits`/`done` frames (a follow-up-suggestions
        // call sits in between). Regenerating on a FAILED read used to double-charge: a
        // phone locked during that window drops the stream, the history read then hits a
        // transport blip (or the 520 the codebase documents at five other sites), and
        // the re-POST stored and billed the same Q+A a second time with no refund path.
        // So: a bounded retry of the read, then a retryable error — never a re-POST on
        // an unproven absence.
        // A transport failure gets a WAIT, not a verdict: the server may still be
        // generating. Poll history with backoff for about the server's own turn budget,
        // adopt the moment the turn lands, and otherwise say we could not confirm.
        let delays: [UInt64] = mayRegenerate ? [0] : [0, 2, 5, 10, 15, 15]
        for (i, delaySeconds) in delays.enumerated() {
            if delaySeconds > 0 { try? await Task.sleep(nanoseconds: delaySeconds * 1_000_000_000) }
            // Superseded (here and twice below): whatever replaced this turn has already set
            // `isAITyping` for itself. Clearing it from here unlocked the send button, and hid
            // the typing dots, under the NEW question.
            guard sessionId == currentSessionId, !Task.isCancelled else {
                refreshCreditsAfterAbandonedTurn(); return
            }
            switch await fetchHistoryForReconcile(sessionId: sessionId) {
            case .fetched(let history):
                guard sessionId == currentSessionId else {
                    refreshCreditsAfterAbandonedTurn(); return
                }
                if Self.historyContainsTurn(history.messages, userMessage: target,
                                            knownAssistantServerIds: known) {
                    // The stream DID persist this turn — adopt server state, don't re-send.
                    messages = history.messages.map { $0.toRichChatMessage() }.keepingRowIds(of: messages)
                    adoptGroundingVerdict(ChatMessageDTO.latestGroundingVerdict(in: history.messages))
                    isAITyping = false
                    // The `credits` frame never arrived (it precedes `done`), so the
                    // balance was last read BEFORE this charged turn; the non-stream
                    // door's adopt path already re-reads it — this one did not, and the
                    // wallet sat one credit stale until the next turn.
                    refreshCreditsIfMoved(nil)
                    return
                }
                if i == delays.count - 1 { break }
            case .unavailable(let error):
                // See the non-stream arm: a cancelled read is not an unconfirmed turn.
                guard sessionId == currentSessionId, !Task.isCancelled else {
                    refreshCreditsAfterAbandonedTurn(); return
                }
                print("⚠️ [ChatVM] Reconcile could not read history — NOT regenerating: \(error)")
                isAITyping = false
                reportTurnFailure(ChatStreamError.unconfirmed)
                return
            }
        }
        guard mayRegenerate else {
            print("⚠️ [ChatVM] Turn not confirmed after polling — NOT regenerating")
            isAITyping = false
            reportTurnFailure(ChatStreamError.unconfirmed)
            return
        }
        // The server itself said the turn was not saved and refunded it — safe to
        // regenerate via the non-streaming endpoint.
        await sendMessageToSession(sessionId: sessionId, message: message)
    }

    /// Server ids of every assistant row currently on screen — what the reconcile's
    /// identity oracle compares against. The live streaming bubble has none.
    private func knownAssistantServerIds() -> Set<String> {
        Set(messages.compactMap { $0.role == .assistant ? $0.serverId : nil })
    }

    private enum HistoryRead {
        case fetched(ChatHistoryDTO)
        case unavailable(Error)
    }

    /// Read the session history for a reconcile, retrying a bounded number of times with
    /// backoff. A 404 is NOT retried (the session is gone; nothing to adopt) — everything
    /// else (transport, 409 SYSTEM_BUSY, 5xx) is a blip worth a second look before we
    /// tell the user we could not confirm their answer was saved.
    private func fetchHistoryForReconcile(sessionId: String) async -> HistoryRead {
        let delays: [UInt64] = [0, 1_000_000_000, 2_500_000_000]
        var last: Error = ChatStreamError.unconfirmed
        for (attempt, delay) in delays.enumerated() {
            if delay > 0 { try? await Task.sleep(nanoseconds: delay) }
            if Task.isCancelled || sessionId != currentSessionId { return .unavailable(last) }
            do {
                let history = try await APIClient.shared.request(
                    endpoint: .getChatHistory(sessionId: sessionId),
                    responseType: ChatHistoryDTO.self
                )
                return .fetched(history)
            } catch {
                last = error
                if case APIError.notFound = error { return .unavailable(error) }
                print("⚠️ [ChatVM] Reconcile history read \(attempt + 1)/\(delays.count) failed: \(error)")
            }
        }
        return .unavailable(last)
    }

    /// True when the streamed turn was already persisted server-side, so the caller should ADOPT
    /// server state instead of regenerating (which would duplicate the turn). The backend
    /// persists user+assistant atomically and the history page always holds the tail, so
    /// the proof is exact: the last row is an assistant row we have NOT seen before, and
    /// the row before it is the user's message with this text. A repeated message
    /// ("why?" / "continue") is safe by construction — the new answer's id is new.
    static func historyContainsTurn(
        _ messages: [ChatMessageDTO], userMessage: String, knownAssistantServerIds: Set<String>
    ) -> Bool {
        guard messages.count >= 2, let last = messages.last, last.role == "assistant" else { return false }
        guard !last.id.isEmpty, !knownAssistantServerIds.contains(last.id) else { return false }
        let question = messages[messages.count - 2]
        guard question.role == "user" else { return false }
        return Self.reconcileKey(question.content) == Self.reconcileKey(userMessage)
    }

    /// Both sides of the reconcile comparison, folded the way the backend persists text:
    /// `normalize_text` is NFKC + zero-width/bidi/control stripping + whitespace collapse.
    /// The non-streaming door has no `meta` frame to hand us the server's copy, so a raw
    /// "hold…" (iOS auto-ellipsis) never matched the persisted "hold..." and a saved,
    /// charged turn was reported as failed.
    static func reconcileKey(_ text: String) -> String {
        let folded = text.precomposedStringWithCompatibilityMapping
        let scalars = folded.unicodeScalars.filter { scalar in
            switch scalar.value {
            // Mirrors `chat_security._INVISIBLE_CODEPOINTS` (pinned by
            // test_ios_paid_path_guards): zero-width, bidi embeddings, bidi ISOLATES
            // (0x2066–0x2069 — missing here until 2026-09-18, so a message carrying one
            // never matched its persisted copy), word-joiner, BOM.
            case 0x200B...0x200F, 0x202A...0x202E, 0x2060...0x2064, 0x2066...0x2069, 0xFEFF:
                return false
            default: return !(scalar.properties.generalCategory == .control)
            }
        }
        let cleaned = String(String.UnicodeScalarView(scalars))
        return cleaned.split(whereSeparator: { $0.isWhitespace || $0.isNewline }).joined(separator: " ")
    }

    // MARK: - Streaming helpers (thinking card + line-by-line reveal)

    /// Append a synthesized thinking stage to the (active) assistant bubble.
    /// Human-readable label for a backend tool name. Falls back to a de-snake-cased form so a
    /// newly added tool still reads sensibly instead of showing a raw identifier.
    static func thinkingLabel(forTool name: String) -> String {
        // Exactly the tools `chat_tools.TOOL_DESCRIPTIONS` declares (a Python source-scan test
        // derives the list from it) — the backend has never emitted any other name. Six phantom
        // cases (get_stock_quote, get_quote, get_company_profile, get_financials,
        // get_income_statement, get_ticker_report, search_news) used to sit here; they matched
        // nothing and read as capabilities the product does not have. A genuinely new tool falls
        // to `default:` and still renders.
        switch name {
        case "get_stock_chart_data":              return "Checking the latest price"
        case "get_sentiment_analysis":            return "Reading the market mood"
        case "get_analyst_analysis":              return "Checking analyst coverage"
        case "get_market_overview":               return "Sizing up the market"
        case "get_ticker_news":                   return "Scanning recent news"
        case "get_market_snapshot":               return "Checking today's market"
        // Not the web-search wording: this tool answers only from deterministic attribution
        // and the ticker's cached news (its web-search tier for large unexplained moves was
        // retired on 2026-10-02), so "Digging deeper" is true on every path. The web-search
        // label belongs to the one tool that does search the web, below.
        case "explain_price_move":                return "Digging deeper"
        // Who owns the stock (2026-10-05): each insider's shares after their latest Form 4 and
        // the 13F institutional holders, read from the Holders data — never the web.
        case "check_ownership_filings":           return "Checking ownership filings"
        // A company's reported figures (2026-10-09): statements, margins, balance sheet,
        // earnings dates and results, analyst estimates, valuation, segments, dividends and
        // splits, read from Caydex's own cached data — never the web.
        case "check_company_financials":          return "Checking company financials"
        // Profile facts for a stock, fund or coin (2026-10-09): the company, its executives and
        // peers, a fund's facts, a coin's supply — Caydex's own data, never the web.
        case "check_asset_profile":               return "Looking up key facts"
        // The live web search (owner decisions 2026-10-02 and 2026-10-08): in any chat, when the
        // user asks and, behind the consent-v3 gate, automatically when Caydex's own data cannot
        // answer. A skipped step never reaches this label, so the words are true wherever they
        // render.
        case "web_search":                        return "Searching the web"
        default:
            let words = name.replacingOccurrences(of: "_", with: " ")
            return words.prefix(1).uppercased() + words.dropFirst()
        }
    }

    private func appendThinkingStage(id: UUID, stage: String) {
        guard let idx = messages.firstIndex(where: { $0.id == id }) else { return }
        let t = messages[idx].thinking
        var stages = t?.stages ?? []
        if stages.last != stage { stages.append(stage) }
        // Patch ONLY the stage list. This used to rebuild `ChatThinking` without `reasoning`,
        // so every `tool_step` / `routing` frame that landed mid-stream blanked the
        // reasoning paragraph the thinking card was showing and dropped it back to the
        // stage list until the next reasoning delta arrived.
        messages[idx].thinking = ChatThinking(
            stages: stages, sourceCount: messages[idx].sources?.count ?? t?.sourceCount,
            elapsedMs: t?.elapsedMs, reasoning: t?.reasoning, webSearchState: t?.webSearchState,
            liveStatus: t?.liveStatus
        )
    }

    /// Attach the source pills to the (active) assistant bubble. The server re-sends the FULL
    /// list when a web search adds pills, so this replaces rather than appends.
    private func applyLiveSources(id: UUID, sources: [ChatSource]) {
        guard let idx = messages.firstIndex(where: { $0.id == id }) else { return }
        messages[idx].sources = sources
        let t = messages[idx].thinking
        // Same rule as `appendThinkingStage`: one channel's frame must not clobber another's.
        messages[idx].thinking = ChatThinking(
            stages: t?.stages ?? [], sourceCount: sources.count,
            elapsedMs: t?.elapsedMs, reasoning: t?.reasoning, webSearchState: t?.webSearchState,
            liveStatus: t?.liveStatus
        )
    }

    /// The live bubble's web-search state, or nil.
    private func webSearchState(id: UUID) -> ChatThinking.WebSearchState? {
        messages.first(where: { $0.id == id })?.thinking?.webSearchState
    }

    /// Patch ONLY the web-search state of the (active) assistant bubble — the same
    /// one-channel-never-clobbers-another rule as `appendThinkingStage`.
    private func setWebSearchState(id: UUID, state: ChatThinking.WebSearchState?) {
        guard let idx = messages.firstIndex(where: { $0.id == id }) else { return }
        let t = messages[idx].thinking
        guard t?.webSearchState != state else { return }
        messages[idx].thinking = ChatThinking(
            stages: t?.stages ?? [], sourceCount: t?.sourceCount,
            elapsedMs: t?.elapsedMs, reasoning: t?.reasoning, webSearchState: state,
            liveStatus: t?.liveStatus
        )
    }

    /// Patch ONLY the live step of the (active) assistant bubble — same rule as above. A no-op
    /// when it already reads `status`, so the per-token `.writing` costs no re-render.
    private func setLiveStatus(id: UUID, status: ChatThinking.LiveStatus?) {
        guard let idx = messages.firstIndex(where: { $0.id == id }) else { return }
        let t = messages[idx].thinking
        guard t?.liveStatus != status else { return }
        messages[idx].thinking = ChatThinking(
            stages: t?.stages ?? [], sourceCount: t?.sourceCount,
            elapsedMs: t?.elapsedMs, reasoning: t?.reasoning, webSearchState: t?.webSearchState,
            liveStatus: status
        )
    }

    /// A Caydex data tool's step landed: clear the live line only if it is still THAT tool's
    /// ("Checking company financials"). Another tool's line, the reading-sources line and the
    /// writing line all stay.
    private func clearLiveDataStatus(id: UUID, tool: String) {
        guard let label = Self.liveDataLabel(forTool: tool),
              let current = messages.first(where: { $0.id == id })?.thinking?.liveStatus,
              current == .caydexData(label: label)
        else { return }
        setLiveStatus(id: id, status: nil)
    }

    /// The live "Checking company financials…" words for a Caydex data tool (the `status`
    /// frame's `caydex_data` phase): `thinkingLabel(forTool:)` for a tool this build labels, and
    /// "Reading Caydex data" for one it does not — never a de-snake-cased identifier. nil for a
    /// blank name and for `web_search`, whose own frames drive "Searching the web…" (the
    /// Caydex-data line must never claim the web).
    static func liveDataLabel(forTool name: String) -> String? {
        guard !name.isEmpty, name != "web_search" else { return nil }
        let label = thinkingLabel(forTool: name)
        // `thinkingLabel`'s `default:` arm, replayed: a label equal to it means no written case.
        let words = name.replacingOccurrences(of: "_", with: " ")
        let unlabelled = words.prefix(1).uppercased() + words.dropFirst()
        return label == unlabelled ? "Reading Caydex data" : label
    }

    /// Set the visible text of the streaming bubble in place (preserves thinking/sources).
    private func setMessageText(id: UUID, text: String) {
        guard let idx = messages.firstIndex(where: { $0.id == id }) else { return }
        messages[idx].content = [.text(text)]
    }

    /// Set the streaming REASONING text on the thinking card in place (preserves stages/sources).
    private func setMessageReasoning(id: UUID, text: String) {
        guard let idx = messages.firstIndex(where: { $0.id == id }) else { return }
        let t = messages[idx].thinking
        messages[idx].thinking = ChatThinking(
            stages: t?.stages ?? [], sourceCount: t?.sourceCount, elapsedMs: t?.elapsedMs, reasoning: text,
            webSearchState: t?.webSearchState, liveStatus: t?.liveStatus
        )
    }

    /// Start the line-by-line reveal loop if it isn't already running. Runs on the main actor
    /// (this VM is @MainActor) interleaving with token arrival via its per-line sleep.
    private func ensureRevealRunning(id: UUID) {
        guard revealTask == nil else { return }
        revealTask = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                if self.revealTick(id: id) { return }   // drained + network finished → stop
                try? await Task.sleep(nanoseconds: Self.revealStepNanos)
            }
        }
    }

    /// Reveal the next chunk of the ANSWER. Returns true when the buffer is fully drained AND the
    /// network stream has finished (so the loop can stop).
    private func revealTick(id: UUID) -> Bool {
        if revealPending.isEmpty { return revealFinished }
        let chunk = Self.nextRevealChunk(&revealPending, finished: revealFinished)
        guard !chunk.isEmpty else { return false }   // waiting for the current line/sentence to complete
        revealShown += chunk
        setMessageText(id: id, text: revealShown)
        return false
    }

    /// Reveal loop for the REASONING channel → writes into the thinking card.
    private func ensureReasonRevealRunning(id: UUID) {
        guard reasonTask == nil else { return }
        reasonTask = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                if self.reasonTick(id: id) {
                    // Self-terminated (drained + finished). Clear the handle so a LATER reasoning
                    // frame can restart the reveal — in a multi-round agentic turn, more thoughts
                    // can arrive AFTER the first answer token set reasonFinished; without this the
                    // late delta would sit unrendered in reasonPending until the `done` frame.
                    self.reasonTask = nil
                    return
                }
                try? await Task.sleep(nanoseconds: Self.revealStepNanos)
            }
        }
    }

    private func reasonTick(id: UUID) -> Bool {
        if reasonPending.isEmpty { return reasonFinished }
        let chunk = Self.nextRevealChunk(&reasonPending, finished: reasonFinished)
        guard !chunk.isEmpty else { return false }
        reasonShown += chunk
        setMessageReasoning(id: id, text: reasonShown)
        return false
    }

    /// Pull the next reveal chunk off the front of `pending`:
    ///  • up to & including the earliest boundary — a newline OR a sentence end (". "/"! "/"? "/": ")
    ///    so even a short, single-line answer reveals progressively, else
    ///  • the whole remainder once the stream has finished, else
    ///  • a chunk when a fragment grows long (so it doesn't stall): up to the next space, or a
    ///    plain cut for a language written without spaces, else
    ///  • "" to wait for the current sentence/line to complete.
    private static func nextRevealChunk(_ pending: inout String, finished: Bool) -> String {
        if let end = firstBoundaryIndex(in: pending) {
            let chunk = String(pending[..<end])
            pending.removeSubrange(pending.startIndex..<end)
            return chunk
        }
        if finished {
            let chunk = pending; pending = ""; return chunk
        }
        if pending.count > 140 {
            let soft = pending.index(pending.startIndex, offsetBy: min(80, pending.count))
            let upto = pending[soft...].firstIndex(of: " ").map { pending.index(after: $0) } ?? soft
            let chunk = String(pending[..<upto])
            pending.removeSubrange(pending.startIndex..<upto)
            return chunk
        }
        return ""
    }

    /// Index just past the earliest reveal boundary: the first newline, or the first
    /// sentence terminator (`.` `!` `?` `:`) immediately followed by a space, or a Japanese or
    /// Chinese one (`。` `！` `？`), which no space follows. nil = none yet.
    private static func firstBoundaryIndex(in s: String) -> String.Index? {
        var best: String.Index? = s.firstIndex(of: "\n").map { s.index(after: $0) }
        var i = s.startIndex
        while i < s.endIndex {
            let c = s[i]
            if c == "。" || c == "！" || c == "？" {
                let boundary = s.index(after: i)
                if best == nil || boundary < best! { best = boundary }
                break
            }
            if c == "." || c == "!" || c == "?" || c == ":" {
                let next = s.index(after: i)
                if next < s.endIndex, s[next] == " " {
                    let boundary = s.index(after: next)   // include the punctuation + the space
                    if best == nil || boundary < best! { best = boundary }
                    break   // earliest sentence boundary found
                }
            }
            i = s.index(after: i)
        }
        return best
    }

    /// Cancel BOTH reveal loops (answer + reasoning) and clear their buffers.
    private func cancelReveal() {
        revealTask?.cancel(); revealTask = nil
        revealPending = ""; revealShown = ""; revealFinished = false
        reasonTask?.cancel(); reasonTask = nil
        reasonPending = ""; reasonShown = ""; reasonFinished = false
    }

    private func replaceMessage(id: UUID, with message: RichChatMessage) {
        if let idx = messages.firstIndex(where: { $0.id == id }) {
            messages[idx] = message
        } else {
            messages.append(message)
        }
    }

    private func finishStreaming() {
        streamingMessageId = nil
        isStreaming = false
        isAITyping = false
        cancelReveal()
    }

    // MARK: - SSE payload decoding

    private static func decodeDelta(_ json: String) -> String? {
        struct Token: Decodable { let delta: String }
        guard let data = json.data(using: .utf8) else { return nil }
        return (try? JSONDecoder().decode(Token.self, from: data))?.delta
    }

    private static func decodeDoneMessage(_ json: String) -> ChatMessageDTO? {
        struct Done: Decodable { let message: ChatMessageDTO }
        guard let data = json.data(using: .utf8) else { return nil }
        // ChatMessageDTO uses explicit snake_case CodingKeys — no keyDecodingStrategy.
        do {
            return try JSONDecoder().decode(Done.self, from: data).message
        } catch {
            // Logged, not swallowed: a `done` that stops decoding is backend↔iOS contract drift
            // (or broken framing — every frame glued into one, 2026-12-10), and the caller only
            // says "malformedDone". The error names the key / position, never the answer text.
            print("⚠️ [ChatVM] `done` frame did not decode (\(data.count) bytes): \(error)")
            return nil
        }
    }

    private static func decodeThinkingStage(_ json: String) -> String? {
        struct Stage: Decodable { let stage: String }
        guard let data = json.data(using: .utf8) else { return nil }
        return (try? JSONDecoder().decode(Stage.self, from: data))?.stage
    }

    /// The `sources` frame's pills through the SAME sanitizer as history and `done`
    /// (`ChatSource.sanitized`), so a live pill can never be one a reload would drop.
    private static func decodeSources(_ json: String) -> [ChatSource]? {
        struct Payload: Decodable { let sources: [ChatSource] }
        guard let data = json.data(using: .utf8) else { return nil }
        return ChatSource.sanitized((try? JSONDecoder().decode(Payload.self, from: data))?.sources)
    }

    /// `tool_start` / `tool_step` → the tool's name and whether the step was skipped (did not
    /// run). Total: a missing or blank name is nil (the frame is ignored), and a missing,
    /// null or wrong-typed `skipped` is false — a malformed flag must not drop the whole step.
    private static func decodeToolFrame(_ json: String) -> (name: String, skipped: Bool)? {
        struct Payload: Decodable {
            let name: String?
            let skipped: Bool?
            enum CodingKeys: String, CodingKey { case name, skipped }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                name = try? c.decode(String.self, forKey: .name)
                skipped = try? c.decode(Bool.self, forKey: .skipped)
            }
        }
        guard let data = json.data(using: .utf8),
              let frame = try? JSONDecoder().decode(Payload.self, from: data),
              let name = frame.name, !name.isEmpty
        else { return nil }
        return (name: name, skipped: frame.skipped == true)
    }

    /// What one `status` frame asks of the card: name a live step, or clear the line.
    private enum LiveStatusFrame: Equatable {
        case show(ChatThinking.LiveStatus)
        case clear
    }

    /// The `status` frame's closed vocabulary, decoded TOTALLY:
    /// `{"phase":"caydex_data","tool":<name>}`, `{"phase":"web_reading","count":1...20}`,
    /// `{"phase":"none"}`. Any other phase, a missing or wrong-typed field, an out-of-range
    /// count or `web_search` as a Caydex tool is nil — the frame is ignored, never guessed at,
    /// and never a decode failure that aborts the stream.
    private static func decodeLiveStatus(_ json: String) -> LiveStatusFrame? {
        struct Payload: Decodable {
            let phase: String?
            let tool: String?
            let count: Int?
            enum CodingKeys: String, CodingKey { case phase, tool, count }
            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                phase = try? c.decode(String.self, forKey: .phase)
                tool = try? c.decode(String.self, forKey: .tool)
                count = try? c.decode(Int.self, forKey: .count)
            }
        }
        guard let data = json.data(using: .utf8),
              let frame = try? JSONDecoder().decode(Payload.self, from: data)
        else { return nil }
        switch frame.phase {
        case "caydex_data":
            guard let tool = frame.tool, let label = liveDataLabel(forTool: tool) else { return nil }
            return .show(.caydexData(label: label))
        case "web_reading":
            guard let count = frame.count, (1...20).contains(count) else { return nil }
            return .show(.readingSources(count: count))
        case "none":
            return .clear
        default:
            return nil
        }
    }

    /// `{"context_grounded": Bool}` from the `grounding` frame. A malformed frame is nil —
    /// "no verdict" — never a decode failure that aborts the stream.
    private static func decodeGroundingVerdict(_ json: String) -> Bool? {
        struct Payload: Decodable {
            let contextGrounded: Bool?
            enum CodingKeys: String, CodingKey { case contextGrounded = "context_grounded" }
        }
        guard let data = json.data(using: .utf8) else { return nil }
        return (try? JSONDecoder().decode(Payload.self, from: data))?.contextGrounded
    }

    /// Record the server's grounding verdict for the chip. nil (an old server, a context type
    /// with no verdict, a malformed frame) never clears one already known for this chat.
    private func adoptGroundingVerdict(_ verdict: Bool?) {
        guard let verdict else { return }
        if !verdict {
            print("⚠️ [ChatVM] Server reports \(currentContextType?.rawValue ?? "nil") grounding did not reach the turn (ref: \(currentReferenceId ?? "nil")) — softening the chip")
        }
        contextGrounded = verdict
    }

    /// Group sessions into TODAY / YESTERDAY / OLDER for the history panel.
    private func groupSessionsByDate(_ sessions: [ChatSessionDTO]) -> [ChatHistoryGroup] {
        let calendar = Calendar.current
        var pinnedItems: [ChatHistoryItem] = []
        var todayItems: [ChatHistoryItem] = []
        var yesterdayItems: [ChatHistoryItem] = []
        var olderItems: [ChatHistoryItem] = []

        for session in sessions {
            let item = session.toChatHistoryItem()
            if item.isSaved {
                // Pinned chats float out of their date bucket into a top "PINNED" section.
                pinnedItems.append(item)
            } else if calendar.isDateInToday(item.timestamp) {
                todayItems.append(item)
            } else if calendar.isDateInYesterday(item.timestamp) {
                yesterdayItems.append(item)
            } else {
                olderItems.append(item)
            }
        }

        var groups: [ChatHistoryGroup] = []
        if !pinnedItems.isEmpty {
            groups.append(ChatHistoryGroup(section: .pinned, items: pinnedItems))
        }
        if !todayItems.isEmpty {
            groups.append(ChatHistoryGroup(section: .today, items: todayItems))
        }
        if !yesterdayItems.isEmpty {
            groups.append(ChatHistoryGroup(section: .yesterday, items: yesterdayItems))
        }
        if !olderItems.isEmpty {
            groups.append(ChatHistoryGroup(section: .older, items: olderItems))
        }
        return groups
    }
}

// MARK: - Adopting saved history

extension Array where Element == RichChatMessage {
    /// The server's copy of a thread already on screen, with the ids its rows have there. A fresh
    /// id on the user's question reads as a NEW question to `ChatMessagesList`, which then pulled
    /// someone reading an earlier answer down to the bottom.
    ///
    /// Newest first, and only ever upwards, so a repeated question keeps its own row and no id is
    /// used twice. A row with no match keeps its fresh id.
    func keepingRowIds(of shown: [RichChatMessage]) -> [RichChatMessage] {
        var rows = self
        var end = shown.count
        for index in rows.indices.reversed() {
            let saved = rows[index]
            guard let match = shown[..<end].lastIndex(where: { $0.isSameRow(as: saved) }) else { continue }
            rows[index].id = shown[match].id
            end = match
        }
        return rows
    }
}

private extension RichChatMessage {
    /// The server's id decides when both sides have one. A question just sent has none, so its
    /// text does, folded as the reconcile folds it (the server stores a normalized copy).
    func isSameRow(as saved: RichChatMessage) -> Bool {
        if let mine = serverId, let theirs = saved.serverId { return mine == theirs }
        guard role == .user, saved.role == .user else { return false }
        return ChatViewModel.reconcileKey(plainText) == ChatViewModel.reconcileKey(saved.plainText)
    }
}
