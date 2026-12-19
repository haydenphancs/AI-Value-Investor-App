//
//  WhaleService.swift
//  ios
//
//  Shared service for managing whale follow state
//  with backend sync and local UserDefaults fallback.
//

import Foundation
import Combine

@MainActor
class WhaleService: ObservableObject {
    static let shared = WhaleService()

    /// Posted once the SERVER has confirmed a follow/unfollow — never on the optimistic
    /// mutation, and that distinction is the whole point of this notification existing.
    ///
    /// Consumers here re-fetch a per-user, server-derived feed (`GET /whales/activity`,
    /// filtered by `whale_follows`). `toggleFollow` returns before its POST is even sent,
    /// so firing on the optimistic change would let that GET overtake the INSERT: the
    /// response would still be missing the new whale, and it would land in the backend's
    /// 10-minute per-user activity cache AFTER `toggle_follow` cleared it — pinning the
    /// pre-follow feed for ten minutes. Posting from inside the request task is what makes
    /// the refresh strictly ordered behind the write.
    ///
    /// Distinct from `.whaleFollowStateChanged`, which is optimistic, is posted only by
    /// `WhaleProfileViewModel` (so it misses the Tracking tab and AllWhalesView entirely),
    /// and carries a payload used to SYNTHESISE a whale row. Different job — don't merge.
    static let followsDidChangeNotification = Notification.Name("WhaleService.followsDidChange")

    /// What the screens show: the server's follows with every tap still on its way applied.
    @Published private(set) var followedWhaleIds: Set<String> = []

    /// What the SERVER last said. Written by a confirmed follow, the roster sync, the profile
    /// reconcile and the disk seed, never by a tap; this set, not the one above, is saved.
    ///
    /// A failed tap reverts to it. It used to revert to the pre-tap value of the OPTIMISTIC
    /// set, so Follow then Unfollow tapped quickly while offline ended on "Following", saved to
    /// disk, for an investor the server had never heard about.
    private(set) var confirmedFollowIds: Set<String> = []

    /// The newest tap still waiting for its answer, per whale. An older answer for the same
    /// whale, or a list read before the tap landed, must not move the button back.
    private var pendingTaps: [String: Int] = [:]
    private var tapCounter = 0

    /// Goes up on each follow change the server confirms. A caller that started a request
    /// before the change compares the two values and drops what that request says about follows.
    private(set) var confirmedChangeCount = 0

    private let apiClient: APIClient

    /// In-flight backend follow-mutation per whale. A new toggle chains after
    /// the previous one for the SAME whale so their requests are strictly
    /// ordered — otherwise two rapid taps race and the server can end in a
    /// state the client never converges to. Keyed by whaleId; the entry always
    /// points at the most recent task (completed tasks are harmless to retain).
    private var followTasks: [String: Task<Void, Never>] = [:]

    /// Bumped by `reset()`. An in-flight follow request captures the value it started
    /// under and refuses to persist if it no longer matches.
    ///
    /// Cancellation alone is NOT enough: a task already past its `await` still runs its
    /// completion branch, and that branch calls `saveFollowedWhales()`. So a Follow tapped
    /// by account A that lands after A signs out re-wrote A's id into the device-global
    /// `followedWhaleIds` key that `reset()` had just removed — handing it to account B on
    /// the next sign-in. That is precisely the bleed `reset()` exists to stop
    /// (auth.md §7), reintroduced through the back door.
    private var identityEpoch = 0

    /// The epoch a caller must capture BEFORE its request and hand back to
    /// `syncFromAPIResponse`. See that method for why.
    var currentIdentityEpoch: Int { identityEpoch }

    private init(apiClient: APIClient = .shared) {
        self.apiClient = apiClient
        loadFollowedWhales()
    }

    // MARK: - Public Methods

    func isFollowing(_ whaleId: String) -> Bool {
        followedWhaleIds.contains(whaleId)
    }

    /// Align the LOCAL follow cache to an authoritative server value (e.g. a
    /// freshly-fetched profile's `is_following`) WITHOUT issuing a backend
    /// follow/unfollow. Lets a screen converge stale local state to server truth
    /// so downstream lookups (isFollowing) stop contradicting the server.
    ///
    /// `asOf` is the `currentIdentityEpoch` the caller read BEFORE its request: this is
    /// the third writer of the device-global follows key, and it had no epoch — a profile
    /// fetched as account A and landing after A signed out wrote A's follow into the set
    /// (and the key) the next account reads, and `TrackingViewModel.reconcileFollowState`
    /// is driven off that set, so guarding only the save would not be enough (F19-5).
    func reconcileLocalFollow(_ whaleId: String, isFollowing: Bool, asOf epoch: Int) {
        guard epoch == identityEpoch else { return }
        // A tap still on its way decides for itself when it lands.
        guard pendingTaps[whaleId] == nil else { return }
        let known = confirmedFollowIds.contains(whaleId) == isFollowing
        guard !known || followedWhaleIds.contains(whaleId) != isFollowing else { return }
        recordConfirmed(whaleId, isFollowing: isFollowing)
        showConfirmed(whaleId)
        saveFollowedWhales()
    }

    private func recordConfirmed(_ whaleId: String, isFollowing: Bool) {
        if isFollowing {
            confirmedFollowIds.insert(whaleId)
        } else {
            confirmedFollowIds.remove(whaleId)
        }
    }

    /// Put the shown state of one whale back on what the server last said.
    private func showConfirmed(_ whaleId: String) {
        if confirmedFollowIds.contains(whaleId) {
            followedWhaleIds.insert(whaleId)
        } else {
            followedWhaleIds.remove(whaleId)
        }
    }

    /// Called when a tap's answer is in. The newest tap for the whale settles the button; an
    /// older one leaves it alone, because a newer answer is still coming.
    private func settleTap(_ tap: Int, for whaleId: String) {
        guard pendingTaps[whaleId] == tap else { return }
        pendingTaps[whaleId] = nil
        showConfirmed(whaleId)
    }

    /// Optimistic toggle: update UI immediately, sync to backend, reconcile the
    /// local set to the authoritative server response, and revert on failure.
    ///
    /// `onPlanRefusal` runs when the server answers that the plan has no tracking slot left
    /// (Pro at its limit: only the server knows). The screen the tap came from shows its plan
    /// sheet and returns true; false, or no closure, falls back to the toast.
    @discardableResult
    func toggleFollow(_ whaleId: String, onPlanRefusal: (@MainActor () -> Bool)? = nil) -> Bool {
        // Following is account-scoped (`whale_follows.user_id` is FK-bound to `public.users`),
        // so a signed-out tap can only ever be refused. Ask for sign-in BEFORE creating any
        // optimistic state: this is the reported bug's exact shape — the button used to fill
        // in, the row used to animate into "Tracked Whales", and then both silently snapped
        // back a moment later, which reads as a broken app rather than a missing account.
        guard AppActions.shared.isSignedIn else {
            AppActions.shared.requestSignIn(for: "follow investors")
            return false
        }

        let wasFollowing = followedWhaleIds.contains(whaleId)
        let newFollowing = !wasFollowing

        // Optimistic update in MEMORY only. `saveFollowedWhales()` used to run here, before the
        // request — so killing the app mid-flight left a follow the server never heard about
        // durably on disk, and a later `/whales` load would silently undo what the user did.
        // The @Published set still drives the snappy UI; disk now only ever records what the
        // server confirmed.
        if newFollowing {
            followedWhaleIds.insert(whaleId)
        } else {
            followedWhaleIds.remove(whaleId)
        }

        // Backend sync — chained AFTER any in-flight mutation for THIS whale so
        // the requests are strictly ordered and the last server response wins.
        let previousTask = followTasks[whaleId]
        let epoch = identityEpoch
        tapCounter &+= 1
        let tap = tapCounter
        pendingTaps[whaleId] = tap
        followTasks[whaleId] = Task { [weak self] in
            await previousTask?.value
            guard let self else { return }
            // The session that started this request must still be the current one.
            guard self.identityEpoch == epoch else { return }
            do {
                let endpoint: APIEndpoint = newFollowing
                    ? .followWhale(whaleId: whaleId)
                    : .unfollowWhale(whaleId: whaleId)

                let response = try await self.apiClient.request(
                    endpoint: endpoint,
                    responseType: FollowResponseDTO.self
                )
                // Reconcile to the authoritative server state instead of
                // trusting the optimistic guess (which a later toggle may have
                // already superseded).
                // Re-check AFTER the await: the sign-out may have landed while the
                // request was in flight.
                guard self.identityEpoch == epoch else { return }
                self.confirmedChangeCount &+= 1
                self.recordConfirmed(whaleId, isFollowing: response.isFollowing)
                self.settleTap(tap, for: whaleId)
                self.saveFollowedWhales()

                // The write has landed and the backend has dropped its activity cache, so
                // anything derived from the follow SET server-side can now safely re-fetch.
                // Success branch only: the catch below reverts to the pre-tap state, so
                // there is no server-side change to go and read.
                NotificationCenter.default.post(
                    name: Self.followsDidChangeNotification,
                    object: nil,
                    userInfo: ["whaleId": whaleId, "isFollowing": response.isFollowing]
                )
            } catch {
                // Revert, and TELL THE USER. The revert was always correct; the silence was the
                // bug — a `print` in a release build is indistinguishable from the app deciding
                // on its own that the tap didn't happen.
                // Same guard on the revert: it persists too, so an ex-user's revert
                // would re-create the key just as the success branch would.
                guard self.identityEpoch == epoch else { return }
                let isNewestTap = self.pendingTaps[whaleId] == tap
                self.settleTap(tap, for: whaleId)
                self.saveFollowedWhales()
                // A newer tap already replaced this one: the button shows that tap, so a plan
                // sheet or a toast about the withdrawn one would be about nothing on screen.
                guard isNewestTap else {
                    print("[WhaleService] ⏭️ A superseded follow tap failed: \(error)")
                    return
                }
                if case .planUpgradeRequired = AppError.from(error), onPlanRefusal?() == true {
                    return
                }
                AppActions.shared.reportMutationFailure(
                    error,
                    action: newFollowing ? "follow this investor" : "unfollow this investor",
                    signInFeature: "follow investors"
                )
            }
        }
        return true
    }

    func follow(_ whaleId: String) {
        guard !followedWhaleIds.contains(whaleId) else { return }
        toggleFollow(whaleId)
    }

    func unfollow(_ whaleId: String) {
        guard followedWhaleIds.contains(whaleId) else { return }
        toggleFollow(whaleId)
    }

    /// Sync local follow state from the API-returned whale list.
    ///
    /// The sole caller (TrackingViewModel.loadWhaleList) passes the FULL
    /// unfiltered list (category nil), and the backend stamps a fresh per-user
    /// `is_following` on every row — so it is authoritative. Assign
    /// UNCONDITIONALLY: an all-false response (the user unfollowed everyone, incl.
    /// on another device) must CLEAR stale local ids, not be ignored. The old
    /// `if !apiFollowed.isEmpty` guard silently kept stale follows forever.
    /// Adopt the server's follow set — the SECOND writer of the device-global
    /// `followedWhaleIds` key, and the one `reset()`'s epoch guard did not cover.
    ///
    /// `toggleFollow` captures `identityEpoch` and refuses to persist under a stale one;
    /// this method did neither. So a `loadWhaleList()` that account A started and that
    /// resolved AFTER A signed out re-wrote A's follows into the key `reset()` had just
    /// removed — handing them to account B on the next sign-in. Same bleed, different
    /// door (auth.md §7).
    ///
    /// `asOf` is the epoch the caller read before its request. It is REQUIRED rather than
    /// defaulted: a default would silently reopen the door for the next caller.
    func syncFromAPIResponse(_ whales: [TrendingWhale], asOf epoch: Int) {
        guard epoch == identityEpoch else {
            print("[WhaleService] ⏭️ Ignoring a follow sync from an ended session")
            return
        }
        let apiFollowed = Set(whales.filter { $0.isFollowing }.map { $0.id })
        confirmedFollowIds = apiFollowed
        // Taps still on their way keep what they show: this list was read before they landed.
        var shown = apiFollowed
        for whaleId in pendingTaps.keys {
            if followedWhaleIds.contains(whaleId) {
                shown.insert(whaleId)
            } else {
                shown.remove(whaleId)
            }
        }
        followedWhaleIds = shown
        saveFollowedWhales()
        print("[WhaleService] 🔄 Synced \(apiFollowed.count) followed whales from API")
    }

    // MARK: - Persistence (local cache)

    private func loadFollowedWhales() {
        if let data = UserDefaults.standard.data(forKey: "followedWhaleIds"),
           let ids = try? JSONDecoder().decode(Set<String>.self, from: data) {
            followedWhaleIds = ids
        } else {
            followedWhaleIds = []
        }
        confirmedFollowIds = followedWhaleIds
    }

    private func saveFollowedWhales() {
        #if DEBUG
        // Screenshot mode follows invented funds: never write them over the account's own.
        if StoreScreenshotMode.isOn { return }
        #endif
        if let data = try? JSONEncoder().encode(confirmedFollowIds) {
            UserDefaults.standard.set(data, forKey: "followedWhaleIds")
        }
    }

    /// Drop this device's followed-whale cache because the session that owned it ended.
    ///
    /// `followedWhaleIds` persists under a device-global UserDefaults key with no user id in
    /// it, and nothing used to clear it — so after A signed out and B signed in on the same
    /// phone, B saw A's followed investors until (and unless) a `/whales` load happened to
    /// reconcile them. Identical in shape to the Learn-store bleed, so it is cleared from the
    /// same funnel: `AppState.discardDataForEndedSession()`.
    func reset() {
        // Bump FIRST, so any request already in flight fails its epoch check and cannot
        // re-persist the ended session's follows after the key below is removed.
        identityEpoch &+= 1
        for task in followTasks.values { task.cancel() }
        followTasks.removeAll()
        pendingTaps.removeAll()
        confirmedFollowIds = []
        followedWhaleIds = []
        UserDefaults.standard.removeObject(forKey: "followedWhaleIds")
    }
}
