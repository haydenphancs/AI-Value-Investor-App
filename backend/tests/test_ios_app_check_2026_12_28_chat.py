"""The chat points of the whole-app check of 2026-12-27, the app's half (2026-12-28).

  C1  a history row names what its chat is about, by the grounding chip's own rule, and the search
      finds a chat by that name; a data code ("^GSPC", "BTCUSD", a slug, an id) is never shown;
  C2  each `sources` frame replaces the pills on the card: the server re-sends the whole list;
  C3  a fund's price card draws "Total Assets" where a company's draws "Market Cap";
  C4  a failed turn is said once, its button names what it opens, and the question comes back to the
      input only when the turn is proven unsaved;
  T5  the two text fields of the chat history leave a ticker as it was typed.

There is no XCTest target, so the Swift is read as text: comments cut (string-aware), each check bound
to the declaration it means. Every check also runs against broken copies of the source (`MUTANTS`,
in memory), so none of them can pass on nothing.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, Optional

import pytest

from app.schemas.chat import ChatSessionResponse, StockChartWidget
from app.services.agents.chat_tools import subject_label

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend" / "ios" / "ios"
FILES = {
    "vm": "ViewModels/ChatViewModel.swift",
    "report_vm": "ViewModels/TickerReportViewModel.swift",
    "screen": "Views/Screens/AIChatScreen.swift",
    "typed": "Core/Utilities/TypedSearch.swift",
    "buy": "Views/Screens/BuyCreditsView.swift",
    "conv": "Models/ChatConversationModels.swift",
    "models": "Models/ChatModels.swift",
    "row": "Views/Molecules/ChatHistoryItemRow.swift",
    "card": "Views/Molecules/ChatStockWidgetView.swift",
    "error": "Core/Utilities/AppError.swift",
    "app": "iosApp.swift",
    "names": "Core/Utilities/MarketSubjectName.swift",
    "crypto": "Core/Utilities/CryptoSymbol.swift",
    "hours": "Core/Utilities/MarketHoursUtil.swift",
}

_MARK = re.compile(r'#"|"""|"|//|/\*|\\\(|\\.|[()]', re.S)
_COMMENT = re.compile(r"/\*|\*/")


def _code(text: str) -> str:
    """The Swift source on one line, without its comments. A "//" inside a string is text, and the
    code inside a string's "\\(…)" is code again."""
    out, i, inside = [], 0, []
    while (m := _MARK.search(text, i)) is not None:
        out.append(text[i:m.start()])
        mark, i = m.group(), m.end()
        here = inside[-1] if inside else ""
        if here in ('"', '"""'):
            if mark == "\\(":
                inside.append("(")
            elif mark == here or (mark == '"""' and here == '"') or (mark == '#"' and here == '"'):
                inside.pop()
                i = m.start() + mark.index('"') + len(here)
                mark = text[m.start():i]
            # Anything else in a string, a "//" too, is its text.
        elif mark == "//":
            end = text.find("\n", i)
            mark, i = "", len(text) if end < 0 else end
        elif mark == "/*":
            depth = 1
            while depth:
                c = _COMMENT.search(text, i)
                assert c, "an unclosed comment"
                depth, i = depth + (1 if c.group() == "/*" else -1), c.end()
            mark = " "
        elif mark == '#"':                       # a raw string: only its own closing ends it
            i = text.index('"#', i) + 2
            mark = text[m.start():i]
        elif mark in ('"', '"""'):
            inside.append(mark)
        elif mark == "(" and here == "(":
            inside.append("(")
        elif mark == ")" and here == "(":
            inside.pop()
        out.append(mark)
    out.append(text[i:])
    assert not inside, "a string or an interpolation never closed"
    return " ".join("".join(out).split())


_RAW: Dict[str, str] = {k: (_IOS / p).read_text(encoding="utf-8") for k, p in FILES.items()}
_SOURCES: Dict[str, str] = {k: _code(v) for k, v in _RAW.items()}


def _block(src: str, header: str) -> str:
    """The balanced body after `header`, which must be the only one of its kind."""
    assert src.count(header) == 1, f"{header!r} is there {src.count(header)}x"
    start = src.index("{", src.index(header) + len(header))
    depth = 0
    for i in range(start, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[start:i + 1]
    raise AssertionError(f"unbalanced braces after {header!r}")


def _between(src: str, start: str, end: str) -> str:
    """The text from the one `start` to the first `end` after it."""
    assert src.count(start) == 1, f"{start!r} is there {src.count(start)}x"
    rest = src[src.index(start):]
    assert end in rest, f"no {end!r} after {start!r}"
    return rest[:rest.index(end)]


def _order(body: str, *parts: str) -> None:
    at = -1
    for part in parts:
        found = body.find(part, at + 1)
        assert found > at, f"missing or out of order: {part}"
        at = found


def test_the_reader_cuts_comments_and_keeps_strings():
    swift = ('let a = "https://x.y//z" // gone\n/* gone /* too */ still */ let b = "\\(f("//b)")) // c"\n'
             'let c = #"^\\^?"[//]"# // gone\nlet d = """\n  "q" // kept\n""" /// gone')
    assert _code(swift) == ('let a = "https://x.y//z" let b = "\\(f("//b)")) // c" '
                            'let c = #"^\\^?"[//]"# let d = """ "q" // kept """')


# ══ C1 — what a chat is about ═════════════════════════════════════════════════════════════════

_ASK_THE_RULE = "viewModel.currentContextType?.subjectLabel(referenceId: viewModel.currentReferenceId)"


def one_rule_names_the_chip_and_the_row(s):
    assert _block(s["screen"], "private var groundingReferenceLabel: String?") == "{ %s }" % _ASK_THE_RULE
    # A chat that saved no screen still has the symbol it was opened on.
    assert _block(s["conv"], "var subject: String?") == (
        "{ chatContextType?.subjectLabel(referenceId: referenceId) "
        "?? stockId.flatMap { ChatContextType.symbolSubject($0) } }")
    item = _block(s["conv"], "func toChatHistoryItem() -> ChatHistoryItem")
    assert "subject: subject, subjectName: subjectName, subjectAliases: subjectAliases ?? []" in item


def no_code_slug_or_id_is_a_name(s):
    rule = _block(s["conv"], "func subjectLabel(referenceId: String?) -> String?")
    head, arms = rule.split("switch self {")
    assert "guard let ref = referenceId, !ref.isEmpty else { return nil }" in head
    # Empty parts kept: "|peter_lynch" has no ticker, and must not read "PETER_LYNCH".
    assert 'let symbol = ref.split(separator: "|", omittingEmptySubsequences: false)' in head
    found = dict(re.findall(r"case ((?:\.\w+(?:, )?)+): (.*?)(?= case \.| \} \}$)", arms))
    assert found == {
        ".tickerReport, .stock, .etf": "return Self.tickerSubject(symbol)",
        ".crypto": "return Self.tickerSubject(CryptoSymbol.bare(symbol))",
        ".index": "return MarketSubjectName.indexLabel(symbol)",
        ".commodity": "return MarketSubjectName.commodityLabel(symbol)",
        ".updatesScope": "return Self.symbolSubject(symbol)",
        ".book": "return LibraryBook.sampleData "
                 ".first(where: { String($0.curriculumOrder) == ref })?.title",
        ".journeyLesson": "return ref",
        # The reference is a slug: the title, or nothing.
        ".moneyMovesArticle": "return MoneyMovesContentStore.shared.article(forSlug: ref)?.title",
        ".portfolio": "return nil",
        ".none": "return nil",
    }


def a_bare_symbol_is_named_like_its_market(s):
    assert _block(s["conv"], "static func symbolSubject(_ symbol: String) -> String?") == (
        '{ if symbol == UpdatesScope.market { return "Market" } '
        "if let market = MarketSubjectName.feedLabel(symbol) { return market } "
        "let code = symbol.trimmingCharacters(in: .whitespacesAndNewlines).uppercased() "
        "if MarketHoursUtil.commoditySymbols.contains(code) { return nil } "
        "return tickerSubject(CryptoSymbol.bare(code)) }")
    assert _block(s["conv"], "private static func tickerSubject(_ symbol: String) -> String?") == (
        "{ let ticker = symbol.trimmingCharacters(in: .whitespacesAndNewlines).uppercased() "
        'return ticker.isEmpty || ticker.hasPrefix("^") ? nil : ticker }')


def the_row_draws_the_subject_beside_its_badge(s):
    row = _block(s["row"], "struct ChatHistoryItemRow: View")
    _order(_block(row, "var body: some View"), "badgeAndSubject .layoutPriority(1)",
           "TimeAgoLabel(text: item.timeAgo) .lineLimit(1) .layoutPriority(2)", "Text(item.title)")
    pair = _block(row, "private var badgeAndSubject: some View")
    _order(pair, "ChatHistoryTypeBadge(type: item.type) .lineLimit(1) .layoutPriority(1)",
           "if let subject = item.subject {", 'Text("·")', ".accessibilityHidden(true)",
           "Text(subject)", ".foregroundColor(AppColors.textSecondary) .lineLimit(1)")
    # The longer name is for the search. Drawn too, the row would say everything twice.
    assert "subjectName" not in row and "subjectAliases" not in row and "item.preview" not in row


def the_search_reads_what_a_chat_is_about(s):
    match = _block(s["screen"], "private static func historyItem(_ item: ChatHistoryItem, matches query: String) -> Bool")
    assert "[item.title, item.subject, item.subjectName, item.preview]" in match
    _order(match, "guard let text else { return false } return TypedSearch.key(text).contains(query)",
           "let typed = TypedSearch.lettersAndDigits(query) guard !saysIt, !typed.isEmpty else { return saysIt }",
           # 2026-12-31: the ticker too, so "BRK.B" finds a BRK-B chat and "sp500" one on the S&P 500.
           "if TypedSearch.names(query, ticker: item.subject, company: item.subjectName) { return true }",
           "return item.subjectAliases.contains { TypedSearch.lettersAndDigits(TypedSearch.key($0)).hasPrefix(typed) }")
    names = _block(s["typed"], "static func names(_ query: String, ticker: String?, company: String?) -> Bool")
    _order(names, "let typed = lettersAndDigits(query)",
           "if typed.count >= 5, let company, lettersAndDigits(key(company)).contains(typed) { return true }",
           "guard typed.count >= 3, let ticker else { return false }",
           "return lettersAndDigits(key(ticker)).hasPrefix(typed)")
    groups = _block(s["screen"], "private var filteredHistoryGroups: [ChatHistoryGroup]")
    assert "group.items.filter { Self.historyItem($0, matches: query) }" in groups


def the_delete_question_says_which_chat(s):
    alert = _block(s["screen"], '.alert("Delete this chat?", isPresented: deleteAlertPresented, presenting: deletingItem)')
    after = s["screen"][s["screen"].index(alert) + len(alert):][:120]
    assert after.startswith(' message: { item in Text("\\(item.titleForPrompt) will be permanently deleted.") }')
    assert _block(s["models"], "var titleForPrompt: String") == (
        '{ guard let subject else { return "“\\(title)”" } return "“\\(title)” (\\(subject))" }')


def the_company_name_comes_from_the_server(s):
    dto = _block(s["conv"], "struct ChatSessionDTO")
    assert "let subjectName: String?" in dto, "an older server does not send it"
    keys = _block(dto, "enum CodingKeys: String, CodingKey")
    assert "let subjectAliases: [String]?" in dto, "nor this"
    for field in ("subjectName", "subjectAliases"):
        key = re.search(rf'case {field} = "(\w+)"', keys).group(1)
        assert not ChatSessionResponse.model_fields[key].is_required()


# ══ C2 ════════════════════════════════════════════════════════════════════════════════════════

def each_list_of_sources_replaces_the_one_before(s):
    """The server adds a pill at a time by sending the whole list again."""
    arm = _between(s["vm"], 'case "sources": guard', 'case "reasoning":')
    assert "guard let srcs = Self.decodeSources(event.data), !srcs.isEmpty else { continue }" in arm
    assert "applyLiveSources(id: ensureBubble(), sources: srcs)" in arm
    apply = _block(s["vm"], "private func applyLiveSources(")
    assert re.search(r"\.sources = sources\b", apply) and ".append" not in apply


# ══ C3 — a fund's card ════════════════════════════════════════════════════════════════════════

def a_fund_card_draws_its_assets_where_the_cap_was(s):
    grid = _block(s["card"], "private var statsGrid: some View")
    assert ('if let mc = widget.formattedMarketCap { WidgetStatItem(label: "Market Cap", value: mc) } '
            "else if let assets = widget.formattedTotalAssets { "
            'WidgetStatItem(label: "Total Assets", value: assets) }') in grid


def an_unknown_size_is_no_row(s):
    card = _block(s["conv"], "struct StockChartWidgetData: nonisolated Codable, Identifiable")
    assert "let marketCap: Double?" in card and "let totalAssets: Double?" in card
    # Nor is a volume nobody reported (0) a number.
    for name, field in (("formattedVolume", "volume"), ("formattedAvgVolume", "avgVolume")):
        assert _block(card, f"var {name}: String") == (
            f'{{ {field} > 0 ? Self.abbreviate(Double({field})) : "—" }}')
    key = re.search(r'case totalAssets = "(\w+)"', card).group(1)
    assert StockChartWidget.model_fields[key].default is None
    assert _block(card, "var formattedTotalAssets: String?") == (
        "{ guard let assets = totalAssets, assets.isFinite, assets > 0 else { return nil } "
        "return currencyPrefix + Self.abbreviate(assets) }")


# ══ C4 — one notice, one honest button, and the question back ═════════════════════════════════

def a_failed_turn_is_said_once(s):
    body = _block(s["vm"], "private func reportTurnFailure(_ error: Error)")
    # The reconnecting branch says its own sentence and leaves: `handleError` would add a toast.
    wait = _block(body, "appState.hasUnusedStoredCredential || appState.auth.status == .authenticated")
    assert wait == ('{ errorMessage = "Reconnecting your account. Send your question again in a moment." '
                    'Task { await appState.restoreSessionIfNeeded(trigger: "chatTurn") } return }')
    # The global notice only for an error whose button opens something, and then nothing more; the
    # banner for every other, and for one the global host kept to itself.
    rest = body[body.index(wait) + len(wait):]
    assert rest == (
        " switch appError.suggestedAction { case .upgrade, .signIn: appState?.handleError(error) "
        "if let appState, appState.currentError == appError { return } "
        "default: break } errorMessage = appError.message }")
    assert body.count("handleError") == 1 and body.count("errorMessage =") == 2


def the_button_says_what_it_opens(s):
    assert _block(s["error"], "var actionTitle: String") == (
        '{ if case .insufficientCredits = self { return "Add Credits" } '
        "return suggestedAction.buttonTitle }")
    toast = _block(s["app"], "struct ErrorToastView: View")
    assert "Text(error.actionTitle)" in toast and "buttonTitle" not in toast
    assert "onAction(error.suggestedAction)" in toast, "the button's words changed, not where it leads"
    # A plan limit still says "Upgrade", and the screen the credits button opens has its name.
    titles = _block(s["error"], "var buttonTitle: String")
    assert 'case .upgrade: return "Upgrade"' in titles
    assert "case .insufficientCredits, .planUpgradeRequired: return .upgrade" in s["error"]
    assert 'ToolbarItem(placement: .principal) { Text("Add Credits")' in s["buy"]


def the_credit_sentences_offer_credits(s):
    arm = _between(s["error"], "case .insufficientCredits(let required, let available):",
                   "case .planUpgradeRequired(let message):")
    assert arm == (
        'case .insufficientCredits(let required, let available): if required <= 0 { '
        'return "You don\'t have enough credits. Add credits or wait for the monthly reset." } '
        'let price: String = required == 1 ? "1 credit" : "\\(required) credits" '
        'return "This needs \\(price), and you have \\(available). Add credits to continue." ')
    assert ('case "INSUFFICIENT_CREDITS": '
            'return "You\'re out of credits. Add credits or wait for the monthly reset."') in s["report_vm"]


def only_a_question_proven_unsaved_comes_back(s):
    vm = s["vm"]
    # Five places and the declaration. A sixth would be a path nobody proved.
    assert vm.count("returnToInput(") == 6 and vm.count("private func returnToInput(") == 1
    # 1. The chat itself could not be opened: nothing was sent. Not when the account changed.
    seed = _block(vm, "func startNewConversation(")
    _order(seed[seed.index("} catch {"):], "guard !Task.isCancelled, seed == seedGeneration else { return }",
           "if !AppError.from(error).isCancellation { returnToInput(failedQuestion(firstMessage)) }",
           "reportTurnFailure(error)")
    # 2. and 3. Refused before it ran, or never sent. Read before a reset forgets the subject.
    refused = _block(vm, "if Self.isTerminalPreflightRefusal(error)")
    _order(refused, "let question = failedQuestion(message)", "removeSessionLocally(sessionId)",
           "returnToInput(question)", "return }")
    unsent = _block(vm, "if !receivedFrame, let unsent = Self.errorIfNeverSent(error)")
    assert "returnToInput(failedQuestion(message))" in unsent
    # 4. A plain server error, once the history was read and does not hold the turn.
    settle = _block(vm, "private func settleFailedOpen(")
    _order(settle, "Self.historyContainsTurn(", "return }",
           "if case .fetched = read { returnToInput(failedQuestion(message)) }", "reportTurnFailure(error)")
    # 5. The other door saves and charges on its own: only a refusal proves anything there.
    door = _block(vm, "private func sendMessageToSession(")
    _order(door, "let question: PendingChatSend? = Self.isTerminalPreflightRefusal(error) "
                 "? failedQuestion(message) : nil", "removeSessionLocally(sessionId)",
           "if let question { returnToInput(question) }")


def a_question_that_may_be_saved_never_comes_back(s):
    vm = s["vm"]
    parts = vm.split("reportTurnFailure(ChatStreamError.unconfirmed)")
    assert len(parts) >= 3, "the two places that cannot tell"
    for before, after in zip(parts, parts[1:]):
        assert "returnToInput" not in before[-260:] + after[:160]
    assert "returnToInput" not in _block(vm, "private func reconcileAfterStreamFailure(")
    # A turn that was cancelled belongs to nobody any more.
    stopped = _block(vm, "if AppError.from(error).isCancellation")
    assert "returnToInput" not in stopped and stopped.endswith("return }")


def the_question_fills_an_empty_input_and_is_never_sent(s):
    hook = _block(s["screen"], ".onChange(of: viewModel.returnedQuestionId)")
    assert hook == (
        "{ _, returned in guard returned != nil, inputText.isEmpty, "
        "let question = viewModel.refusedQuestion else { return } "
        "inputText = question inputIsRefusedQuestion = true }")
    # `returnedQuestionId` is a failed turn's own mark, so a merely refused question does not fire it.
    assert _block(s["vm"], "var returnedQuestionId: UUID?") == "{ refusedSeed?.failedBubbleId }"
    kept = _block(s["vm"], "private func failedQuestion(_ message: String) -> PendingChatSend")
    assert "failedBubbleId: messages.last(where: { $0.role == .user })?.id" in kept
    for part in ("stockId: currentStockId", "context: currentContext", "contextType: currentContextType",
                 "referenceId: currentReferenceId"):
        assert part in kept, f"asked again without its subject: {part}"
    # Emptied by the send and refilled in one update: the first change must not drop the question.
    erased = _block(s["screen"], ".onChange(of: inputText)")
    _order(erased, "guard text.isEmpty, inputIsRefusedQuestion else { return }",
           "guard inputText.isEmpty else { return }", "viewModel.dropRefusedSeed()")


def asking_again_leaves_one_bubble(s):
    send = _block(s["vm"], "func sendMessage(_ text: String, fromRefusedQuestion: Bool = false)")
    held = _block(send, "if let held = refusedSeed, fromRefusedQuestion || held.isTypedAgain(as: text)")
    _order(held, "dropRefusedSeed()",
           "if let failed = held.failedBubbleId { messages.removeAll { $0.id == failed } }",
           "startNewConversation(")
    assert send.index(held) < send.index("messages.append(userMessage)")
    # Typed again by hand, it is the failed question too. Not a refused one: the same words may ask
    # about another subject.
    assert _block(s["vm"], "func isTypedAgain(as text: String) -> Bool") == (
        "{ failedBubbleId != nil && message.trimmingCharacters(in: .whitespacesAndNewlines) "
        "== text.trimmingCharacters(in: .whitespacesAndNewlines) }")


def a_newer_question_keeps_the_input(s):
    assert _block(s["vm"], "private func returnToInput(_ question: PendingChatSend)") == (
        "{ if let waiting = refusedSeed, waiting.failedBubbleId == nil { return } "
        "refusedSeed = question }")


def one_accounts_question_never_reaches_the_next(s):
    vm = s["vm"]
    seed = _block(vm, "struct PendingChatSend")
    assert "let accountId: String? = ChatViewModel.askingAccountId" in seed
    assert _block(vm, "private static var askingAccountId: String?") == (
        "{ (AppActions.shared.currentAccountId ?? AppActions.shared.restoringAccountId)?.lowercased() }")
    assert _block(vm, "func dropQuestionOfAnotherAccount()") == (
        "{ guard let waiting = refusedSeed, waiting.accountId != Self.askingAccountId else { return } "
        "dropRefusedSeed() }")
    # Asked before the question is offered, each time the chat opens.
    _order(_block(s["screen"], ".globalAudioOverlay(token: chatToken, forceCompact: true) .onAppear"),
           "viewModel.dropQuestionOfAnotherAccount()",
           "if inputText.isEmpty, let draft = viewModel.refusedQuestion {")
    # And a chat that is reset for the next account forgets it outright.
    assert "resetConversation()" in _block(vm, "func resetForIdentityChange()")
    assert "dropRefusedSeed()" in _block(vm, "func resetConversation()")


# ══ T5 ════════════════════════════════════════════════════════════════════════════════════════

def a_ticker_is_kept_as_it_was_typed(s):
    search = _between(s["screen"], 'TextField("Search history", text: $historySearchText)',
                      "if !historySearchText.isEmpty")
    assert ".autocorrectionDisabled()" in search and ".textInputAutocapitalization(.never)" in search
    rename = _between(s["screen"], 'TextField("Name", text: $renameText)', "Button(")
    assert ".autocorrectionDisabled()" in rename


# ══ the checks, and a broken copy for each ════════════════════════════════════════════════════

CHECKS = [v for k, v in list(globals().items())
          if callable(v) and getattr(v, "__module__", "") == __name__
          and not k.startswith(("_", "test_"))]


@pytest.mark.parametrize("check", CHECKS, ids=lambda f: f.__name__)
def test_the_app(check):
    check(_SOURCES)


#: (check, file, the text as it stands in the file, the same text broken). The text occurs once.
MUTANTS = [
    (one_rule_names_the_chip_and_the_row, "screen", _ASK_THE_RULE, "viewModel.currentReferenceId"),
    (one_rule_names_the_chip_and_the_row, "conv", "            subject: subject,", "            subject: nil,"),
    (one_rule_names_the_chip_and_the_row, "conv",
     "            ?? stockId.flatMap { ChatContextType.symbolSubject($0) }", ""),
    (no_code_slug_or_id_is_a_name, "conv", "return Self.tickerSubject(CryptoSymbol.bare(symbol))",
     "return symbol.uppercased()"),
    (no_code_slug_or_id_is_a_name, "conv", "return MarketSubjectName.indexLabel(symbol)", "return symbol"),
    (no_code_slug_or_id_is_a_name, "conv",
     "return MoneyMovesContentStore.shared.article(forSlug: ref)?.title", "return ref"),
    (no_code_slug_or_id_is_a_name, "conv", 'ref.split(separator: "|", omittingEmptySubsequences: false)',
     'ref.split(separator: "|")'),
    (a_bare_symbol_is_named_like_its_market, "conv",
     "if MarketHoursUtil.commoditySymbols.contains(code) { return nil }", ""),
    (a_bare_symbol_is_named_like_its_market, "conv",
     'return ticker.isEmpty || ticker.hasPrefix("^") ? nil : ticker', "return ticker"),
    (the_row_draws_the_subject_beside_its_badge, "row", "Text(subject)", "Text(item.type.rawValue)"),
    (the_row_draws_the_subject_beside_its_badge, "row", "                    badgeAndSubject\n",
     "                    ChatHistoryTypeBadge(type: item.type)\n"),
    (the_search_reads_what_a_chat_is_about, "screen",
     "[item.title, item.subject, item.subjectName, item.preview]", "[item.title, item.preview]"),
    (the_search_reads_what_a_chat_is_about, "typed", "if typed.count >= 5, let company", "if let company"),
    (the_search_reads_what_a_chat_is_about, "typed", "guard typed.count >= 3, let ticker", "guard let ticker"),
    (the_search_reads_what_a_chat_is_about, "screen",
     "        if TypedSearch.names(query, ticker: item.subject, company: item.subjectName) { return true }\n", ""),
    (the_search_reads_what_a_chat_is_about, "screen", "guard !saysIt, !typed.isEmpty else { return saysIt }",
     "guard !saysIt else { return true }"),
    (the_search_reads_what_a_chat_is_about, "screen",
     "        return item.subjectAliases.contains {\n"
     "            TypedSearch.lettersAndDigits(TypedSearch.key($0)).hasPrefix(typed)\n        }\n",
     "        return false\n"),
    (the_delete_question_says_which_chat, "screen", "\\(item.titleForPrompt) will be", "“\\(item.title)” will be"),
    (the_delete_question_says_which_chat, "models", 'return "“\\(title)” (\\(subject))"', 'return "“\\(title)”"'),
    (the_company_name_comes_from_the_server, "conv", 'case subjectName = "subject_name"',
     'case subjectName = "subjectName"'),
    (the_company_name_comes_from_the_server, "conv", "let subjectName: String?", "let subjectName: String"),
    (the_company_name_comes_from_the_server, "conv", "let subjectAliases: [String]?", "let subjectAliases: [String]"),
    (the_company_name_comes_from_the_server, "conv", 'case subjectAliases = "subject_aliases"',
     'case subjectAliases = "subjectAliases"'),
    (each_list_of_sources_replaces_the_one_before, "vm",
     "applyLiveSources(id: ensureBubble(), sources: srcs)", "_ = srcs"),
    (a_fund_card_draws_its_assets_where_the_cap_was, "card", 'label: "Total Assets"', 'label: "Market Cap"'),
    (an_unknown_size_is_no_row, "conv", 'case totalAssets = "total_assets"', 'case totalAssets = "totalAssets"'),
    (an_unknown_size_is_no_row, "conv",
     "guard let assets = totalAssets, assets.isFinite, assets > 0 else { return nil }",
     "let assets = totalAssets ?? 0"),
    (an_unknown_size_is_no_row, "conv", 'volume > 0 ? Self.abbreviate(Double(volume)) : "—"',
     "Self.abbreviate(Double(volume))"),
    (a_failed_turn_is_said_once, "vm", "if let appState, appState.currentError == appError { return }", ""),
    (a_failed_turn_is_said_once, "vm", 'Task { await appState.restoreSessionIfNeeded(trigger: "chatTurn") }',
     "appState.handleError(error)"),
    (the_button_says_what_it_opens, "error", 'if case .insufficientCredits = self { return "Add Credits" }', ""),
    (the_button_says_what_it_opens, "app", "Text(error.actionTitle)", "Text(error.suggestedAction.buttonTitle)"),
    (the_credit_sentences_offer_credits, "error",
     "You don't have enough credits. Add credits or wait", "You don't have enough credits. Upgrade your tier or wait"),
    (the_credit_sentences_offer_credits, "error", "Add credits to continue.", "Upgrade your plan to get more."),
    (the_credit_sentences_offer_credits, "report_vm", "You're out of credits. Add credits or wait",
     "You're out of credits. Upgrade your tier or wait"),
    (only_a_question_proven_unsaved_comes_back, "vm",
     "if !AppError.from(error).isCancellation { returnToInput(failedQuestion(firstMessage)) }", ""),
    (only_a_question_proven_unsaved_comes_back, "vm",
     "if case .fetched = read { returnToInput(failedQuestion(message)) }",
     "returnToInput(failedQuestion(message))"),
    (only_a_question_proven_unsaved_comes_back, "vm", "if let question { returnToInput(question) }",
     "returnToInput(failedQuestion(message))"),
    (a_question_that_may_be_saved_never_comes_back, "vm",
     "                    reportTurnFailure(ChatStreamError.unconfirmed)\n                    return\n",
     "                    reportTurnFailure(ChatStreamError.unconfirmed)\n"
     "                    returnToInput(failedQuestion(message))\n                    return\n"),
    (the_question_fills_an_empty_input_and_is_never_sent, "screen",
     "guard returned != nil, inputText.isEmpty, let question", "guard returned != nil, let question"),
    (the_question_fills_an_empty_input_and_is_never_sent, "screen",
     "            inputText = question\n            inputIsRefusedQuestion = true\n",
     "            viewModel.sendMessage(question, fromRefusedQuestion: true)\n"),
    (the_question_fills_an_empty_input_and_is_never_sent, "screen",
     "            guard inputText.isEmpty else { return }\n", ""),
    (asking_again_leaves_one_bubble, "vm",
     "if let failed = held.failedBubbleId { messages.removeAll { $0.id == failed } }", ""),
    (asking_again_leaves_one_bubble, "vm", "fromRefusedQuestion || held.isTypedAgain(as: text)",
     "fromRefusedQuestion"),
    (asking_again_leaves_one_bubble, "vm", "failedBubbleId != nil && message.trimming", "message.trimming"),
    (a_newer_question_keeps_the_input, "vm",
     "if let waiting = refusedSeed, waiting.failedBubbleId == nil { return }", ""),
    (one_accounts_question_never_reaches_the_next, "screen",
     "            viewModel.dropQuestionOfAnotherAccount()\n", ""),
    (one_accounts_question_never_reaches_the_next, "vm",
     "guard let waiting = refusedSeed, waiting.accountId != Self.askingAccountId else { return }",
     "guard refusedSeed == nil else { return }"),
    (a_ticker_is_kept_as_it_was_typed, "screen",
     "                    .autocorrectionDisabled()\n                    .textInputAutocapitalization(.never)\n", ""),
    (a_ticker_is_kept_as_it_was_typed, "screen",
     'TextField("Name", text: $renameText)\n                .autocorrectionDisabled()',
     'TextField("Name", text: $renameText)'),
]


@pytest.mark.parametrize("check, name, old, new", MUTANTS,
                         ids=[f"{m[0].__name__}-{i}" for i, m in enumerate(MUTANTS)])
def test_each_check_fails_on_a_broken_copy(check, name, old, new):
    assert _RAW[name].count(old) == 1, f"stale mutant, {_RAW[name].count(old)}x: {old}"
    broken = {**_SOURCES, name: _code(_RAW[name].replace(old, new))}
    with pytest.raises((AssertionError, AttributeError, KeyError, ValueError)):
        check(broken)


def test_every_check_has_a_broken_copy():
    assert {m[0] for m in MUTANTS} == set(CHECKS) and len(CHECKS) >= 18


# ══ what the rule says, with the app's own tables ═════════════════════════════════════════════

def _names() -> tuple:
    index = dict(re.findall(r'case "(\^\w+)": return "([^"]+)"', _SOURCES["names"]))
    roots = dict(re.findall(r'case "([A-Z]{2})": return "([^"]+)"', _SOURCES["names"]))
    listed = _block_brackets(_SOURCES["hours"], "nonisolated static let commoditySymbols: Set<String> =")
    codes = set(re.findall(r'"([A-Z]+USD)"', listed))
    assert len(index) == 3 and len(roots) == 7 and len(codes) >= 17 and "ZSUSD" in codes
    # The spelling a pill uses: "the Dow Jones" without its "the".
    assert 'case "Dow Jones Industrial Average"?: return "the Dow Jones"' in _SOURCES["names"]
    index["^DJI"] = "Dow Jones"
    return index, {k: v.title() for k, v in roots.items()}, codes


def _block_brackets(src: str, header: str) -> str:
    at = src.index("[", src.index(header) + len(header))
    return src[at:src.index("]", at) + 1]


def _bare(symbol: str) -> str:
    """`CryptoSymbol.bare`, whose body is checked beside it."""
    assert _block(_SOURCES["crypto"], "static func bare(_ symbol: String) -> String") == (
        "{ let s = symbol.trimmingCharacters(in: .whitespacesAndNewlines).uppercased() "
        'guard s.count > 3, s.hasSuffix("USD") else { return s } return String(s.dropLast(3)) }')
    s = symbol.strip().upper()
    return s[:-3] if len(s) > 3 and s.endswith("USD") else s


def _symbol_subject(symbol: str) -> Optional[str]:
    """`ChatContextType.symbolSubject` line for line (`a_bare_symbol_is_named_like_its_market`)."""
    index, roots, codes = _names()
    if symbol == "__MARKET__":
        return "Market"
    code = symbol.strip().upper()
    if code in index:
        return index[code]
    if len(code) > 3 and code.endswith("USD") and code[:-3] in roots:
        return roots[code[:-3]]
    if code in codes:
        return None
    ticker = _bare(code)
    return None if not ticker or ticker.startswith("^") else ticker


@pytest.mark.parametrize("symbol, want", [
    ("ORCL", "ORCL"), ("orcl", "ORCL"), ("BRK-B", "BRK-B"), ("7203.T", "7203.T"),
    ("BTCUSD", "BTC"), ("BTC", "BTC"), ("USD", "USD"),          # "USD" alone is a listed fund
    ("^GSPC", "S&P 500"), ("^DJI", "Dow Jones"), ("GCUSD", "Gold"), ("CLUSD", "Crude Oil"),
    ("CL", "CL"),                                               # Colgate, never the oil
    ("ZSUSD", None),                                            # soybeans, never Zscaler's "ZS"
    ("^VIX", None), ("__MARKET__", "Market"), ("", None), ("  ", None),
])
def test_a_chat_is_named_in_words_a_reader_knows(symbol, want):
    assert _symbol_subject(symbol) == want


@pytest.mark.parametrize("symbol", ["ORCL", "BRK-B", "BTCUSD", "BTC", "^GSPC", "^IXIC", "^DJI", "GCUSD",
                                    "SIUSD", "CLUSD", "NGUSD", "PLUSD", "PAUSD", "HGUSD", "CL", "^VIX",
                                    "ZSUSD", "ZCUSD", "KCUSD", ""])
def test_the_pills_of_an_answer_name_a_subject_like_the_chat_does(symbol):
    """"Grounded on Crypto · BTC" above "Price data · BTCUSD" would read as two different things."""
    assert subject_label(symbol) == _symbol_subject(symbol)


def test_no_sentence_offers_an_upgrade_for_missing_credits_any_more():
    old = re.compile(r"Upgrade your tier|Upgrade your plan to get more")
    swift = [p for p in (_REPO / "frontend" / "ios").rglob("*.swift") if ".build" not in p.parts]
    server = list((_REPO / "backend" / "app").rglob("*.py"))
    assert len(swift) > 300 and len(server) > 100
    assert [str(p.relative_to(_REPO)) for p in swift + server
            if old.search(p.read_text(encoding="utf-8", errors="replace"))] == []
