//
//  CaydexAIChatBar.swift
//  ios
//
//  Molecule: Shared bottom AI chat bar used across all detail screens.
//  Supports optional suggestion pills above the input field.
//
//  A suggestion pill FILLS the field and puts the cursor in it; it never sends (owner,
//  2026-12-21: "if users hit on a question, it will fill out the Cay AI bar, then user can
//  hit enter or send icon to ask"). The question is a paid turn, so the send is always the
//  user's own tap on return or the arrow — and a chip that only fills can never cost a
//  credit by accident. The bar does the fill itself, so no call site can bring the
//  auto-send back; `onSuggestionTap` is an after-fill hook only
//  (`test_ios_cay_ai_chips_fill_never_send.py`).
//

import SwiftUI

struct CaydexAIChatBar: View {
    @Binding var inputText: String
    var placeholder: String = "Ask Cay AI..."
    var suggestions: [String] = []
    /// When true the suggestion row drifts continuously (the global Ask Cay AI chat).
    /// Default false ⇒ the five detail bars keep a still row with no edit at their call
    /// sites, which is what the tester asked for: changing questions, no motion.
    ///
    /// Declared next to `suggestions` because Swift's memberwise init is positional:
    /// the call-site order has to mirror this one.
    var marquee: Bool = false
    /// Called AFTER the bar has put the chip's question in the field and focused it. Never a
    /// send: the user sends with return or the arrow.
    var onSuggestionTap: ((String) -> Void)?
    var onSend: (() -> Void)?
    /// When true (e.g. AIChatScreen while the AI is replying), the send button is disabled so the
    /// user can't fire a second concurrent request. Default false ⇒ no change for other call sites.
    var isBusy: Bool = false
    /// The audio player's square to the left of the input (`ChatBarAudioControl`), shown while an
    /// episode is active. On for every screen with this bar; the AI chat screen alone turns it
    /// off, because its player sits in its top bar. Declared LAST: the memberwise init is
    /// positional, and every existing call site must keep compiling unchanged.
    var showsAudioControl: Bool = true
    /// Bump it to put the cursor in the field from OUTSIDE the bar — the chat screen's
    /// follow-up questions under an answer fill this field too. Declared LAST (positional
    /// memberwise init): every existing call site compiles unchanged.
    var focusRequest: Int = 0

    /// The input card's height, measured, so the audio square matches it.
    @State private var inputHeight: CGFloat = 0
    /// The field's focus. Set by a chip tap (and `focusRequest`) so the keyboard opens with the
    /// question in place and its return key ("send") one tap away.
    @FocusState private var isInputFocused: Bool

    private var canSend: Bool {
        !isBusy && !inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    /// A chip tap: the question goes into the field, the cursor follows it. NO send.
    private func fill(with question: String) {
        inputText = question
        isInputFocused = true
        onSuggestionTap?(question)
    }

    var body: some View {
        VStack(spacing: AppSpacing.sm) {
            // Suggestion chips row (only shown when suggestions are provided).
            //
            // `MarqueeChipRow` rather than a ScrollView: it drifts when asked to, pauses on
            // touch so a moving chip is still tappable, and collapses to a still, pannable
            // row for Reduce Motion / VoiceOver / the detail bars — all through one
            // `isPaused` flag, with no second layout to keep in step. See that file's header.
            if !suggestions.isEmpty {
                MarqueeChipRow(
                    chips: suggestions,
                    drifts: marquee,
                    onTap: { fill(with: $0) }
                )
                .padding(.horizontal, AppSpacing.lg)
            }

            // Input row: the audio square (while an episode is active) to the LEFT of the input
            // card, as its own container. Spacing 0 — the square carries its own gap, so with no
            // episode the card is exactly as wide as it always was.
            HStack(spacing: 0) {
                if showsAudioControl {
                    ChatBarAudioControl(side: inputHeight)
                }

                // Input bar
                HStack(spacing: AppSpacing.md) {
                    // Sparkle icon
                    Image(systemName: AppSymbols.ai)
                        .font(AppTypography.iconMedium).fontWeight(.medium)
                        .foregroundColor(AppColors.primaryBlue)

                    // Text field
                    TextField(placeholder, text: $inputText)
                        .font(AppTypography.body)
                        .foregroundColor(AppColors.textPrimary)
                        .focused($isInputFocused)
                        // Tapping the bar just focuses the field (keyboard opens inline, the
                        // full chat cover stays closed) so the user can keep reading while typing.
                        // Hitting return fires the same send path as the button → opens the chat.
                        .submitLabel(.send)
                        .onSubmit {
                            if canSend {
                                onSend?()
                            }
                        }

                    // Send button
                    Button(action: {
                        if canSend {
                            onSend?()
                        }
                    }) {
                        Image(systemName: "arrow.up.circle.fill")
                            .font(AppTypography.iconDisplay)
                            .foregroundColor(canSend ? AppColors.primaryBlue : AppColors.textMuted)
                    }
                    .buttonStyle(PlainButtonStyle())
                    .disabled(!canSend)
                }
                .padding(.horizontal, AppSpacing.lg)
                .padding(.vertical, AppSpacing.sm)
                .cardSurface(cornerRadius: AppCornerRadius.extraLarge, elevation: .raised)
                // The square's side follows the card's real height (it grows with text size).
                .onGeometryChange(for: CGFloat.self) { proxy in
                    proxy.size.height
                } action: { height in
                    inputHeight = height
                }
            }
            .padding(.horizontal, AppSpacing.lg)
        }
        .padding(.bottom, AppSpacing.md)
        .onChange(of: focusRequest) { _, _ in
            isInputFocused = true
        }
        .background(
            LinearGradient(
                colors: [
                    AppColors.background.opacity(0),
                    AppColors.background.opacity(0.7),
                    AppColors.background.opacity(0.95),
                    AppColors.background
                ],
                startPoint: .top,
                endPoint: .bottom
            )
            .ignoresSafeArea()
        )
    }
}

// MARK: - Suggestion Chip
struct CaydexAISuggestionChip: View {
    let text: String
    /// The widest the pill may be: the width of the row it sits in (`MarqueeChipRow` passes its
    /// MEASURED viewport, never the width offered to the chip). A question that fits keeps its
    /// one line; a wider one wraps at this width, so it is read whole. nil = no limit.
    var maxWidth: CGFloat? = nil
    var onTap: (() -> Void)?

    /// What it can be HIT on. Apple's HIG minimum, not a tunable.
    fileprivate static let hitTargetHeight: CGFloat = 44

    /// The widest the TEXT may be: the pill's limit less its own padding. nil while the row is
    /// unmeasured (0) or too narrow to hold any text.
    private var textMaxWidth: CGFloat? {
        guard let maxWidth else { return nil }
        let width = maxWidth - 2 * AppSpacing.md
        return width > 0 ? width : nil
    }

    var body: some View {
        Button(action: {
            onTap?()
        }) {
            // One line at the question's own width, which never depends on the width offered:
            // the marquee needs that, or its loop unit never settles. A question wider than its
            // row wraps AT the row (`ChipTextLayout`), never cut at the row's edge: with Display
            // Zoom on a 375-pt iPhone the row is 288 pt, and at default size 62 of 410 shipped
            // questions were wider than that, up to 342 pt (measured 2026-12-22). That width is
            // still the text's and the row's alone, so the loop unit settles all the same.
            ChipTextLayout(maxWidth: textMaxWidth) {
                Text(text)
                    .font(AppTypography.caption)
                    .foregroundColor(AppColors.textSecondary)
            }
            .padding(.horizontal, AppSpacing.md)
            .padding(.vertical, AppSpacing.sm)
            .background(
                RoundedRectangle(cornerRadius: AppCornerRadius.pill)
                    .cardFill()
            )
            .overlay(
                RoundedRectangle(cornerRadius: AppCornerRadius.pill)
                    .stroke(AppColors.cardBackgroundLight, lineWidth: 1)
            )
            // Room for the stroke, which draws half outside the pill: a wrapped pill sets the
            // row's height (`MarqueeChipRow`), and the row clips at its edge.
            .padding(.vertical, AppSpacing.xxs)
            // HIT AREA only, bringing the target to Apple's 44pt minimum: a one-line pill keeps
            // its designed size, centred where the old fixed padding put it; a wrapped one is
            // already taller. Frame first, `contentShape` after: `.hitSlop()` is a documented
            // no-op on a Button label (its negative padding hands the frame straight back), and
            // a contentShape applied BEFORE the frame would shrink back to the glyphs.
            .frame(minHeight: Self.hitTargetHeight)
            .contentShape(Rectangle())
        }
        .buttonStyle(PlainButtonStyle())
    }
}

/// Lays out ONE text at its one-line width, or, when that is wider than `maxWidth`, wrapped at
/// `maxWidth`. Either way the width is a function of the text and `maxWidth` only, never of
/// the width proposed: the chip row lays its chips out at their own size (`fixedSize`), and a
/// width that followed the proposal would never settle there.
private struct ChipTextLayout: Layout {
    let maxWidth: CGFloat?

    /// The one proposal the text is measured AND placed with, so the lines it is drawn with are
    /// the lines it was measured with.
    private func textProposal(_ text: LayoutSubview) -> ProposedViewSize {
        guard let maxWidth, text.sizeThatFits(.unspecified).width > maxWidth else { return .unspecified }
        return ProposedViewSize(width: maxWidth, height: nil)
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard let text = subviews.first else { return .zero }
        return text.sizeThatFits(textProposal(text))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        guard let text = subviews.first else { return }
        text.place(at: bounds.origin, anchor: .topLeading, proposal: textProposal(text))
    }
}

// MARK: - Preview
#Preview {
    struct PreviewWrapper: View {
        @State private var text = ""

        var body: some View {
            VStack {
                Spacer()

                // With suggestions
                CaydexAIChatBar(
                    inputText: $text,
                    suggestions: ["What's the P/E ratio?", "Why does it move?", "What's the outlook?"]
                )

                // Without suggestions
                CaydexAIChatBar(
                    inputText: $text
                )
            }
            .background(AppColors.background)
        }
    }

    return PreviewWrapper()
}
