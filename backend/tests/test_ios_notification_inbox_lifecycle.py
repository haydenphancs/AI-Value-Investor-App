"""The inbox's lifetime rules: what ends a visit, a page, a session, and what must survive a view.

`NotificationInboxViewModel` became a process-wide singleton so the badge could refresh away from
the Alerts tab. Everything it used to get for free by dying with the view (an ended visit, a
dropped page, a cancelled request) is now a rule somebody has to write down. 2026-12-19 bugs:
cancelled requests toasted "Couldn't …", rows stayed "New" forever, a failed load marked alerts
read unseen, a stale page was spliced into a refreshed list, paging stalled under a filter, and
a push tapped at the sign-in wall opened inside the next account. 2026-12-24: a lock-screen Mark
as Read held through a same-account reconnect was dropped by the Alerts tab's reset, and a sign-in
fan-out cut at its identity fence stayed cut for the rest of the process.

There is no XCTest target, so these are source scans: comment-stripped, bound to one declaration,
and every check is run against an in-memory mutant that must FAIL it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_VM = _IOS / "ViewModels" / "NotificationInboxViewModel.swift"
_SECTION = _IOS / "Views" / "Organisms" / "NotificationInboxSection.swift"
_TAB = _IOS / "Views" / "Organisms" / "AlertsTabContent.swift"
_STATE = _IOS / "Core" / "State" / "AppState.swift"
_CONTENT = _IOS / "ContentView.swift"


def _strip(src: str) -> str:
    return "\n".join(re.sub(r"(^|\s)//.*$", "", line) for line in src.splitlines())


def _read(path: Path) -> str:
    assert path.exists(), f"{path} is missing — this guard would otherwise pass vacuously"
    return _strip(path.read_text(encoding="utf-8"))


def _block(src: str, header: str) -> str:
    """The braces that follow `header`, which must occur exactly once."""
    assert src.count(header) == 1, f"{header!r} occurs {src.count(header)} times"
    start = src.index("{", src.index(header) + len(header) - 1)
    depth = 0
    for i in range(start, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start : i + 1]
    raise AssertionError(f"unbalanced braces after {header!r}")


def _ordered(body: str, *tokens: str) -> None:
    at = -1
    for token in tokens:
        nxt = body.find(token, at + 1)
        assert nxt != -1, f"{token!r} is missing, or not after what must precede it"
        at = nxt


# ── the checks ───────────────────────────────────────────────────────────────


def _cancelled_mutations_are_silent(src: str) -> None:
    _ordered(
        _block(src, "func reportMutationFailure("),
        "if appError.isCancellation { return }", "Analytics.shared.track", "showToast(",
    )


def _read_posts_outlive_the_view(src: str) -> None:
    for header, call in (
        ("func markRead(_ item: NotificationEventDTO) async", "repository.markRead(ids:"),
        ("func markAllRead() async", "repository.markAllRead()"),
    ):
        _ordered(_block(src, header), "await Task {", call, "}.value")
    _ordered(
        _block(src, "private func fetchNextPage() async"),
        "let task = Task { await performNextPage(", "pageTask = task", "await task.value",
    )


def _mark_gate_is_the_rows_not_the_badge(src: str) -> None:
    gate = _block(src, "private var hasUnreadToMark: Bool")
    assert "unreadCount > 0 || !markableItems.isEmpty" in gate, (
        "an undelivered row no longer counts, so it stays New forever"
    )
    assert '!$0.isRead && $0.deliveryState != "deferred"' in _block(
        src, "private var markableItems: [NotificationEventDTO]"
    ), "a held row counts, so the mark-all posts again on every visit"
    for header in ("func markAllRead() async", "func markAllReadOnView() async"):
        body = _block(src, header)
        assert "guard hasUnreadToMark else {" in body, f"{header} gates on something else"
        assert "guard unreadCount > 0" not in body


def _a_held_row_is_not_read_before_it_is_sent(src: str) -> None:
    """Held at 23:00, delivered at 07:00 in the same process: `locallyRead` outlives the visit, so
    an id put there by the mark-all hid the dot of a row the badge was counting."""
    body = _block(src, "func markAllRead() async")
    assert "applyOptimisticRead(ids: markableItems.map(\\.id))" in body
    assert body.count("applyOptimisticRead(") == 1


def _a_visit_ends(src: str) -> None:
    ended = _block(src, "func endViewingSession()")
    assert "unreadOnOpen = []" in ended and "viewingEpoch &+= 1" in ended
    _ordered(
        _block(src, "func markRead(_ item: NotificationEventDTO) async"),
        "unreadOnOpen.remove(item.id)", "guard !item.isRead",
    )
    for header in ("func load()", "private func performLoad() async"):
        body = _block(src, header)
        assert "unreadOnOpen" not in body and "endViewingSession" not in body, (
            "a refresh blanks the dots of a user who is still looking"
        )


def _the_tab_ends_the_visit(src: str) -> None:
    change = _block(src, ".onChange(of: isActiveTab)")
    assert "if !isActive { notifications.endViewingSession() }" in change
    assert "endViewingSession()" in _block(src, ".onDisappear")


def _only_a_landed_page_is_marked_read(src: str) -> None:
    for header in ("private func loadAll() async", "private func refreshAll() async"):
        gated = _block(_block(src, header), "if await notifications.loadAndWait()")
        assert "markAllReadOnView()" in gated
        assert _block(src, header).count("markAllReadOnView()") == 1
    assert "notifications.load()" not in src, "a bare load() never marks what it brings in"
    assert "errorNotice(message) { Task { await loadAll() } }" in src


def _load_reports_whether_it_landed(src: str) -> None:
    _ordered(
        _block(src, "func loadAndWait() async -> Bool"),
        "load()", "let visit = viewingEpoch", "let mine = loadTask", "await mine?.value",
        "mine?.isCancelled == false && lastLoadApplied && visit == viewingEpoch",
    )
    _ordered(_block(src, "func load()"), "lastLoadApplied = false", "Task {")
    body = _block(src, "private func performLoad() async")
    assert src.count("lastLoadApplied = true") == 1
    _ordered(body, "guard !Task.isCancelled", "items = page.items", "lastLoadApplied = true",
             "} catch {")


def _a_stale_page_is_dropped(src: str) -> None:
    page = _block(src, "private func performNextPage(")
    _ordered(
        page, "await repository.fetchNotifications", "guard started == pageGeneration",
        "items.append", "} catch {", "guard started == pageGeneration", "reportMutationFailure",
    )
    assert "if started == pageGeneration { isLoadingMore = false }" in page
    assert "pageGeneration &+= 1" in _block(src, "private func invalidatePaging()")
    assert "isLoadingMore = false" in _block(src, "private func invalidatePaging()"), (
        "the owning page no longer clears the spinner, so paging is blocked for good"
    )
    for header in ("func load()", "func reset()"):
        assert "invalidatePaging()" in _block(src, header)
    _ordered(
        _block(src, "private func performLoad() async"),
        "guard !Task.isCancelled", "invalidatePaging()", "items = page.items",
    )


def _a_read_never_crosses_a_session(src: str) -> None:
    assert src.count("sessionEpoch &+= 1") == 1
    assert "sessionEpoch &+= 1" in _block(src, "func reset()")
    for header, call in (
        ("func markRead(_ item: NotificationEventDTO) async", "repository.markRead(ids:"),
        ("func markAllRead() async", "repository.markAllRead()"),
    ):
        _ordered(
            _block(src, header), "let session = sessionEpoch", call,
            "guard session == sessionEpoch", "unreadCount = result.unreadCount",
        )
    # A tapped push's read names its account, so its answer is judged by that account: a reset for
    # the same account keeps it, any other account drops it. An untagged one, by the session.
    _ordered(
        _block(src, "func markReadFromNotificationAction(dedupKey: String?, sentTo: String?) async"),
        "let session = sessionEpoch", "repository.markRead(dedupKeys:",
        "guard readAnswerApplies(sentTo: sentTo, session: session) else { return }",
        "unreadCount = result.unreadCount",
    )
    _ordered(
        _block(src, "private func readAnswerApplies(sentTo: String?, session: Int) -> Bool"),
        "guard sentTo != nil else { return session == sessionEpoch }",
        "return AppActions.shared.pushRecipient(sentTo) == .signedInAccount",
    )


def _paging_continues_under_a_filter(src: str) -> None:
    _ordered(
        _block(src, "static func rows("),
        '.task(id: "\\(viewModel.pagingKey)|\\(groups.count)")',
        "autoLoadNextPage(renderedRows: groups.count)",
        "pagingFooter(viewModel: viewModel, renderedRows: groups.count)",
    )
    _ordered(
        _block(src, "private static func pagingFooter("),
        "needsManualPaging(renderedRows: renderedRows)", 'Button("Load more")', "loadNextPage()",
    )


def _a_list_with_every_row_hidden_still_pages(src: str) -> None:
    _ordered(
        _block(src, "static func emptyListPaging("),
        "if viewModel.hasNextPage {", "Color.clear.frame(height: 1)",
        "pagingFooter(viewModel: viewModel, renderedRows: 0)",
        ".task(id: viewModel.pagingKey)", "autoLoadNextPage(renderedRows: 0)",
    )


def _the_empty_branch_offers_paging(src: str) -> None:
    empty = _block(_block(src, "private func notificationRows("), "if items.isEmpty")
    # Beside the notice, not inside it: with roll-ups showing, the notice is suppressed.
    rest = empty.replace(_block(empty, "if isFiltered && !hasRollups"), "")
    assert "NotificationInboxSection.emptyListPaging(viewModel: notifications)" in rest


def _automatic_paging_is_bounded(src: str) -> None:
    key = _block(src, "var pagingKey: String")
    assert "pageGeneration" in key and "nextCursor" in key
    _ordered(
        _block(src, "func autoLoadNextPage(renderedRows: Int) async"),
        "!isLoadingMore", "!isFullLoadInFlight", "fruitlessAutoPages + 1",
        "guard fruitlessAutoPages < Self.maxFruitlessAutoPages",
        "pagingPausedAtRows = renderedRows", "return", "fetchNextPage()",
    )
    assert "nextCursor != nil" in _block(src, "func needsManualPaging(renderedRows: Int) -> Bool")
    _ordered(_block(src, "private func performNextPage("), "} catch {", "pagingPausedAtRows =")


def _a_session_end_takes_its_banners(src: str) -> None:
    assert "removeAllDeliveredNotifications()" in _block(
        src, "private func discardDataForEndedSession()"
    )


def _a_parked_push_has_an_age_and_an_owner(src: str) -> None:
    parked = _block(src, "var pendingPushNotification: PushedNotification?")
    _ordered(
        parked, "guard pendingPushNotification != nil else { return }",
        "pushParkedAt = Date()", "pushParkedAtWall = auth.status == .unauthenticated",
        "pushParkedFor = pendingPushNotification?.recipientTag",
    )
    gate = _block(src, "func canOpenParkedPush(now: Date = Date()) -> Bool")
    # A tagged push is judged by the account it was SENT to (auth.md §7, 2026-12-22) before the
    # best guess, which an untagged push (a server from before the tag) still takes.
    _ordered(
        gate, "now.timeIntervalSince(pushParkedAt) <= PendingDeepLink.maxAge", "return false",
        "switch pushRecipient(pushParkedFor) {", "case .untagged:", "break",
        "guard pushParkedAtWall, let ended = endedSessionUserId else { return true }",
        "guard user.profile?.id == ended", "return false",
    )
    tagged = re.findall(r"\bpushParkedFor\s*=(?!=)", src)
    assert len(tagged) == 1 and "pushParkedFor = pendingPushNotification?.recipientTag" in parked, (
        "the parked push's recipient has a second writer: it must come from the push itself")
    assert "deliveredAt" not in gate, "an hours-old alert tapped just now must still open"
    ended = re.sub(r"\s+", " ", _block(src, "private var lastAuthenticatedUserId: String?"))
    assert ("let ended = oldValue ?? deviceStoresOwner endingSessionOwner = ended "
            "if let pushOwner = oldValue ?? stampOrLaunchOwner { endedSessionUserId = pushOwner }") in ended, (
        "a session end names no owner for the parked push, or names a sign-in adopted without its profile")
    # A sign-in adopted without its profile never registered this phone for pushes: an alert that still
    # arrives is an earlier account's, so it is never the parked push's owner (review 2026-12-22).
    recorded = re.sub(r"\s+", " ", _block(src, "private var stampOrLaunchOwner: String?"))
    assert "adoptedSessionOwner" not in recorded and recorded.startswith(
        "{ if let stamp = UserDefaults.standard.string(forKey: Self.deviceStoresOwnerKey), !stamp.isEmpty "
        "{ return stamp }"), "the parked push's owner can be a sign-in adopted without its profile"
    writers = re.findall(r"\bendedSessionUserId\s*=(?!=)", src)
    assert len(writers) == 1 and "endedSessionUserId = pushOwner" in ended, (
        "the parked push's owner has a second writer: a sign-in adopted without its profile can be named the "
        "owner of the previous account's alerts")


def _the_shell_asks_before_opening(src: str) -> None:
    _ordered(
        _block(src, ".onChange(of: appState.pendingPushNotification, initial: true)"),
        "!appState.parkedPushAwaitsIdentity else { return }",
        "appState.pendingPushNotification = nil", "guard appState.canOpenParkedPush()",
        "presentTappedPush(pushed)",
    )


def _a_push_waits_for_an_unknown_identity(src: str) -> None:
    """Tapped at the wall, signed in, but `/users/me` failed: nil is not "somebody else".

    A tagged push waits for a CONFIRMED account wherever it was tapped; only an untagged one keeps
    the wall guess (auth.md §7)."""
    _ordered(
        _block(src, "var parkedPushAwaitsIdentity: Bool"),
        "if pushParkedFor != nil { return pushRecipient(pushParkedFor) == .unconfirmed }",
        "return pushParkedAtWall && endedSessionUserId != nil && user.profile == nil",
    )


def _the_shell_asks_again_when_the_session_settles(src: str) -> None:
    _ordered(
        _block(src, ".onChange(of: appState.auth.status)"),
        "status == .authenticated", "let pushed = appState.pendingPushNotification",
        "appState.pendingPushNotification = nil", "guard appState.canOpenParkedPush()",
        "presentTappedPush(pushed)",
    )


def _a_read_that_did_not_land_is_retried(src: str) -> None:
    hold = _block(src, "private func holdRead(")
    _ordered(hold, "guard heldReadIsLive(sentTo: sentTo, session: session)", "isSignedIn",
             "isRestoringSession", "insert(")
    assert _block(
        src, "func markReadFromNotificationAction(dedupKey: String?, sentTo: String?) async"
    ).count("holdRead(dedupKey, sentTo: sentTo, session: session)") == 3
    _ordered(
        _block(src, "func retryHeldReads() async"),
        "!heldReadKeys.isEmpty", "heldReadKeys = []",
        "guard heldReadIsLive(sentTo: read.sentTo, session: session)",
        "markReadFromNotificationAction(dedupKey: read.dedupKey, sentTo: read.sentTo)",
    )
    _ordered(
        _block(src, "func refreshUnreadCount() async"),
        "isSignedIn", "await retryHeldReads()", "repository.fetchNotifications",
    )


def _a_held_read_outlives_a_reset_for_its_account(src: str) -> None:
    """The Alerts tab resets the inbox on every identity move, a same-account reconnect's included,
    and the reset cleared every held read: a Mark as Read tapped on the lock screen while the
    session was healing was lost. A read tagged with its account now outlives a reset for that
    account, and is still judged by it when sent; an untagged one (a dedup key repeats across
    accounts) still dies with its inbox session. A reset keeps a read only for the account signed
    in at that moment."""
    live = _block(src, "private func heldReadIsLive(sentTo: String?, session: Int) -> Bool")
    assert re.fullmatch(r"\{\s*sentTo != nil \|\| session == sessionEpoch\s*\}", live), (
        "a held read is no longer judged by its account when tagged and by its session otherwise")
    reset = _block(src, "func reset()")
    assert "heldReadKeys = []" not in reset, "a reset for the same account drops its held reads again"
    _ordered(
        reset,
        "let kept = heldReadKeys.filter { AppActions.shared.pushRecipient($0.sentTo) == .signedInAccount }",
        "heldReadKeys = kept",
    )
    loop = _block(_block(src, "func retryHeldReads() async"), "for read in held")
    _ordered(loop, "guard heldReadIsLive(sentTo: read.sentTo, session: session) else {", "continue",
             "markReadFromNotificationAction(dedupKey: read.dedupKey, sentTo: read.sentTo)")
    assert "return" not in loop, "a reset during the retry abandons every read after it, tagged or not"


def _every_dropped_read_is_logged(src: str) -> None:
    """A held read that is never sent leaves its row unread, and nothing said why (2026-12-24)."""
    _ordered(_block(src, "private func holdRead("), "else {", "log.info(", "return", "}",
             "heldReadKeys.insert(")
    _ordered(_block(_block(src, "func retryHeldReads() async"), "for read in held"),
             "else {", "log.info(", "continue")
    _ordered(_block(src, "func reset()"), "if kept.count != heldReadKeys.count {", "log.info(",
             "heldReadKeys = kept")


def _a_healed_session_retries_too(src: str) -> None:
    healed = _block(src, "if let userId, userId == lastAuthenticatedUserId {")
    _ordered(healed, "retryHeldReads()", "return")


def _a_cut_fan_out_is_finished_for_its_account(src: str) -> None:
    """A same-credential restore that failed for a transient reason while a sign-in's fan-out was
    in its StoreKit / credits awaits disarmed the client, which moved the identity, so the fence
    stopped the fan-out. `lastAuthenticatedUserId` still named the account, so every heal took the
    same-account branch and never did the work below the fence: the Learn progress kept at the last
    session end, the Learn stores and the badge waited for the next launch (2026-12-24)."""
    oa = _block(src, "private func onAuthenticated(userId: String? = nil, identity: Int) async")
    healed = _block(oa, "if let userId, userId == lastAuthenticatedUserId {")
    _ordered(_block(healed, "if fanOutOwedTo == userId"), "fanOutOwedTo = nil",
             "finishCutFanOut(userId: userId)")
    _ordered(healed, "if fanOutOwedTo == userId", "return")
    full = oa.replace(healed, "")
    # Numbered before the first await, so a fan-out that resumes after a newer one started knows.
    _ordered(full, "lastAuthenticatedUserId = userId", "fanOutOwedTo = nil", "fanOutsStarted &+= 1",
             "let fanOut = fanOutsStarted", "await StoreKitService.shared.drainUnfinishedTransactions()",
             "guard identity == identityGeneration else")
    _ordered(_block(full, "guard identity == identityGeneration else"),
             "noteCutFanOut(userId: userId, fanOut: fanOut)", "return")
    _ordered(
        _block(src, "private func noteCutFanOut(userId: String?, fanOut: Int)"),
        "guard let userId, userId == lastAuthenticatedUserId, fanOut == fanOutsStarted else { return }",
        "if auth.status == .authenticated, user.profile?.id == userId {",
        "finishCutFanOut(userId: userId)", "} else {", "fanOutOwedTo = userId",
    )
    _ordered(_block(src, "private func finishCutFanOut(userId: String)"),
             "EndedLearnProgress.restore(for: userId)", "hydrateLearnStores()", "refreshUnreadCount()")


def _two_investors_are_two_rows(src: str) -> None:
    key = _block(src, "private static func groupKey(_ item: NotificationEventDTO) -> String?")
    assert 'return "\\(item.kind)|\\(ticker)|\\(item.route["whale_id"] ?? "")"' in key


# ── each check, and the mutants it must catch ────────────────────────────────

def _a_tapped_read_fences_the_count_read_beside_it(src):
    body = _block(src, "func markReadFromNotificationAction(")
    assert 0 < body.find("readEpoch &+= 1") < body.find("unreadCount = result.unreadCount")


_CASES = [
    (_cancelled_mutations_are_silent, _STATE, [
        ("if appError.isCancellation { return }\n\n        \n        \n        Analytics.shared.track(.mutationFailed",
         "Analytics.shared.track(.mutationFailed"),
    ]),
    (_read_posts_outlive_the_view, _VM, [
        ("await Task {\n            do {\n                let result = try await repository.markAllRead()",
         "do {\n            do {\n                let result = try await repository.markAllRead()"),
        ("await task.value", "task.cancel()"),
    ]),
    (_mark_gate_is_the_rows_not_the_badge, _VM, [
        ("|| !markableItems.isEmpty", "&& !markableItems.isEmpty"),
        (' && $0.deliveryState != "deferred"', ""),
        ("guard hasUnreadToMark else { return }", "guard unreadCount > 0 else { return }"),
    ]),
    (_a_held_row_is_not_read_before_it_is_sent, _VM, [
        ("ids: markableItems.map", "ids: items.filter { !$0.isRead }.map"),
    ]),
    (_a_visit_ends, _VM, [
        ("if !unreadOnOpen.isEmpty { unreadOnOpen = [] }", ""),
        ("if unreadOnOpen.contains(item.id) { unreadOnOpen.remove(item.id) }", ""),
    ]),
    (_the_tab_ends_the_visit, _TAB, [
        (".onDisappear { notifications.endViewingSession() }", ""),
        ("if !isActive { notifications", "if isActive { notifications"),
    ]),
    (_only_a_landed_page_is_marked_read, _TAB, [
        ("{ Task { await loadAll() } }\n                .padding",
         "{ notifications.load() }\n                .padding"),
        ("if await notifications.loadAndWait() {\n            await notifications.markAllReadOnView()\n        }\n        await priceAlerts.load()",
         "_ = await notifications.loadAndWait()\n        await notifications.markAllReadOnView()\n        await priceAlerts.load()"),
    ]),
    (_load_reports_whether_it_landed, _VM, [
        (" && lastLoadApplied && visit == viewingEpoch", ""),
        ("mine?.isCancelled == false && ", ""),
        ("        lastLoadApplied = false\n        loadTask", "        loadTask"),
    ]),
    (_a_stale_page_is_dropped, _VM, [
        ("guard started == pageGeneration else { return }\n            \n", "\n"),
        ("if started == pageGeneration { isLoadingMore = false }", "isLoadingMore = false"),
        ("invalidatePaging()\n            items = page.items", "items = page.items"),
    ]),
    (_a_read_never_crosses_a_session, _VM, [
        ("sessionEpoch &+= 1", ""),
        ("repository.markAllRead()\n                guard session == sessionEpoch else { return }",
         "repository.markAllRead()"),
        ("guard readAnswerApplies(sentTo: sentTo, session: session) else { return }", ""),
        ("guard sentTo != nil else { return session == sessionEpoch }",
         "guard sentTo != nil else { return true }"),
        ("return AppActions.shared.pushRecipient(sentTo) == .signedInAccount",
         "return AppActions.shared.pushRecipient(sentTo) != .anotherAccount"),
    ]),
    (_paging_continues_under_a_filter, _SECTION, [
        ('.task(id: "\\(viewModel.pagingKey)|\\(groups.count)")', ".task"),
        ('Button("Load more")', 'Text("Load more")'),
    ]),
    (_a_list_with_every_row_hidden_still_pages, _SECTION, [
        (".task(id: viewModel.pagingKey)", ".task"),
        ("await viewModel.autoLoadNextPage(renderedRows: 0)", ""),
        ("pagingFooter(viewModel: viewModel, renderedRows: 0)", ""),
    ]),
    (_the_empty_branch_offers_paging, _TAB, [
        ("                }\n                NotificationInboxSection.emptyListPaging(viewModel: notifications)\n",
         "                NotificationInboxSection.emptyListPaging(viewModel: notifications)\n                }\n"),
        ("NotificationInboxSection.emptyListPaging(viewModel: notifications)", ""),
    ]),
    (_automatic_paging_is_bounded, _VM, [
        ("guard fruitlessAutoPages < Self.maxFruitlessAutoPages", "guard true"),
        ('|\\(nextCursor ?? "")"', '"'),
        ("pagingPausedAtRows = autoPageRows", ""),
    ]),
    (_a_session_end_takes_its_banners, _STATE, [
        ("UNUserNotificationCenter.current().removeAllDeliveredNotifications()", ""),
    ]),
    (_a_parked_push_has_an_age_and_an_owner, _STATE, [
        ("pushParkedAtWall = auth.status == .unauthenticated", ""),
        ("guard user.profile?.id == ended", "guard user.profile?.id != nil"),
        ("oldValue ?? deviceStoresOwner", "oldValue"),
        ("oldValue ?? stampOrLaunchOwner", "oldValue ?? deviceStoresOwner"),
        ("oldValue ?? stampOrLaunchOwner", "oldValue"),
        ("guard let subject = launchCredentialRead?.subject, !subject.isEmpty else { return nil }",
         "guard let subject = launchCredentialRead?.subject, !subject.isEmpty else { return adoptedSessionOwner }"),
        ("            adoptedSessionOwner = account\n",
         "            adoptedSessionOwner = account\n            endedSessionUserId = account\n"),
        ("            pushParkedFor = pendingPushNotification?.recipientTag\n", ""),
        ("switch pushRecipient(pushParkedFor) {", "switch pushRecipient(nil) {"),
        ("        case .untagged:\n            break\n", "        case .untagged:\n            return true\n"),
        ("        pendingPushNotification = nil\n        pendingResearchTicker = nil\n",
         "        pendingPushNotification = nil\n        pushParkedFor = nil\n        pendingResearchTicker = nil\n"),
    ]),
    (_the_shell_asks_before_opening, _CONTENT, [
        ("guard appState.canOpenParkedPush() else { return }", ""),
        (", !appState.parkedPushAwaitsIdentity else", " else"),
    ]),
    (_the_shell_asks_again_when_the_session_settles, _CONTENT, [
        ("guard status == .authenticated,", "guard status == .unauthenticated,"),
    ]),
    (_a_push_waits_for_an_unknown_identity, _STATE, [
        (" && user.profile == nil", ""),
        ("pushParkedAtWall && endedSessionUserId", "endedSessionUserId"),
        ("pushRecipient(pushParkedFor) == .unconfirmed }", "pushRecipient(pushParkedFor) == .anotherAccount }"),
        ("        if pushParkedFor != nil { return pushRecipient(pushParkedFor) == .unconfirmed }\n", ""),
    ]),
    (_a_read_that_did_not_land_is_retried, _VM, [
        ("await retryHeldReads()", ""),
        ("AppActions.shared.isSignedIn || AppActions.shared.isRestoringSession else", "true else"),
        ("guard heldReadIsLive(sentTo: sentTo, session: session),", "guard true,"),
        ("guard heldReadIsLive(sentTo: read.sentTo, session: session) else {", "if false {"),
    ]),
    (_a_held_read_outlives_a_reset_for_its_account, _VM, [
        # What the reset and the retry did before 2026-12-24.
        ("        heldReadKeys = kept\n", "        heldReadKeys = []\n"),
        ("guard heldReadIsLive(sentTo: read.sentTo, session: session) else {",
         "guard session == sessionEpoch else {"),
        ("                continue\n", "                return\n"),
        # Kept across a session end, or kept untagged.
        ("pushRecipient($0.sentTo) == .signedInAccount", "pushRecipient($0.sentTo) != .anotherAccount"),
        ("sentTo != nil || session == sessionEpoch", "session == sessionEpoch"),
        ("sentTo != nil || session == sessionEpoch", "sentTo != nil && session == sessionEpoch"),
        ("sentTo != nil || session == sessionEpoch", "true"),
    ]),
    (_every_dropped_read_is_logged, _VM, [
        ('            log.info("mark-as-read dropped: no session can hold it (tagged: '
         '\\(sentTo != nil, privacy: .public))")\n', ""),
        ('                log.info("held mark-as-read dropped: it names no account, and the inbox was '
         'reset since it was held")\n', ""),
        ('            log.info("held mark-as-read dropped at reset: '
         '\\(self.heldReadKeys.count - kept.count, privacy: .public)")\n', ""),
    ]),
    (_a_tapped_read_fences_the_count_read_beside_it, _VM, [
        ("readEpoch &+= 1\n            unreadCount = result.unreadCount", "unreadCount = result.unreadCount"),
    ]),
    (_a_healed_session_retries_too, _STATE, [
        ("Task { await NotificationInboxViewModel.shared.retryHeldReads() }", ""),
    ]),
    (_a_cut_fan_out_is_finished_for_its_account, _STATE, [
        # The process before 2026-12-24: the fence just stopped, and nothing finished the work.
        ("            noteCutFanOut(userId: userId, fanOut: fanOut)\n", ""),
        ("            if fanOutOwedTo == userId {\n                fanOutOwedTo = nil\n"
         "                finishCutFanOut(userId: userId)\n            }\n", ""),
        # Finished twice, or for a session still disarmed, or never cleared.
        (", fanOut == fanOutsStarted else { return }", " else { return }"),
        ("        fanOutOwedTo = nil\n        fanOutsStarted &+= 1\n", "        fanOutsStarted &+= 1\n"),
        ("        fanOutsStarted &+= 1\n        let fanOut = fanOutsStarted\n",
         "        let fanOut = fanOutsStarted\n"),
        ("if auth.status == .authenticated, user.profile?.id == userId {", "if true {"),
        ("guard let userId, userId == lastAuthenticatedUserId,", "guard let userId,"),
        # Finished without what it owed.
        ("        EndedLearnProgress.restore(for: userId)\n        hydrateLearnStores()\n",
         "        hydrateLearnStores()\n"),
        ("        Task { await inbox.refreshUnreadCount() }\n", ""),
    ]),
    (_two_investors_are_two_rows, _SECTION, [
        ('|\\(item.route["whale_id"] ?? "")', ""),
    ]),
]


@pytest.mark.parametrize("check,path,_m", _CASES, ids=[c[0].__name__.strip("_") for c in _CASES])
def test_the_rule_holds(check, path, _m):
    check(_read(path))


@pytest.mark.parametrize(
    "check,path,old,new",
    [(c, p, o, n) for c, p, ms in _CASES for o, n in ms],
    ids=[f"{c.__name__.strip('_')}-{i}" for c, _p, ms in _CASES for i, _ in enumerate(ms)],
)
def test_each_check_catches_its_mutant(check, path, old, new):
    src = re.sub(r"[ \t]+$", "", _read(path), flags=re.M)
    old = re.sub(r"[ \t]+$", "", old, flags=re.M)
    assert old in src, "the mutant no longer applies; update it with the source"
    with pytest.raises(AssertionError):
        check(src.replace(old, new, 1))
