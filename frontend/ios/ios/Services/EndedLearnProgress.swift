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
//  Each set is stored under the id of the account that owns it and given back to that account only. It
//  is never shown, merged or uploaded for anybody else, and it goes when the account is deleted.
//  Completions only: they are append-only, so giving old ones back cannot undo anything. Bookmarks and
//  Money Moves can be un-marked, and would come back from the dead.
//
//  ONE ENTRY PER ACCOUNT (2026-12-21). The device used to hold a single slot: a second account's session
//  end wrote over the first account's never-uploaded completions, and a second account's DELETION erased
//  them whoever owned them. Now each account keeps its own entry, up to `maxAccounts` per device (the
//  oldest session end goes first past that), and a deletion drops only the deleted account's.
//

import Foundation

@MainActor
enum EndedLearnProgress {
    /// userId → ["lessons": [String], "cores": [String], "at": seconds since 1970 of the session end].
    private static let key = "learn.endedSessionProgressByUser"
    /// The single slot used before 2026-12-21 ({user, lessons, cores}). Read into the map by `load()`,
    /// removed by the next `save(_:)`; never written again.
    private static let legacyKey = "learn.endedSessionProgress"
    /// Accounts kept on one device. Past it, the entry whose session ended longest ago goes first.
    static let maxAccounts = 4

    /// Call before the stores are reset. An unknown owner, or nothing finished, changes nothing: a second
    /// sign-out must not erase the first one's work. An entry already kept for this account is UNIONED,
    /// never replaced — completions are append-only.
    static func keep(for userId: String?) {
        let lessons = JourneyProgressStore.shared.completedTitles
        let cores = BookProgressStore.shared.completed
        guard let userId, !userId.isEmpty, !(lessons.isEmpty && cores.isEmpty) else { return }
        var all = load()
        let earlier = all[userId]
        all[userId] = Entry(
            lessons: lessons.union(earlier?.lessons ?? []),
            cores: cores.union(earlier?.cores ?? []),
            endedAt: Date().timeIntervalSince1970
        )
        save(all)
    }

    /// Give this account its own set back, before the stores sync. Used once. Every other account's
    /// entry stays untouched for its owner.
    static func restore(for userId: String) {
        var all = load()
        guard let saved = all.removeValue(forKey: userId) else { return }
        JourneyProgressStore.shared.restoreCompleted(saved.lessons)
        BookProgressStore.shared.restoreCompleted(saved.cores)
        save(all)
    }

    /// The account was deleted: its kept set goes with it (auth.md §7). Only ITS entry — another
    /// account's offline completions on this phone are not the deleted account's to erase.
    static func drop(for userId: String?) {
        guard let userId, !userId.isEmpty else { return }
        var all = load()
        guard all.removeValue(forKey: userId) != nil else { return }
        save(all)
    }

    // MARK: - Storage

    private struct Entry {
        let lessons: Set<String>
        let cores: Set<String>
        let endedAt: Double
    }

    /// The kept entries, the pre-2026-12-21 single slot folded in. A malformed row is skipped, never
    /// fatal: this is a best-effort keepsake, and one bad row must not cost the others.
    private static func load() -> [String: Entry] {
        let defaults = UserDefaults.standard
        var out: [String: Entry] = [:]
        for (user, value) in defaults.dictionary(forKey: key) ?? [:] {
            guard !user.isEmpty, let row = value as? [String: Any] else { continue }
            out[user] = Entry(
                lessons: Set(row["lessons"] as? [String] ?? []),
                cores: Set(row["cores"] as? [String] ?? []),
                endedAt: row["at"] as? Double ?? 0
            )
        }
        if let legacy = defaults.dictionary(forKey: legacyKey),
           let user = legacy["user"] as? String, !user.isEmpty {
            let earlier = out[user]
            out[user] = Entry(
                lessons: Set(legacy["lessons"] as? [String] ?? []).union(earlier?.lessons ?? []),
                cores: Set(legacy["cores"] as? [String] ?? []).union(earlier?.cores ?? []),
                endedAt: earlier?.endedAt ?? 0
            )
        }
        return out
    }

    private static func save(_ all: [String: Entry]) {
        let defaults = UserDefaults.standard
        let newest = all.sorted { $0.value.endedAt > $1.value.endedAt }.prefix(maxAccounts)
        if newest.count < all.count {
            print("[EndedLearnProgress] \(all.count - newest.count) older account(s) past \(maxAccounts) dropped from this device")
        }
        var stored: [String: Any] = [:]
        for (user, entry) in newest {
            stored[user] = [
                "lessons": Array(entry.lessons),
                "cores": Array(entry.cores),
                "at": entry.endedAt,
            ] as [String: Any]
        }
        if stored.isEmpty {
            defaults.removeObject(forKey: key)
        } else {
            defaults.set(stored, forKey: key)
        }
        defaults.removeObject(forKey: legacyKey)   // folded into the map by `load()`
    }
}
