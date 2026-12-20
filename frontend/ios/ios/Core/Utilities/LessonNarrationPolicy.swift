//
//  LessonNarrationPolicy.swift
//  ios
//
//  The decisions behind the Investor Journey lesson player's play/pause button and its
//  auto-advance, as pure functions over plain values.
//
//  ⚠️ FOUNDATION ONLY — no `import SwiftUI`. There is no XCTest target in this project, so
//  the only way to EXECUTE this branching logic in CI is to pipe this file into
//  `xcrun swift -` from pytest (`backend/tests/test_ios_lesson_narration_policy.py`, same
//  mechanism as `MoneyMoveDateFormatting`). A SwiftUI import makes it unrunnable there.
//
//  WHY IT EXISTS (TestFlight 1.0(8)): Pause used to hold for ONE card. Every card change
//  started the next clip unconditionally, so a learner who wanted to read without the voice
//  had to press Pause on every card. Pause is now STICKY for the rest of the lesson
//  ("muted"): no narration and no auto-advance until the learner presses Play; the next
//  lesson starts voiced again (developer decision 2026-09-22).
//
//  Three traps the rules below encode:
//   1. `AIVoiceManager.resume()` with nothing loaded REPLAYS its `lastRequest` — which, after
//      a card change, is the PREVIOUS card's clip. So "Play" must restart the CURRENT card
//      unless the engine still holds this card's paused audio (`canResumeInPlace`). Every
//      card change calls `stop()` first, so a held item always belongs to the current card.
//   2. After a clip finishes, the button used to show "play" during the 1.5 s before the
//      auto-advance fired, so the learner could not stop it — and a tap replayed the card
//      while the timer still advanced mid-replay. An armed auto-advance now shows "pause".
//   3. The icon must never claim silence while audio plays: `isPlaying` alone shows pause.
//

import Foundation

enum LessonNarrationPolicy {

    /// What a card does when it becomes current.
    enum CardStart: Equatable {
        case narrate
        case silent   // muted: no clip, no speech, no auto-advance — the learner reads
    }

    /// What a tap on the play/pause button does.
    enum Tap: Equatable {
        case pause          // mute the rest of the lesson; stop audio and any armed advance
        case resumeInPlace  // unmute; continue this card's paused audio where it stopped
        case restartCard    // unmute; narrate the current card from its start
    }

    // MARK: - Timing

    /// The beat between a finished card and the next one.
    static let advanceDelayAfterClip: TimeInterval = 1.5
    /// How long a card with nothing to say stays up.
    static let advanceDelayForSilentCard: TimeInterval = 2.0
    /// How long the audio session is kept after a clip FINISHES. Must outlast both delays above:
    /// at 1.2 s the app handed the session back before the next card took it again, so the
    /// learner's own music came in for a moment between every two cards.
    static let sessionReleaseAfterClip: TimeInterval = 3.0
    /// How long it is kept after the lesson is closed or a card is swiped away.
    static let sessionReleaseAfterStop: TimeInterval = 1.2

    /// Whether a finished card may ARM the auto-advance at all. `autoplayNext` is Settings →
    /// Playback → "Autoplay Next", read when the card finishes. Asked at the arming, not at the
    /// firing, so the pause glyph never shows for an advance that will not come.
    /// Never while VoiceOver is on: the card would change under the listener mid-sentence.
    static func shouldArmAutoAdvance(autoplayNext: Bool, muted: Bool, voiceOver: Bool = false) -> Bool {
        autoplayNext && !muted && !voiceOver
    }

    // MARK: - Touch

    /// How far a finger must travel sideways to change the card.
    static let swipeThreshold: Double = 50
    /// A forward tap this soon after the lesson moved on by itself was aimed at the card that left.
    static let tapGraceAfterAutoAdvance: TimeInterval = 0.3

    enum Swipe: Equatable { case next, previous, none }

    /// What a finished drag does. `startIndex` is the card the finger went down on: when the
    /// auto-advance moved the lesson on during the drag, the swipe is spent, or it skips a card.
    /// A mostly vertical drag is not a swipe.
    static func swipe(dx: Double, dy: Double, startIndex: Int?, currentIndex: Int) -> Swipe {
        guard startIndex == nil || startIndex == currentIndex else { return .none }
        guard abs(dx) > swipeThreshold, abs(dx) > abs(dy) else { return .none }
        return dx < 0 ? .next : .previous
    }

    static func acceptsForwardTap(sinceAutoAdvance seconds: TimeInterval?) -> Bool {
        guard let seconds else { return true }
        return seconds < 0 || seconds >= tapGraceAfterAutoAdvance
    }

    // MARK: - Loading

    /// Waiting shorter than this shows nothing: most clips start at once, and a spinner that
    /// blinks on every card is worse than none.
    static let spinnerDelay: TimeInterval = 0.3
    /// A clip that has made no sound after this long is read by the phone's own voice.
    static let firstSoundTimeout: TimeInterval = 10
    /// A signing outage fails every card the same way. One catalogue download per this long.
    static let refreshCooldown: TimeInterval = 30

    static func mayRefresh(sinceLastRefresh seconds: TimeInterval?) -> Bool {
        guard let seconds else { return true }
        return seconds < 0 || seconds >= refreshCooldown
    }

    static func cardStart(muted: Bool) -> CardStart {
        muted ? .silent : .narrate
    }

    /// Whether the button shows the pause glyph. True while audio plays, and while an
    /// auto-advance is armed (so the learner can still stop the lesson moving on).
    static func showsPause(muted: Bool, isPlaying: Bool, advancePending: Bool) -> Bool {
        isPlaying || (advancePending && !muted)
    }

    /// The action for a button tap. Always the inverse of what the glyph shows.
    static func tap(muted: Bool, isPlaying: Bool, advancePending: Bool,
                    canResumeInPlace: Bool) -> Tap {
        if showsPause(muted: muted, isPlaying: isPlaying, advancePending: advancePending) {
            return .pause
        }
        return canResumeInPlace ? .resumeInPlace : .restartCard
    }

    /// Whether a firing auto-advance timer may move the lesson on. `sourceIndex` is the card
    /// that armed it: a timer that outlived a manual swipe must not skip a second card.
    static func shouldAutoAdvance(muted: Bool, currentIndex: Int, sourceIndex: Int) -> Bool {
        !muted && currentIndex == sourceIndex
    }

    /// Whether a narration-finished callback may arm the auto-advance. The engine's completion
    /// can arrive late (a clip-load failure falls back to speech asynchronously), so it is
    /// honoured only for the card that started it, and never while muted.
    static func shouldHonorCompletion(muted: Bool, currentIndex: Int, narratedIndex: Int) -> Bool {
        !muted && currentIndex == narratedIndex
    }
}

/// Which narration URL to play. The buckets are private, so a URL is signed and goes stale; the same
/// recording also appears under `/object/public/` when the server could not sign, and that form is
/// dead. Comparing whole URLs, or even whole paths, treated the two as different recordings, and the
/// lesson went to the phone's own voice with the good URL already in hand.
nonisolated enum LessonClipURL {

    /// `…/object/sign/journey-media/audio/x.m4a?token=…` → `journey-media/audio/x.m4a`. Nil for a
    /// bundled clip name; the plain path for a URL of any other shape.
    static func recording(_ clip: String?) -> String? {
        guard let clip, clip.hasPrefix("http"), let path = URL(string: clip)?.path, !path.isEmpty else {
            return nil
        }
        for form in ["sign", "public", "authenticated"] {
            if let r = path.range(of: "/object/\(form)/") { return String(path[r.upperBound...]) }
        }
        return path
    }

    static func isUnsigned(_ clip: String?) -> Bool {
        clip?.contains("/object/public/") ?? false
    }

    /// The first URL among `held` for the same recording as `stale` that is worth a retry.
    static func replacement(for stale: String, in held: [String]) -> String? {
        guard let wanted = recording(stale) else { return nil }
        return held.first { $0 != stale && !isUnsigned($0) && recording($0) == wanted }
    }

    /// The URL to keep when the store reloads: a refresh during a signing outage must not swap a
    /// working signed URL for the dead public form.
    static func merged(incoming: String?, held: String?) -> String? {
        guard isUnsigned(incoming), let held, !isUnsigned(held),
              recording(held) == recording(incoming) else { return incoming }
        return held
    }

    /// The URL a card should play now: the store's, unless it is the dead form and the card has better.
    static func current(stored: String?, card: String?) -> String? {
        guard let stored, stored.hasPrefix("http") else { return card }
        if isUnsigned(stored), let card, card.hasPrefix("http"), !isUnsigned(card) { return card }
        return stored
    }
}
