//
//  MoneyMoveBookmarkStore.swift
//  ios
//
//  The ONE saved Money Move topic. Account-synced through
//  GET/PUT/DELETE /api/v1/learn/money-move-bookmark, with a local UserDefaults cache in front so
//  the row renders instantly and keeps working offline.
//
//  Keyed by article `slug` — the canonical id, the same key MoneyMovesProgressStore uses, so a
//  saved topic and a completed one can never disagree about which article they mean. A placeholder
//  card carries an empty slug and is deliberately not saveable (see MoneyMovesDetailView).
//
//  WHY THIS IS NOT A SECOND BookmarkStore
//  --------------------------------------
//  BookmarkStore is longer because it reconciles an ordered LIST: per-title tombstones and pending
//  adds, in-flight counting, and a collapse pass retrofitting "one at a time" onto list storage.
//  None of that is needed here, because this resource is single-valued on the wire and the server
//  REPLACES: PUT wipes any other row for this user, so displacing the previous topic needs no
//  DELETE and no ordering ever has to be reconciled. That holds only once a PUT lands: see
//  `mayBeOnServer` for a save undone before it did.
//
//  What survives from that store is the part that is genuinely load-bearing:
//
//   * `needsPush` / `pendingRemovals` — the tombstone system collapsed to what one value needs.
//     While either is set, `hydrate` RE-PUSHES local instead of adopting the server's answer.
//     Without it, an un-bookmark made offline is resurrected by the next GET (the server still
//     has the row) and the user's explicit tap is silently reversed.
//   * `localVersion` — a response that was issued before a local write describes a pre-write
//     server, so merging it puts back what the user just changed.
//   * `LearnIdentityEpoch` — `localVersion` cannot see the ACCOUNT changing underneath a request,
//     because each identity starts from its own local state. Without this, the previous account's
//     bookmark is adopted and then pushed into the new one.
//
//  ⚠️ The defaults key carries no user id, so this store MUST be reset from
//  `AppState.discardDataForEndedSession()` — auth.md §7, the same rule the four Learn stores,
//  `WhaleService.followedWhaleIds` and `SearchHistoryStore` are all bound by.
//

import Combine
import Foundation
import OSLog

@MainActor
final class MoneyMoveBookmarkStore: ObservableObject {
    static let shared = MoneyMoveBookmarkStore()

    /// The saved topic's slug — at most one, ever. `nil` means nothing is saved.
    @Published private(set) var bookmarkedSlug: String?

    /// `bookmarkedSlug` holds a local value the server has not confirmed.
    private var needsPush = false

    /// Slugs to DELETE so the user's un-save holds, none confirmed yet. Kept separately from
    /// `bookmarkedSlug` because a removal has to remember WHICH slug to delete after the
    /// visible value is already gone.
    private var pendingRemovals: Set<String> = []

    /// Every slug the server may be holding: the last one it confirmed, plus each one sent since.
    /// An un-save must DELETE all of them. Deleting only the visible slug brought back the topic it
    /// had displaced whenever the displacing PUT never landed (save X over W offline, un-save X).
    private var mayBeOnServer: Set<String> = []

    /// Monotonic counter of local writes. Every request snapshots it before awaiting; a response
    /// carrying a stale snapshot predates that write and must not be adopted.
    private var localVersion: UInt64 = 0

    /// The hydrate currently in flight, if any. Concurrent callers JOIN it.
    private var hydrateTask: Task<Void, Never>?

    /// The identity `hydrateTask` loads for. Joining a previous account's task would return with
    /// nothing loaded for this one, because its response is discarded.
    private var hydrateEpoch: UInt64?

    /// Tail of the write queue (see `enqueuePush`).
    private var writeChain: Task<Void, Never>?

    private static let slugKey = "moneyMoves.bookmarkedSlug"
    private static let pendingRemovalsKey = "moneyMoves.pendingRemovedBookmarks"
    /// The single string an older build stored before `pendingRemovals`. Read once, then removed.
    private static let legacyPendingRemovalKey = "moneyMoves.pendingRemovedBookmark"
    private static let mayBeOnServerKey = "moneyMoves.bookmarksMaybeOnServer"
    private static let needsPushKey = "moneyMoves.bookmarkNeedsPush"
    /// `os.Logger`, not `print()` — CLAUDE.md bans `print()` in production code. The older stores
    /// in this folder predate that rule and should not be copied here.
    private static let log = Logger(subsystem: "com.phan.caydex", category: "money-move-bookmark")

    private let apiClient: APIClient
    private let defaults: UserDefaults

    init(apiClient: APIClient = .shared, defaults: UserDefaults = .standard) {
        self.apiClient = apiClient
        self.defaults = defaults
        let savedSlug = defaults.string(forKey: Self.slugKey)
        bookmarkedSlug = savedSlug
        pendingRemovals = Set(defaults.stringArray(forKey: Self.pendingRemovalsKey) ?? [])
        needsPush = defaults.bool(forKey: Self.needsPushKey)
        // No key yet (an older build's data): the saved topic is the only slug known to be there.
        let legacyHeld: [String] = savedSlug.map { [$0] } ?? []
        mayBeOnServer = Set(defaults.stringArray(forKey: Self.mayBeOnServerKey) ?? legacyHeld)
        if let legacy = defaults.string(forKey: Self.legacyPendingRemovalKey) {
            pendingRemovals.insert(legacy)
            mayBeOnServer.insert(legacy)
        }
    }

    // MARK: - Reads

    func isBookmarked(slug: String) -> Bool {
        !slug.isEmpty && bookmarkedSlug == slug
    }

    /// True while a local change is waiting on the network — `hydrate` must not overwrite it.
    private var hasUnsyncedWrite: Bool { needsPush || !pendingRemovals.isEmpty }

    // MARK: - Writes

    /// Save this topic, or clear it if it is already the saved one.
    ///
    /// **Exactly one topic is saved at a time.** Saving a new one displaces the old with no
    /// DELETE at all: the backend's PUT is replace-semantics, so the displaced row is gone by the
    /// time the response lands.
    func toggle(slug: String) {
        let s = slug.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.isEmpty else { return }

        if bookmarkedSlug == s {
            bookmarkedSlug = nil
            // Remember what to DELETE; blocks hydrate from resurrecting it. By name, never "delete
            // everything": another device may have saved a topic this one has not seen.
            pendingRemovals = mayBeOnServer.union([s])
            needsPush = false
        } else {
            bookmarkedSlug = s
            needsPush = true
            // Queued removals are superseded: the PUT below replaces every row for this user, so
            // the old slug is deleted server-side by the save itself. `mayBeOnServer` still
            // remembers them, in case this save is undone before that PUT lands.
            pendingRemovals = []
        }
        bumpLocalVersion()          // invalidates any response already in flight
        persistLocal()
        enqueuePush()
    }

    /// Drop the saved topic this device holds locally. Called on SIGN-OUT
    /// (`AppState.discardDataForEndedSession`).
    ///
    /// The defaults key carries no user id, so leaving it in place would let the next account to
    /// sign in on this device see the previous user's saved topic AND — via `pushUnsynced` — write
    /// it into their own rows. Costs a signed-in user nothing: `hydrate()` refills from their own
    /// row the next time the Money Moves screen opens.
    func reset() {
        // Drop the queue even when nothing is stored: a stalled request of the previous account
        // would otherwise hold up the next account's first save until it times out.
        writeChain = nil
        guard bookmarkedSlug != nil || hasUnsyncedWrite || !mayBeOnServer.isEmpty else { return }
        bookmarkedSlug = nil
        pendingRemovals = []
        mayBeOnServer = []
        needsPush = false
        bumpLocalVersion()   // any hydrate/push already in flight must not re-fill what was cleared
        persistLocal()
    }

    private func bumpLocalVersion() { localVersion &+= 1 }

    // MARK: - Backend sync (best-effort; the local cache is what the UI reads)

    /// Pull the server's saved topic. Call when the Money Moves screen opens.
    ///
    /// Single-flight: concurrent callers join the running task rather than issuing a second GET.
    func hydrate() async {
        let epoch = LearnIdentityEpoch.current
        if let running = hydrateTask, !running.isCancelled, hydrateEpoch == epoch {
            await running.value
            return
        }
        let task = Task { [weak self] in
            guard let self else { return }
            await self.performHydrate()
            // Cleared HERE, as the task's own last act, rather than after `await task.value`
            // below. Between a task finishing and its awaiting caller being resumed, a THIRD
            // caller can observe a completed-but-still-registered task: it would "join" something
            // already done and return instantly without ever loading. That is a silently skipped
            // refresh. (Same reasoning as BookmarkStore.hydrate.)
            // Only while the slot is still ours: a newer identity may have registered its own.
            if self.hydrateEpoch == epoch { self.hydrateTask = nil }
        }
        hydrateTask = task
        hydrateEpoch = epoch
        await task.value
    }

    private func performHydrate() async {
        // A local change is waiting on the network. Adopting the server's answer now would
        // reverse it — most damagingly for a removal, where the server still holds the row the
        // user cleared. Push local instead; the next hydrate reads back the settled value.
        if hasUnsyncedWrite {
            await enqueuePush().value
            return
        }

        let token = localVersion
        let epoch = LearnIdentityEpoch.current
        do {
            let resp = try await apiClient.request(
                endpoint: .getMoneyMoveBookmark,
                responseType: MoneyMoveBookmarkResponse.self
            )
            // The ACCOUNT changed while this was in flight (sign-out / switch). `localVersion`
            // cannot see that — each account starts from its own local state.
            guard epoch == LearnIdentityEpoch.current else {
                Self.log.info("discarded a hydrate from a previous identity")
                return
            }
            // A local write landed while this GET was in flight, so the response describes a
            // PRE-write server. Drop it; the next hydrate is authoritative.
            guard token == localVersion else {
                Self.log.info("discarded a stale hydrate — a local write raced the GET")
                return
            }
            noteServerHolds(resp.bookmark)
            adopt(resp.bookmark)
        } catch {
            // Offline or signed out: keep whatever is local. A decode/contract or 5xx failure
            // silently hides a synced bookmark, so surface it (quiet on routine offline).
            report(error, operation: "hydrate")
        }
    }

    /// Queue a push of whatever is unsynced when its turn comes. One at a time: as independent
    /// tasks, two taps could reach the server in either order and leave it holding the older
    /// choice, and two overlapping PUTs could each delete the other's row. Because the push reads
    /// the live state, a burst of taps collapses into its last one. Dropped if the account changes
    /// before its turn.
    @discardableResult
    private func enqueuePush() -> Task<Void, Never> {
        let previous = writeChain
        let epoch = LearnIdentityEpoch.current
        let task = Task {
            if let previous { await previous.value }
            guard epoch == LearnIdentityEpoch.current else { return }
            await self.pushUnsynced()
        }
        writeChain = task
        return task
    }

    /// Push whatever local change has not been confirmed. No-op when everything is in sync.
    /// Only `enqueuePush` may call this.
    private func pushUnsynced() async {
        if needsPush {
            guard let slug = bookmarkedSlug else {
                // Defensive: `toggle` cannot produce "needs push, nothing to push" — but a
                // partially-written defaults blob (killed mid-`persistLocal`) can restore one,
                // and left set it would block EVERY future hydrate from adopting the server's
                // value. Permanent silent staleness with no way back, so heal it here.
                needsPush = false
                persistLocal()
                return
            }
            await pushSet(slug)
        } else {
            let epoch = LearnIdentityEpoch.current
            for slug in pendingRemovals.sorted() {
                guard epoch == LearnIdentityEpoch.current else { return }
                // A save made while the previous DELETE ran superseded the rest.
                guard pendingRemovals.contains(slug) else { continue }
                await pushRemove(slug)
            }
        }
    }

    private func pushSet(_ slug: String) async {
        mayBeOnServer.insert(slug)   // before sending: a lost response does not mean a lost PUT
        persistLocal()
        let token = localVersion
        let epoch = LearnIdentityEpoch.current
        do {
            let resp = try await apiClient.request(
                endpoint: .setMoneyMoveBookmark(slug: slug),
                responseType: MoneyMoveBookmarkResponse.self
            )
            // TWO guards, answering different questions — see the type comment. Bail before
            // clearing `needsPush`, or a save that raced a sign-out is marked synced for the
            // wrong account and never retried for the right one.
            guard epoch == LearnIdentityEpoch.current, token == localVersion else { return }
            // A 2xx with nothing saved: another device's save or un-save ran at the same moment and
            // removed this row. Stay flagged, so the next hydrate saves it again.
            guard let saved = resp.bookmark else {
                Self.log.warning("save \(slug, privacy: .public) answered 2xx with nothing saved; will retry")
                return
            }
            needsPush = false
            noteServerHolds(saved)
            adopt(saved)
            persistLocal()
        } catch {
            // Stays flagged; the next hydrate retries. The backend surfaces its own failures
            // rather than answering 200, so a 2xx really does mean the row landed.
            report(error, operation: "save \(slug)")
        }
    }

    private func pushRemove(_ slug: String) async {
        let token = localVersion
        let epoch = LearnIdentityEpoch.current
        do {
            let resp = try await apiClient.request(
                endpoint: .removeMoneyMoveBookmark(slug: slug),
                responseType: MoneyMoveBookmarkResponse.self
            )
            guard epoch == LearnIdentityEpoch.current else { return }
            if token == localVersion { noteServerHolds(resp.bookmark) }
            // Another device's topic may be left in `resp.bookmark`. It is not shown here, right
            // after the user cleared theirs; the next hydrate adopts it.
            if pendingRemovals.remove(slug) != nil {
                bumpLocalVersion()   // any GET issued earlier predates this; it must not adopt
            }
            persistLocal()
        } catch {
            // Stays tombstoned so a racing hydrate can't resurrect it; retried on next hydrate.
            report(error, operation: "remove \(slug)")
        }
    }

    /// Record what an up-to-date response proves the server holds, and nothing else.
    private func noteServerHolds(_ remote: String?) {
        let held: Set<String> = remote.map { [$0] } ?? []
        guard mayBeOnServer != held else { return }
        mayBeOnServer = held
        persistLocal()
    }

    /// Take the server's value as our own, unless it is a slug the user just cleared.
    private func adopt(_ remote: String?) {
        if let remote, pendingRemovals.contains(remote) { return }
        guard bookmarkedSlug != remote else { return }
        bookmarkedSlug = remote
        persistLocal()
    }

    private func report(_ error: Error, operation: String) {
        let appError = AppError.from(error)
        guard !appError.isExpectedOffline else { return }
        Self.log.error(
            "\(operation, privacy: .public) failed [\(appError.title, privacy: .public)]: \(appError.message, privacy: .public)"
        )
    }

    private func persistLocal() {
        defaults.set(bookmarkedSlug, forKey: Self.slugKey)
        defaults.set(Array(pendingRemovals), forKey: Self.pendingRemovalsKey)
        defaults.removeObject(forKey: Self.legacyPendingRemovalKey)
        defaults.set(Array(mayBeOnServer), forKey: Self.mayBeOnServerKey)
        defaults.set(needsPush, forKey: Self.needsPushKey)
    }
}

// MARK: - DTO

/// Backend response: `{ "bookmark": "<slug>" | null }`. Single-valued, not a list — the Money
/// Moves screen shows exactly one saved topic.
struct MoneyMoveBookmarkResponse: nonisolated Decodable {
    let bookmark: String?
}
