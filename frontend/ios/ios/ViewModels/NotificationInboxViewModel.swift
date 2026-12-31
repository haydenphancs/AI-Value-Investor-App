//
//  NotificationInboxViewModel.swift
//  ios
//
//  Owns the notification inbox: paging, read state, and the unread count that drives the
//  tab-bar badge.
//

import Combine
import Foundation
import UserNotifications   // removeAllDeliveredNotifications — see markAllRead
import os

@MainActor
final class NotificationInboxViewModel: ObservableObject {

    enum State: Equatable {
        case loading
        case loaded
        case empty
        case error(String)
        /// A stored credential that has not been validated yet. NOT `signedOut` — this user is
        /// signed in as far as they are concerned, and `AppState.requestSignIn` declines to
        /// prompt during a restore, so a Sign In button here would be inert. (auth.md §5)
        case reconnecting
        /// No account. Distinct from `.empty`: their notifications may well exist, just not
        /// for this device — "No notifications yet" would be a lie by omission.
        case signedOut
    }

    @Published private(set) var state: State = .loading
    @Published private(set) var items: [NotificationEventDTO] = []
    @Published private(set) var unreadCount: Int = 0
    @Published private(set) var isLoadingMore = false

    /// The ONE instance.
    ///
    /// It used to be a `@StateObject` private to `AlertsTabContent`, which meant the unread count
    /// only ever refreshed while the Alerts segment was on screen — and that screen marked
    /// everything read on sight (since 2026-12-28: once Activity has been on the screen). So the
    /// number behind the tab-bar badge was updated exclusively by the surface that immediately
    /// zeroes it; on Assets or Whales it was whatever the last push tap left, and for a user
    /// whose pushes are not arriving at all, permanently `0`.
    ///
    /// Shared so `refreshUnreadCount()` can run from launch and foreground, and so the badge on
    /// the Alerts segment has something true to draw. Same shape and the same reason as
    /// `PriceAlertStore.shared`.
    ///
    /// ⚠️ This keeps the ONE-WRITER rule that `AlertsTabContent` documents at the top of the file
    /// intact: every count still leaves through `AppState.notificationUnreadDidChange(_:)` from
    /// this object. A separate refresher object would have been a second writer, which is exactly
    /// the bug that comment exists to prevent.
    @MainActor static let shared = NotificationInboxViewModel()

    private let repository: NotificationRepositoryProtocol
    private let log = Logger(subsystem: "com.phan.caydex", category: "notifications")
    /// Keyset cursor. `nil` after a load means there is no next page.
    private var nextCursor: String?
    private var loadTask: Task<Void, Never>?
    /// Whether the latest `load()` put a page on screen.
    private var lastLoadApplied = false
    private var pageTask: Task<Void, Never>?
    /// Bumped whenever the list is replaced or cleared. A page fetched under an older one would
    /// be spliced onto a list it does not continue, so it is dropped (as `CreditHistoryViewModel`).
    private var pageGeneration = 0
    /// Bumped only by `reset()`. A read confirmed after it belongs to the ended session, unless it
    /// is tagged: that one is judged by the account its push was sent to (`readAnswerApplies`), so
    /// a reset for that same account keeps it. Not `readEpoch`, which every optimistic read moves.
    private var sessionEpoch = 0
    /// Bumped when the user leaves the list. See `loadAndWait`.
    private var viewingEpoch = 0
    /// Automatic pages in a row that added no visible row, and the row count they were asked at.
    private var fruitlessAutoPages = 0
    private var autoPageRows: Int?
    /// The rendered row count at which automatic paging gave up (too many fruitless pages, or a
    /// failure). The list then offers "Load more" instead of silently ending.
    @Published private var pagingPausedAtRows: Int?
    private static let maxFruitlessAutoPages = 3
    /// Opened pushes whose mark-read did not reach the server. In memory only.
    private var heldReadKeys: Set<HeldRead> = []
    /// A held read: its dedup key, and the account its push was sent to (`PushRecipientTag`; nil
    /// from a server that tags none), judged again when it is sent.
    private struct HeldRead: Hashable {
        let dedupKey: String
        let sentTo: String?
    }
    /// True for the duration of `performLoad`. `loadTask != nil` cannot answer this — a completed
    /// Task is neither nil nor cancelled, so that test would be true forever after the first load.
    private var isFullLoadInFlight = false
    /// A count read stood aside for the full load in flight (`refreshUnreadCount`). The load
    /// publishes the count when it lands; when it fails or is refused, it asks for it once
    /// (`askForTheCountTheLoadOwed`). Before, a failed load after a reset left the badge on the
    /// count from before the reset (review 2026-12-24, item E).
    private var countAwaitsLoad = false
    /// Moves when read state moves under a count: an optimistic read, a reset, a load's or a
    /// mark-all's answer, and every APPLIED answer to an in-app or a tapped push's read, written
    /// or not (a stale one moves it too). A count read, a page, an in-app read and a tapped push's
    /// read capture it before their await, and an answer that finds it moved writes no count: it
    /// was counted before whatever moved it. A count read's and a page's own writes do not move
    /// it (review 2026-12-24 #3, INBOX-K1).
    private var readEpoch = 0

    /// Optional + nil-coalesce, matching the codebase's injection idiom (`SearchViewModel`,
    /// `HomeDashboardViewModel`). `NotificationRepository.init` is MainActor-isolated, and a
    /// default argument is evaluated at the CALL SITE under nonisolated checking — so the
    /// live default is constructed here, inside this `@MainActor` init.
    init(repository: NotificationRepositoryProtocol? = nil) {
        self.repository = repository ?? NotificationRepository()
    }

    // MARK: - Loading

    /// Fetch the first page, replacing whatever is on screen.
    ///
    /// Cancel-and-replace: a pull-to-refresh landing while a load is in flight must not
    /// let the older response win and show stale rows.
    func load() {
        loadTask?.cancel()
        invalidatePaging()
        isFullLoadInFlight = true
        lastLoadApplied = false
        loadTask = Task { [weak self] in
            await self?.performLoad()
        }
    }

    /// `load()` that the caller can await.
    ///
    /// The Alerts tab has to mark everything read once Activity is on the screen — that is
    /// what clears the badge — and it cannot do that before the first page lands.
    /// Sequencing on `state` instead would miss the case where the page is ALREADY loaded on
    /// re-entry, since `.onChange` does not fire when nothing changed.
    ///
    /// Returns whether this load put a page in front of a user who is still looking. Never infer
    /// that from `state`: a superseded or cancelled load leaves the old `.loaded` behind.
    func loadAndWait() async -> Bool {
        load()
        let visit = viewingEpoch
        let mine = loadTask
        await mine?.value
        return mine?.isCancelled == false && lastLoadApplied && visit == viewingEpoch
    }

    private func performLoad() async {
        // A cancelled load has been replaced (or reset), and the flag is its successor's.
        defer { if !Task.isCancelled { isFullLoadInFlight = false } }
        // THREE outcomes, not two — "not armed right now" is not "signed out" — and all three
        // are decided from the OUTCOME of the request, never from a pre-flight `auth.status`
        // read (the same shape as `HomeDashboardViewModel.performLoad` and
        // `ResearchViewModel.loadReports`).
        //
        // This used to open with `guard AppActions.shared.isSignedIn`. At launch
        // `primeStoredCredential` arms the token while the status still reads `.restoring`, so
        // that guard refused an ARMED request that would have succeeded and drew
        // "Reconnecting…" — on the screen a cold-launch push tap lands on. `GET
        // /users/me/notifications` is `.signInRequired`, so an UNARMED call is refused by
        // `APIClient.buildRequest` before any I/O and arrives here typed as
        // `AppError.signInRequired`; asking it costs nothing.
        //
        // This mattered less when Profile → Notification History was a second door to the same
        // list; it is the only door now.
        do {
            let page = try await repository.fetchNotifications(limit: 30, before: nil)
            guard !Task.isCancelled else { return }
            invalidatePaging()
            items = page.items
            // A tapped push's read answered after this was counted before it (review 2026-12-24,
            // item G).
            readEpoch &+= 1
            unreadCount = page.unreadCount
            countAwaitsLoad = false
            nextCursor = page.nextCursor
            state = page.items.isEmpty ? .empty : .loaded
            AppState.notificationUnreadDidChange(unreadCount)
            lastLoadApplied = true
        } catch {
            guard !Task.isCancelled else { return }
            // Neither branch below publishes a count, so a count read that stood aside for this
            // load is asked for now.
            askForTheCountTheLoadOwed()
            // ⚠️ `catch is CancellationError` does NOT work against APIClient — it wraps
            // anything unknown into `APIError.networkError`, so cancellation arrives
            // nested. `Task.isCancelled` is the reliable check (the same trap
            // SettingsSyncManager documents).
            let appError = AppError.from(error)
            if case .signInRequired = appError {
                // No token armed, so APIClient refused before any I/O. Drop rows nothing can
                // refresh, and say WHY: "Reconnecting…" for a stored credential that is healing
                // (auth.md §5), the sign-in prompt otherwise. `AlertsTabContent` heals it on
                // `.authenticated` and on an identity change.
                items = []
                nextCursor = nil
                let reconnecting = AppActions.shared.isRestoringSession
                state = reconnecting ? .reconnecting : .signedOut
                // The designed path while no credential is armed — info, not a failure.
                log.info("load notifications refused — no armed credential (reconnecting: \(reconnecting, privacy: .public))")
                // Deliberately does NOT publish an unread count. A refused read proves nothing
                // about what is unread, and zeroing the badge here would be the second-writer
                // bug documented in `AlertsTabContent` wearing different clothes.
                return
            }
            log.error("load notifications failed: \(String(describing: type(of: error))): \(appError.message, privacy: .public)")
            // An EMPTY inbox and a BROKEN inbox must not look alike: the backend answers
            // 503 NOTIFICATIONS_UNAVAILABLE rather than an empty 200 precisely so this
            // branch can exist.
            //
            // And never an EMPTY message — `AppError.message` passes some backend strings
            // through verbatim, and a blank one renders as a warning triangle with no
            // sentence, which says less than saying nothing.
            let text = appError.message.trimmingCharacters(in: .whitespacesAndNewlines)
            state = .error(text.isEmpty ? "We couldn't load your notifications." : text)
        }
    }

    /// Append the next page. No-op when there is none, or one is already in flight.
    ///
    /// The "am I near the end?" decision is the CALLER'S, and that is not incidental. This used to
    /// take the current row and check it against `items.suffix(5)` — the model's own tail — which
    /// silently stops working the moment the view renders a SUBSET: with an Activity filter on,
    /// the last five decoded rows can all be hidden, so no visible row ever satisfies the test and
    /// the list just ends, with matching rows unfetched on the next page. The view knows what it
    /// actually drew; this does not.
    ///
    /// This is also the "Load more" button, so it re-arms automatic paging.
    func loadNextPage() async {
        fruitlessAutoPages = 0
        pagingPausedAtRows = nil
        await fetchNextPage()
    }

    /// Changes whenever a page lands or the list is replaced; the trigger rows key on it.
    var pagingKey: String { "\(pageGeneration)|\(nextCursor ?? "")" }

    /// The next page, asked for by the rows on screen. Bounded: a rare filter would otherwise
    /// walk the whole inbox 30 rows at a time with nothing new to show for it.
    func autoLoadNextPage(renderedRows: Int) async {
        guard nextCursor != nil, !isLoadingMore, !isFullLoadInFlight,
              pagingPausedAtRows != renderedRows else { return }
        fruitlessAutoPages = autoPageRows == renderedRows ? fruitlessAutoPages + 1 : 0
        autoPageRows = renderedRows
        guard fruitlessAutoPages < Self.maxFruitlessAutoPages else {
            pagingPausedAtRows = renderedRows
            return
        }
        await fetchNextPage()
    }

    var hasNextPage: Bool { nextCursor != nil }

    func needsManualPaging(renderedRows: Int) -> Bool {
        nextCursor != nil && pagingPausedAtRows == renderedRows
    }

    /// In a Task of its own: the caller is a row's `.task`, which SwiftUI cancels when that row
    /// scrolls away.
    private func fetchNextPage() async {
        guard let cursor = nextCursor, !isLoadingMore, !isFullLoadInFlight else { return }
        isLoadingMore = true
        let started = pageGeneration
        let task = Task { await performNextPage(cursor: cursor, generation: started) }
        pageTask = task
        await task.value
    }

    /// Drop any page in flight and its UI state. See `pageGeneration`.
    private func invalidatePaging() {
        pageGeneration &+= 1
        pageTask?.cancel()
        pageTask = nil
        isLoadingMore = false
        fruitlessAutoPages = 0
        autoPageRows = nil
        pagingPausedAtRows = nil
    }

    private func performNextPage(cursor: String, generation started: Int) async {
        // Only the generation that started this owns the spinner.
        defer { if started == pageGeneration { isLoadingMore = false } }
        let reads = readEpoch
        do {
            let page = try await repository.fetchNotifications(limit: 30, before: cursor)
            guard started == pageGeneration else { return }
            // De-duplicate by id: keyset paging on a non-unique timestamp can legitimately
            // repeat a row at a page boundary, and a duplicate `Identifiable` id inside a
            // SwiftUI List is a runtime problem, not a cosmetic one.
            let known = Set(items.map(\.id))
            items.append(contentsOf: page.items.filter { !known.contains($0.id) })
            nextCursor = page.nextCursor
            // Counted before a read that landed meanwhile (the mark-all on open): do not put the
            // badge back.
            if reads == readEpoch {
                unreadCount = page.unreadCount
                AppState.notificationUnreadDidChange(unreadCount)
            }
        } catch {
            guard started == pageGeneration else { return }
            pagingPausedAtRows = autoPageRows
            // Non-fatal: the rows already on screen stay. Report so it is not silent —
            // a pagination failure that says nothing looks like "that's all there is".
            AppActions.shared.reportMutationFailure(
                AppError.from(error), action: "load more notifications"
            )
        }
    }

    /// Refresh ONLY the unread count. Leaves `items` and `state` exactly as they are.
    ///
    /// This is what makes the badge mean something away from the Alerts tab. Called on
    /// authentication (cold launch of a signed-in user, and a fresh sign-in) and on every
    /// foreground — see `AppState.onAuthenticated` and `iosApp`.
    ///
    /// No new endpoint: `GET /users/me/notifications` already takes `limit` and already returns
    /// `unread_count`, so one row answers the question. (`notification_inbox_service.unread_count`
    /// exists un-exposed if a count-only route is ever worth a backend deploy; it would save a
    /// single row.)
    ///
    /// ⚠️ Publishes NOTHING when signed out or restoring — a read that never happened proves
    /// nothing about what is unread, and zeroing the badge here would be the second-writer bug in
    /// different clothes.
    func refreshUnreadCount() async {
        // The one status read left in this file, kept on purpose: this is not the pre-flight
        // GATE `performLoad` dropped. It latches nothing — no state, no rows, no badge write —
        // so skipping it cannot strand a screen, and the launch skip heals by construction:
        // `AppState.establishAuthenticatedSession` publishes `.authenticated` BEFORE it calls
        // `onAuthenticated`, whose fan-out calls this. A cold-launch `didBecomeActive` landing
        // while the status still reads `.restoring` is skipped, and the fan-out's call a moment
        // later refreshes the badge for the identity that actually settled.
        guard AppActions.shared.isSignedIn else { return }
        // A full page load is authoritative and already publishes; racing it buys nothing. It
        // publishes only when it lands, so it asks for the count itself if it does not.
        guard !isFullLoadInFlight else {
            countAwaitsLoad = true
            return
        }
        // First, so the count read below already includes them (what they ask for, too).
        _ = await retryHeldReads()

        let epoch = readEpoch
        let session = sessionEpoch
        do {
            let page = try await repository.fetchNotifications(limit: 1, before: nil)
            // The race this closes: a refresh in flight when the user opens Alerts lands AFTER
            // `markAllReadOnView()` and puts the badge back on a list they just read.
            guard epoch == readEpoch, !isFullLoadInFlight else {
                if isFullLoadInFlight {
                    // The load publishes the count, or asks for it when it fails.
                    countAwaitsLoad = true
                } else if session != sessionEpoch {
                    // A RESET under this read is different: it leaves the badge to whatever asks
                    // next, and with the Alerts tab off screen nothing does. The tab resets on
                    // every identity move, a reconnect of the same account included, so the count
                    // a heal asked for was lost until the next foreground (2026-12-24). Asked
                    // again, after the reset; signed out, that read stops at the guard on top.
                    Task { await refreshUnreadCount() }
                }
                return
            }
            unreadCount = page.unreadCount
            AppState.notificationUnreadDidChange(unreadCount)
        } catch {
            // Deliberately non-fatal and NOT routed to `reportMutationFailure`: nobody asked for
            // this, it is a background badge refresh. Still said out loud — a badge that quietly
            // stops updating is the bug this method exists to fix.
            let appError = AppError.from(error)
            log.warning("unread count refresh failed (badge may be stale): \(String(describing: type(of: error))): \(appError.message, privacy: .public)")
        }
    }

    /// A load that published no count (it failed, or was refused) asks once for the count a count
    /// read stood aside for (`countAwaitsLoad`). After the load has returned: the read must not
    /// stand aside for the load that is asking.
    private func askForTheCountTheLoadOwed() {
        guard countAwaitsLoad else { return }
        countAwaitsLoad = false
        Task { await refreshUnreadCount() }
    }

    // MARK: - Read state

    /// Mark one row read. Optimistic in memory, reconciled from the server response.
    ///
    /// Optimistic UI is fine; PERSISTING it before the server confirms is not — so
    /// nothing is written to disk here, and the authoritative unread count comes back
    /// from the same call.
    func markRead(_ item: NotificationEventDTO) async {
        // Before the guard: after the mark-all on open the row IS read, and only this snapshot
        // still lights its dot.
        if unreadOnOpen.contains(item.id) { unreadOnOpen.remove(item.id) }
        guard !item.isRead else { return }
        let session = sessionEpoch
        applyOptimisticRead(ids: [item.id])
        // After the optimistic read, which moves it: what moves it next is not this read.
        let reads = readEpoch
        // In a Task of its own, so a screen dismissed mid-request cannot abort the read.
        await Task {
            do {
                let result = try await repository.markRead(ids: [item.id])
                guard session == sessionEpoch else { return }
                // As a tapped push's answer: counted before whatever moved read state while it was
                // out (a mark-all, a load, another read), it can be older than the badge. A push's
                // detail screen opened during the Alerts tab's mark-all wrote its older count over
                // it (review 2026-12-24, item F).
                let current = reads == readEpoch
                readEpoch &+= 1
                guard current else {
                    // Not written: the count is asked for again, after everything that moved it.
                    await refreshUnreadCount()
                    return
                }
                unreadCount = result.unreadCount
                AppState.notificationUnreadDidChange(unreadCount)
            } catch {
                guard session == sessionEpoch else { return }
                // Reload rather than guess: the badge is the one piece of state a user sees
                // without opening the app, and a wrong one is worse than a brief spinner.
                AppActions.shared.reportMutationFailure(
                    AppError.from(error), action: "mark that notification read"
                )
                load()
            }
        }.value
    }

    /// Mark read from the notification's own "Mark as Read" button.
    ///
    /// That action is registered on all six categories, so every push the app sends offers
    /// it — and it did nothing at all: it fired one analytics event and returned. Nothing
    /// in the payload identified the row, because `route` carries a ticker and a tab and
    /// never an id. The backend now sends `dedup_key`, which is the other half of the
    /// `(user_id, dedup_key)` unique index.
    ///
    /// ⚠️ NO NETWORK CALL WITHOUT A TOKEN ALREADY IN MEMORY. This runs from
    /// `didReceive` for a NON-foreground action, which iOS may service by launching the
    /// app in the background with no scene — before `AppState.restoreSession` has put a
    /// token on `APIClient`. Firing anyway would 401, and `.unauthorized` sets
    /// `triggersTokenRefresh`, so a button tap would kick off a background refresh from a
    /// process that is about to be suspended. Read the client's token (auth.md §8 — never
    /// the Keychain, the two deliberately diverge during `.restoring`) and skip if absent.
    ///
    /// Skipping costs nothing durable: Alerts marks everything read once Activity has been on
    /// the screen, so the state converges the next time the user looks. A push OPENED straight into its screen
    /// also comes through here, and there the badge would come back for the alert on screen, so
    /// a read that did not land is held and retried (`retryHeldReads`).
    ///
    /// ⚠️ NO OPTIMISTIC LOCAL DECREMENT. There was one — `unreadCount = max(0, unreadCount
    /// - 1)` — and on the path this method exists for it WIPED the badge instead of
    /// decrementing it. iOS services a non-foreground action by launching the app in the
    /// background with no scene, so this singleton is constructed FRESH with
    /// `unreadCount == 0` and nothing has loaded the inbox: `max(0, 0 - 1)` is 0, and a
    /// user with five unread alerts watched all five disappear from the icon for marking
    /// one read.
    ///
    /// It hid in testing because a simulator run with a genuinely-empty inbox produces
    /// 0 either way — the wrong answer and the right answer are the same number.
    ///
    /// There is no public getter for the current icon badge, so a correct local
    /// decrement is not available. The server's count is the only trustworthy number and
    /// it is the only thing that writes the badge here. When the call is skipped or
    /// fails, the badge is left ALONE — stale by one is a far smaller lie than zeroed.
    ///
    /// `sentTo` is the account the push was sent to (`PushRecipientTag`). A dedup key is not
    /// unique across accounts, so another account's push never marks anything here: it could
    /// mark this account's own row read unseen. Before the signed-in account is known, the read
    /// is held with it and judged again when it is sent.
    ///
    /// Returns whether the count must be asked for again: the answer was counted before read
    /// state moved while it was out, so it was not written. The CALLER asks
    /// (`refreshUnreadCount`), and the lock-screen action awaits it before it returns, because iOS
    /// may suspend the app right after: an unawaited ask left the icon one too high until the
    /// next foreground (review 2026-12-24, item A). Never asked from here: `refreshUnreadCount`
    /// sends the held reads through this first, so asking from here would go round.
    func markReadFromNotificationAction(dedupKey: String?, sentTo: String?) async -> Bool {
        guard let dedupKey, !dedupKey.isEmpty else {
            log.warning("mark-as-read tapped but the payload carried no dedup_key")
            return false
        }
        let session = sessionEpoch
        switch AppActions.shared.pushRecipient(sentTo) {
        case .anotherAccount:
            log.info("mark-as-read skipped: the push was sent to another account")
            return false
        case .unconfirmed:
            log.info("mark-as-read deferred: whose push it is is not known yet")
            holdRead(dedupKey, sentTo: sentTo, session: session)
            return false
        case .signedInAccount, .untagged:
            break
        }
        guard await APIClient.shared.currentAuthToken() != nil else {
            log.info("mark-as-read deferred: no auth token in memory (background launch)")
            holdRead(dedupKey, sentTo: sentTo, session: session)
            return false
        }
        let reads = readEpoch
        do {
            let result = try await repository.markRead(dedupKeys: [dedupKey])
            guard readAnswerApplies(sentTo: sentTo, session: session) else { return false }
            // Whether read state moved while this was out: a reset for the same account (and the
            // Alerts tab's mark-all after it), a load, a mark-all, another read. The server
            // counted this answer before that, so it can be older than the badge (2026-12-24).
            let current = reads == readEpoch
            // A tap also starts a count read; one answered before this must not land on top.
            readEpoch &+= 1
            guard current else {
                // Not written: the caller asks for the count again, after everything that moved it.
                return true
            }
            unreadCount = result.unreadCount
            AppState.notificationUnreadDidChange(unreadCount)
            return false
        } catch {
            // No toast is possible — the app is in the background and this action
            // deliberately does not foreground it. Logged rather than silent, per
            // auth.md §6, and self-healing: Alerts marks everything read when Activity is seen.
            let appError = AppError.from(error)
            log.warning("mark-as-read from notification failed: \(appError.message, privacy: .public)")
            holdRead(dedupKey, sentTo: sentTo, session: session)
            return false
        }
    }

    /// Only for a session that exists (signed in or healing). An untagged read also only for the
    /// inbox session it was tapped in (`heldReadIsLive`): a dedup key is not unique across
    /// accounts, so one held at the sign-in wall could mark the NEXT user's own row read. A tagged
    /// one is judged by its account when it is sent, so it never marks another account's row.
    /// A read that cannot be held is dropped, and the log names the rule that dropped it (its
    /// caller logged why the read was not sent). At `.warning`, which is kept: either can lose a tap.
    private func holdRead(_ dedupKey: String, sentTo: String?, session: Int) {
        // Not only at a session end: a launch for a lock-screen action may have no window, and
        // `AppActions` is configured from the root view, so no session is known there yet.
        guard AppActions.shared.isSignedIn || AppActions.shared.isRestoringSession else {
            log.warning("mark-as-read dropped: no session can hold it (tagged: \(sentTo != nil, privacy: .public))")
            return
        }
        guard heldReadIsLive(sentTo: sentTo, session: session) else {
            log.warning("mark-as-read dropped: it names no account, and the inbox was reset during this attempt")
            return
        }
        heldReadKeys.insert(HeldRead(dedupKey: dedupKey, sentTo: sentTo))
    }

    /// Whether a Mark as Read tapped under `session` may still be held or sent. A TAGGED read
    /// names the account its push was sent to and is judged by that account when it is sent
    /// (`markReadFromNotificationAction`), so a reset for the SAME account does not end it: the
    /// Alerts tab resets on every identity move, a reconnect's included, and that reset used to
    /// lose every held read but the first (2026-12-24). An untagged one names no account, so only
    /// the inbox session it was tapped in may send it.
    private func heldReadIsLive(sentTo: String?, session: Int) -> Bool {
        sentTo != nil || session == sessionEpoch
    }

    /// Whether a Mark as Read's answer may set the count. It is the answering account's count: a
    /// tagged read's only while that account is still the one signed in (a reset for the same
    /// account keeps it), an untagged one's only within the inbox session it was sent in.
    private func readAnswerApplies(sentTo: String?, session: Int) -> Bool {
        guard sentTo != nil else { return session == sessionEpoch }
        return AppActions.shared.pushRecipient(sentTo) == .signedInAccount
    }

    /// Send the reads that did not land: on every unread refresh (sign-in, foreground) and when a
    /// session heals. No request when nothing is held. A failure holds the key again, and each
    /// is judged again against the account signed in now (`markReadFromNotificationAction`).
    /// Each read is judged on its own: a reset during the loop ends only the untagged ones. One
    /// at a time, each awaited, so a reset or a session end between them is seen by the next.
    ///
    /// Returns whether a read's answer asks for the count again. `refreshUnreadCount` reads the
    /// count right after this anyway; the heal asks for it (`AppState.onAuthenticated`).
    func retryHeldReads() async -> Bool {
        guard !heldReadKeys.isEmpty else { return false }
        let held = heldReadKeys
        heldReadKeys = []
        let session = sessionEpoch
        var countOwed = false
        for read in held {
            guard heldReadIsLive(sentTo: read.sentTo, session: session) else {
                log.warning("held mark-as-read dropped: it names no account, and the inbox was reset since it was held")
                continue
            }
            if await markReadFromNotificationAction(dedupKey: read.dedupKey, sentTo: read.sentTo) {
                countOwed = true
            }
        }
        return countOwed
    }

    /// The loaded rows a mark-all changes. A held (`deferred`) one is left unread by the server
    /// until it is sent: counting it would post again on every visit, and marking it read here
    /// would hide its dot once it is delivered.
    private var markableItems: [NotificationEventDTO] {
        items.filter { !$0.isRead && $0.deliveryState != "deferred" }
    }

    /// Is there a row a mark-all would change?
    ///
    /// NOT just the badge number: that counts delivered pushes only, so a user with no registered
    /// phone has a whole inbox unread at count 0.
    private var hasUnreadToMark: Bool {
        unreadCount > 0 || !markableItems.isEmpty
    }

    func markAllRead() async {
        guard hasUnreadToMark else { return }
        let session = sessionEpoch
        applyOptimisticRead(ids: markableItems.map(\.id))
        // In a Task of its own: the caller is a view's `.task`, cancelled when the user leaves.
        await Task {
            // Before the request goes out: a read held after it may be for a push the server's
            // update came too early to cover.
            let heldAtSend = heldReadKeys
            do {
                let result = try await repository.markAllRead()
                guard session == sessionEpoch else { return }
                // Every row this account had when the mark-all went out is read now, so the reads
                // held before it are done. One held while it was out stays held: its push may have
                // come after the server's update, and the answer clearing it lost that tap until
                // the next Alerts visit (review 2026-12-24, item B). Sending it again is harmless:
                // the server marks only a row not read yet. One held for another account is never
                // sent here anyway (`markReadFromNotificationAction`).
                let cleared = heldReadKeys.intersection(heldAtSend).count
                if cleared > 0 {
                    log.info("held mark-as-read cleared by mark-all: \(cleared, privacy: .public)")
                }
                heldReadKeys.subtract(heldAtSend)
                // A tapped push's read answered after this was counted before it (item G).
                readEpoch &+= 1
                unreadCount = result.unreadCount
                AppState.notificationUnreadDidChange(unreadCount)
                // Everything is read, so nothing should still be sitting in Notification Center.
                // Leaving them there is the mirror of the phantom badge: the user clears the app
                // and still finds a stack of banners describing alerts they have already seen.
                if unreadCount == 0 {
                    UNUserNotificationCenter.current().removeAllDeliveredNotifications()
                }
            } catch {
                guard session == sessionEpoch else { return }
                AppActions.shared.reportMutationFailure(
                    AppError.from(error), action: "mark your notifications read"
                )
                load()
            }
        }.value
    }

    /// In-memory only. `NotificationEventDTO` is immutable and decode-only, so the read
    /// stamp is applied by rebuilding the affected rows through a lightweight wrapper the
    /// view reads instead of mutating the DTO.
    ///
    /// The count moves only for rows it is known to count: DELIVERED rows of the loaded list that
    /// were still unread. The server's unread count is `push_state = 'sent'`; a held, failed or
    /// no-device row was never in it (review 2026-12-24 #3, INBOX-F1).
    ///
    /// The count is not always the list's: `refreshUnreadCount` replaces it without touching
    /// `items`. A row listed as held or pending may have been sent since, and a count read after
    /// that counts it. Nothing here tells whether one was, so such a row is left to the server's
    /// answer, which comes back with the read. That holds whether the user taps the listed copy
    /// or a push's detail screen passes a fresher copy that says it was sent. Until the answer,
    /// the badge can read one too high. Taking the row off on the fresher copy's word would read
    /// one too LOW when no count was read since its push (the tap's own refresh still in flight),
    /// the class of bug below (review 2026-12-25 #4, A7).
    ///
    /// A push's detail screen marks a row fetched on its own, and after a reset (or before any
    /// load) the count is the reset's 0, not the badge's: taking one off it published 0 and wiped
    /// the badge until the answer came back, the bug `markReadFromNotificationAction` documents
    /// (review 2026-12-24, item F). The answer is the count then.
    private func applyOptimisticRead(ids: [String]) {
        guard !ids.isEmpty else { return }
        let marked = Set(ids)
        let counted = items.filter { marked.contains($0.id) && !isRead($0) && $0.wasDelivered }.count
        readEpoch &+= 1
        locallyRead.formUnion(marked)
        guard counted > 0 else { return }
        unreadCount = max(0, unreadCount - counted)
        AppState.notificationUnreadDidChange(unreadCount)
    }

    /// Ids marked read on this device but not yet confirmed by the server. The row view
    /// ORs this with `item.isRead`, so the dot disappears immediately on tap without
    /// pretending the DTO changed.
    @Published private(set) var locallyRead: Set<String> = []

    func isRead(_ item: NotificationEventDTO) -> Bool {
        item.isRead || locallyRead.contains(item.id)
    }

    /// Ids that were still unread when this viewing session began.
    ///
    /// The Alerts tab clears the badge by marking everything read once Activity is on the
    /// screen — which is the whole point, since the reported bug was a badge nothing could clear.
    /// Without this snapshot that would blank every row as it appeared, so the screen you
    /// opened to see what was new would tell you nothing.
    @Published private(set) var unreadOnOpen: Set<String> = []

    /// Draw the "new" dot for rows that were unread when you arrived, even once the
    /// mark-all-read below has landed.
    func showsUnreadDot(_ item: NotificationEventDTO) -> Bool {
        unreadOnOpen.contains(item.id) || !isRead(item)
    }

    /// Mark everything read because the user is LOOKING at the list.
    ///
    /// Separate from `markAllRead()` — that one is the explicit toolbar action and carries no
    /// snapshot. Safe to call on every appearance; the snapshot grows within a viewing session
    /// and ends with it (`endViewingSession`).
    ///
    /// ⚠️ **Reconciles the icon badge even when there is nothing to mark.** It used to
    /// `guard unreadCount > 0` and return, which made the screen whose entire job is to clear
    /// the badge a no-op in precisely the case that needs it: the badge stale-HIGH while this
    /// view model's in-memory count is already 0. That is reachable from a push tap, from
    /// `reset()`, and from any load that failed — and it is what the phantom "1" report was.
    /// Publishing a 0 we already believe costs one local write and is idempotent.
    func markAllReadOnView() async {
        guard hasUnreadToMark else {
            AppState.notificationUnreadDidChange(unreadCount)
            return
        }
        unreadOnOpen.formUnion(items.filter { !isRead($0) }.map(\.id))
        await markAllRead()
    }

    /// The user left the list, so its rows are no longer "new". Not done by a load: a refresh
    /// must not blank the dots of someone still looking.
    func endViewingSession() {
        viewingEpoch &+= 1
        if !unreadOnOpen.isEmpty { unreadOnOpen = [] }
    }

    /// Clear everything when the session ends.
    ///
    /// auth.md §7: any store not keyed by user id must be reset when a session ends, or
    /// the next account to sign in on this device inherits the previous user's rows.
    ///
    /// Also run by the Alerts tab on every identity move, and a reconnect of the SAME account is
    /// one. So a held read stays only when it names the account signed in now: every session end
    /// clears the profile before it gets here (an account switch names the account coming in),
    /// and an untagged read names no account, so neither keeps any.
    func reset() {
        loadTask?.cancel()
        isFullLoadInFlight = false
        invalidatePaging()
        sessionEpoch &+= 1
        readEpoch &+= 1
        let kept = heldReadKeys.filter { AppActions.shared.pushRecipient($0.sentTo) == .signedInAccount }
        // An untagged read names no account, so a reconnect of the same account drops it too: a
        // lost tap, kept in the log (`.warning`). The rest name an account that is not the one
        // signed in now, which only a session end or an account switch leaves: by design.
        let untagged = heldReadKeys.filter { $0.sentTo == nil }.count
        let otherAccounts = heldReadKeys.count - kept.count - untagged
        if untagged > 0 {
            log.warning("held mark-as-read dropped at reset: \(untagged, privacy: .public) that name no account")
        }
        if otherAccounts > 0 {
            log.info("held mark-as-read dropped at reset: \(otherAccounts, privacy: .public) for an account not signed in now")
        }
        heldReadKeys = kept
        items = []
        unreadCount = 0
        nextCursor = nil
        locallyRead = []
        unreadOnOpen = []
        state = .loading
        // A count read stood aside for the load cancelled above, which now publishes nothing:
        // asked for again, after the reset (signed out, it stops at its first guard).
        askForTheCountTheLoadOwed()
    }
}
