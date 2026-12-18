//
//  ReviewPromptPolicy.swift
//  ios
//
//  WHEN the app may ask for an App Store rating on its own, as a pure decision.
//
//  ⚠️ FOUNDATION ONLY. There is no XCTest target, so `backend/tests/test_ios_review_prompt.py`
//  pipes this file into `xcrun swift -` and executes it.
//
//  The "Rate the App" row in Settings is a different thing: there the PERSON asked, so it opens
//  the App Store's review page (`InstallSourcePolicy.rateAction`). Here the APP picks the moment,
//  and Apple's own prompt is the only thing it may show: no "do you like the app?" question first,
//  and never a reward for rating.
//
//  iOS shows the prompt at most three times in 365 days and never says whether it did, so each ask
//  is worth spending well: after a finished lesson or a read report, never at launch, never in the
//  middle of something, never twice on one version.
//

import Foundation

/// What this phone remembers. Counts and dates only: no lesson, no ticker, no account.
struct ReviewPromptHistory: Codable, Equatable {
    /// Good moments so far: a lesson finished, a research report read.
    var moments: Int = 0
    /// The different calendar days those fell on, as "yyyy-MM-dd". Never more than `requiredDays`.
    var days: [String] = []
    var lastAskedAt: Date?
    var lastAskedVersion: String?
}

enum ReviewPromptPolicy {

    static let requiredMoments = 3
    static let requiredDays = 2
    /// Three asks a year is iOS's own limit; this spreads ours out instead of using them up.
    static let minimumGap: TimeInterval = 120 * 24 * 60 * 60
    /// A report closed sooner than this was glanced at, not read.
    static let reportReadSeconds: TimeInterval = 30

    static func recording(_ history: ReviewPromptHistory, day: String) -> ReviewPromptHistory {
        var next = history
        // Capped: past the requirement the number says nothing more.
        next.moments = min(max(history.moments, 0) + 1, requiredMoments)
        if !next.days.contains(day), next.days.count < requiredDays { next.days.append(day) }
        return next
    }

    static func shouldAsk(_ history: ReviewPromptHistory,
                          now: Date,
                          appVersion: String,
                          source: InstallSource?) -> Bool {
        // Only a KNOWN App Store install: TestFlight never shows the prompt, and an ask that
        // cannot appear must not use up this version's one chance.
        guard source == .appStore else { return false }
        guard history.moments >= requiredMoments, history.days.count >= requiredDays else { return false }
        guard history.lastAskedVersion != appVersion else { return false }
        guard let last = history.lastAskedAt else { return true }
        // A clock set back gives a negative gap, which is below the minimum: wait.
        return now.timeIntervalSince(last) >= minimumGap
    }

    /// The moments start over, so the next ask is earned again.
    static func asked(now: Date, appVersion: String) -> ReviewPromptHistory {
        ReviewPromptHistory(lastAskedAt: now, lastAskedVersion: appVersion)
    }

    /// Sign-out: what the person did goes, when this phone was last asked stays.
    static func endingSession(_ history: ReviewPromptHistory) -> ReviewPromptHistory {
        ReviewPromptHistory(lastAskedAt: history.lastAskedAt, lastAskedVersion: history.lastAskedVersion)
    }

    static func wasRead(openedAt: Date?, closedAt: Date) -> Bool {
        guard let openedAt else { return false }
        return closedAt.timeIntervalSince(openedAt) >= reportReadSeconds
    }
}
