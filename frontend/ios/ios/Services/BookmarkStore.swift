//
//  BookmarkStore.swift
//  ios
//
//  Single source of truth for book bookmarks. Mirrors BookProgressStore: a local UserDefaults
//  cache (instant + offline) that writes through to the backend (GET/POST/DELETE
//  /api/v1/learn/bookmarks). On hydrate the server's list is adopted, except for this device's own
//  unconfirmed writes (`pendingAdds` / `pendingRemovals`), so bookmarks survive reinstall and sync
//  across devices without ever losing a local write or undoing one made on another device.
//
//  Bookmarks are keyed by book TITLE — the only stable id shared by LibraryBook, EducationBook,
//  and SearchBookItem (their `id` is a regenerated UUID; only LibraryBook has curriculumOrder).
//  So bookmarking a book on any surface (Library card, Learn "AI-Enabled Books" card, Search,
//  detail header) reflects everywhere that observes this store.
//
//  EXACTLY ONE book is bookmarked at a time: bookmarking a book displaces whatever was bookmarked
//  before. The bookmark is the "the book I'm reading" marker the Book Library hero card resumes
//  from, and that card can only point at one book — a second bookmark made it ambiguous. The
//  storage stays a most-recent-first LIST rather than a single string so extras arriving from an
//  older build or another device can be collapsed rather than silently ignored.
//

import Foundation
import Combine

@MainActor
final class BookmarkStore: ObservableObject {
    static let shared = BookmarkStore()

    /// Bookmarked book titles, most-recent-first (head = latest bookmarked).
    @Published private(set) var bookmarkedTitles: [String] = []

    /// Titles the user un-bookmarked whose backend DELETE hasn't confirmed yet. hydrate()'s
    /// union-merge would otherwise resurrect a just-removed bookmark the moment the GET races ahead
    /// of (or the device is offline for) the DELETE — the book silently reappears bookmarked against
    /// the user's tap. Persisted so an offline removal survives relaunch; cleared once the DELETE
    /// confirms (or the user re-bookmarks). Unlike BookProgressStore, bookmarks are removable, so a
    /// plain union is unsafe here.
    private var pendingRemovals: Set<String> = []

    /// Bookmarked titles whose POST the server has not confirmed. The ONLY titles `merge` keeps
    /// against a server list that lacks them, and the only ones `pushUnsynced` re-POSTs. Treating
    /// every title the server lacks as unsynced instead let a second phone undo a bookmark changed
    /// or removed on the first, and delete the newer one server-side. Persisted so an offline add
    /// survives relaunch.
    private var pendingAdds: Set<String> = []

    /// True until the first successful GET after updating from a build that had no `pendingAdds`:
    /// the title saved then may be an offline add nobody recorded as one. See `seedLegacyAdds`.
    private var needsLegacySeed = false

    /// Monotonic counter of LOCAL writes (a toggle, or a pending add / tombstone retiring once its
    /// request confirms). Every request snapshots it before awaiting; a response carrying a stale
    /// snapshot describes the server as it was BEFORE that write and must not be merged. Without
    /// this, a hydrate GET issued before an un-bookmark can land after the DELETE confirmed and
    /// cleared the tombstone, resurrecting the title with no tombstone left to filter it; and one
    /// issued before an add can land after its POST confirmed, dropping the bookmark just made.
    private var localVersion: UInt64 = 0

    /// Titles with a POST/DELETE queued or in flight, counted. Read only when a GET retires pending
    /// writes: one that predates such a write proves nothing about that title.
    private var inFlightPushes: [String: Int] = [:]

    /// Tail of the write queue (see `enqueueWrite`).
    private var writeChain: Task<Void, Never>?

    private static let defaultsKey = "bookLibrary.bookmarkedTitles"
    private static let pendingRemovalsKey = "bookLibrary.pendingRemovedBookmarks"
    private static let pendingAddsKey = "bookLibrary.pendingAddedBookmarks"
    private static let pendingAddsSeededKey = "bookLibrary.pendingAddedBookmarksSeeded"
    private let apiClient: APIClient

    private init(apiClient: APIClient = .shared) {
        self.apiClient = apiClient
        bookmarkedTitles = UserDefaults.standard.stringArray(forKey: Self.defaultsKey) ?? []
        pendingRemovals = Set(UserDefaults.standard.stringArray(forKey: Self.pendingRemovalsKey) ?? [])
        pendingAdds = Set(UserDefaults.standard.stringArray(forKey: Self.pendingAddsKey) ?? [])
        needsLegacySeed = !bookmarkedTitles.isEmpty
            && !UserDefaults.standard.bool(forKey: Self.pendingAddsSeededKey)
        // Retired with the reconcile pins; nothing reads it, and it outlived a sign-out.
        UserDefaults.standard.removeObject(forKey: "bookLibrary.reconciledBookmarks")
        // An install made before the one-at-a-time rule still has several saved. Collapse on the
        // spot (purely local — the tombstones this leaves behind are what `hydrate` turns into the
        // server-side DELETEs), so the UI never renders two filled bookmarks even for one frame.
        collapseToSingleBookmark()
    }

    // MARK: - Reads

    func isBookmarked(_ title: String) -> Bool {
        bookmarkedTitles.contains(title)
    }

    /// The bookmarked book — there is at most one (the Book Library hero card resumes this), or nil.
    var mostRecent: String? { bookmarkedTitles.first }

    // MARK: - Writes

    /// Add or remove a bookmark. Updates locally first (instant), then pushes to the backend.
    ///
    /// **Exactly one book can be bookmarked at a time** — bookmarking a book un-bookmarks whatever
    /// else was bookmarked, on every surface at once (Library card, Learn card, Search, the detail
    /// hero and its sticky header), because they all route through here. The bookmark is the "one
    /// book I'm reading" marker the Book Library hero card resumes from, so a second one made that
    /// card ambiguous — it could only ever point at one of them.
    func toggle(_ title: String) {
        let t = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        needsLegacySeed = false   // either branch replaces whatever the old build had saved
        if bookmarkedTitles.contains(t) {
            bookmarkedTitles.removeAll { $0 == t }
            pendingAdds.remove(t)
            pendingRemovals.insert(t)           // tombstone until the DELETE confirms
            bumpLocalVersion()                  // invalidates any response already in flight
            persistLocal()
            enqueueWrite(t) { await self.pushRemove(t) }
        } else {
            // Everything currently bookmarked is displaced by this tap. They get the SAME tombstone
            // treatment as an explicit un-bookmark, so a hydrate racing these DELETEs can't
            // resurrect them and `pushUnsynced` retries any DELETE that fails offline.
            let displaced = bookmarkedTitles.filter { $0 != t }
            bookmarkedTitles = [t]
            pendingAdds = [t]
            pendingRemovals.formUnion(displaced)
            pendingRemovals.remove(t)           // re-bookmarking supersedes any pending removal
            bumpLocalVersion()
            persistLocal()
            // Add first: it is the user's intent, and it must land even if a DELETE fails. The
            // response can't resurrect the displaced titles — `merge` filters tombstones.
            enqueueWrite(t) { await self.pushAdd(t) }
            for old in displaced {
                enqueueWrite(old) { await self.pushRemove(old) }
            }
        }
    }

    /// Collapse a multi-bookmark list down to the single most-recent one, tombstoning the rest.
    ///
    /// Needed because "one at a time" is a NEW rule: installs that predate it (and any device still
    /// running the old build, or a stale server row) carry several bookmarks, and without this they
    /// would keep rendering several filled bookmark icons forever. Tombstoning rather than plain
    /// dropping is what makes the cleanup durable — `pushUnsynced` sees each tombstone still present
    /// server-side on the next hydrate and retries its DELETE, so the extras don't come back.
    ///
    /// - Returns: true when it changed something (so callers can skip a redundant persist).
    @discardableResult
    private func collapseToSingleBookmark() -> Bool {
        guard bookmarkedTitles.count > 1 else { return false }
        let keep = bookmarkedTitles[0]          // most-recent-first, so the head is the live one
        let displaced = bookmarkedTitles.dropFirst()
        bookmarkedTitles = [keep]
        pendingRemovals.formUnion(displaced)
        pendingAdds.formIntersection(bookmarkedTitles)
        bumpLocalVersion()
        persistLocal()
        print("[BookmarkStore] collapsed \(displaced.count) extra bookmark(s) — one book at a time")
        return true
    }

    /// Drop every bookmark this device holds locally.
    ///
    /// Called on SIGN-OUT (see `AppState.signOut`). These bookmarks are device-global — the
    /// defaults keys carry no user id — so leaving them in place let the next account to sign in
    /// on this device see them in its own view AND, via `pushUnsynced`, POST them into that
    /// account server-side. Clearing costs a signed-in user nothing: `hydrate()` refills from
    /// their own rows on the next Learn open.
    ///
    /// Tombstones and pending adds are cleared too — they are the PREVIOUS account's writes, so
    /// applying them to the next one would suppress its real bookmarks or push a stranger's.
    func reset() {
        // Drop the queue even when nothing is stored: a stalled request of the previous account
        // would otherwise hold up the next account's first write until it times out.
        writeChain = nil
        guard !bookmarkedTitles.isEmpty || !pendingRemovals.isEmpty || !pendingAdds.isEmpty
                || needsLegacySeed
        else { return }
        bookmarkedTitles.removeAll()
        pendingRemovals.removeAll()
        pendingAdds.removeAll()
        needsLegacySeed = false
        bumpLocalVersion()   // any hydrate/push already in flight must not re-fill what was cleared
        persistLocal()
    }

    /// Called for every local write, so an in-flight request can tell its snapshot went stale.
    private func bumpLocalVersion() { localVersion &+= 1 }

    // MARK: - Backend sync (best-effort; the local cache is the source of truth)

    /// The hydrate currently in flight, if any. Concurrent callers JOIN it.
    ///
    /// Two independent triggers hydrate this store on a signed-in launch —
    /// `AppState.hydrateLearnStores()` from the auth fan-out and the Wiser screen's own
    /// `.task` — and both are legitimate: the Wiser tab must work for a guest, who never
    /// reaches the fan-out. The `localVersion` / `LearnIdentityEpoch` checks below guard the
    /// MERGE, not the REQUEST, so without this both went out and this store's endpoint was
    /// fetched twice per launch.
    private var hydrateTask: Task<Void, Never>?

    /// The identity `hydrateTask` loads for. Joining a previous account's task would return with
    /// nothing loaded for this one, because its response is discarded.
    private var hydrateEpoch: UInt64?

    /// Pull the server's bookmarks and merge them in. Call when the Library / Learn screen opens.
    func hydrate() async {
        let epoch = LearnIdentityEpoch.current
        if let running = hydrateTask, !running.isCancelled, hydrateEpoch == epoch {
            await running.value
            return
        }
        let task = Task { [weak self] in
            guard let self else { return }
            await self.performHydrate()
            // Cleared HERE, as the task's own last act, rather than after `await
            // task.value` below. Between a task finishing and its awaiting caller
            // being resumed, a THIRD caller can run and observe a completed-but-still
            // -registered task: it would "join" something already done and return
            // instantly without ever loading. That is a silently skipped refresh —
            // and for `handleIdentityChange` it would mean adopting a load that
            // completed under the PREVIOUS identity.
            // Only while the slot is still ours: a newer identity may have registered its own.
            if self.hydrateEpoch == epoch { self.hydrateTask = nil }
        }
        hydrateTask = task
        hydrateEpoch = epoch
        await task.value
    }

    private func performHydrate() async {
        let token = localVersion
        let epoch = LearnIdentityEpoch.current
        do {
            let resp = try await apiClient.request(
                endpoint: .getBookBookmarks,
                responseType: BookmarkListResponse.self
            )
            // The ACCOUNT changed while this was in flight (sign-out / switch). `localVersion`
            // cannot see that — each account starts from its own local state — so check the
            // identity epoch too, or the previous user's saved books get merged in and then
            // pushed into the new account.
            guard epoch == LearnIdentityEpoch.current else {
                print("[BookmarkStore] discarded a hydrate from a previous identity")
                return
            }
            // A local write (un-bookmark, or a DELETE confirming and retiring its tombstone) landed
            // while this GET was in flight, so the response describes a PRE-write server state.
            // Merging it would put back what the user just removed, or drop what they just added.
            // Drop it; the next hydrate is authoritative.
            guard token == localVersion else {
                print("[BookmarkStore] discarded a stale hydrate — a local write raced the GET")
                return
            }
            let remote = Set(resp.bookmarks)
            seedLegacyAdds(remote: resp.bookmarks)
            merge(resp.bookmarks)
            retireConfirmedWrites(remote: remote)
            // `merge` above already collapsed any extras the server handed back (rows written
            // before the one-at-a-time rule, or by a device still on the old build) into tombstones.
            // They survive retireConfirmedWrites — it only retires tombstones the server does NOT
            // have — so pushUnsynced picks them up as `staleTombstones` and DELETEs them right here,
            // rather than leaving the cleanup to some later hydrate.
            await pushUnsynced(remote: remote)
        } catch {
            // Offline or signed out: keep whatever is local — but a decode/contract or 5xx failure
            // silently hides synced bookmarks, so surface it (stays quiet on routine offline).
            let appError = AppError.from(error)
            if !appError.isExpectedOffline {
                print("[BookmarkStore] hydrate failed [\(appError.title)]: \(appError.message) — raw: \(error)")
                if appError.isReportableBackgroundFailure(raw: error) {
                    Analytics.shared.trackBackgroundFailureOnce(op: "book_bookmark_hydrate", code: appError.analyticsCode)
                }
            }
        }
    }

    /// Adopt the list saved by a build that had no `pendingAdds`, once.
    ///
    /// That build never recorded whether a title had synced. If the server has some other bookmark
    /// this device never removed, that one is newer or was made elsewhere, and wins. If it has
    /// none, the local title is treated as an offline add and pushed, so it is not lost (the cost:
    /// a bookmark removed on another phone before the update can come back one last time).
    private func seedLegacyAdds(remote: [String]) {
        guard needsLegacySeed else { return }
        needsLegacySeed = false
        if remote.allSatisfy({ pendingRemovals.contains($0) }) {
            pendingAdds.formUnion(bookmarkedTitles)
        }
        persistLocal()
    }

    /// Re-push this device's unconfirmed adds, and retry removals whose DELETE never confirmed.
    ///
    /// Without this, a bookmark whose POST failed was LOST FOREVER: `toggle` on an
    /// already-bookmarked title takes the REMOVE branch, so the failed add could never be
    /// re-pushed. Bookmark offline, reinstall, gone.
    private func pushUnsynced(remote: Set<String>) async {
        let unsyncedAdds = bookmarkedTitles.filter { pendingAdds.contains($0) && !remote.contains($0) }
        // A tombstone the server STILL has means the DELETE never landed; retry it.
        let staleTombstones = pendingRemovals.intersection(remote)

        // Identity guard on the WRITE side — see BookProgressStore.pushUnsynced. Both loops
        // below are awaited network batches, and an account switch partway through wrote the
        // previous user's bookmarks into the new account.
        let epoch = LearnIdentityEpoch.current

        if !unsyncedAdds.isEmpty {
            print("[BookmarkStore] re-pushing \(unsyncedAdds.count) unsynced bookmark(s)")
            for key in unsyncedAdds {
                guard epoch == LearnIdentityEpoch.current else {
                    print("[BookmarkStore] abandoned a reconcile push from a previous identity")
                    return
                }
                await enqueueWrite(key) { await self.pushAdd(key) }.value
            }
        }
        if !staleTombstones.isEmpty {
            print("[BookmarkStore] retrying \(staleTombstones.count) unconfirmed removal(s)")
            for key in staleTombstones.sorted().prefix(Self.maxReconcilePushes) {
                guard epoch == LearnIdentityEpoch.current else {
                    print("[BookmarkStore] abandoned a tombstone retry from a previous identity")
                    return
                }
                await enqueueWrite(key) { await self.pushRemove(key) }.value
            }
        }
    }

    private static let maxReconcilePushes = 25

    /// Retire the pending writes this GET proves the server already has. `pushUnsynced` only ever
    /// retries a tombstone the server STILL holds, so a title whose DELETE failed offline before its
    /// add had ever synced kept its tombstone forever — permanently filtering that title out of
    /// every merge, including a legitimate re-bookmark made later on another device. In the same
    /// way, an add whose POST landed but whose response was lost is confirmed by being listed.
    /// Titles with a write still in flight are left alone: this GET may predate that write.
    private func retireConfirmedWrites(remote: Set<String>) {
        let removed = pendingRemovals.filter { !remote.contains($0) && inFlightPushes[$0] == nil }
        let added = pendingAdds.filter { remote.contains($0) && inFlightPushes[$0] == nil }
        guard !removed.isEmpty || !added.isEmpty else { return }
        pendingRemovals.subtract(removed)
        pendingAdds.subtract(added)
        persistLocal()
    }

    /// Run `write` once every earlier write has finished, so two quick taps reach the server in the
    /// order they were made. As independent tasks, a DELETE could overtake its POST and leave the
    /// server holding the opposite of the last tap. Dropped if the account changes before its turn.
    ///
    /// Counted in flight from HERE, not from when the request starts: in that gap a hydrate would
    /// otherwise see a removed title absent server-side and retire its tombstone early.
    /// Never call this from inside a `write` and await the result: it would wait on itself.
    @discardableResult
    private func enqueueWrite(
        _ key: String, _ write: @escaping @MainActor () async -> Void
    ) -> Task<Void, Never> {
        let previous = writeChain
        let epoch = LearnIdentityEpoch.current
        beginPush(key)
        let task = Task {
            if let previous { await previous.value }
            if epoch == LearnIdentityEpoch.current { await write() }
            self.endPush(key)
        }
        writeChain = task
        return task
    }

    private func beginPush(_ key: String) { inFlightPushes[key, default: 0] += 1 }

    private func endPush(_ key: String) {
        guard let count = inFlightPushes[key] else { return }
        if count <= 1 { inFlightPushes.removeValue(forKey: key) } else { inFlightPushes[key] = count - 1 }
    }

    private func pushAdd(_ key: String) async {
        // Un-bookmarked, or already confirmed, while this waited its turn.
        guard pendingAdds.contains(key) else { return }
        let token = localVersion
        let epoch = LearnIdentityEpoch.current
        do {
            let resp = try await apiClient.request(
                endpoint: .addBookBookmark(key: key),
                responseType: BookmarkListResponse.self
            )
            // TWO guards, answering different questions. `localVersion` catches a local toggle
            // racing this POST; it cannot see the ACCOUNT changing underneath, because each
            // identity starts from its own local state.
            guard epoch == LearnIdentityEpoch.current else { return }
            if token == localVersion { merge(resp.bookmarks) }
            // Confirmed only by being LISTED, never by a bare 2xx: a failed insert has been
            // answered 200. Retired after the merge, like a tombstone in `pushRemove`.
            guard resp.bookmarks.contains(key) else {
                print("[BookmarkStore] add for \(key) answered 200 without it — will retry")
                Analytics.shared.trackBackgroundFailureOnce(op: "book_bookmark_push", code: "missing_in_answer")
                return
            }
            if pendingAdds.remove(key) != nil {
                bumpLocalVersion()   // a GET issued earlier predates this add; it must not merge
                persistLocal()
            }
        } catch {
            // Non-fatal: stays in the local cache and `pushUnsynced` retries on the next hydrate.
            let appError = AppError.from(error)
            if !appError.isExpectedOffline {
                print("[BookmarkStore] add failed for \(key) [\(appError.title)]: \(appError.message)")
                if appError.isReportableBackgroundFailure(raw: error) {
                    Analytics.shared.trackBackgroundFailureOnce(op: "book_bookmark_push", code: appError.analyticsCode)
                }
            }
        }
    }

    private func pushRemove(_ key: String) async {
        // Re-bookmarked, or already confirmed, while this waited its turn.
        guard pendingRemovals.contains(key) else { return }
        let token = localVersion
        let epoch = LearnIdentityEpoch.current
        do {
            let resp = try await apiClient.request(
                endpoint: .removeBookBookmark(key: key),
                responseType: BookmarkListResponse.self
            )
            // Identity moved while this was in flight → the response is the previous account's
            // list. Bail before touching either the store or the tombstone.
            guard epoch == LearnIdentityEpoch.current else { return }
            // Merge BEFORE retiring the tombstone: while `key` is still tombstoned the merge cannot
            // resurrect it, and retiring the tombstone is itself a local write that would
            // invalidate this very token.
            if token == localVersion { merge(resp.bookmarks) }
            if pendingRemovals.remove(key) != nil {   // DELETE confirmed → the title is gone server-side
                bumpLocalVersion()                    // any GET issued earlier predates this; it must not merge
                persistLocal()
            }
        } catch {
            // Stays tombstoned (pendingRemovals) so a racing/next hydrate() can't resurrect it;
            // `pushUnsynced` retries the DELETE on the next hydrate.
            let appError = AppError.from(error)
            if !appError.isExpectedOffline {
                print("[BookmarkStore] remove failed for \(key) [\(appError.title)]: \(appError.message)")
                if appError.isReportableBackgroundFailure(raw: error) {
                    Analytics.shared.trackBackgroundFailureOnce(op: "book_bookmark_remove", code: appError.analyticsCode)
                }
            }
        }
    }

    /// Adopt the server's list, except for this device's own unconfirmed writes: titles in
    /// `pendingRemovals` stay out until their DELETE confirms, and titles in `pendingAdds` stay in,
    /// ahead of the rest because they are this user's latest tap. A confirmed local title the
    /// server no longer lists was removed on another device, so it goes.
    private func merge(_ remote: [String]) {
        let effectiveRemote = remote.filter { !pendingRemovals.contains($0) }
        let pendingLocal = bookmarkedTitles.filter { pendingAdds.contains($0) }
        let merged = pendingLocal + effectiveRemote.filter { !pendingLocal.contains($0) }

        // Collapse on BOTH paths, including "nothing changed" — the list can already have been
        // multi-valued before this response arrived. This is the single funnel every server→local
        // reconciliation passes through (hydrate, pushAdd, pushRemove), so enforcing one-at-a-time
        // here is what stops a second bookmark leaking in from another device between hydrates:
        // toggling A while the server still holds C would otherwise merge to [A, C] and sit there
        // until the next hydrate.
        guard merged != bookmarkedTitles else {
            collapseToSingleBookmark()
            return
        }
        bookmarkedTitles = merged
        persistLocal()
        collapseToSingleBookmark()
    }

    private func persistLocal() {
        UserDefaults.standard.set(bookmarkedTitles, forKey: Self.defaultsKey)
        UserDefaults.standard.set(Array(pendingRemovals), forKey: Self.pendingRemovalsKey)
        UserDefaults.standard.set(Array(pendingAdds), forKey: Self.pendingAddsKey)
        UserDefaults.standard.set(!needsLegacySeed, forKey: Self.pendingAddsSeededKey)
    }
}

// MARK: - DTO

/// Backend bookmark list response: `{ "bookmarks": [title, ...] }`, most-recent-first.
struct BookmarkListResponse: nonisolated Decodable {
    let bookmarks: [String]
}
