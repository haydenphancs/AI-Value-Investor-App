//
//  ReviewPromptStore.swift
//  ios
//
//  Remembers good moments for `ReviewPromptPolicy`, and hands a moment to the screen underneath.
//
//  The moment and the ask happen on two different screens: the lesson or report is a cover, and the
//  prompt may only appear once that cover is gone. So the closing screen calls `noteMoment()`, and
//  the host's `onDismiss` calls `takeFreshMoment()`. Only the close and back buttons note one. A
//  cover taken down by anything else (Ask Cay AI, Run Again, Delete, a widget or push tap) leaves
//  nothing to take, so those can never lead to a prompt.
//

import Foundation
import OSLog

@MainActor
final class ReviewPromptStore {
    static let shared = ReviewPromptStore()

    private static let defaultsKey = "reviewPrompt.history"
    /// A cover takes well under a second to close. A moment with no host to take it (a report
    /// opened from a notification) goes stale instead of being credited to a later close.
    private static let freshness: TimeInterval = 5
    private let log = Logger(subsystem: "com.phan.caydex", category: "review-prompt")
    private let defaults: UserDefaults
    private var history = ReviewPromptHistory()
    private var freshSince: Date?

    private init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        guard let data = defaults.data(forKey: Self.defaultsKey) else { return }
        do {
            history = try JSONDecoder().decode(ReviewPromptHistory.self, from: data)
        } catch {
            log.error("review prompt history unreadable, starting over: \(String(describing: error), privacy: .public)")
        }
    }

    func noteMoment(now: Date = Date()) {
        history = ReviewPromptPolicy.recording(history, day: Self.day(now))
        freshSince = now
        save()
    }

    func takeFreshMoment(now: Date = Date()) -> Bool {
        defer { freshSince = nil }
        guard let since = freshSince else { return false }
        return abs(now.timeIntervalSince(since)) <= Self.freshness
    }

    /// True at most once per app version: a yes is recorded before it is returned.
    func claimAsk(now: Date = Date()) -> Bool {
        let version = AppInfo.appVersion
        guard ReviewPromptPolicy.shouldAsk(history, now: now, appVersion: version,
                                           source: InstallSourceStore.current) else { return false }
        history = ReviewPromptPolicy.asked(now: now, appVersion: version)
        save()
        log.info("asking iOS for the rating prompt (version \(version, privacy: .public))")
        return true
    }

    func clearForEndedSession() {
        history = ReviewPromptPolicy.endingSession(history)
        freshSince = nil
        save()
    }

    private func save() {
        do {
            defaults.set(try JSONEncoder().encode(history), forKey: Self.defaultsKey)
        } catch {
            log.error("review prompt history not saved: \(String(describing: error), privacy: .public)")
        }
    }

    private static func day(_ date: Date) -> String {
        let parts = Calendar(identifier: .gregorian).dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }
}
