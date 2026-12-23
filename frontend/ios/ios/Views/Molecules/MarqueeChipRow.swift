//
//  MarqueeChipRow.swift
//  ios
//
//  Molecule: the suggestion-chip row above "Ask Cay AI…". Drifts continuously on the
//  global chat; sits still on the five detail bars.
//
//  ── ONE CODE PATH ──────────────────────────────────────────────────────────────────
//  Reduce Motion, VoiceOver, a finger on the row, an off-screen row, a backgrounded app,
//  a detail bar that never drifts, and a row with too few chips to overflow are ALL the
//  same still row. Every one of them is a term in `isPaused`, which feeds TimelineView's
//  `paused:` argument; `body` never branches on any of them. A second, static branch
//  would be a second thing to keep in sync, and the one that gets edited is never the one
//  the reviewer is looking at.
//
//  ── WHY TimelineView AND NOT THE OBVIOUS ALTERNATIVES ──────────────────────────────
//  • `.scrollPosition(id:)` writes its binding during layout and has frozen this app
//    before. It is banned, and `test_ios_collapse_scroll_guards.py` already scans every
//    file under `Views/` for it.
//  • A `ScrollViewReader` + repeated `scrollTo` is a discrete animated jump, not drift,
//    and driving it per frame over a changing content size is the same family of bug.
//  • `.repeatForever` on the offset — the approach the old, unused `MarqueeText` atom
//    took, removed alongside this change — CANNOT BE PAUSED. SwiftUI offers no pause on a running animation, and the presentation
//    layer's current value is unreadable from pure SwiftUI, so stopping means cancelling
//    and resuming means jumping. It also loses the single code path, since Reduce Motion
//    would need its own branch. And this app has already hard-frozen the main thread once
//    with `.repeatForever` wrapped around a resizing subtree.
//  • A `Timer` publisher writing `@State` re-evaluates the WHOLE enclosing body 60×/s —
//    including `CaydexAIChatBar`'s `TextField` and its `@FocusState`. TimelineView keeps
//    the invalidation inside its own closure.
//

import SwiftUI

struct MarqueeChipRow: View {

    let chips: [String]
    /// The global chat passes `true`. The detail bars leave it `false`, which is why they
    /// need no edit at all to stay still.
    var drifts: Bool = false
    /// Points per second. Slow on purpose: a chip has to stay readable and aimable, and
    /// this is a suggestion strip, not a stock ticker.
    var speed: CGFloat = 18
    var spacing: CGFloat = AppSpacing.sm
    var onTap: (String) -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.accessibilityVoiceOverEnabled) private var voiceOverEnabled
    /// ⚠️ Compared against `.background`, NOT `!= .active`. `.inactive` is transient — the
    /// app switcher, Control Centre, an incoming call — and on the Simulator it is also
    /// every moment the window is not key. Pausing on it made the row look permanently
    /// dead to anyone testing with a browser or terminal in focus, which is exactly how
    /// this was first reported.
    @Environment(\.scenePhase) private var scenePhase

    @State private var tileWidth: CGFloat = 0
    /// The tallest chip's height. A chip is `rowHeight` tall until its question wraps.
    @State private var tileHeight: CGFloat = 0
    @State private var viewportWidth: CGFloat = 0
    /// The width the chips wrap at: `viewportWidth`, taken up one update after it is measured
    /// (the `.task(id: viewportWidth)` in `body` says why never in the same update).
    @State private var wrapWidth: CGFloat = 0
    /// The ONLY positional state. Drift and drag both resolve into this one number.
    @State private var base: CGFloat = 0
    @State private var anchor: Date = .now
    @State private var lastTranslation: CGFloat = 0
    @State private var isTouching = false
    @State private var isOnScreen = false
    @State private var resumeTask: Task<Void, Never>?
    /// True once this touch has travelled far enough to be a SWIPE rather than a tap.
    ///
    /// ⚠️ REPORTED FROM TESTFLIGHT 1.0 (8): *"when i try to sweep right, it suddenly
    /// 'touch' then ask the question. But i intent to sweep right only."* — and it sent
    /// the question, which costs a credit.
    ///
    /// The cause is specific to a marquee and is why the usual reasoning ("a Button
    /// cancels when the finger leaves it") does not save us: the row translates 1:1 with
    /// the finger, so the chip travels UNDER the touch. The touch therefore never leaves
    /// that Button's bounds, its tap is never cancelled, and it fires on release at the
    /// end of every swipe.
    ///
    /// Reset on touch-DOWN and never in `onEnded`, because `onEnded` and the Button's
    /// action both fire on release with no defined order — clearing it there would race
    /// the very read it exists for.
    @State private var didDrag = false
    /// The identity of the touch currently (or most recently) driving `pan`: the
    /// `startLocation` of its `DragGesture.Value`, which is constant for the life of one
    /// gesture and differs for the next. This — NOT the `isTouching` latch — decides what
    /// "touch-down" means in `onChanged`, because the latch is released by a TIMER and is
    /// wrong in both directions:
    ///
    ///  • it stays TRUE for `resumeDelay` after a swipe's `onEnded` (and for
    ///    `cancelledGestureTimeout` when `onEnded` is never delivered), so a tap landing in
    ///    that window skipped the touch-down reset, inherited the previous swipe's
    ///    `didDrag = true`, and was swallowed by the chip's guard — and every retry re-armed
    ///    the watchdog, so the row sat frozen and dead until left alone for 3 s;
    ///  • it goes FALSE under a finger held STILL for 3 s (no move events, so nothing
    ///    re-arms the watchdog), and the next 1 pt nudge re-ran the reset, zeroed
    ///    `lastTranslation` and re-applied the whole translation since touch-down — the
    ///    ~150 pt jump — for exactly the "drag, then hold to read" the delay exists for.
    ///
    /// Cleared in `onEnded` only. Never by the watchdog: with no events it cannot tell a
    /// still finger from a cancelled gesture, and clearing it there would bring the jump
    /// back. A cancelled gesture is superseded by the next touch's different start point.
    @State private var gestureStart: CGPoint?

    /// Movement past which a touch is a swipe, matching UIKit's own pan slop. Below it a
    /// finger that wobbled a point or two on a small target still counts as a tap.
    private static let dragSlop: CGFloat = 10
    /// A FLICK is recognised early from its predicted end — but only once the finger has really
    /// travelled (`flickMinTravel`) and only when that prediction is far (`flickSlop`).
    ///
    /// ⚠️ REPORTED 2026-12-21 (owner): *"sometime i have to touch twice to open."* The predicted
    /// end used to be compared against `dragSlop` (10 pt) alone. A real finger tap is never
    /// perfectly still: a 1-3 pt roll at lift-off is fast for a few milliseconds, and the
    /// velocity-based prediction turns that into 15-90 pt — so an ordinary tap was marked a
    /// swipe and the chip's guard swallowed it. The Simulator never shows it (a mouse click
    /// does not move), which is how it shipped. A real swipe or flick passes `dragSlop` on its
    /// live translation within a frame or two; the predicted test now only catches the short,
    /// fast flick that releases under the slop.
    private static let flickSlop: CGFloat = 72
    private static let flickMinTravel: CGFloat = 4

    /// How long after letting go before the row drifts again — long enough to read the
    /// chip you stopped on.
    private static let resumeDelay: Duration = .seconds(1.2)
    /// Backstop for a gesture that is cancelled rather than ended (see `onChanged`). Longer
    /// than `resumeDelay` so it never pre-empts a real drag still in progress, short enough
    /// that a stuck row visibly heals itself.
    private static let cancelledGestureTimeout: Duration = .seconds(3)

    /// Apple's minimum comfortable target, and the row's least height. The pill itself stays
    /// its designed height; the extra is hit area rather than a bigger chip. Only a question
    /// that wraps (wider than the row) makes the row taller: it grows to that chip.
    static let rowHeight: CGFloat = 44

    /// The widest a chip may be: the row's own MEASURED width, so a question wider than the row
    /// wraps there instead of running past the edge. nil until measured, never the proposal.
    private var chipMaxWidth: CGFloat? { wrapWidth > 0 ? wrapWidth : nil }

    private var unit: CGFloat { tileWidth + spacing }

    /// Whether the content is actually wider than the screen. When it is not there is
    /// nothing to scroll to, so the row must not drift into empty space — and it must not
    /// draw a second copy of chips the user can already see.
    private var overflows: Bool { tileWidth > 1 && tileWidth > viewportWidth + 1 }

    private var tileCount: Int {
        guard overflows, unit > 0 else { return 1 }
        return max(2, Int((viewportWidth / unit).rounded(.up)) + 1)
    }

    private var isPaused: Bool {
        !drifts
            || !overflows
            || reduceMotion
            || voiceOverEnabled          // you cannot chase a moving element with a rotor
            || isTouching
            || !isOnScreen
            || scenePhase == .background
    }

    var body: some View {
        // Built once per body evaluation and captured by the closure below, so a 60 Hz
        // tick re-applies a transform rather than rebuilding ten Buttons.
        let content = tiles

        // ⚠️ The tiled row is `.fixedSize(horizontal: true)`, so it reports its FULL
        // intrinsic width — several screens wide once tiled. That width must not escape
        // upward. It is held inside an `.overlay` on a `Color.clear` that owns the frame,
        // because an overlay's child never sizes its parent; `.frame(maxWidth: .infinity)`
        // alone does NOT contain a fixedSize child, and `.clipped()` only affects drawing,
        // not layout.
        //
        // Getting this wrong is not a cosmetic bug and it is not local: the oversized row
        // widened the whole enclosing VStack, which pushed AIChatScreen's ✕ off the right
        // edge of the screen and centred the empty-state greeting somewhere off-canvas.
        // Both looked like unrelated missing views. Verified on the simulator.
        //
        // The HEIGHT comes from the tiles, through a preference like the widths: a wrapped
        // question makes its chip taller than `rowHeight`, and the row grows to it rather than
        // clip its lines. One-line chips keep exactly `rowHeight`.
        return Color.clear
            .frame(height: max(Self.rowHeight, tileHeight))
            .frame(maxWidth: .infinity)
            .overlay(alignment: .leading) {
                TimelineView(.animation(minimumInterval: 1.0 / 60.0, paused: isPaused)) { context in
                    content.offset(x: offset(at: context.date))
                }
                .fixedSize()
            }
            .clipped()
        .background(
            GeometryReader { proxy in
                Color.clear.preference(key: MarqueeViewportWidthKey.self, value: proxy.size.width)
            }
        )
        // Preferences are delivered after layout settles and neither width depends on the
        // offset, so this converges in one pass — it is NOT the write-during-layout cycle
        // that makes `.scrollPosition` unsafe. The epsilon stops float jitter re-entering.
        .onPreferenceChange(MarqueeViewportWidthKey.self) { width in
            if abs(width - viewportWidth) > 0.5 { viewportWidth = width }
        }
        .onPreferenceChange(MarqueeTileWidthKey.self) { width in
            if abs(width - tileWidth) > 0.5 {
                tileWidth = width
                base = 0
                anchor = .now
            }
        }
        // The tile's height does not depend on the row's height (the tiles are laid out at
        // their own size), so this converges in one pass too.
        .onPreferenceChange(MarqueeTileHeightKey.self) { height in
            if abs(height - tileHeight) > 0.5 { tileHeight = height }
        }
        // ⚠️ The chips wrap at a newly measured width one update LATER, never in the update
        // that measured it. A tile's size follows that width, and SwiftUI delivers a bound
        // preference's change at most ONCE per frame: a second change in the same frame is
        // dropped for good ("Bound preference MarqueeTileHeightKey tried to update multiple
        // times per frame", SwiftUI's own log, Simulator 2026-12-22). The row is first laid
        // out narrower than it ends up (252 pt, then 358 on a 390-pt iPhone), so with the
        // width applied at once the chips wrapped and unwrapped in one frame, the unwrap was
        // dropped, and the row stayed a line too tall with its loop unit short of the real
        // tile (it jumped mid-drag). Applied from a task, each width is laid out in a frame of
        // its own, so its one change is delivered.
        .task(id: viewportWidth) { [width = viewportWidth] in
            wrapWidth = width
        }
        .contentShape(Rectangle())
        .simultaneousGesture(pan)
        .onAppear {
            isOnScreen = true
            anchor = .now
        }
        // Freeze and resume WITHOUT jumping. Pausing commits the current position into
        // `base`; resuming restarts the clock from there. Both arms reset `anchor`, so
        // elapsed time never accumulates while the row is standing still — otherwise
        // returning from the background would fast-forward it by however long the app was
        // away. This fires for every pause reason: Reduce Motion, VoiceOver, a finger
        // down, the app deactivating, or the row scrolling out of sight.
        .onChange(of: isPaused) { _, paused in
            if paused { base = rawOffset(at: .now) }
            anchor = .now
        }
        .onDisappear {
            isOnScreen = false
            resumeTask?.cancel()
            // Cancelling the pending release without clearing the latch is the same freeze
            // by another door: the row would come back on-screen still believing a finger
            // is down, and never drift again.
            isTouching = false
            didDrag = false
            gestureStart = nil
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Suggested questions")
        // A custom clipped container has no native scroll for VoiceOver to drive, so the
        // rotor would be unable to reach anything off-screen without this.
        .accessibilityScrollAction { edge in
            guard overflows else { return }
            let step = viewportWidth * 0.8
            base = wrapped(offset(at: .now) + (edge == .leading ? step : -step))
            anchor = .now
        }
    }

    private var tiles: some View {
        HStack(spacing: spacing) {
            ForEach(0..<tileCount, id: \.self) { tile in
                singleRow
                    // Only the first copy is real to VoiceOver; the rest are the seamless
                    // loop's machinery and would otherwise read every question 2-3 times.
                    .accessibilityHidden(tile != 0)
                    .background(
                        GeometryReader { proxy in
                            Color.clear
                                .preference(key: MarqueeTileWidthKey.self, value: proxy.size.width)
                                .preference(key: MarqueeTileHeightKey.self, value: proxy.size.height)
                        }
                    )
            }
        }
        .fixedSize(horizontal: true, vertical: false)
    }

    private var singleRow: some View {
        HStack(spacing: spacing) {
            // Index-keyed, NEVER `id: \.self`. Tiling repeats every string, and two equal
            // ids inside one ForEach collapse to a single element — which is exactly why
            // the row this replaced could not simply be wrapped.
            ForEach(Array(chips.enumerated()), id: \.offset) { _, chip in
                CaydexAISuggestionChip(text: chip, maxWidth: chipMaxWidth) {
                    // The swipe/tap split. See `didDrag` — a marquee chip cannot rely on
                    // the Button cancelling itself, because the chip moves with the finger.
                    guard !didDrag else { return }
                    onTap(chip)
                }
            }
        }
    }

    /// Where the row sits right now. A pure function of time — nothing animates; the
    /// offset simply differs each frame.
    private func offset(at date: Date) -> CGFloat {
        // While paused, hold the frozen position. `base` IS that position, because the
        // pause transition below commits it. An earlier version instead zeroed `elapsed`
        // here WITHOUT committing, so every pause snapped the row back to wherever it had
        // last been dragged — which read as "it moves for a second, then jumps back".
        isPaused ? wrapped(base) : rawOffset(at: date)
    }

    /// The drifting position, ignoring the pause state. Split out so the pause transition
    /// can ask "where are we?" without `offset` answering with the frozen value.
    private func rawOffset(at date: Date) -> CGFloat {
        guard overflows else { return 0 }
        return wrapped(base - speed * CGFloat(max(0, date.timeIntervalSince(anchor))))
    }

    /// Folds any real number into `(-unit, 0]`.
    ///
    /// This is what makes the loop seamless AND the drag endless: there is no start or end
    /// to clamp against, in either direction, so nothing can be dragged "off" the row.
    private func wrapped(_ value: CGFloat) -> CGFloat {
        guard unit > 0 else { return 0 }
        let remainder = value.truncatingRemainder(dividingBy: unit)
        return remainder > 0 ? remainder - unit : remainder
    }

    private var pan: some Gesture {
        // `minimumDistance: 0` so `onChanged` fires on TOUCH DOWN — the chip the user is
        // aiming at stops moving BEFORE the tap resolves, which is the whole reason a
        // moving target is tappable here. `.simultaneousGesture` so the chip's own Button
        // still receives that tap; a plain `.gesture` on the parent would lose to the
        // child, and the child would then swallow every pan that begins on a chip, which
        // is nearly all of them.
        DragGesture(minimumDistance: 0)
            .onChanged { value in
                // A row that FITS never moves: `isPaused` is permanently true and `base` is
                // written only by this drag, so a 5 pt swipe right folded through `wrapped`
                // into `5 - unit` — the whole row translated off-screen for the life of the
                // view. Same guard `accessibilityScrollAction` already applies.
                guard overflows else { return }
                // Touch-DOWN is a NEW GESTURE, keyed on its identity (see `gestureStart`),
                // never on `!isTouching`: the latch can still be held by the previous
                // swipe's resume timer (a tap in that window must not inherit its
                // `didDrag`), or already released under a still finger (a nudge after that
                // must not restart its translation from zero).
                if gestureStart != value.startLocation {
                    gestureStart = value.startLocation
                    lastTranslation = 0
                    didDrag = false
                }
                if !isTouching {
                    // Commit wherever the row is NOW — for a fresh touch that is the drifting
                    // position; for the same gesture re-entering after the watchdog released
                    // it, the position it drifted to under the finger. Either way the delta
                    // applied below is only the movement since the last event.
                    base = offset(at: .now)
                    anchor = .now
                    isTouching = true
                    // ⚠️ ARMED HERE, NOT ONLY IN `onEnded` — this is the other half of the
                    // TestFlight report, *"It doesn't move."*
                    //
                    // `isTouching` is a latch and `onEnded` was its only release. But a
                    // DragGesture running `.simultaneousGesture` alongside a child Button
                    // is CANCELLED when that Button claims the touch, and SwiftUI's
                    // DragGesture has no `onCancelled` — so on a tap, `onEnded` may never
                    // arrive. `isTouching` then stays true forever and the row is paused
                    // for the rest of the session, having drifted only until the user's
                    // first touch. That is exactly the reported symptom.
                    //
                    // So the release is armed at touch-DOWN with a generous timeout, and
                    // `onEnded` merely replaces it with the shorter, nicer one. A dropped
                    // `onEnded` now costs a couple of still seconds instead of the feature.
                }
                // RE-ARMED ON EVERY EVENT, not only at touch-down, so a live drag keeps
                // pushing the deadline back and a cancelled gesture (no more events) still
                // heals in the same time. This alone is NOT the hold-still fix: a finger
                // that stops moving produces no events, so the watchdog does release it —
                // which is fine only because the block above keys the translation reset on
                // gesture identity, so the re-entry applies the incremental delta, not the
                // whole translation.
                scheduleResume(after: Self.cancelledGestureTimeout)
                let delta = value.translation.width - lastTranslation
                lastTranslation = value.translation.width
                base = wrapped(base + delta)
                // `predictedEndTranslation` as well as the live one. A FLICK delivers few
                // `onChanged` events and can release while the instantaneous translation is
                // still under the slop — and a flick is exactly what "sweep right" is. The
                // predicted value carries the velocity, so a fast gesture is recognised as a
                // drag on the first event rather than the last one that never arrives — but
                // only with real travel and a far prediction (`isSwipe`): a still finger's
                // lift-off roll predicts far too, and that read as "tap twice" (2026-12-21).
                //
                // Checked here and never in `onEnded`: that fires on release alongside the
                // Button's own action, with no defined order between them.
                if Self.isSwipe(translation: value.translation.width,
                                predictedEnd: value.predictedEndTranslation.width) {
                    didDrag = true
                }
            }
            .onEnded { _ in
                guard overflows else { return }
                anchor = .now
                lastTranslation = 0
                // The gesture is over; the next touch is a new one even if it starts on the
                // same point. (`didDrag` is deliberately NOT cleared here — see its doc.)
                gestureStart = nil
                // A beat before drifting again, so letting go to read something does not
                // immediately pull it away.
                scheduleResume(after: Self.resumeDelay)
            }
    }

    /// Swipe or tap, from one drag event. A tap that rolled a few points at lift-off stays a tap
    /// (see `flickSlop`); a real drag passes `dragSlop`; a short fast flick passes the travel
    /// floor AND a far predicted end.
    static func isSwipe(translation: CGFloat, predictedEnd: CGFloat) -> Bool {
        if abs(translation) > dragSlop { return true }
        return abs(translation) > flickMinTravel && abs(predictedEnd) > flickSlop
    }

    /// Release the `isTouching` latch after `delay`, replacing any pending release.
    ///
    /// One place, so the watchdog armed on touch-down and the polite delay armed on
    /// touch-up cannot drift apart — and so neither can leave the row stuck.
    private func scheduleResume(after delay: Duration) {
        resumeTask?.cancel()
        resumeTask = Task { @MainActor in
            try? await Task.sleep(for: delay)
            guard !Task.isCancelled else { return }
            anchor = .now
            isTouching = false
        }
    }
}

// All tiles are the same width, so `max` is exact rather than a heuristic.
private struct MarqueeTileWidthKey: PreferenceKey {
    static var defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) {
        value = max(value, nextValue())
    }
}

// All tiles are the same height too; the tallest chip in a tile sets it.
private struct MarqueeTileHeightKey: PreferenceKey {
    static var defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) {
        value = max(value, nextValue())
    }
}

private struct MarqueeViewportWidthKey: PreferenceKey {
    static var defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) {
        value = max(value, nextValue())
    }
}

#Preview("Drifting") {
    VStack {
        Spacer()
        MarqueeChipRow(
            chips: [
                "What tickers are hot today?", "Why is NVDA up 6% today?", "What is a moat?",
                "How do I read a balance sheet?", "What topics are hot today?",
            ],
            drifts: true
        ) { _ in }
    }
    .background(AppColors.background)
}

#Preview("Static — too few chips to overflow") {
    VStack {
        Spacer()
        MarqueeChipRow(chips: ["What is a moat?"], drifts: true) { _ in }
    }
    .background(AppColors.background)
}
