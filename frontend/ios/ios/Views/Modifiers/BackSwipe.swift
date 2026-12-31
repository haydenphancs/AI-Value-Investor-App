//
//  BackSwipe.swift
//  ios
//
//  Modifier: edge-anchored swipe-to-go-back that does NOT fight the scroll view.
//

import QuartzCore
import SwiftUI

/// Swipe-from-the-left-edge to pop, for screens that hide the navigation bar.
///
/// WHY THIS EXISTS
/// ---------------
/// Seven screens hand-rolled this, all identically, and all in the form that breaks scrolling:
///
/// ```swift
/// .gesture(DragGesture().onEnded { v in
///     if v.translation.width > 100 { handleBackTapped() } })
/// ```
///
/// Three separate faults in that one block:
///
/// 1. **`.gesture` COMPETES with the ScrollView's pan.** It is attached to the whole screen,
///    outside the `ScrollView`, alongside `.refreshable`. A `DragGesture` with the default
///    `minimumDistance` of 10 engages on any drag ≥10pt in ANY direction — including a plain
///    vertical scroll — so the scroll and the swipe arbitrate over every flick. Reported from
///    TestFlight as *"I cant scroll this screen to the bottom. It's like shaking."*
/// 2. **No axis filter.** `translation.width > 100` was checked without comparing it to
///    `.height`, so a lazy diagonal flick down-and-right popped the screen mid-scroll.
/// 3. **No origin filter.** Any rightward drag anywhere on the screen counted, including one
///    that began inside a horizontal carousel.
///
/// The fix is `.simultaneousGesture`, which lets the ScrollView keep its pan instead of
/// arbitrating for it. But that cuts both ways: `.gesture` used to give child gestures
/// priority, which is the only reason a right-swipe on the key-stats carousel did not also
/// pop the screen. Under `.simultaneousGesture` it would — so the origin filter below is
/// **load-bearing**, not tidiness. It is what replaces the priority we gave up.
///
/// A simultaneous drag does not cancel the tap under it either: a swipe across a full-width row
/// closed the page AND opened the row on release. `isSwipingBack` disables the page for the rest
/// of the touch, which drops a press already under way.
///
/// Matches the system interactive-pop affordance, which `.navigationBarHidden(true)` disables
/// and which is why these screens rolled their own at all. Attach it BEFORE
/// `.globalAudioOverlay`, on the page itself, so the player drawn over the page is not part of it.
struct BackSwipe: ViewModifier {
    /// How far from the leading edge a back-swipe may begin: one `HitSlop.minimumTarget`. The
    /// system edge-pan region is ~20-30pt.
    static let standardEdgeWidth: CGFloat = 44

    /// For a screen with a row that scrolls sideways. Those rows start `AppSpacing.lg` (16 pt)
    /// in, INSIDE the standard zone, so dragging one back to its first card would close the page.
    static let narrowEdgeWidth: CGFloat = 24

    let edgeWidth: CGFloat
    let onBack: () -> Void

    /// Where the screen's price chart is. A pan that STARTS on the chart belongs to the chart
    /// — dragging right there scrolls back in time — and must never also pop the screen. The
    /// chart sits 16 pt from the edge, inside the 44 pt origin zone, so the origin filter
    /// alone cannot tell the two apart. nil on screens without a chart.
    @Environment(\.chartTouchRegion) private var chartTouchRegion

    /// The finger is swiping back: from the moment the drag reads as one until it lifts. A
    /// gesture state, because it also ends when the SYSTEM takes the touch and `onEnded` never
    /// runs; a page left disabled would be a dead page.
    @GestureState private var isSwipingBack = false

    /// Travel required to commit. Unchanged from the seven call sites this replaces.
    private static let commitDistance: CGFloat = 100

    /// Horizontal travel must beat vertical by this factor. A scroll that drifts sideways is
    /// still a scroll.
    private static let axisRatio: CGFloat = 1.5

    func body(content: Content) -> some View {
        content
            .disabled(isSwipingBack)
            .simultaneousGesture(
                // minimumDistance 20 (not the default 10) so a tap-with-a-wobble never arms it.
                DragGesture(minimumDistance: 20, coordinateSpace: .global)
                    .updating($isSwipingBack) { value, swiping, _ in
                        // Only ever set: a swipe that turns downwards must not hand the touch
                        // back to the row it began on.
                        if readsAsBackSwipe(value) { swiping = true }
                    }
                    .onEnded { value in
                        guard !Self.playerCoversThePage else { return }
                        guard value.startLocation.x <= edgeWidth else { return }
                        if let region = chartTouchRegion?.frame, region.contains(value.startLocation) { return }
                        guard value.translation.width > Self.commitDistance else { return }
                        guard abs(value.translation.width)
                                > abs(value.translation.height) * Self.axisRatio else { return }
                        onBack()
                    }
            )
    }

    /// The tests of the release above without its distance: the row under the finger has to be
    /// let go of as soon as the drag is a back-swipe, not once it is far enough to close the page.
    private func readsAsBackSwipe(_ value: DragGesture.Value) -> Bool {
        guard !Self.playerCoversThePage else { return false }
        guard value.startLocation.x <= edgeWidth else { return false }
        if let region = chartTouchRegion?.frame, region.contains(value.startLocation) { return false }
        return value.translation.width > abs(value.translation.height) * Self.axisRatio
    }

    /// The full-screen player is up. Six screens carry this modifier OUTSIDE their audio overlay,
    /// so there a drag of the player's own slider reaches it too: it is the slider's.
    private static var playerCoversThePage: Bool { AudioManager.shared.showFullScreenPlayer }
}

extension View {
    /// Edge-anchored swipe-to-go-back. Safe to combine with a `ScrollView`; see `BackSwipe`.
    /// A screen with a row that scrolls sideways passes `BackSwipe.narrowEdgeWidth`.
    func backSwipe(
        edgeWidth: CGFloat = BackSwipe.standardEdgeWidth,
        perform onBack: @escaping () -> Void
    ) -> some View {
        modifier(BackSwipe(edgeWidth: edgeWidth, onBack: onBack))
    }
}

/// The chart's on-screen frame in GLOBAL coordinates, for `BackSwipe`. A plain reference box,
/// never published: the chart writes it on every scroll frame (its global frame moves as the
/// page scrolls), and a published value would re-render the whole screen at scroll rate —
/// the regression `DetailScrollContainer`'s reference box exists to prevent.
final class ChartTouchRegion {
    /// The chart's global frame, written on every geometry change.
    var chartFrame: CGRect = .null
    /// The chart can pan right now — not on 1D (one session, scrub only) and not while its
    /// bars are loading. Written every chart pass.
    var isPannable = false
    /// A scrub is armed on the chart (from the hold that arms it until the finger lifts). A
    /// scrub that starts at the left edge and drags right is the chart's touch even where the
    /// chart cannot pan; its release must not pop the screen — however long the finger rested
    /// before lifting (a resting finger sends no movement).
    var scrubArmed = false
    /// When the last scrub ended (`CACurrentMediaTime`). BackSwipe's `onEnded` and the
    /// scrub's end arrive together in either order: whichever runs second still sees one.
    var lastScrubAt: CFTimeInterval = 0
    static let scrubGrace: CFTimeInterval = 0.5
    /// What BackSwipe leaves alone: the chart's frame while it can pan or a scrub is (or just
    /// was) armed, else nothing (a quick edge swipe on a 1D chart is the back gesture again).
    var frame: CGRect {
        isPannable || scrubArmed || CACurrentMediaTime() - lastScrubAt < Self.scrubGrace ? chartFrame : .null
    }
}

extension EnvironmentValues {
    /// Injected by a detail screen OUTSIDE `.backSwipe { }`, so both the modifier and the
    /// chart inside the screen read the same box.
    @Entry var chartTouchRegion: ChartTouchRegion? = nil
}
