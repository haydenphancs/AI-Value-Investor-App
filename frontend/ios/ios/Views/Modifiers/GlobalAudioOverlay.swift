//
//  GlobalAudioOverlay.swift
//  ios
//
//  Reusable overlay that keeps the global audio player visible on `.fullScreenCover` detail
//  screens. A full-screen cover draws ABOVE RootContainerView, hiding the root audio overlay — so
//  every covered screen renders the player itself via this modifier instead. It mirrors the two
//  presentations the root uses (bottom mini player / full-screen player).
//
//  WHERE THE PLAYER LIVES. A screen with an Ask Cay AI bar shows the player as the square beside
//  that bar (`ChatBarAudioControl`, inside `CaydexAIChatBar`); the AI chat screen shows it as a
//  pill in its top bar (`AudioStatusIsland`). Nothing ever floats at the top: the old status
//  island did, on iPhones without a Dynamic Island, over the stock header's Search and bell — and
//  a Dynamic Island shows Now Playing only once the user leaves the app, so it was never a
//  substitute either. Same layout on every iPhone.
//
//  ONE PLAYER, NEVER TWO. Only a PRESENTATION hides the root's layer. A host PUSHED inside a tab's
//  NavigationStack is still in the root's tree, where RootContainerView already draws the player,
//  so drawing it here as well stacked a second capsule a couple of points off the first — the
//  "double edge" on Money Moves, a push that carried the cover-only `showBottomMiniPlayer`. There is
//  no host registration and the root never suppresses itself; instead this modifier asks UIKit
//  whether its host is presented (`ModalPresentationReader`) and draws only when it is, or while that
//  is still unknown. The asset screens, pushed in Tracking and presented everywhere else, need no
//  flag of their own.
//
//  Apply ONE of these shapes per screen:
//   • Asset/stock screens     → `.globalAudioOverlay(token:, forceCompact: true)`
//       The root's floating player stands down while the screen is open, so it never lands on
//       "Ask Cay AI"; the square beside that bar is the screen's player.
//   • Other cover screens      → `.globalAudioOverlay(token:, showBottomMiniPlayer: true)`
//       (Trending / lists with no chat bar) — keeps the bottom mini player so audio persists.
//       With a VISIBLE navigation bar, add `hidesNavigationBar: true`: the bar draws above this
//       overlay, and would otherwise sit over the full-screen player's own header.
//       A screen that is only ever PUSHED in a tab (Money Moves, Journey, Library) takes none of
//       this: the root draws the player over it and `.miniPlayerSafeArea()` keeps its last row clear.
//   • Wiser reading screens    → `.globalAudioOverlay(token:, readerHost:)`
//       Their player is the square beside their Ask Cay AI bar; this modifier supplies the
//       full-screen player and the in-place "Read".
//
//  The full-screen player's "Read" works on EVERY host: a Wiser reader showing the narrated book
//  jumps in place (`readerHost`); any other host — including another book's screen — opens the
//  narrated core in a reader cover presented from here (`narratedCoreReader(item:)`).
//

import SwiftUI

struct GlobalAudioOverlay: ViewModifier {
    @StateObject private var audioManager = AudioManager.shared

    /// Whether this screen's bottom tab is the active one. For a screen pushed inside a tab's
    /// NavigationStack, tabs are opacity-mounted (no onDisappear on a tab switch), so forced-compact
    /// must follow this reactively or it hides the player on other tabs. fullScreenCover screens
    /// don't inherit it → default `true` (a presented cover is always foreground).
    @Environment(\.isActiveTab) private var isActiveTab

    /// Stable per-screen token (a `@State` UUID string on the host view). Idempotently keys the
    /// compact-mode reason for this screen.
    let token: String
    /// Asset screens set this — the root's floating player stands down for the screen's whole
    /// lifetime, so it never lands on their Ask Cay AI bar (their square beside it plays instead).
    var forceCompact: Bool = false
    /// Cover screens with no chat bar set this — render the bottom mini player when not compact.
    var showBottomMiniPlayer: Bool = false
    /// The host shows a system navigation bar: hide it while the full-screen player is up.
    var hidesNavigationBar: Bool = false
    /// Wiser reading screens pass the book they show and how to jump to one of its cores. Used
    /// only when the NARRATED book is that book; otherwise Read opens a reader cover from here.
    var readerHost: BookReaderHost? = nil

    /// Read's target when this host can't jump in place (see `openNarratedCore`).
    @State private var readerRoute: NarratedCoreRoute?

    /// Whether the host sits inside a modal presentation (a cover or a sheet). nil until
    /// `ModalPresentationReader` has seen the host reach a window.
    @State private var isInsideModalPresentation: Bool?

    /// Draw the mini player and the full-screen player HERE only where the root's own
    /// layer cannot be seen: inside a presentation — or while that is still unknown, so a failed
    /// read can only ever leave the old double render, never a cover with no player at all. A host
    /// known to be in the root's tree (a push inside a tab) leaves both to RootContainerView.
    private var drawsPlayerChrome: Bool { isInsideModalPresentation != false }

    /// Whether the bottom mini player has room here. Compact mode belongs to a screen with an Ask bar
    /// in the ROOT's tree; inside a presentation that screen is underneath, still holding its reason,
    /// and this host is the only place left to draw the player (a whale alert opened over a stock).
    private var allowsMiniPlayer: Bool {
        isInsideModalPresentation == true || !audioManager.isCompactMode
    }

    func body(content: Content) -> some View {
        content
            // Reserve bottom space so scroll content / fixed CTAs aren't hidden behind the floating
            // bottom mini player (the same `GlobalMiniPlayer.contentClearance` as
            // `miniPlayerSafeArea()`). Deliberately NOT gated on `drawsPlayerChrome`: on a pushed
            // host the capsule is the root's, but it floats over this screen all the same.
            .safeAreaInset(edge: .bottom) {
                if showBottomMiniPlayer && audioManager.hasActiveEpisode
                    && allowsMiniPlayer && !audioManager.showFullScreenPlayer {
                    Color.clear.frame(height: GlobalMiniPlayer.contentClearance)
                }
            }
            // Bottom mini player (only for cover screens without an Ask Cay AI bar — a screen with
            // one carries the player as the square beside its bar, `ChatBarAudioControl`)
            .overlay(alignment: .bottom) {
                if drawsPlayerChrome && showBottomMiniPlayer && audioManager.hasActiveEpisode && allowsMiniPlayer && !audioManager.showFullScreenPlayer {
                    GlobalMiniPlayer()
                        .transition(.move(edge: .bottom).combined(with: .opacity))
                }
            }
            // Full-screen now-playing
            .overlay {
                if drawsPlayerChrome && audioManager.showFullScreenPlayer {
                    FullScreenAudioPlayer(onNavigateToCore: openNarratedCore)
                        .transition(.move(edge: .bottom))
                        .zIndex(100)
                }
            }
            .modifier(NavigationBarStandDown(
                isOffered: hidesNavigationBar,
                isHidden: drawsPlayerChrome && audioManager.showFullScreenPlayer
            ))
            // Presented, or pushed in the root's own tree? Decides `drawsPlayerChrome`.
            .background(
                ModalPresentationReader { isInsideModalPresentation = $0 }
                    .frame(width: 0, height: 0)
                    .allowsHitTesting(false)
                    .accessibilityHidden(true)
            )
            // Re-inject so the hosted players resolve `@EnvironmentObject AudioManager` even though the
            // environment object does NOT cross the presenting `.fullScreenCover` boundary.
            .environmentObject(audioManager)
            .animation(.spring(response: 0.3, dampingFraction: 0.85), value: audioManager.isCompactMode)
            .animation(.spring(response: 0.35, dampingFraction: 0.85), value: audioManager.hasActiveEpisode)
            .animation(.spring(response: 0.4, dampingFraction: 0.85), value: audioManager.showFullScreenPlayer)
            .onAppear {
                // Asset screens stand the root's player down while their tab is foreground.
                if forceCompact { audioManager.setCompactMode(isActiveTab, reason: token) }
                if !showBottomMiniPlayer { audioManager.setSmallControlScreen(isActiveTab, token: token) }
            }
            .onChange(of: isActiveTab) { _, active in
                // Reactively release/re-engage when the tab is backgrounded/foregrounded (a pushed
                // asset screen never gets onDisappear on a tab switch — tabs are opacity-mounted).
                if forceCompact { audioManager.setCompactMode(active, reason: token) }
                if !showBottomMiniPlayer { audioManager.setSmallControlScreen(active, token: token) }
            }
            .onDisappear {
                // Release both forced-compact and chat-focus reasons keyed by this token.
                audioManager.setCompactMode(false, reason: token)
                audioManager.setSmallControlScreen(false, token: token)
            }
            .narratedCoreReader(item: $readerRoute)
            // This modifier sits on screens no tab root resets — an asset screen pushed in Tracking
            // is a push that tab keeps — so it clears its own reader cover for a widget or push tap.
            .onPresentationReset {
                readerRoute = nil
            }
    }

    /// Same book → jump the reader already on screen. Anything else → present the narrated
    /// book's reader. The two book screens used to receive a bare core number and apply it to
    /// THEIR book, so with book A playing and book B open, Read opened core N of book B.
    private func openNarratedCore(_ route: NarratedCoreRoute) {
        if let host = readerHost, host.curriculumOrder == route.curriculumOrder {
            host.openCore(route.coreNumber)
        } else {
            readerRoute = route
        }
    }
}

/// Hides the host's system navigation bar while the full-screen player covers it. Adds NOTHING to a
/// host that did not ask: most of them hide their bar themselves, and a second, outer `.automatic`
/// for the same bar is a second opinion about it. `isOffered` is constant per host, so the branch
/// never changes the content's identity.
private struct NavigationBarStandDown: ViewModifier {
    let isOffered: Bool
    let isHidden: Bool

    @ViewBuilder
    func body(content: Content) -> some View {
        if isOffered {
            content.toolbar(isHidden ? .hidden : .automatic, for: .navigationBar)
        } else {
            content
        }
    }
}

// MARK: - Presentation probe

/// Reports whether the view it sits in lives inside a modal presentation — a `.fullScreenCover` or
/// a `.sheet` — rather than in the root's own tree (a tab, or a push inside a tab's
/// NavigationStack). Read from UIKit because SwiftUI has no value that tells a cover from a push;
/// `ModalPresentationProbe` answers a different question (is ANYTHING presented right now).
///
/// `presentingViewController` is non-nil for a presented controller AND for every child of one
/// (UIKit reports the presenter of the nearest presented ancestor), so a screen pushed inside a
/// cover's own NavigationStack — an asset screen in `AlertDestinationCover` — reads as presented.
private struct ModalPresentationReader: UIViewRepresentable {
    let onResolve: (Bool) -> Void

    func makeUIView(context: Context) -> ProbeView {
        let view = ProbeView()
        view.isUserInteractionEnabled = false
        view.onResolve = onResolve
        return view
    }

    func updateUIView(_ uiView: ProbeView, context: Context) {
        uiView.onResolve = onResolve
    }

    final class ProbeView: UIView {
        var onResolve: ((Bool) -> Void)?

        override func didMoveToWindow() {
            super.didMoveToWindow()
            guard window != nil else { return }
            // No controller in the chain: report nothing, so the overlay keeps drawing.
            guard let controller = hostViewController else { return }
            let presented = controller.presentingViewController != nil
            // A turn later: this runs inside UIKit's view-hierarchy update, and writing SwiftUI
            // state synchronously from here would be a write during a view update.
            DispatchQueue.main.async { [weak self] in
                self?.onResolve?(presented)
            }
        }
    }
}

// MARK: - Book reader host

/// A Wiser reading screen that can show a core of ITS book in place.
struct BookReaderHost {
    let curriculumOrder: Int
    let openCore: (Int) -> Void
}

// MARK: - Narrated-core reader cover

/// Presents `BookCoreDetailView` for a `NarratedCoreRoute` — the full-screen player's Read from a
/// host that has no reader of that book on screen (a tab root, a news or article cover, another
/// book). Item-based on purpose: `fullScreenCover(isPresented:)` silently fails to present when
/// nested inside another cover (see `AIChatCoverModifier`), and most hosts ARE covers.
private struct NarratedCoreReaderCover: ViewModifier {
    @Environment(\.appState) private var appState
    @Binding var route: NarratedCoreRoute?

    func body(content: Content) -> some View {
        content.fullScreenCover(item: $route) { route in
            // Resolved again here, not captured: the route is a value, and the player only offers
            // Read for a route the catalog resolves, so this `if` is a backstop, not a branch.
            if let target = LibraryBook.narratedCore(for: route),
               let chapter = target.chapter.getDetailContent(for: target.book) {
                BookCoreDetailView(content: chapter, book: target.book, onFinishedBook: {
                    self.route = nil
                })
                // A cover does not inherit these for free — same set `AlertDestinationCover` and
                // `BookDetailView`'s own reader cover inject.
                .environmentObject(AudioManager.shared)
                .environment(appState)
                .environment(\.appState, appState)
            }
        }
    }
}

// MARK: - Active-tab environment

/// Injected by ContentView onto each bottom tab (`selectedTab == X`) so deeply-pushed screens can tell
/// whether their tab is foreground — needed because tabs are opacity-mounted (no appear/disappear on a
/// tab switch). Defaults to `true`: views outside the tab tree (e.g. fullScreenCover content, which does
/// NOT inherit it) are treated as foreground when presented.
struct IsActiveTabKey: EnvironmentKey {
    static let defaultValue: Bool = true
}

extension EnvironmentValues {
    var isActiveTab: Bool {
        get { self[IsActiveTabKey.self] }
        set { self[IsActiveTabKey.self] = newValue }
    }
}

extension View {
    /// Keep the global audio player visible on a `.fullScreenCover` detail screen. See
    /// `GlobalAudioOverlay` for the three usage shapes.
    func globalAudioOverlay(
        token: String,
        forceCompact: Bool = false,
        showBottomMiniPlayer: Bool = false,
        hidesNavigationBar: Bool = false,
        readerHost: BookReaderHost? = nil
    ) -> some View {
        modifier(GlobalAudioOverlay(
            token: token,
            forceCompact: forceCompact,
            showBottomMiniPlayer: showBottomMiniPlayer,
            hidesNavigationBar: hidesNavigationBar,
            readerHost: readerHost
        ))
    }

    /// Present the reader for the narrated core whenever `item` is set. Used by
    /// `RootContainerView` (player expanded from a tab root) and by `GlobalAudioOverlay`.
    func narratedCoreReader(item: Binding<NarratedCoreRoute?>) -> some View {
        modifier(NarratedCoreReaderCover(route: item))
    }

}
