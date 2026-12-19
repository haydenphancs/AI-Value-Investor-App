//
//  MoneyMovesProgressStore.swift
//  ios
//
//  Single source of truth for Money Moves article completion (which case studies the learner
//  has finished). Mirrors BookProgressStore: HYBRID persistence — a local UserDefaults cache
//  (instant + offline) that writes through to the backend
//  (GET/POST/DELETE /api/v1/learn/progress/money_move). On hydrate the server's set is adopted,
//  except for this device's own unconfirmed writes (`pendingCompleted` / `pendingUncompleted`), so
//  progress survives reinstall and syncs across devices without losing a local write. Not the
//  union BookProgressStore uses: a completion can be undone here, and a union brings it back.
//
//  Keyed by article `slug` (the canonical stable id; also the audio file key). A move is marked
//  complete when the learner reaches the end of the article or finishes its narration.
//

import Foundation
import Combine

@MainActor
final class MoneyMovesProgressStore: ObservableObject {
    static let shared = MoneyMovesProgressStore()

    /// Slugs of the articles the learner has completed.
    @Published private(set) var completed: Set<String> = []

    /// Slugs the user un-completed whose backend DELETE hasn't confirmed yet. hydrate()'s union-merge
    /// would otherwise resurrect a just-unmarked slug the moment the GET races ahead of (or the
    /// device is offline for) the DELETE — flipping the article back to "Completed" against the
    /// user's explicit tap. Persisted so an offline unmark survives relaunch; cleared once the
    /// DELETE confirms (or the user re-completes).
    private var pendingUncompleted: Set<String> = []

    /// Completed slugs whose POST the server has not confirmed. The ONLY slugs a hydrate keeps when
    /// the server lacks them, and the only ones `pushUnsynced` re-POSTs. Treating every slug the
    /// server lacks as unsynced instead let a second phone re-complete an article the user had
    /// un-marked on the first. Persisted so an offline completion survives relaunch.
    private var pendingCompleted: Set<String> = []

    /// True until the first successful GET after updating from a build that had no
    /// `pendingCompleted`: what was saved then may hold offline completions. See `seedLegacyPending`.
    private var needsLegacySeed = false

    /// Monotonic counter of LOCAL writes (a mark/unmark/reset, or a pending write retiring once its
    /// request confirms). Every request snapshots it before awaiting; a response carrying a stale
    /// snapshot describes the server as it was BEFORE that write and must not be merged. Without
    /// this, a hydrate GET issued before an un-mark can land after the DELETE confirmed and cleared
    /// the tombstone, re-completing the article with no tombstone left to filter it; and one issued
    /// before a completion can land after its POST confirmed, dropping the completion just made.
    private var localVersion: UInt64 = 0

    /// Slugs with a POST/DELETE queued or in flight, counted. Read only when a GET retires pending
    /// writes: one that predates such a write proves nothing about that slug.
    private var inFlightPushes: [String: Int] = [:]

    /// Tail of the write queue (see `enqueueWrite`).
    private var writeChain: Task<Void, Never>?

    private static let defaultsKey = "moneyMoves.completedSlugs"
    private static let pendingKey = "moneyMoves.pendingUncompletedSlugs"
    private static let pendingCompletedKey = "moneyMoves.pendingCompletedSlugs"
    private static let pendingCompletedSeededKey = "moneyMoves.pendingCompletedSlugsSeeded"
    private static let contentType = "money_move"
    private let apiClient: APIClient

    private init(apiClient: APIClient = .shared) {
        self.apiClient = apiClient
        completed = Set(UserDefaults.standard.stringArray(forKey: Self.defaultsKey) ?? [])
        pendingUncompleted = Set(UserDefaults.standard.stringArray(forKey: Self.pendingKey) ?? [])
        pendingCompleted = Set(UserDefaults.standard.stringArray(forKey: Self.pendingCompletedKey) ?? [])
        needsLegacySeed = !completed.isEmpty
            && !UserDefaults.standard.bool(forKey: Self.pendingCompletedSeededKey)
    }

    // MARK: - Reads
    func isCompleted(slug: String) -> Bool {
        !slug.isEmpty && completed.contains(slug)
    }

    var completedCount: Int { completed.count }

    // MARK: - Writes

    /// Record a finished article. Idempotent; persists locally and pushes to the backend.
    func markCompleted(slug: String) {
        let s = slug.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.isEmpty, !completed.contains(s) else { return }
        // Inside the idempotence guard: once per article ever, not per re-open.
        Analytics.shared.track(.lessonCompleted, ["kind": .string("money_move")])
        completed.insert(s)
        pendingCompleted.insert(s)
        pendingUncompleted.remove(s)   // re-completing supersedes any pending un-completion tombstone
        bumpLocalVersion()             // invalidates any response already in flight
        persistLocal()
        enqueueWrite(s) { await self.pushCompletion(s) }
    }

    /// Un-mark an article (the article-end toggle's "undo"). Removes it locally AND on the backend
    /// (DELETE) so it doesn't reappear on the next sync.
    func unmarkCompleted(slug: String) {
        let s = slug.trimmingCharacters(in: .whitespacesAndNewlines)
        guard completed.contains(s) else { return }
        completed.remove(s)
        pendingCompleted.remove(s)
        pendingUncompleted.insert(s)   // tombstone until the DELETE confirms; blocks hydrate() resurrection
        bumpLocalVersion()
        persistLocal()
        enqueueWrite(s) { await self.pushUncompletion(s) }
    }

    /// Called for every local write, so an in-flight request can tell its snapshot went stale.
    private func bumpLocalVersion() { localVersion &+= 1 }

    /// Flip completion — used by the article-end Complete / Completed button.
    func toggleCompleted(slug: String) {
        isCompleted(slug: slug) ? unmarkCompleted(slug: slug) : markCompleted(slug: slug)
    }

    /// Clear all progress (debug / reset). Local only.
    func reset() {
        // Drop the queue even when nothing is stored: a stalled request of the previous account
        // would otherwise hold up the next account's first write until it times out.
        writeChain = nil
        guard !completed.isEmpty || !pendingUncompleted.isEmpty || !pendingCompleted.isEmpty
                || needsLegacySeed
        else { return }
        completed.removeAll()
        pendingUncompleted.removeAll()
        pendingCompleted.removeAll()
        needsLegacySeed = false
        bumpLocalVersion()   // a hydrate already in flight must not re-fill what was just cleared
        persistLocal()
    }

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
                endpoint: .getLearnProgress(contentType: Self.contentType),
                responseType: LearnProgressResponse.self
            )
            // The ACCOUNT changed while this was in flight (sign-out / switch). `localVersion`
            // cannot see that — each account starts from its own local state — so check the
            // identity epoch too, or the previous user's slugs get merged in and then pushed
            // into the new account.
            guard epoch == LearnIdentityEpoch.current else {
                print("[MoneyMovesProgressStore] discarded a hydrate from a previous identity")
                return
            }
            // A local write (un-mark, or a DELETE confirming and retiring its tombstone) landed
            // while this GET was in flight, so the response describes a PRE-write server state.
            // Adopting it would flip the article back to "Completed", or drop a completion just
            // made. Drop it; the next hydrate is authoritative.
            guard token == localVersion else {
                print("[MoneyMovesProgressStore] discarded a stale hydrate — a local write raced the GET")
                return
            }
            let remote = Set(resp.keys)
            seedLegacyPending(remote: remote)
            adopt(remote)
            retireConfirmedWrites(remote: remote)
            await pushUnsynced(remote: remote)
        } catch {
            // Offline or signed out: keep whatever is local — but a decode/contract or 5xx failure
            // silently hides synced progress, so surface it (stays quiet on routine offline).
            let appError = AppError.from(error)
            if !appError.isExpectedOffline {
                print("[MoneyMovesProgressStore] hydrate failed [\(appError.title)]: \(appError.message) — raw: \(error)")
            }
        }
    }

    /// Adopt the set saved by a build that had no `pendingCompleted`, once. That build never
    /// recorded which slugs had synced, so everything the server lacks is treated as an offline
    /// completion and pushed rather than lost (the cost: an article un-marked on another phone
    /// before the update can come back one last time).
    private func seedLegacyPending(remote: Set<String>) {
        guard needsLegacySeed else { return }
        needsLegacySeed = false
        pendingCompleted.formUnion(completed.subtracting(remote))
        persistLocal()
    }

    /// Re-push this device's unconfirmed completions, and retry un-completions whose DELETE never
    /// confirmed.
    ///
    /// Without this, a completion whose POST failed was LOST FOREVER: `markCompleted` returns early
    /// once the slug is in the local set, so it could never be re-pushed. Finish an article
    /// offline, reinstall, and it was gone.
    private func pushUnsynced(remote: Set<String>) async {
        let unsynced = pendingCompleted.subtracting(remote)
        // A tombstone the server STILL has means the DELETE never landed; retry it.
        let staleTombstones = pendingUncompleted.intersection(remote)

        // Identity guard on the WRITE side — see BookProgressStore.pushUnsynced. Both loops
        // below are awaited network batches, and an account switch partway through wrote the
        // previous user's articles into the new account.
        let epoch = LearnIdentityEpoch.current

        if !unsynced.isEmpty {
            print("[MoneyMovesProgressStore] re-pushing \(unsynced.count) unsynced completion(s)")
            // Bounded, and the bound can't strand anything: sorting makes the batch deterministic
            // and each pushed slug leaves `unsynced` once the server has it, so successive hydrates
            // drain the backlog 25 at a time.
            for slug in unsynced.sorted().prefix(Self.maxReconcilePushes) {
                guard epoch == LearnIdentityEpoch.current else {
                    print("[MoneyMovesProgressStore] abandoned a reconcile push from a previous identity")
                    return
                }
                await enqueueWrite(slug) { await self.pushCompletion(slug) }.value
            }
        }
        if !staleTombstones.isEmpty {
            print("[MoneyMovesProgressStore] retrying \(staleTombstones.count) unconfirmed un-completion(s)")
            for slug in staleTombstones.sorted().prefix(Self.maxReconcilePushes) {
                guard epoch == LearnIdentityEpoch.current else {
                    print("[MoneyMovesProgressStore] abandoned a tombstone retry from a previous identity")
                    return
                }
                await enqueueWrite(slug) { await self.pushUncompletion(slug) }.value
            }
        }
    }

    private static let maxReconcilePushes = 25

    /// Retire the pending writes this GET proves the server already has. `pushUnsynced` only ever
    /// retries a tombstone the server STILL holds, so a slug whose DELETE failed offline before its
    /// completion had ever synced kept its tombstone forever — permanently filtering that slug out
    /// of every merge, including a legitimate completion made later on another device. In the same
    /// way, a completion whose POST landed but whose response was lost is confirmed by being listed.
    /// Slugs with a write still in flight are left alone: this GET may predate that write.
    private func retireConfirmedWrites(remote: Set<String>) {
        let removed = pendingUncompleted.filter { !remote.contains($0) && inFlightPushes[$0] == nil }
        let added = pendingCompleted.filter { remote.contains($0) && inFlightPushes[$0] == nil }
        guard !removed.isEmpty || !added.isEmpty else { return }
        pendingUncompleted.subtract(removed)
        pendingCompleted.subtract(added)
        persistLocal()
    }

    /// Run `write` once every earlier write has finished, so two quick taps reach the server in the
    /// order they were made. As independent tasks, a DELETE could overtake its POST and leave the
    /// server holding the opposite of the last tap. Dropped if the account changes before its turn.
    ///
    /// Counted in flight from HERE, not from when the request starts: in that gap a hydrate would
    /// otherwise see an un-marked slug absent server-side and retire its tombstone early.
    /// Never call this from inside a `write` and await the result: it would wait on itself.
    @discardableResult
    private func enqueueWrite(
        _ slug: String, _ write: @escaping @MainActor () async -> Void
    ) -> Task<Void, Never> {
        let previous = writeChain
        let epoch = LearnIdentityEpoch.current
        beginPush(slug)
        let task = Task {
            if let previous { await previous.value }
            if epoch == LearnIdentityEpoch.current { await write() }
            self.endPush(slug)
        }
        writeChain = task
        return task
    }

    private func beginPush(_ slug: String) { inFlightPushes[slug, default: 0] += 1 }

    private func endPush(_ slug: String) {
        guard let count = inFlightPushes[slug] else { return }
        if count <= 1 { inFlightPushes.removeValue(forKey: slug) } else { inFlightPushes[slug] = count - 1 }
    }

    private func pushCompletion(_ slug: String) async {
        // Un-marked, or already confirmed, while this waited its turn.
        guard pendingCompleted.contains(slug) else { return }
        let token = localVersion
        let epoch = LearnIdentityEpoch.current
        do {
            let resp = try await apiClient.request(
                endpoint: .completeLearnItem(contentType: Self.contentType, key: slug),
                responseType: LearnProgressResponse.self
            )
            // TWO guards, and they answer different questions. `localVersion` catches a local
            // write racing this POST; it CANNOT see the account changing underneath, because
            // each identity starts from its own local state. That is what the epoch is for.
            guard epoch == LearnIdentityEpoch.current else { return }
            if token == localVersion { merge(resp) }
            // Confirmed only by being LISTED, never by a bare 2xx: a failed insert has been
            // answered 200. Retired after the merge, like a tombstone in `pushUncompletion`.
            guard resp.keys.contains(slug) else {
                print("[MoneyMovesProgressStore] push for \(slug) answered 200 without it — will retry")
                return
            }
            if pendingCompleted.remove(slug) != nil {
                bumpLocalVersion()   // a GET issued earlier predates this completion; it must not merge
                persistLocal()
            }
        } catch {
            // Non-fatal: stays in the local cache and `pushUnsynced` retries on the next hydrate.
            // Logged rather than swallowed — a persistent failure means progress is only local.
            let appError = AppError.from(error)
            if !appError.isExpectedOffline {
                print("[MoneyMovesProgressStore] push failed for \(slug) [\(appError.title)]: \(appError.message)")
            }
        }
    }

    private func pushUncompletion(_ slug: String) async {
        // Re-completed, or already confirmed, while this waited its turn.
        guard pendingUncompleted.contains(slug) else { return }
        let token = localVersion
        let epoch = LearnIdentityEpoch.current
        do {
            let resp = try await apiClient.request(
                endpoint: .uncompleteLearnItem(contentType: Self.contentType, key: slug),
                responseType: LearnProgressResponse.self
            )
            // Identity moved while this was in flight → the response is the previous account's
            // row set. Bail before touching either the store or the tombstone.
            guard epoch == LearnIdentityEpoch.current else { return }
            // Merge BEFORE retiring the tombstone: while `slug` is still tombstoned the merge cannot
            // resurrect it, and retiring the tombstone is itself a local write that would
            // invalidate this very token.
            if token == localVersion { merge(resp) }
            if pendingUncompleted.remove(slug) != nil {   // DELETE confirmed → the slug is gone server-side
                bumpLocalVersion()                        // any GET issued earlier predates this; it must not merge
                persistLocal()
            }
        } catch {
            // Stays tombstoned (pendingUncompleted) so a racing/next hydrate() can't resurrect it;
            // `pushUnsynced` retries the DELETE on the next hydrate. Logged, not swallowed.
            let appError = AppError.from(error)
            if !appError.isExpectedOffline {
                print("[MoneyMovesProgressStore] delete failed for \(slug) [\(appError.title)]: \(appError.message)")
            }
        }
    }

    /// Take a fresh GET as the truth, except for this device's own unconfirmed writes. A confirmed
    /// local slug the server no longer lists was un-marked on another device, so it goes.
    private func adopt(_ remote: Set<String>) {
        let settled = remote.subtracting(pendingUncompleted).union(pendingCompleted)
        guard settled != completed else { return }
        completed = settled
        persistLocal()
    }

    /// Union in a push response. Only `adopt` may drop a slug.
    private func merge(_ resp: LearnProgressResponse) {
        // Subtract not-yet-confirmed un-completions so the union can't resurrect a slug the user
        // just removed while its DELETE is still in flight (or failed offline).
        let remote = Set(resp.keys).subtracting(pendingUncompleted)
        guard !remote.isSubset(of: completed) else { return }
        completed.formUnion(remote)
        persistLocal()
    }

    private func persistLocal() {
        UserDefaults.standard.set(Array(completed), forKey: Self.defaultsKey)
        UserDefaults.standard.set(Array(pendingUncompleted), forKey: Self.pendingKey)
        UserDefaults.standard.set(Array(pendingCompleted), forKey: Self.pendingCompletedKey)
        UserDefaults.standard.set(!needsLegacySeed, forKey: Self.pendingCompletedSeededKey)
    }
}

// Shared Learn-progress DTOs (LearnProgressResponse / CompleteLearnItemRequest) live in
// BookProgressStore.swift and are reused here.
