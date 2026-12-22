//
//  AudioClock.swift
//  ios
//
//  The ONE clock every narration time label uses: the book page's "Listen Now 23:28", the core
//  timeline's start times, the full-screen player's elapsed / remaining pair, the mini player's
//  "M:SS Remaining..." and an article's duration chip.
//
//  ⚠️ FOUNDATION ONLY — no `import SwiftUI`. There is no XCTest target, so the only way to
//  EXECUTE these rules in CI is to pipe this file into `xcrun swift -` from pytest
//  (`backend/tests/test_ios_audio_clock.py`, the `LessonNarrationPolicy` mechanism).
//
//  WHY IT EXISTS (Books deep check, 2026-12-21). Three labels for one recording disagreed:
//   1. The full player truncated elapsed and remaining SEPARATELY, so at a playhead with a
//      fraction (every x.5 s tick, every drag) they added up to one second less than the book:
//      "0:10" + "-23:17" = 23:27 under a "Listen Now 23:28". The two labels also changed half a
//      second apart. Remaining is now the WHOLE total minus the WHOLE elapsed, so the pair always
//      sums to the total the page prints and both labels change on the same tick.
//   2. Past an hour the page printed "62:10" while the player printed "1:02:10". Every label
//      now switches to H:MM:SS at one hour.
//   3. `Int(_:)` traps on NaN / infinity, and a duration comes from a media file or the server.
//      The mini player and an article chip called it bare.
//

import Foundation

nonisolated enum AudioClock {

    /// The whole seconds a label shows: the fraction dropped, NaN and infinity read as 0, and
    /// clamped to 0...99:59:59.
    static func wholeSeconds(_ time: TimeInterval) -> Int {
        time.isFinite ? Int(min(max(0, time), 359_999)) : 0
    }

    /// "M:SS" under an hour, "H:MM:SS" from an hour. Negative input reads as 0.
    static func label(seconds: Int) -> String {
        let total = min(max(0, seconds), 359_999)
        let hours = total / 3600
        let minutes = (total % 3600) / 60
        let secs = total % 60
        if hours > 0 {
            return String(format: "%d:%02d:%02d", hours, minutes, secs)
        }
        return String(format: "%d:%02d", minutes, secs)
    }

    static func label(_ time: TimeInterval) -> String {
        label(seconds: wholeSeconds(time))
    }

    /// The seconds a "remaining" label shows: the whole total minus the whole elapsed, never
    /// below 0. Elapsed + remaining is then always exactly the total the page shows.
    static func remainingSeconds(duration: TimeInterval, currentTime: TimeInterval) -> Int {
        max(0, wholeSeconds(duration) - wholeSeconds(currentTime))
    }
}
