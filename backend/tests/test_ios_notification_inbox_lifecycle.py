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
_DELEGATE = _IOS / "Core" / "AppDelegate.swift"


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


def _depth_at(body: str, at: int) -> int:
    """How many braces are open at `at` in `body`, which starts with its own `{`."""
    return body[:at].count("{") - body[:at].count("}")


# What a pinned log line may interpolate: a Bool or a count, never an id. A dedup key or an account
# says whose alert it was, and `[^"\n]*` let `\(userId, privacy: .public)` through (review
# 2026-12-24, item S).
_LOG_TEXT = r'(?:[^"\\\n]|\\\((?:sentTo != nil|untagged|otherAccounts|cleared), privacy: \.public\))*'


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
    # The page's own: the Activity header has an `.onDisappear` too, for what is on the screen.
    assert "        .onDisappear { notifications.endViewingSession() }\n" in src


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
        "guard readAnswerApplies(sentTo: sentTo, session: session) else { return false }",
        "unreadCount = result.unreadCount",
    )
    # Beside the session bump: a reset moves read state too, or a tapped push's read counted before
    # it is written over the reset's count (review 2026-12-24, item O).
    assert re.search(r"^[ \t]*sessionEpoch &\+= 1\n[ \t]*readEpoch &\+= 1$", _block(src, "func reset()"), re.M), (
        "a reset no longer moves read state with the session")
    # The whole body: an `||` or an early `return true` passes every ordered token (review 2026-12-24).
    assert re.fullmatch(
        r"\{\s*guard sentTo != nil else \{ return session == sessionEpoch \}\s*"
        r"return AppActions\.shared\.pushRecipient\(sentTo\) == \.signedInAccount\s*\}",
        _block(src, "private func readAnswerApplies(sentTo: String?, session: Int) -> Bool"),
    ), "a read's answer is judged by something other than its account, or its session when untagged"


def _a_late_read_answer_asks_again(src: str) -> None:
    """A tapped push's answer was counted before whatever moved read state while it was out (a reset
    for the same account, then the Alerts tab's mark-all; another read), and writing it put an older
    count on the badge: 4 on a fully read inbox until the next foreground (review 2026-12-24). It
    is not written, and the CALLER asks for the count again: the lock-screen action awaits it, because
    iOS may suspend the app as soon as that returns, and an unawaited ask left the icon one too high
    (review 2026-12-24, item A). Never asked from inside: `refreshUnreadCount` sends the held reads
    through this first, so an ask from here would go round."""
    body = _block(src, "func markReadFromNotificationAction(dedupKey: String?, sentTo: String?) async -> Bool")
    _ordered(
        body, "guard await APIClient.shared.currentAuthToken() != nil else {", "let reads = readEpoch",
        "try await repository.markRead(dedupKeys: [dedupKey])",
        "guard readAnswerApplies(sentTo: sentTo, session: session) else { return false }",
        "let current = reads == readEpoch", "readEpoch &+= 1", "guard current else {",
        "unreadCount = result.unreadCount",
    )
    # Whole: `|| true`, `|| sentTo != nil` and `|| session == sessionEpoch` each wrote a stale count
    # and passed every token (review 2026-12-24, item N).
    currents = re.findall(r"^[ \t]*let current = (.*)$", body, re.M)
    assert currents == ["reads == readEpoch"], (
        f"a late answer is judged by {currents}, not by whether read state moved while it was out")
    assert re.fullmatch(r"\{\s*return true\s*\}", _block(body, "guard current else {")), (
        "a late answer is written over the badge, or dropped with nothing asking for the count again")
    assert "refreshUnreadCount" not in body and "Task {" not in body, (
        "a tapped read asks for the count itself: in a task nothing awaits, or round through the held reads")
    # A written answer and a failed send owe nothing: `true` there made every lock-screen tap wait
    # for a full recount before returning (review 2026-12-24 #3, INBOX-T1).
    assert re.search(r"unreadCount = result\.unreadCount\s*AppState\.notificationUnreadDidChange\(unreadCount\)\s*"
                     r"return false\s*\} catch \{", body), (
        "a written answer owes the caller a recount, or a failed send does")
    failed = body[body.index("} catch {"):]
    assert re.findall(r"\breturn\b[^\n]*", failed) == ["return false"], (
        "a written answer owes the caller a recount, or a failed send does")


def _a_count_a_reset_dropped_is_asked_again(src: str) -> None:
    """The Alerts tab resets the inbox on every identity move, a same-account reconnect's included.
    A count read in flight then was dropped, and with the tab off screen nothing asked again: the
    badge kept its old number until the next foreground (review 2026-12-24)."""
    body = _block(src, "func refreshUnreadCount() async")
    # The held reads go out FIRST: the retry's "count owed" is thrown away (`_ =`) only because
    # the epoch is read after them, so a stale held answer cannot strand this count read
    # (review 2026-12-24 #3, INBOX-T1).
    _ordered(
        body, "_ = await retryHeldReads()", "let epoch = readEpoch", "let session = sessionEpoch",
        "try await repository.fetchNotifications(limit: 1, before: nil)",
        "guard epoch == readEpoch, !isFullLoadInFlight else {", "unreadCount = page.unreadCount",
    )
    # Awaited in line, at the body's top level, right before the epoch read: the order above
    # passed `Task { _ = await retryHeldReads() }`, whose held answers then land after the epoch
    # read and strand this count again (review 2026-12-25 #4, C6).
    inline = re.search(r"(?m)^[ \t]*_ = await retryHeldReads\(\)\s*let epoch = readEpoch\s*"
                       r"let session = sessionEpoch", body)
    assert inline and _depth_at(body, inline.start()) == 1, (
        "the held reads are not retried in line, right before the epoch read")
    assert re.fullmatch(
        r"\{\s*if isFullLoadInFlight \{\s*countAwaitsLoad = true\s*\} else if session != sessionEpoch \{\s*"
        r"Task \{ await refreshUnreadCount\(\) \}\s*\}\s*return\s*\}",
        _block(body, "guard epoch == readEpoch, !isFullLoadInFlight else {"),
    ), "a count read a reset dropped is not asked for again, or one a load overtook is not left to it"


def _a_count_that_stood_aside_for_a_load_is_asked_for(src: str) -> None:
    """A count read stands aside for a full load, which publishes the count only when it lands. A
    load that failed, was refused or was cancelled by a reset left the badge on the count from before
    it (review 2026-12-24, item E). Such a load asks for the count, once."""
    refresh = _block(src, "func refreshUnreadCount() async")
    assert re.fullmatch(r"\{\s*countAwaitsLoad = true\s*return\s*\}",
                        _block(refresh, "guard !isFullLoadInFlight else {")), (
        "a count read stands aside for a load without leaving it the count")
    load = _block(src, "private func performLoad() async")
    _ordered(load, "items = page.items", "unreadCount = page.unreadCount", "countAwaitsLoad = false",
             "AppState.notificationUnreadDidChange(unreadCount)", "} catch {")
    assert re.match(r"\{\s*guard !Task\.isCancelled else \{ return \}\s*askForTheCountTheLoadOwed\(\)",
                    _block(load, "} catch {")), "a load that publishes no count does not ask for the one it was left"
    assert re.fullmatch(
        r"\{\s*guard countAwaitsLoad else \{ return \}\s*countAwaitsLoad = false\s*"
        r"Task \{ await refreshUnreadCount\(\) \}\s*\}",
        _block(src, "private func askForTheCountTheLoadOwed()"),
    ), "the count a load was left is asked for more than once, or never"
    assert re.search(r"askForTheCountTheLoadOwed\(\)\s*\}$", _block(src, "func reset()")), (
        "a count read that stood aside for a load a reset cancelled is never asked for")


def _an_in_app_read_answer_asks_again(src: str) -> None:
    """An in-app read (a row tapped, a push's detail screen) is counted as a tapped push's is: an
    answer counted before read state moved while it was out is not written, and the count is asked
    for again. Fenced by the session alone, a detail screen opened during the Alerts tab's mark-all
    wrote its older count over the mark-all's (review 2026-12-24, item F)."""
    body = _block(src, "func markRead(_ item: NotificationEventDTO) async")
    _ordered(body, "let session = sessionEpoch", "applyOptimisticRead(ids: [item.id])", "let reads = readEpoch",
             "try await repository.markRead(ids: [item.id])", "guard session == sessionEpoch else { return }",
             "let current = reads == readEpoch", "readEpoch &+= 1", "guard current else {",
             "unreadCount = result.unreadCount")
    currents = re.findall(r"^[ \t]*let current = (.*)$", body, re.M)
    assert currents == ["reads == readEpoch"], f"an in-app read's answer is judged by {currents}"
    assert re.fullmatch(r"\{\s*await refreshUnreadCount\(\)\s*return\s*\}", _block(body, "guard current else {")), (
        "an in-app read's late answer is written over the badge, or dropped with nothing asking again")


def _an_optimistic_read_counts_only_what_the_list_counted(src: str) -> None:
    """An optimistic read takes off the badge only rows the loaded list counted. A push's detail
    screen reads a row fetched on its own, and after a reset the count is the reset's 0: taking one
    off it published 0 and wiped the badge until the answer came (review 2026-12-24, item F). Read
    state still moves, so a count read already out is not written over it.

    A row listed as held or pending whose push went out since is judged by the LISTED copy, never
    by a fresher one a push's detail screen passes: whether the count holds it depends on whether a
    count was read after its push, and taking it off on the fresher copy's word read one too low
    while the tap's own refresh was still out (review 2026-12-25 #4, A7: left to the answer)."""
    assert re.fullmatch(
        r"\{\s*guard !ids\.isEmpty else \{ return \}\s*let marked = Set\(ids\)\s*"
        r"let counted = items\.filter \{ marked\.contains\(\$0\.id\) && !isRead\(\$0\) && \$0\.wasDelivered \}\.count\s*"
        r"readEpoch &\+= 1\s*locallyRead\.formUnion\(marked\)\s*guard counted > 0 else \{ return \}\s*"
        r"unreadCount = max\(0, unreadCount - counted\)\s*AppState\.notificationUnreadDidChange\(unreadCount\)\s*\}",
        _block(src, "private func applyOptimisticRead("),
    ), "an optimistic read takes a row the loaded list did not count off the badge, or moves no read state"


def _every_counted_answer_moves_read_state(src: str) -> None:
    """An answer that writes a count moves read state, so a tapped push's read counted before it and
    answered after it is not written over it (review 2026-12-24, item G): the load's, the mark-all's,
    the in-app read's (`_an_in_app_read_answer_asks_again`) and the tapped read's own."""
    _ordered(_block(src, "private func performLoad() async"), "items = page.items", "readEpoch &+= 1",
             "unreadCount = page.unreadCount")
    _ordered(_block(src, "func markAllRead() async"), "guard session == sessionEpoch else { return }",
             "readEpoch &+= 1", "unreadCount = result.unreadCount")


def _the_lock_screen_read_awaits_its_recount(src: str) -> None:
    """The lock-screen Mark as Read: iOS may suspend the app as soon as the handler returns, so the
    count a late answer owes is asked for, and awaited, before it does. In a task nothing awaited, the
    icon stayed one too high until the next foreground (review 2026-12-24, item A)."""
    branch = _block(src, "if response.actionIdentifier == Action.markRead {")
    assert re.search(r"^\s*let countOwed = await NotificationInboxViewModel\.shared\.markReadFromNotificationAction\(",
                     branch, re.M), "the lock-screen read drops what its answer owes"
    assert re.fullmatch(r"\{\s*await NotificationInboxViewModel\.shared\.refreshUnreadCount\(\)\s*\}",
                        _block(branch, "if countOwed {")), "the count a late answer owes is not asked for, awaited"
    _ordered(branch, "let countOwed = await", "if countOwed {", "return")
    assert "Task {" not in branch, "the lock-screen read leaves work to a task nothing awaits"


def _a_direct_push_read_asks_for_its_recount(src: str) -> None:
    """A push opened straight on its screen marks its row read, and asks for the count its answer
    owes (review 2026-12-24, item A)."""
    assert re.fullmatch(
        r"\{\s*Task \{\s*let inbox = NotificationInboxViewModel\.shared\s*"
        r"if await inbox\.markReadFromNotificationAction\(\s*dedupKey: pushed\.dedupKey, sentTo: pushed\.recipientTag\s*\) \{\s*"
        r"await inbox\.refreshUnreadCount\(\)\s*\}\s*\}\s*\}",
        _block(src, "if direct != nil {"),
    ), "a push opened on its screen drops the count its read's answer owes"


def _a_healed_session_pays_a_refused_purchase(src: str) -> None:
    """A purchase the `.restoring` window refused stays unfinished, and Apple redelivers it only at
    the next launch. The same-account heal runs no drain of its own, so it pays the one owed, whatever
    else the heal finds (review 2026-12-24, item C)."""
    oa = _block(src, "private func onAuthenticated(userId: String? = nil, identity: Int) async")
    healed = _block(oa, "if let userId, userId == lastAuthenticatedUserId {")
    call = "StoreKitService.shared.payOwedDrain()"
    assert healed.count(call) == 1 and _depth_at(healed, healed.index(call)) == 1, (
        "the heal does not pay a refused purchase's drain, or only under a condition of its own")
    _ordered(healed, call, "return")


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
    _ordered(hold, "isSignedIn", "isRestoringSession", "guard heldReadIsLive(sentTo: sentTo, session: session)",
             "insert(")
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


def _a_read_is_held_only_where_its_rule_allows(src: str) -> None:
    """Two rules, two guards, two lines (review 2026-12-24): with one guard, an untagged read refused
    because its inbox session ended was logged as "no session can hold it" while the user was signed
    in. The session gate is pinned whole: `|| isRestoringSession && sentTo == nil` dropped a TAGGED
    read during `.restoring`, the very case a held read exists for, and passed every token."""
    assert re.fullmatch(
        r'\{\s*guard AppActions\.shared\.isSignedIn \|\| AppActions\.shared\.isRestoringSession else \{\s*'
        r'log\.warning\("mark-as-read dropped: no session can hold it' + _LOG_TEXT + r'"\)\s*return\s*\}\s*'
        r'guard heldReadIsLive\(sentTo: sentTo, session: session\) else \{\s*'
        r'log\.warning\("mark-as-read dropped: it names no account' + _LOG_TEXT + r'"\)\s*return\s*\}\s*'
        r'heldReadKeys\.insert\(HeldRead\(dedupKey: dedupKey, sentTo: sentTo\)\)\s*\}',
        _block(src, "private func holdRead(_ dedupKey: String, sentTo: String?, session: Int)"),
    ), "holdRead no longer holds a read exactly when a session exists and its rule keeps it"


def _the_retry_reads_the_session_once(src: str) -> None:
    """The retry takes every held read and the session ONCE, before its loop (review 2026-12-24). A
    session read inside the loop passes an untagged read held before a sign-out, which then marks
    the next account's own row read; a filtered set loses reads without a line in the log."""
    body = _block(src, "func retryHeldReads() async")
    assert re.match(
        r"\{\s*guard !heldReadKeys\.isEmpty else \{ return false \}\s*let held = heldReadKeys\s*heldReadKeys = \[\]\s*"
        r"let session = sessionEpoch\s*var countOwed = false\s*for read in held \{", body,
    ), "retryHeldReads no longer takes every held read, and the session, once before its loop"
    assert "sessionEpoch" not in _block(body, "for read in held"), "the retry loop reads the session again"
    # One read at a time, each AWAITED, and the count its answer owes handed back (review 2026-12-24,
    # items A and R): a send in a task of its own lands after a reset or a session end the loop never
    # sees, and a task wrap passed every ordered token.
    assert re.fullmatch(
        r'\{\s*guard heldReadIsLive\(sentTo: read\.sentTo, session: session\) else \{\s*'
        r'log\.warning\("' + _LOG_TEXT + r'"\)\s*continue\s*\}\s*'
        r'if await markReadFromNotificationAction\(dedupKey: read\.dedupKey, sentTo: read\.sentTo\) \{\s*'
        r'countOwed = true\s*\}\s*\}',
        _block(body, "for read in held"),
    ), "the retry no longer sends each held read in turn, awaited, keeping the count its answer owes"
    assert re.search(r"\}\s*return countOwed\s*\}$", body), "the count a retried read owes is not handed back"


def _every_dropped_read_is_logged(src: str) -> None:
    """A held read that is never sent leaves its row unread, and nothing said why (2026-12-24). A drop
    that can lose a tap is logged at `.warning`, which iOS keeps; `.info` lives in memory only, so it
    is left to the drops a session end or an account switch makes by design (review 2026-12-24)."""
    hold = _block(src, "private func holdRead(")
    _ordered(hold, "else {", "log.warning(", "return", "}", "else {", "log.warning(", "return", "}",
             "heldReadKeys.insert(")
    assert "log.info(" not in hold, "a drop that loses a tap is logged where iOS does not keep it"
    _ordered(_block(_block(src, "func retryHeldReads() async"), "for read in held"),
             "else {", "log.warning(", "continue")
    reset = _block(src, "func reset()")
    _ordered(reset, "let untagged = heldReadKeys.filter { $0.sentTo == nil }.count",
             "let otherAccounts = heldReadKeys.count - kept.count - untagged", "heldReadKeys = kept")
    assert "log.warning(" in _block(reset, "if untagged > 0 {"), "an untagged read lost at a reconnect is not kept"
    assert "log.info(" in _block(reset, "if otherAccounts > 0 {"), "another account's dropped read is not logged"
    # Only after the mark-all landed for this session, and only the reads held when it went out: one
    # held while it was out may be for a push the server's update came too early to cover, and the
    # answer clearing it lost that tap (review 2026-12-24, item B).
    mark_all = _block(src, "func markAllRead() async")
    _ordered(mark_all, "let heldAtSend = heldReadKeys", "try await repository.markAllRead()",
             "guard session == sessionEpoch else { return }",
             "let cleared = heldReadKeys.intersection(heldAtSend).count", "if cleared > 0 {",
             'log.info("held mark-as-read cleared by mark-all: \\(cleared, privacy: .public)")',
             "heldReadKeys.subtract(heldAtSend)")
    assert "heldReadKeys = []" not in mark_all and mark_all.count("heldReadKeys") == 3, (
        "the mark-all clears reads held while it was out")


def _a_healed_session_retries_too(src: str) -> None:
    healed = _block(src, "if let userId, userId == lastAuthenticatedUserId {")
    # The reads the `.restoring` window refused, and the count one of their answers owes (review
    # 2026-12-24, item A).
    assert re.search(
        r"Task \{\s*let inbox = NotificationInboxViewModel\.shared\s*"
        r"if await inbox\.retryHeldReads\(\) \{ await inbox\.refreshUnreadCount\(\) \}\s*\}", healed,
    ), "the heal does not retry the held reads, or drops the count their answers owe"
    _ordered(healed, "retryHeldReads()", "return")


def _a_cut_fan_out_is_finished_for_its_account(src: str) -> None:
    """A same-credential restore that failed for a transient reason while a sign-in's fan-out was
    in its StoreKit / credits awaits disarmed the client, which moved the identity, so the fence
    stopped the fan-out. `lastAuthenticatedUserId` still named the account, so every heal took the
    same-account branch and never did the work below the fence: the Learn progress kept at the last
    session end, the Learn stores and the badge waited for the next launch (2026-12-24)."""
    oa = _block(src, "private func onAuthenticated(userId: String? = nil, identity: Int) async")
    healed = _block(oa, "if let userId, userId == lastAuthenticatedUserId {")
    # Bound with its brace, so a second condition on the header cannot hide (review 2026-12-24): one
    # that is false whenever the heal comes means the debt is never paid.
    assert re.fullmatch(
        r'\{\s*fanOutOwedTo = nil\s*Self\.fanOutLog\.notice\("' + _LOG_TEXT + r'"\)\s*finishCutFanOut\(userId: userId\)\s*\}',
        _block(healed, "if fanOutOwedTo == userId {"),
    ), "the heal no longer pays exactly the debt this account is owed, once, and says so"
    _ordered(healed, "if fanOutOwedTo == userId {", "return")
    # A statement of the heal itself: under a condition of its own (`if auth.status != .authenticated`)
    # that is false whenever the heal comes, the debt is never paid (review 2026-12-24, item P).
    assert _depth_at(healed, healed.index("if fanOutOwedTo == userId {")) == 1, (
        "the heal pays the debt only under a condition of its own")
    full = oa.replace(healed, "")
    # Numbered before the first await, so a fan-out that resumes after a newer one started knows.
    _ordered(full, "lastAuthenticatedUserId = userId", "fanOutOwedTo = nil", "fanOutsStarted &+= 1",
             "let fanOut = fanOutsStarted", "await StoreKitService.shared.drainUnfinishedTransactions()",
             "guard identity == identityGeneration else")
    _ordered(_block(full, "guard identity == identityGeneration else"),
             "noteCutFanOut(userId: userId, fanOut: fanOut)", "return")
    # Only the full fan-out numbers itself: a bump anywhere else voids every cut whose heal lands
    # first, and the debt is recorded in one place only (review 2026-12-24).
    bumps = re.findall(r"\bfanOutsStarted\s*(?:&?[+-]=|=(?!=))", src.replace("private var fanOutsStarted = 0", ""))
    assert len(bumps) == 1 and "fanOutsStarted" not in healed, "the fan-out serial moves outside the full fan-out"
    assert src.count("fanOutOwedTo = userId") == 1, "the debt is recorded somewhere besides a cut that stays owed"
    # Both branches whole: a debt recorded after finishing at once is paid twice.
    # Every outcome says so, the one that owes nothing too: nothing else records a cut (item I).
    assert re.fullmatch(
        r'\{\s*guard let userId, userId == lastAuthenticatedUserId, fanOut == fanOutsStarted else \{\s*'
        r'Self\.fanOutLog\.notice\("' + _LOG_TEXT + r'"\)\s*return\s*\}\s*'
        r'if auth\.status == \.authenticated, user\.profile\?\.id == userId \{\s*'
        r'Self\.fanOutLog\.notice\("' + _LOG_TEXT + r'"\)\s*finishCutFanOut\(userId: userId\)\s*'
        r'\} else \{\s*Self\.fanOutLog\.notice\("' + _LOG_TEXT + r'"\)\s*fanOutOwedTo = userId\s*\}\s*\}',
        _block(src, "private func noteCutFanOut(userId: String?, fanOut: Int)"),
    ), "a cut fan-out is no longer either finished at once, owed, or neither, and said so"
    finish = _block(src, "private func finishCutFanOut(userId: String)")
    _ordered(finish, "EndedLearnProgress.restore(for: userId)", "hydrateLearnStores()", "refreshUnreadCount()")
    # The disarm that cut the fan-out landed during its StoreKit and credits awaits, so their calls
    # may have been refused: both again, the drain first so the balance counts it (review 2026-12-24).
    # Whole, so none of it runs only sometimes: `if false {…}`, `if auth.status == .restoring {…}` and
    # an early guard each passed the tokens (item Q).
    assert re.fullmatch(
        r"\{\s*Task \{ \[weak self\] in\s*await StoreKitService\.shared\.drainUnfinishedTransactions\(\)\s*"
        r"await self\?\.refreshCredits\(\)\s*\}\s*EndedLearnProgress\.restore\(for: userId\)\s*hydrateLearnStores\(\)\s*"
        r"let inbox = NotificationInboxViewModel\.shared\s*Task \{ await inbox\.refreshUnreadCount\(\) \}\s*\}",
        finish,
    ), "a cut fan-out's work is not all done, in order, every time it is finished"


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
        ("await Task {\n\n\n            let heldAtSend = heldReadKeys", "do {\n\n\n            let heldAtSend = heldReadKeys"),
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
        ("if await notifications.loadAndWait() {\n            if activityIsInFront {\n"
         "                await notifications.markAllReadOnView()\n            } else {\n"
         "                waitingPageUnread = appState.unreadNotificationCount\n            }\n        }\n"
         "        await priceAlertsLoad\n        await digestLoad",
         "_ = await notifications.loadAndWait()\n        await notifications.markAllReadOnView()\n"
         "        await priceAlertsLoad\n        await digestLoad"),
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
        ("guard readAnswerApplies(sentTo: sentTo, session: session) else { return false }", ""),
        ("guard sentTo != nil else { return session == sessionEpoch }",
         "guard sentTo != nil else { return true }"),
        ("return AppActions.shared.pushRecipient(sentTo) == .signedInAccount",
         "return AppActions.shared.pushRecipient(sentTo) != .anotherAccount"),
        # Review 2026-12-24: both passed the ordered tokens.
        ("return AppActions.shared.pushRecipient(sentTo) == .signedInAccount",
         "return AppActions.shared.pushRecipient(sentTo) == .signedInAccount || sentTo != nil"),
        ("        guard sentTo != nil else { return session == sessionEpoch }\n",
         "        return true\n        guard sentTo != nil else { return session == sessionEpoch }\n"),
        # A reset that leaves read state where it was (item O).
        ("        sessionEpoch &+= 1\n        readEpoch &+= 1\n", "        sessionEpoch &+= 1\n"),
    ]),
    (_a_late_read_answer_asks_again, _VM, [
        # INBOX-T1: a written answer, or a failed send, owing the caller a recount.
        ("            unreadCount = result.unreadCount\n            AppState.notificationUnreadDidChange(unreadCount)\n"
         "            return false\n        } catch {",
         "            unreadCount = result.unreadCount\n            AppState.notificationUnreadDidChange(unreadCount)\n"
         "            return true\n        } catch {"),
        ("            holdRead(dedupKey, sentTo: sentTo, session: session)\n            return false\n        }\n    }\n",
         "            holdRead(dedupKey, sentTo: sentTo, session: session)\n            return true\n        }\n    }\n"),
        # The answer written whatever moved meanwhile: what 430ff5cf allowed after a same-account reset.
        ("\n            let current = reads == readEpoch\n", "\n            let current = true\n"),
        # Dropped with nothing owed, the count the caller asks for never asked (item A).
        ("                return true\n            }\n            unreadCount = result.unreadCount",
         "                return false\n            }\n            unreadCount = result.unreadCount"),
        ("        let reads = readEpoch\n        do {\n"
         "            let result = try await repository.markRead(dedupKeys: [dedupKey])\n",
         "        do {\n            let result = try await repository.markRead(dedupKeys: [dedupKey])\n"
         "            let reads = readEpoch\n"),
        # Each passed every ordered token (item N).
        ("\n            let current = reads == readEpoch\n", "\n            let current = reads == readEpoch || true\n"),
        ("\n            let current = reads == readEpoch\n",
         "\n            let current = reads == readEpoch || sentTo != nil\n"),
        ("\n            let current = reads == readEpoch\n",
         "\n            let current = reads == readEpoch || session == sessionEpoch\n"),
        # The unawaited ask item A removed, back in.
        ("                return true\n            }\n            unreadCount = result.unreadCount",
         "                Task { await refreshUnreadCount() }\n                return true\n            }\n"
         "            unreadCount = result.unreadCount"),
    ]),
    (_the_lock_screen_read_awaits_its_recount, _DELEGATE, [
        ("            if countOwed {\n                await NotificationInboxViewModel.shared.refreshUnreadCount()\n            }\n",
         "            if countOwed {\n                Task { await NotificationInboxViewModel.shared.refreshUnreadCount() }\n"
         "            }\n"),
        ("            if countOwed {\n                await NotificationInboxViewModel.shared.refreshUnreadCount()\n            }\n",
         ""),
        ("            let countOwed = await NotificationInboxViewModel.shared.markReadFromNotificationAction(",
         "            let countOwed = false\n"
         "            _ = await NotificationInboxViewModel.shared.markReadFromNotificationAction("),
    ]),
    (_a_direct_push_read_asks_for_its_recount, _CONTENT, [
        ("                ) {\n                    await inbox.refreshUnreadCount()\n                }\n",
         "                ) {\n                }\n"),
        ("                ) {\n                    await inbox.refreshUnreadCount()", "                ) == false {\n"
         "                    await inbox.refreshUnreadCount()"),
        ("                    await inbox.refreshUnreadCount()\n", "                    Task { await inbox.refreshUnreadCount() }\n"),
    ]),
    (_an_in_app_read_answer_asks_again, _VM, [
        # Read state captured after the answer: a move during the flight is invisible.
        ("        let reads = readEpoch\n\n        await Task {\n            do {\n"
         "                let result = try await repository.markRead(ids: [item.id])\n",
         "        await Task {\n            do {\n                let result = try await repository.markRead(ids: [item.id])\n"
         "                let reads = readEpoch\n"),
        # No fence: what it was before item F.
        ("                let current = reads == readEpoch\n                readEpoch &+= 1\n                guard current else {\n\n"
         "                    await refreshUnreadCount()\n                    return\n                }\n", ""),
        ("                let current = reads == readEpoch\n",
         "                let current = reads == readEpoch || session == sessionEpoch\n"),
        ("                guard current else {\n\n                    await refreshUnreadCount()\n                    return\n",
         "                guard current else {\n\n                    return\n"),
    ]),
    (_an_optimistic_read_counts_only_what_the_list_counted, _VM, [
        ("let counted = items.filter { marked.contains($0.id) && !isRead($0) && $0.wasDelivered }.count", "let counted = marked.count"),
        (" && !isRead($0) && $0.wasDelivered }.count", " && $0.wasDelivered }.count"),
        # Review 2026-12-24 #3, INBOX-F1: a row whose push never went out was never in the count.
        (" && !isRead($0) && $0.wasDelivered }.count", " && !isRead($0) }.count"),
        # Review 2026-12-25 #4, A7: the fresher copy's delivery state, taken on its word.
        (" && !isRead($0) && $0.wasDelivered }.count",
         " && !isRead($0) && ($0.wasDelivered || deliveredNow.contains($0.id)) }.count"),
        ("        guard counted > 0 else { return }\n", ""),
        ("        readEpoch &+= 1\n        locallyRead.formUnion(marked)\n        guard counted > 0 else { return }\n",
         "        locallyRead.formUnion(marked)\n        guard counted > 0 else { return }\n        readEpoch &+= 1\n"),
    ]),
    (_every_counted_answer_moves_read_state, _VM, [
        ("            readEpoch &+= 1\n            unreadCount = page.unreadCount\n", "            unreadCount = page.unreadCount\n"),
        ("                heldReadKeys.subtract(heldAtSend)\n\n                readEpoch &+= 1\n",
         "                heldReadKeys.subtract(heldAtSend)\n\n"),
    ]),
    (_a_count_a_reset_dropped_is_asked_again, _VM, [
        # INBOX-T1: the epoch read before the held reads go out (their stale answer then strands it).
        ("        _ = await retryHeldReads()\n\n        let epoch = readEpoch\n",
         "        let epoch = readEpoch\n        _ = await retryHeldReads()\n\n"),
        # C6: the retry wrapped in a Task passed the order above.
        ("        _ = await retryHeldReads()\n\n        let epoch = readEpoch\n",
         "        Task { _ = await retryHeldReads() }\n\n        let epoch = readEpoch\n"),
        ("        _ = await retryHeldReads()\n\n        let epoch = readEpoch\n",
         "        Task {\n            _ = await retryHeldReads()\n        }\n        let epoch = readEpoch\n"),
        ("} else if session != sessionEpoch {", "} else if false {"),
        # A count a load overtook, left to nobody (item E).
        ("                if isFullLoadInFlight {\n\n                    countAwaitsLoad = true\n                } else if",
         "                if isFullLoadInFlight {\n\n                } else if"),
        ("                    Task { await refreshUnreadCount() }\n", ""),
        ("        let session = sessionEpoch\n        do {\n"
         "            let page = try await repository.fetchNotifications(limit: 1, before: nil)\n",
         "        do {\n            let page = try await repository.fetchNotifications(limit: 1, before: nil)\n"
         "            let session = sessionEpoch\n"),
    ]),
    (_a_count_that_stood_aside_for_a_load_is_asked_for, _VM, [
        ("        guard !isFullLoadInFlight else {\n            countAwaitsLoad = true\n            return\n        }\n",
         "        guard !isFullLoadInFlight else {\n            return\n        }\n"),
        ("            countAwaitsLoad = false\n            nextCursor = page.nextCursor\n", "            nextCursor = page.nextCursor\n"),
        ("            askForTheCountTheLoadOwed()\n", ""),
        ("        guard countAwaitsLoad else { return }\n        countAwaitsLoad = false\n",
         "        guard countAwaitsLoad else { return }\n"),
        ("        guard countAwaitsLoad else { return }\n", ""),
        ("        state = .loading\n\n\n        askForTheCountTheLoadOwed()\n", "        state = .loading\n\n\n"),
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
        ("guard heldReadIsLive(sentTo: sentTo, session: session) else {", "guard true else {"),
        ("guard heldReadIsLive(sentTo: read.sentTo, session: session) else {", "if false {"),
    ]),
    (_a_read_is_held_only_where_its_rule_allows, _VM, [
        # A tagged read dropped while `.restoring`, the case a held read exists for.
        ("guard AppActions.shared.isSignedIn || AppActions.shared.isRestoringSession else {",
         "guard AppActions.shared.isSignedIn || AppActions.shared.isRestoringSession && sentTo == nil else {"),
        # One guard for both rules again (review item 2), or the second rule logged as the first.
        ('        guard AppActions.shared.isSignedIn || AppActions.shared.isRestoringSession else {\n'
         '            log.warning("mark-as-read dropped: no session can hold it (tagged: '
         '\\(sentTo != nil, privacy: .public))")\n            return\n        }\n'
         '        guard heldReadIsLive(sentTo: sentTo, session: session) else {\n'
         '            log.warning("mark-as-read dropped: it names no account, and the inbox was reset during this '
         'attempt")\n            return\n        }\n',
         '        guard heldReadIsLive(sentTo: sentTo, session: session),\n'
         '              AppActions.shared.isSignedIn || AppActions.shared.isRestoringSession else {\n'
         '            log.warning("mark-as-read dropped: no session can hold it (tagged: '
         '\\(sentTo != nil, privacy: .public))")\n            return\n        }\n'),
        ("mark-as-read dropped: it names no account, and the inbox was reset during this attempt",
         "mark-as-read dropped: no session can hold it"),
        ("no session can hold it (tagged: \\(sentTo != nil, privacy: .public))",
         "no session can hold it (tagged: \\(dedupKey, privacy: .public))"),
    ]),
    (_the_retry_reads_the_session_once, _VM, [
        ("        let session = sessionEpoch\n        var countOwed = false\n        for read in held {\n",
         "        var countOwed = false\n        for read in held {\n            let session = sessionEpoch\n"),
        ("        let held = heldReadKeys\n", "        let held = heldReadKeys.filter { $0.sentTo != nil }\n"),
        # Each send in a task nothing awaits, or the count it owes dropped (items A, R).
        ("            if await markReadFromNotificationAction(dedupKey: read.dedupKey, sentTo: read.sentTo) {\n"
         "                countOwed = true\n            }\n",
         "            Task { _ = await markReadFromNotificationAction(dedupKey: read.dedupKey, sentTo: read.sentTo) }\n"),
        ("                countOwed = true\n", ""),
        ("        return countOwed\n", "        return false\n"),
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
        ('            log.warning("mark-as-read dropped: no session can hold it (tagged: '
         '\\(sentTo != nil, privacy: .public))")\n', ""),
        ('            log.warning("mark-as-read dropped: it names no account, and the inbox was reset during this '
         'attempt")\n', ""),
        ('log.warning("mark-as-read dropped: it names no account', 'log.info("mark-as-read dropped: it names no account'),
        ('                log.warning("held mark-as-read dropped: it names no account, and the inbox was '
         'reset since it was held")\n', ""),
        ('log.warning("held mark-as-read dropped: it names no account',
         'log.info("held mark-as-read dropped: it names no account'),
        ('            log.warning("held mark-as-read dropped at reset: \\(untagged, privacy: .public) that name no '
         'account")\n', ""),
        ('log.warning("held mark-as-read dropped at reset: \\(untagged',
         'log.info("held mark-as-read dropped at reset: \\(untagged'),
        ('            log.info("held mark-as-read dropped at reset: \\(otherAccounts, privacy: .public) for an '
         'account not signed in now")\n', ""),
        ('                    log.info("held mark-as-read cleared by mark-all: \\(cleared, privacy: .public)")\n', ""),
        # Item B: every held read cleared, those held during the flight too; or counted after the send.
        ("                heldReadKeys.subtract(heldAtSend)\n", "                heldReadKeys = []\n"),
        ("            let heldAtSend = heldReadKeys\n            do {\n                let result = try await repository.markAllRead()\n",
         "            do {\n                let result = try await repository.markAllRead()\n"
         "                let heldAtSend = heldReadKeys\n"),
        ("let cleared = heldReadKeys.intersection(heldAtSend).count", "let cleared = heldReadKeys.count"),
        ('mark-all: \\(cleared, privacy: .public)")', 'mark-all: \\(heldAtSend, privacy: .public)")'),
    ]),
    (_a_tapped_read_fences_the_count_read_beside_it, _VM, [
        ("            readEpoch &+= 1\n            guard current else {", "            guard current else {"),
    ]),
    (_a_healed_session_retries_too, _STATE, [
        ("                if await inbox.retryHeldReads() { await inbox.refreshUnreadCount() }\n",
         "                _ = await inbox.retryHeldReads()\n"),
        ("            Task {\n                let inbox = NotificationInboxViewModel.shared\n"
         "                if await inbox.retryHeldReads() { await inbox.refreshUnreadCount() }\n            }\n", ""),
    ]),
    (_a_healed_session_pays_a_refused_purchase, _STATE, [
        ("            StoreKitService.shared.payOwedDrain()\n", ""),
        ("            StoreKitService.shared.payOwedDrain()\n",
         "            if fanOutOwedTo == nil { StoreKitService.shared.payOwedDrain() }\n"),
    ]),
    (_a_cut_fan_out_is_finished_for_its_account, _STATE, [
        # The process before 2026-12-24: the fence just stopped, and nothing finished the work.
        ("            noteCutFanOut(userId: userId, fanOut: fanOut)\n", ""),
        ("            if fanOutOwedTo == userId {\n                fanOutOwedTo = nil\n"
         '                Self.fanOutLog.notice("a fan-out cut at its identity fence is finished now, at the heal")\n'
         "                finishCutFanOut(userId: userId)\n            }\n", ""),
        # Review 2026-12-24 (item 6c, 6e): each passed the checks before it.
        ("if fanOutOwedTo == userId {", "if fanOutOwedTo == userId && auth.status != .authenticated {"),
        ("            finishCutFanOut(userId: userId)\n        } else {",
         "            finishCutFanOut(userId: userId)\n            fanOutOwedTo = userId\n        } else {"),
        ("            if fanOutOwedTo == userId {\n", "            fanOutsStarted &+= 1\n            if fanOutOwedTo == userId {\n"),
        ("        if let userId, userId == lastAuthenticatedUserId {\n",
         "        fanOutsStarted &+= 1\n        if let userId, userId == lastAuthenticatedUserId {\n"),
        # A debt owed, finished at once, or paid at the heal, with no line saying so (item 3).
        ('            Self.fanOutLog.notice("fan-out cut at its identity fence; owed to this account until the '
         'session heals")\n', ""),
        ('            Self.fanOutLog.notice("fan-out cut at its identity fence; the session has healed already, so '
         'it is finished now")\n', ""),
        ('                Self.fanOutLog.notice("a fan-out cut at its identity fence is finished now, at the heal")\n',
         ""),
        # The purchases the disarm refused, not repeated, or the balance read before the drain (item 8).
        ("            await StoreKitService.shared.drainUnfinishedTransactions()\n            await self?.refreshCredits()\n",
         "            await self?.refreshCredits()\n"),
        ("            await StoreKitService.shared.drainUnfinishedTransactions()\n            await self?.refreshCredits()\n",
         "            await self?.refreshCredits()\n            await StoreKitService.shared.drainUnfinishedTransactions()\n"),
        # Finished twice, or for a session still disarmed, or never cleared.
        (", fanOut == fanOutsStarted else {", " else {"),
        ("        fanOutOwedTo = nil\n        fanOutsStarted &+= 1\n", "        fanOutsStarted &+= 1\n"),
        ("        fanOutsStarted &+= 1\n        let fanOut = fanOutsStarted\n",
         "        let fanOut = fanOutsStarted\n"),
        ("if auth.status == .authenticated, user.profile?.id == userId {", "if true {"),
        ("guard let userId, userId == lastAuthenticatedUserId,", "guard let userId,"),
        # Finished without what it owed.
        ("        EndedLearnProgress.restore(for: userId)\n        hydrateLearnStores()\n",
         "        hydrateLearnStores()\n"),
        ("        Task { await inbox.refreshUnreadCount() }\n", ""),
        # The cut that owes nothing, unsaid (item I); an id in a log line (item S).
        ('            Self.fanOutLog.notice("fan-out cut at its identity fence; nothing owed: the session ended, or a '
         'newer fan-out runs")\n', ""),
        ('owed to this account until the session heals")', 'owed to this account until the session heals: '
         '\\(userId, privacy: .public)")'),
        # The heal's debt paid only under a condition of its own (item P).
        ("            if fanOutOwedTo == userId {\n                fanOutOwedTo = nil\n"
         '                Self.fanOutLog.notice("a fan-out cut at its identity fence is finished now, at the heal")\n'
         "                finishCutFanOut(userId: userId)\n            }\n",
         "            if auth.status != .authenticated {\n            if fanOutOwedTo == userId {\n                fanOutOwedTo = nil\n"
         '                Self.fanOutLog.notice("a fan-out cut at its identity fence is finished now, at the heal")\n'
         "                finishCutFanOut(userId: userId)\n            }\n            }\n"),
        # Part of the finished work run only sometimes (item Q).
        ("        Task { [weak self] in\n            await StoreKitService.shared.drainUnfinishedTransactions()\n"
         "            await self?.refreshCredits()\n        }\n",
         "        if false {\n        Task { [weak self] in\n            await StoreKitService.shared.drainUnfinishedTransactions()\n"
         "            await self?.refreshCredits()\n        }\n        }\n"),
        ("        let inbox = NotificationInboxViewModel.shared\n        Task { await inbox.refreshUnreadCount() }\n",
         "        let inbox = NotificationInboxViewModel.shared\n"
         "        if auth.status == .restoring { Task { await inbox.refreshUnreadCount() } }\n"),
        ("private func finishCutFanOut(userId: String) {\n",
         "private func finishCutFanOut(userId: String) {\n        guard auth.status == .restoring else { return }\n"),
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
