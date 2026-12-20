//
//  ChatMessagesList.swift
//  ios
//
//  Organism: Scrollable list of chat messages
//

import SwiftUI

struct ChatMessagesList: View {
    let messages: [RichChatMessage]
    /// The id of the message currently streaming (shows a blinking caret). nil = none.
    var streamingMessageId: UUID? = nil
    /// Tapping a follow-up suggestion under the LATEST answer sends it as a new message.
    var onFollowUpTap: ((String) -> Void)? = nil
    /// Tapping a web source pill on ANY answer opens its article — the screen presents it, never
    /// a row (a row can be torn down by the lazy stack while it is presenting).
    var onOpenSource: ((URL) -> Void)? = nil

    /// Keep the newest text in view as it arrives. Only a scroll by the user turns it off (the
    /// answer growing must not), and sending, returning to the bottom or the button turns it on.
    @State private var followsTail = true
    @State private var isNearBottom = true

    private var lastUserMessageId: UUID? {
        messages.last(where: { $0.role == .user })?.id
    }

    /// Changes on a new message AND as the streaming message grows, so the view
    /// stays pinned to the newest content while tokens arrive (the in-place update
    /// of the streaming bubble doesn't change `messages.count`).
    private var scrollKey: Int {
        let last = messages.last
        let lastTextCount = last?.content.reduce(0) { acc, item in
            if case .text(let t) = item { return acc + t.count }
            return acc
        } ?? 0
        // Also track the reasoning card's growth: during the pre-token phase the answer text is empty
        // and only `thinking.reasoning` grows, so keying on text length alone left the view un-pinned
        // (no auto-scroll) until the first answer token arrived.
        let lastReasonCount = last?.thinking?.reasoning?.count ?? 0
        // And the pills: a web search re-sends the source list mid-stream, and the first pill
        // row adds height to the expanded card.
        let lastSourceCount = last?.sources?.count ?? 0
        return messages.count &* 1_000_003 &+ lastTextCount &+ lastReasonCount &+ lastSourceCount
    }

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView(showsIndicators: false) {
                LazyVStack(spacing: AppSpacing.xl) {
                    ForEach(messages) { message in
                        ChatMessageRow(
                            message: message,
                            isStreaming: message.id == streamingMessageId,
                            isLast: message.id == messages.last?.id,
                            onFollowUpTap: onFollowUpTap,
                            onOpenSource: onOpenSource
                        )
                        .id(message.id)
                    }
                }
                .padding(.horizontal, AppSpacing.lg)
                .padding(.vertical, AppSpacing.md)
            }
            // A resumed or reopened conversation arrives whole, so `scrollKey` never changes and
            // the list rested on its OLDEST message. The `initialOffset` role only: the bare form
            // also pins a short chat to the bottom and moves the text when a card expands.
            .defaultScrollAnchor(.bottom, for: .initialOffset)
            .onChange(of: scrollKey) { _, _ in
                // Follow new messages AND streaming growth to the bottom — unless the user has
                // scrolled up to read: every revealed sentence used to pull them back down.
                if followsTail { scrollToLatest(proxy) }
            }
            .onChange(of: lastUserMessageId) { _, _ in
                // Their own new question: whatever they were reading, they are here now.
                followsTail = true
                scrollToLatest(proxy)
            }
            .onScrollGeometryChange(for: Bool.self) { geometry in
                Self.isAtBottom(geometry)
            } action: { _, isNear in
                isNearBottom = isNear
            }
            .onScrollPhaseChange { _, phase, context in
                switch phase {
                case .interacting:
                    followsTail = false
                case .idle where Self.isAtBottom(context.geometry):
                    followsTail = true
                default:
                    break
                }
            }
            .overlay(alignment: .bottom) {
                if !followsTail && !isNearBottom {
                    jumpToLatestButton(proxy)
                }
            }
        }
    }

    /// Wide enough that a line or two arriving as the finger lifts still counts as the bottom.
    nonisolated private static func isAtBottom(_ geometry: ScrollGeometry) -> Bool {
        geometry.contentSize.height - geometry.visibleRect.maxY <= 120
    }

    private func scrollToLatest(_ proxy: ScrollViewProxy) {
        guard let lastMessage = messages.last else { return }
        withAnimation {
            proxy.scrollTo(lastMessage.id, anchor: .bottom)
        }
    }

    private func jumpToLatestButton(_ proxy: ScrollViewProxy) -> some View {
        Button {
            followsTail = true
            scrollToLatest(proxy)
        } label: {
            Image(systemName: "arrow.down")
                .font(AppTypography.iconSmall).fontWeight(.semibold)
                .foregroundColor(AppColors.textOnAccent)
                .frame(width: 44, height: 44)
                .background(Circle().fill(AppColors.primaryFill).padding(AppSpacing.xs))
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Jump to the latest message")
        .padding(.bottom, AppSpacing.xs)
    }
}

// MARK: - Chat Message Row
struct ChatMessageRow: View {
    let message: RichChatMessage
    var isStreaming: Bool = false
    /// The last message in the list — only it shows follow-up suggestion chips.
    var isLast: Bool = false
    var onFollowUpTap: ((String) -> Void)? = nil
    var onOpenSource: ((URL) -> Void)? = nil

    var body: some View {
        switch message.role {
        case .user:
            userMessage
        case .assistant:
            assistantMessage
        }
    }

    private var userMessage: some View {
        Group {
            if case .text(let text) = message.content.first {
                UserMessageBubble(text: text, timestamp: message.formattedTime)
            }
        }
    }

    private var assistantMessage: some View {
        AIMessageContent(
            content: message.content,
            timestamp: message.formattedTime,
            messageDate: message.timestamp,
            isStreaming: isStreaming,
            thinking: message.thinking,
            sources: message.sources,
            suggestions: message.suggestions,
            showFollowUps: isLast,
            onFollowUpTap: onFollowUpTap,
            credit: message.credit,
            truncated: message.truncated,
            onOpenSource: onOpenSource
        )
    }
}

#Preview {
    ZStack {
        AppColors.background
            .ignoresSafeArea()

        ChatMessagesList(messages: RichChatMessage.sampleConversation)
    }
}
