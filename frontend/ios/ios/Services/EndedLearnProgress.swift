//
//  EndedLearnProgress.swift
//  ios
//
//  Lessons and book cores finished OFFLINE, kept for the account that finished them when its session
//  ends before they reached the server.
//
//  Both stores keep their completions on the phone under a key with no user id, so a session end must
//  empty them (auth.md §7), or the next account inherits them. But a completion whose upload failed
//  existed nowhere else: a learner who finished three lessons on a plane and whose sign-in had expired
//  by landing lost all three for good.
//
//  The set is stored with the id of the account that owns it and given back to that account only. It
//  is never shown, merged or uploaded for anybody else, and it goes when the account is deleted.
//  Completions only: they are append-only, so giving old ones back cannot undo anything. Bookmarks and
//  Money Moves can be un-marked, and would come back from the dead.
//

import Foundation

@MainActor
enum EndedLearnProgress {
    private static let key = "learn.endedSessionProgress"

    /// Call before the stores are reset. An unknown owner, or nothing finished, keeps what is there:
    /// a second sign-out must not erase the first one's work.
    static func keep(for userId: String?) {
        let lessons = JourneyProgressStore.shared.completedTitles
        let cores = BookProgressStore.shared.completed
        guard let userId, !userId.isEmpty, !(lessons.isEmpty && cores.isEmpty) else { return }
        UserDefaults.standard.set(
            ["user": userId, "lessons": Array(lessons), "cores": Array(cores)] as [String: Any], forKey: key)
    }

    /// Give the set back to its owner, before the stores sync. Used once. Another account's set stays
    /// untouched for its owner, until a newer session end replaces it.
    static func restore(for userId: String) {
        guard let saved = UserDefaults.standard.dictionary(forKey: key),
              saved["user"] as? String == userId else { return }
        JourneyProgressStore.shared.restoreCompleted(Set(saved["lessons"] as? [String] ?? []))
        BookProgressStore.shared.restoreCompleted(Set(saved["cores"] as? [String] ?? []))
        drop()
    }

    static func drop() {
        UserDefaults.standard.removeObject(forKey: key)
    }
}
