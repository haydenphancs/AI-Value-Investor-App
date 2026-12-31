"""AI chat on iOS: the 2026-12-20 review (HIST-1/2/3/5, START-1, IOS-CHAT-1..5, UI-1..9, CT-3).

There is no XCTest target, so each fix is pinned in the Swift source (comments stripped, the
declaration brace-bound) and, where it is text or number work, modelled here line for line, so the
outcome is checked as well as the spelling.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_VM = _IOS / "ViewModels/ChatViewModel.swift"
_SCREEN = _IOS / "Views/Screens/AIChatScreen.swift"
_TYPED = _IOS / "Core/Utilities/TypedSearch.swift"
_STORE = _IOS / "Services/ChatStartersStore.swift"
_LIST = _IOS / "Views/Organisms/ChatMessagesList.swift"
_MODELS = _IOS / "Models/ChatConversationModels.swift"
_CARD = _IOS / "Views/Molecules/ChatStockWidgetView.swift"
_OVERVIEW = _IOS / "Views/Molecules/ChatMarketOverviewWidget.swift"
_MARKDOWN = _IOS / "Views/Atoms/MarkdownText.swift"


def _code(path: Path) -> str:
    return "\n".join(
        "" if line.strip().startswith("//") else re.sub(r"\s//.*$", "", line)
        for line in path.read_text(encoding="utf-8").splitlines()
    )


def _block(src: str, header: str) -> str:
    assert src.count(header) == 1, f"{header!r} found {src.count(header)}x"
    at = src.index("{", src.index(header))
    depth = 0
    for i in range(at, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[at:i + 1]
    pytest.fail(f"unbalanced braces after {header!r}")


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


# ── HIST-2 / IOS-CHAT-1: reopening the chat that is answering ────────────────


def test_reopening_the_chat_that_is_answering_changes_nothing():
    load = _block(_code(_VM), "func loadConversation(sessionId: String)")
    guard = load.index("guard !(isAITyping && sessionId == currentSessionId) else { return }")
    for effect in ("respondTask?.cancel()", "seedGeneration &+= 1", "messages = []"):
        if effect in load:
            assert guard < load.index(effect), f"{effect} runs before the guard"


# ── HIST-1: a history chat that fails to load ────────────────────────────────


def test_a_failed_load_never_leaves_the_unseen_chat_as_the_target():
    load = _flat(_block(_code(_VM), "func loadConversation(sessionId: String)"))
    catch = load[load.rindex("guard load == seedGeneration else { return }"):]
    assert 'errorMessage = "Failed to load' not in load
    assert catch.index("currentSessionId = nil") < catch.index("failedSessionId = sessionId")
    # `errorMessage = nil` clears the retry, so the retry is set after the message.
    assert catch.index("errorMessage = AppError.from(error).message") < catch.index("failedSessionId = sessionId")


def test_a_chat_deleted_elsewhere_leaves_the_list_and_says_so():
    load = _flat(_block(_code(_VM), "func loadConversation(sessionId: String)"))
    gone = load[load.index("if case APIError.notFound = error {"):]
    gone = gone[: gone.index("return }")]
    # The removal resets the conversation, banner included: the message must come second.
    assert gone.index("removeSessionLocally(sessionId)") < gone.index(
        "errorMessage = AppError.from(ChatStreamError.sessionGone).message")
    assert "failedSessionId" not in gone, "a deleted chat cannot be retried"


def test_the_retry_lives_and_dies_with_the_banner():
    vm = _code(_VM)
    assert "failedSessionId = nil" in _block(vm, "@Published var errorMessage: String?")
    retry = _block(vm, "func retryFailedLoad()")
    assert "guard let sessionId = failedSessionId else { return }" in retry
    assert "loadConversation(sessionId: sessionId)" in retry
    screen = _flat(_code(_SCREEN))
    assert ('if viewModel.failedSessionId != nil { Button("Try Again") { viewModel.retryFailedLoad() }'
            in screen)


# ── HIST-3: a history walk must not undo a delete, pin or rename ─────────────


@pytest.mark.parametrize("header", [
    "func deleteSession(_ sessionId: String)",
    "func setPinned(_ sessionId: String, pinned: Bool)",
    "func renameSession(_ sessionId: String, title: String)",
    "private func removeSessionLocally(_ sessionId: String)",
])
def test_every_list_change_restarts_a_walk_in_flight(header):
    body = _block(_code(_VM), header)
    assert body.index("historyGroups = groupSessionsByDate") < body.index("restartHistoryWalkIfRunning()")


def test_the_restart_is_only_for_a_walk_in_flight():
    vm = _code(_VM)
    assert "if isLoadingHistory { loadHistory() }" in _block(vm, "private func restartHistoryWalkIfRunning()")
    # A restart is only safe because the superseded walk publishes nothing.
    assert "historyLoadTask?.cancel()" in _block(vm, "func loadHistory()")


# ── HIST-5: search and the curly apostrophe ──────────────────────────────────


def _search_key(text: str) -> str:
    import unicodedata
    for curly, straight in (("\u2018", "'"), ("\u2019", "'"), ("\u201c", '"'), ("\u201d", '"')):
        text = text.replace(curly, straight)
    text = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    return text.lower()


def test_search_folds_both_sides_the_same_way():
    screen = _code(_SCREEN)
    key = _block(_code(_TYPED), "static func key(_ text: String) -> String")
    for code in ("2018", "2019", "201C", "201D"):
        assert f"\\u{{{code}}}" in key
    assert "locale: nil" in key, "Turkish case rules would stop 'info' matching 'Info'"
    assert ".caseInsensitive" in key and ".diacriticInsensitive" in key
    # The typed text is folded once, and every text of a row by the same rule (2026-12-28: the
    # chat's subject and its company name are searched beside the title and the preview).
    groups = _block(screen, "private var filteredHistoryGroups")
    row = _block(screen, "private static func historyItem(_ item: ChatHistoryItem, matches query: String) -> Bool")
    assert "lowercased()" not in groups + row
    assert groups.count("TypedSearch.key(") == 1
    assert "group.items.filter { Self.historyItem($0, matches: query) }" in groups
    assert "[item.title, item.subject, item.subjectName, item.preview]" in row
    assert "return TypedSearch.key(text).contains(query)" in row


@pytest.mark.parametrize("typed,title", [
    ("what\u2019s driving", "What's driving Nvidia?"),
    ("nestle", "Nestl\u00e9 dividend"),
    ("\u201cmoat\u201d", 'What is a "moat"?'),
    ("INFO", "More info on KO"),
])
def test_what_the_keyboard_types_finds_the_chat(typed, title):
    assert _search_key(typed) in _search_key(title)


# ── START-1: live chips get old within the day ───────────────────────────────


def test_chips_that_quote_a_move_are_asked_for_again():
    store = _code(_STORE)
    stale = _block(store, "private var liveChipsAreStale: Bool")
    assert "Self.liveKinds.contains($0.kind)" in stale
    assert "age < 0 || age >= Self.liveChipMaxAge" in stale
    minutes = int(re.search(r"liveChipMaxAge: TimeInterval = (\d+) \* 60", store).group(1))
    assert 15 <= minutes <= 30, "the server rebuilds its set every 15 minutes"
    assert "!liveChipsAreStale { return }" in _block(store, "func prefetch() async")


def test_the_live_kinds_are_the_ones_the_server_sends():
    kinds = set(re.findall(r'"(\w+)"', re.search(
        r"liveKinds: Set<String> = \[([^\]]*)\]", _code(_STORE)).group(1)))
    server = (_IOS.parents[2] / "backend/app/services/chat_starters_service.py").read_text()
    for kind in kinds:
        assert f'"{kind}"' in server, f"{kind} is not a kind the server sends"


def test_a_refresh_never_swaps_todays_set_for_the_fallback():
    load = _block(_code(_STORE), "private func load(expecting day: String) async")
    keep = load.index("if payload.isFallback, let remote, !remote.isFallback, isRemoteCurrent {")
    assert keep < load.index("remote = payload") < load.index("remoteFetchedAt = Date()")
    assert "log.warning(" in load[keep: load.index("remote = payload")]
    assert "remoteFetchedAt = nil" in _block(_code(_STORE), "func clearForEndedSession()")


def test_an_open_chat_asks_again_when_the_app_comes_back():
    body = _flat(_code(_SCREEN))
    assert "@Environment(\\.scenePhase) private var scenePhase" in body
    assert re.search(
        r"\.onChange\(of: scenePhase\) \{ _, phase in guard phase == \.active else \{ return \} "
        r"Task \{ await ChatStartersStore\.shared\.prefetch\(\) \}", body)


# ── IOS-CHAT-2 / 3 / 4: what a failed turn says ──────────────────────────────


def _stream_fn() -> str:
    src = _code(_VM)
    return _block(src, "private func streamMessageToSession(")


def test_an_offline_send_says_so_before_any_reconcile():
    body = _stream_fn()
    offline = body.index("if !receivedFrame, let unsent = Self.errorIfNeverSent(error) {")
    assert body.index("isTerminalPreflightRefusal") < offline < body.index("await reconcileAfterStreamFailure(")
    arm = body[offline: body.index("return", offline)]
    assert "isAITyping = false" in arm and "reportTurnFailure(unsent)" in arm


def test_only_errors_that_prove_nothing_was_sent_skip_the_reconcile():
    fn = _block(_code(_VM), "static func errorIfNeverSent(_ error: Error) -> Error?")
    for code in ("notConnectedToInternet", "dataNotAllowed", "internationalRoamingOff",
                 "dnsLookupFailed", "cannotFindHost", "cannotConnectToHost"):
        assert f".{code}" in fn
    for code in ("networkConnectionLost", "timedOut", "cancelled"):
        assert f".{code}" not in fn, f"{code} can strike after the server has the question"
    assert re.search(r"default:\s*return nil", fn)


def test_a_frame_is_noted_before_it_is_read():
    """The session guard above it returns, so nothing after it can throw with the flag unset."""
    body = _stream_fn()
    loop = body[body.index("for try await event in events {"):]
    assert loop.index("receivedFrame = true") < loop.index("switch event.event {")


def test_a_5xx_in_place_of_a_stream_is_one_look_and_never_a_second_charge():
    body = _stream_fn()
    arm = body.index("if !receivedFrame, case APIError.serverError = error {")
    assert arm < body.index("await reconcileAfterStreamFailure(")
    assert "await settleFailedOpen(" in body[arm: body.index("return", arm)]
    settle = _block(_code(_VM), "private func settleFailedOpen(")
    assert settle.count("fetchHistoryForReconcile(") == 1
    assert "Task.sleep" not in settle and "sendMessage" not in settle and "sendChatMessage" not in settle
    fence = settle.index("guard sessionId == currentSessionId, !Task.isCancelled else {")
    assert fence < settle.index("isAITyping = false"), "a chat the user left must not be written to"
    assert settle.index("historyContainsTurn(") < settle.index("reportTurnFailure(error)")


def test_the_unconfirmed_copy_names_an_action_that_exists():
    src = _code(_VM)
    assert "Refresh the conversation" not in src, "there is no refresh in the chat"
    assert "Reopen this chat from your history before sending it again." in src


def test_a_failed_start_says_why():
    seed = _block(_code(_VM), "func startNewConversation(")
    assert "Failed to start conversation. Please try again." not in seed
    assert re.search(r"isAITyping = false\s*reportTurnFailure\(error\)", seed[seed.index("} catch {"):])


# ── IOS-CHAT-5: an answer in a language without spaces ───────────────────────

_SOFT = 140


def _first_boundary(s: str) -> int | None:
    best = None
    for i, c in enumerate(s):
        if c in "。！？":
            best = i + 1
            break
        if c in ".!?:" and i + 1 < len(s) and s[i + 1] == " ":
            best = i + 2
            break
    newline = s.find("\n")
    if newline != -1 and (best is None or newline + 1 < best):
        best = newline + 1
    return best


def _next_chunk(pending: str) -> tuple[str | None, str]:
    cut = _first_boundary(pending)
    if cut is None and len(pending) > _SOFT:
        space = pending.find(" ", _SOFT)
        cut = space + 1 if space != -1 else _SOFT
    return (None, pending) if cut is None else (pending[:cut], pending[cut:])


def test_the_reveal_rules_are_the_ones_modelled():
    vm = _code(_VM)
    chunk = _flat(_block(vm, "static func nextRevealChunk("))
    assert ('let upto = pending[soft...].firstIndex(of: " ").map { pending.index(after: $0) } ?? soft'
            in chunk)
    assert "140" in chunk
    boundary = _block(vm, "static func firstBoundaryIndex(")
    assert 'if c == "。" || c == "！" || c == "？" {' in boundary


def test_japanese_text_streams_a_sentence_at_a_time():
    text = "株価は上昇しました。利益も増えました。次の四半期"
    chunk, rest = _next_chunk(text)
    assert chunk == "株価は上昇しました。"
    chunk, rest = _next_chunk(rest)
    assert chunk == "利益も増えました。"
    assert _next_chunk(rest) == (None, "次の四半期")


def test_a_long_run_without_any_space_still_moves():
    chunk, rest = _next_chunk("株" * 500)
    assert len(chunk) == _SOFT and len(rest) == 360
    english = "word " * 40
    chunk, rest = _next_chunk(english)
    assert chunk.endswith(" ") and (chunk + rest) == english, "English still breaks on a word"


# ── UI-2: reading up the thread while an answer streams ──────────────────────


def test_the_list_follows_only_while_the_reader_is_at_the_bottom():
    view = _code(_LIST)
    follow = _flat(_block(view, ".onChange(of: scrollKey)"))
    assert "if followsTail { scrollToLatest(proxy) }" in follow
    assert "scrollTo(" not in follow
    sent = _flat(_block(view, ".onChange(of: lastUserMessageId)"))
    assert sent.index("followsTail = true") < sent.index("scrollToLatest(proxy)")
    phase = _flat(_block(view, ".onScrollPhaseChange"))
    assert "case .interacting: followsTail = false" in phase
    assert "case .idle where Self.isAtBottom(context.geometry): followsTail = true" in phase


def test_the_answer_growing_is_not_taken_for_a_scroll():
    """`followsTail` turned off by the geometry alone would stop following on the first long
    paragraph: the content grows before the scroll catches up."""
    geometry = _code(_LIST)
    geometry = geometry[geometry.index(".onScrollGeometryChange("): geometry.index(".onScrollPhaseChange")]
    assert "isNearBottom = isNear" in geometry and "followsTail" not in geometry


def test_there_is_a_way_back_to_the_bottom():
    view = _code(_LIST)
    assert "if !followsTail && !isNearBottom {" in view
    button = _block(view, "private func jumpToLatestButton(")
    assert "followsTail = true" in button and "scrollToLatest(proxy)" in button
    assert ".frame(width: 44, height: 44)" in button and ".accessibilityLabel(" in button


def test_every_adopted_history_keeps_the_rows_on_screen():
    """A dropped stream ends by swapping in the saved thread. With fresh ids the user's own question
    looked newly sent, and a reader who had scrolled up was pulled to the bottom."""
    vm = _code(_VM)
    swap = "messages = history.messages.map { $0.toRichChatMessage() }"
    for header in ("private func settleFailedOpen(", "private func reconcileAfterStreamFailure(",
                   "private func sendMessageToSession("):
        body = _block(vm, header)
        assert body.count(swap) == 1 and swap + ".keepingRowIds(of: messages)" in body, header
    # The only other swap opens ANOTHER chat, over an emptied list: there is nothing to keep.
    load = _block(vm, "func loadConversation(sessionId: String)")
    assert vm.count(swap) == 4 and load.index("messages = []") < load.index(swap)


def test_the_row_matching_rule_is_the_one_modelled_below():
    vm = _code(_VM)
    keep = _flat(_block(vm, "func keepingRowIds(of shown: [RichChatMessage])"))
    assert "var end = shown.count for index in rows.indices.reversed() {" in keep
    assert ("guard let match = shown[..<end].lastIndex(where: { $0.isSameRow(as: saved) }) "
            "else { continue } rows[index].id = shown[match].id end = match }") in keep
    same = _flat(_block(vm, "func isSameRow(as saved: RichChatMessage)"))
    assert same == (
        "{ if let mine = serverId, let theirs = saved.serverId { return mine == theirs } "
        "guard role == .user, saved.role == .user else { return false } "
        "return ChatViewModel.reconcileKey(plainText) == ChatViewModel.reconcileKey(saved.plainText) }")


def _keeping_row_ids(saved, shown):
    """`keepingRowIds(of:)` line for line. A row is (id, role, text, server id)."""
    def key(text):
        return " ".join(unicodedata.normalize("NFKC", text).split())

    def same(mine, theirs):
        if mine[3] is not None and theirs[3] is not None:
            return mine[3] == theirs[3]
        return mine[1] == theirs[1] == "user" and key(mine[2]) == key(theirs[2])

    ids, end = [row[0] for row in saved], len(shown)
    for index in reversed(range(len(saved))):
        match = next((i for i in reversed(range(end)) if same(shown[i], saved[index])), None)
        if match is not None:
            ids[index], end = shown[match][0], match
    return ids


_SAVED = [("n1", "user", "yes", "s1"), ("n2", "assistant", "A1", "s2"),
          ("n3", "user", "hold...", "s3"), ("n4", "assistant", "A2", "s4")]


@pytest.mark.parametrize("shown,expected", [
    # The plain case: the question just sent has no server id; iOS typed an ellipsis.
    ([("a", "user", "yes", None), ("b", "assistant", "A1", "s2"), ("c", "user", " hold\u2026", None)],
     ["a", "b", "c", "n4"]),
    # A reopened chat: every older row has its server id.
    ([("a", "user", "yes", "s1"), ("b", "assistant", "A1", "s2"), ("c", "user", "hold...", None)],
     ["a", "b", "c", "n4"]),
    # A failed send left a bubble the server never saved.
    ([("a", "user", "yes", None), ("b", "assistant", "A1", "s2"), ("x", "user", "hold...", None),
      ("c", "user", "hold...", None)], ["a", "b", "c", "n4"]),
    # The thread on screen is longer than the page the server returned.
    ([("z", "user", "yes", "s0"), ("a", "user", "yes", "s1"), ("b", "assistant", "A1", "s2"),
      ("c", "user", "hold...", None)], ["a", "b", "c", "n4"]),
    ([], ["n1", "n2", "n3", "n4"]),
])
def test_adopted_rows_take_the_ids_already_on_screen(shown, expected):
    assert _keeping_row_ids(_SAVED, shown) == expected


def test_a_repeated_question_never_gives_two_rows_one_id():
    saved = [("n1", "user", "why?", "s1"), ("n2", "assistant", "A", "s2"),
             ("n3", "user", "why?", "s3"), ("n4", "assistant", "B", "s4")]
    ids = _keeping_row_ids(saved, [("a", "user", "why?", None)])
    assert ids == ["n1", "n2", "a", "n4"] and len(set(ids)) == 4


# ── UI-5: typing behind the history panel ────────────────────────────────────


def test_opening_history_takes_the_keyboard_from_the_hidden_chat():
    screen = _code(_SCREEN)
    tap = _block(screen, "private func handleHistoryTap()")
    assert (tap.index("if !showingHistory {") < tap.index("hideKeyboard()")
            < tap.index("showingHistory.toggle()"))
    send = _flat(_block(screen, "private func handleSend()"))
    assert send.startswith("{ guard !showingHistory else { return }"), "a paid send from a hidden field"


def test_the_permission_screen_is_not_half_covered_by_the_keyboard():
    """It appears on Send, with the question's keyboard still up over what gets sent where."""
    screen = _code(_SCREEN)
    assert "resignFirstResponder" in _block(screen, "private func hideKeyboard()")
    assert ".onAppear(perform: hideKeyboard)" in _block(screen, "if viewModel.needsAIConsent")


# ── UI-1 / CT-3: the price card's currency ───────────────────────────────────


def _prefix(currency: str | None) -> str:
    code = (currency or "").strip()
    return "$" if not code or code.upper() == "USD" else f"{code} "


def test_the_card_rule_is_the_one_modelled():
    widget = _block(_code(_MODELS), "struct StockChartWidgetData: nonisolated Codable")
    assert "let currency: String?" in widget
    assert 'return code.isEmpty || code.uppercased() == "USD" ? nil : code' in widget
    assert 'var currencyPrefix: String { foreignCurrency.map { $0 + " " } ?? "$" }' in widget


@pytest.mark.parametrize("currency,prefix", [
    (None, "$"), ("", "$"), ("  ", "$"), ("USD", "$"), ("usd", "$"), ("JPY", "JPY "), ("DKK", "DKK "),
])
def test_card_prefix(currency, prefix):
    assert _prefix(currency) == prefix


@pytest.mark.parametrize("currency", [None, "", "USD", "JPY", "GBP"])
def test_the_card_and_the_answer_beside_it_say_the_same(currency):
    from app.utils.currency import money_prefix

    assert _prefix(currency) == money_prefix(currency)


def test_no_price_on_the_card_is_hardwired_to_dollars():
    widget = _block(_code(_MODELS), "struct StockChartWidgetData: nonisolated Codable")
    card = _code(_CARD)
    for src in (widget, card):
        assert "asPriceLevelCurrency" not in src
        assert not re.search(r'format: "\$', src)
    assert "return prefix + String(format:" in _block(card, "private static func axisLabel(")


def test_a_foreign_listing_is_not_called_live_or_closed_on_new_yorks_clock():
    widget = _block(_code(_MODELS), "struct StockChartWidgetData: nonisolated Codable")
    assert "var knownMarketOpen: Bool? { foreignCurrency == nil ? isMarketOpen : nil }" in widget
    badge = _block(_code(_CARD), "private var freshnessBadge: some View")
    assert "if let isOpen = widget.knownMarketOpen {" in badge
    assert "isMarketOpen ?? false" not in badge, "unknown used to read Closed"


# ── UI-7: a delisted company's card ──────────────────────────────────────────


def test_a_delisted_card_says_so_before_anything_else():
    widget = _block(_code(_MODELS), "struct StockChartWidgetData: nonisolated Codable")
    for key in ("listing_status", "delisted_date", "delisted_exchange", "last_trade_date"):
        assert f'"{key}"' in widget
    assert "DelistedListing.from(" in _block(widget, "var delisting: DelistedListing?")
    badge = _block(_code(_CARD), "private var freshnessBadge: some View")
    assert badge.index("if let delisting = widget.delisting {") < badge.index("isPayloadFresh")
    assert "DelistedListing.pillText" in badge and "delisting.lastCloseLine" in badge


def test_the_server_sends_the_keys_the_card_reads():
    from app.schemas import chat

    stock = next(m for m in vars(chat).values()
                 if hasattr(m, "model_fields") and "historical_data" in m.model_fields)
    assert {"currency", "listing_status", "delisted_date", "delisted_exchange",
            "last_trade_date"} <= set(stock.model_fields)


# ── UI-3 / UI-6: the market overview card ────────────────────────────────────


def test_the_overview_card_says_when_it_was_read():
    data = _block(_code(_MODELS), "struct MarketOverviewWidgetData: nonisolated Codable")
    assert "let asOf: String?" in data and 'case asOf = "as_of"' in data
    view = _code(_OVERVIEW)
    label = _block(view, "private var asOfLabel: String?")
    assert "BackendISO8601.date(from: asOf)" in label and "else { return nil }" in label
    assert "marketInstantLabel(date)" in label
    assert "if let asOfLabel {" in view, "no time stated, no line"
    card = _code(_CARD)
    assert 'asOfInstantFormatter.string(from: date) + " ET"' in _block(card, "static func marketInstantLabel(")
    assert "f.timeZone = marketTimeZone" in _block(
        card, "private static let asOfInstantFormatter: DateFormatter =")
    assert re.search(r'marketTimeZone\b.*"America/New_York"', card)


def test_the_server_sends_the_overview_time():
    from app.schemas import chat

    overview = next(m for m in vars(chat).values()
                    if hasattr(m, "model_fields") and "macro_indicators" in m.model_fields)
    assert "as_of" in overview.model_fields


def test_a_message_from_another_day_says_the_day():
    message = _block(_code(_MODELS), "var formattedTime: String")
    assert "Calendar.current.isDateInToday(timestamp)" in message
    models = _code(_MODELS)
    assert 'setLocalizedDateFormatFromTemplate("jmm")' in models
    assert 'setLocalizedDateFormatFromTemplate("MMMdyyyyjmm")' in models


def test_the_expensive_label_uses_a_theme_colour():
    view = _code(_OVERVIEW)
    assert 'case "expensive": return AppColors.alertOrange' in view
    assert not re.search(r"return \.(orange|red|green|yellow|blue)\b", view)


# ── UI-4 / UI-8: blocks ──────────────────────────────────────────────────────


def _cells(line: str) -> list[str]:
    parts, current, escaped = [], "", False
    for c in line:
        if escaped:
            current += "|" if c == "|" else "\\" + c
            escaped = False
        elif c == "\\":
            escaped = True
        elif c == "|":
            parts.append(current)
            current = ""
        else:
            current += c
    if escaped:
        current += "\\"
    parts = [p.strip(" \t") for p in (*parts, current)]
    if line.startswith("|"):
        parts.pop(0)
    if line.endswith("|") and parts and parts[-1] == "":
        parts.pop()
    return parts


def _separator(line: str) -> bool:
    if "|" not in line or "-" not in line:
        return False
    parts = _cells(line)
    return bool(parts) and all(p and set(p) <= {"-", ":"} for p in parts)


def _rule(line: str) -> bool:
    marks = line.replace(" ", "")
    return len(marks) >= 3 and marks[0] in "-*_" and set(marks) == {marks[0]}


def _depth(indent: int, opened: list[int]) -> int:
    while opened and indent < opened[-1]:
        opened.pop()
    if not opened or indent >= opened[-1] + 2:
        opened.append(indent)
    return min(len(opened) - 1, 3)


def _blocks(text: str) -> list[tuple]:
    out: list[tuple] = []
    raw = text.replace("\r\n", "\n").split("\n")
    lines = [r.strip(" \t") for r in raw]
    opened: list[int] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line:
            i += 1
            continue
        if (i + 1 < len(lines) and "|" in line and not _separator(line)
                and _separator(lines[i + 1]) and _cells(line)):
            j, rows = i + 2, []
            while j < len(lines) and "|" in lines[j]:
                row = _cells(lines[j])
                if row:
                    rows.append(row)
                j += 1
            out.append(("table", _cells(line), rows))
            opened, i = [], j
            continue
        head = raw[i][: len(raw[i]) - len(raw[i].lstrip(" \t"))]
        indent = head.count(" ") + 4 * head.count("\t")
        i += 1
        if _rule(line):
            out.append(("rule",))
            opened = []
        elif _separator(line):
            continue
        elif m := re.match(r"(#{1,4}) (.*)", line):
            out.append(("heading", m[2].strip()))
            opened = []
        elif line.startswith(("- ", "* ")):
            out.append(("bullet", line[2:].strip(" \t"), _depth(indent, opened)))
        elif m := re.match(r"(\d+)[.)] (.*)", line):
            out.append(("numbered", m[2].strip(" \t"), _depth(indent, opened)))
        else:
            filled = [c for c in _cells(line) if c]
            pipes = line.startswith("| ") and line.endswith(" |") and len(filled) >= 2
            out.append(("paragraph", " · ".join(filled) if pipes else line))
            if indent == 0:
                opened = []
    if out and out[-1] == ("rule",):
        out.pop()
    return out


def test_the_block_rules_are_the_ones_modelled():
    src = _code(_MARKDOWN)
    blocks = _flat(_block(src, "fileprivate static func blocks(from text: String)"))
    order = ["parseTable(at: i, in: lines)", "if isRule(line)", "else if isSeparatorRow(line)",
             "headingLevel(line)", 'line.hasPrefix("- ")', "numberedItem(line)", "pipeRowText(line) ?? line"]
    places = [blocks.index(step) for step in order]
    assert places == sorted(places)
    assert "if case .rule? = out.last { out.removeLast() }" in blocks
    assert ".dropFirst(2)).trimmingCharacters(in: .whitespaces)" in blocks
    depth = _flat(_block(src, "private static func listDepth("))
    assert "while let last = open.last, indent < last { open.removeLast() }" in depth
    assert "if indent >= last + 2 { open.append(indent) }" in depth
    assert "return min(open.count - 1, 3)" in depth
    table = _flat(_block(src, "private static func parseTable("))
    assert 'while i < lines.count, lines[i].contains("|") {' in table
    assert "!isSeparatorRow(lines[start]), isSeparatorRow(lines[start + 1])" in table
    assert "marks.count >= 3" in _block(src, "private static func isRule(")
    separator = _flat(_block(src, "private static func isSeparatorRow("))
    assert 'guard line.contains("|"), line.contains("-") else { return false }' in separator
    assert '!part.isEmpty && part.allSatisfy { $0 == "-" || $0 == ":" }' in separator
    assert 'if line.hasPrefix("|") { parts.removeFirst() }' in _block(src, "private static func cells(")


_TABLE = "Compare:\n| Metric | AAPL | MSFT |\n|---|:-:|---:|\n| P/E | 31 | **35** |\n| Net margin | 24% |\nDone."


def test_a_table_is_a_table():
    assert _blocks(_TABLE) == [
        ("paragraph", "Compare:"),
        ("table", ["Metric", "AAPL", "MSFT"], [["P/E", "31", "**35**"], ["Net margin", "24%"]]),
        ("paragraph", "Done."),
    ]
    assert _blocks("a | b\n--- | ---\n1 | 2") == [("table", ["a", "b"], [["1", "2"]])]
    assert _blocks("| A \\| B | C |\n|---|---|")[0][1] == ["A | B", "C"]


def test_a_table_streams_without_ever_showing_its_dashes():
    for end in range(1, len(_TABLE) + 1):
        for kind, *rest in _blocks(_TABLE[:end]):
            if kind == "paragraph" and "|" in rest[0]:
                assert "--" not in rest[0], _TABLE[:end]


def test_a_short_row_is_padded_not_crashed():
    table = _block(_code(_MARKDOWN), "fileprivate struct MarkdownTable")
    assert 'row.indices.contains(column) ? row[column] : ""' in table
    view = _block(_code(_MARKDOWN), "private struct MarkdownTableView: View")
    assert not re.search(r"\brow\[|header\[", view), "a cell is read only through MarkdownTable.cell"
    assert "1..<max(1, table.columnCount)" in view, "1..<0 traps"


def test_rules_bars_and_absolute_values():
    assert _blocks("One\n---\nTwo") == [("paragraph", "One"), ("rule",), ("paragraph", "Two")]
    assert _blocks("One\n---") == [("paragraph", "One")]
    assert _blocks("* * *\nx")[0] == ("rule",)
    assert _blocks("--") == [("paragraph", "--")]
    assert _blocks("|x| > 2 is rare") == [("paragraph", "|x| > 2 is rare")]
    assert _blocks("| KO | 24% |") == [("paragraph", "KO · 24%")]
    assert _blocks("|") == [("paragraph", "|")]


@pytest.mark.parametrize("step", [2, 3, 4])
def test_nested_bullets_keep_their_level(step):
    text = f"- a\n{' ' * step}- b\n{' ' * 2 * step}- c\n- d"
    assert [b[2] for b in _blocks(text)] == [0, 1, 2, 0]


def test_nesting_is_capped_and_resets():
    deep = "\n".join(" " * (2 * n) + "- x" for n in range(8))
    assert max(b[2] for b in _blocks(deep)) == 3
    assert _blocks("1. a\n   - b\nText\n  - c")[-1] == ("bullet", "c", 0)


def test_extra_spaces_after_a_bullet_are_dropped():
    assert _blocks("*   **Revenue** grew") == [("bullet", "**Revenue** grew", 0)]
    assert _blocks("1.  First") == [("numbered", "First", 0)]


# ── UI-9: figures that look like Markdown ────────────────────────────────────


def _escape(raw: str) -> str:
    out, i = "", 0
    while i < len(raw):
        c = raw[i]
        if c == "\\" and i + 1 < len(raw):
            out += raw[i: i + 2]
            i += 2
            continue
        if c == "`":
            ticks = re.match(r"`+", raw[i:])[0]
            end = re.search(rf"(?<!`){ticks}(?!`)", raw[i + len(ticks):])
            if end:
                stop = i + len(ticks) + end.end()
                out += raw[i:stop]
                i = stop
                continue
        before = raw[i - 1] if i else " "
        after = raw[i + 1] if i + 1 < len(raw) else " "
        if (c == "*" and before.isnumeric() and after.isnumeric()) or (c == "~" and "~" not in (before, after)):
            out += "\\"
        out += c
        i += 1
    return out


def test_the_escape_rules_are_the_ones_modelled():
    src = _code(_MARKDOWN)
    fn = _block(src, "static func escapingLiteralMarks(_ raw: String) -> String")
    assert 'let isTimesSign = c == "*" && previous.isNumber && next.isNumber' in fn
    assert 'let isLoneTilde = c == "~" && previous != "~" && next != "~"' in fn
    assert "codeSpanEnd(chars, from: i)" in fn
    inline = _block(src, "private struct MarkdownInline")
    assert "markdown: Self.escapingLiteralMarks(raw)" in inline
    assert "AttributedString(raw)" in inline, "the plain fallback must not show the backslashes"


@pytest.mark.parametrize("raw,escaped", [
    ("5*3*2 = 30", "5\\*3\\*2 = 30"),
    ("between ~$5 and ~$6", "between \\~$5 and \\~$6"),
    ("**Bold 5** and *it*", "**Bold 5** and *it*"),
    ("~~gone~~", "~~gone~~"),
    ("`5*3` stays", "`5*3` stays"),
    ("5\\*3", "5\\*3"),
    ("`open 5*3", "`open 5\\*3"),
    ("", ""), ("*", "*"), ("~", "\\~"), ("5*", "5*"),
])
def test_figures_keep_their_signs(raw, escaped):
    assert _escape(raw) == escaped
