"""The iOS half of the Cay AI PORTFOLIO chat (batch 2, 2026-12-10).

There is no XCTest target, so the contract the backend relies on is pinned from the Swift
source (testing.md §3):

  1. `PortfolioAskCayAIEntry` opens the grounded chat with `context_type` PORTFOLIO,
     `reference_id` = the portfolio id, and NOTHING else (no context text, no stock id): the
     backend builds the description itself from the owner's rows. Its starter chips are the
     server's `PORTFOLIO_STARTER_QUESTIONS`, verbatim and in order.
  2. It is presented like the Updates tab's grounded chat (`.aiChatCover`, which re-injects
     `\\.appState`), and per-portfolio state is dropped on a portfolio switch and on an identity
     change (the owner's isolation rule; auth.md §7).
  3. It never decides to SHOW itself: the caller shows it only from a LIVE insights answer. It
     only steps aside, for the refused portfolio id, after the server refused that portfolio's
     chat as switched off (`PORTFOLIO_CHAT_UNAVAILABLE`) and the chat was closed — through a
     real zero-size placeholder, so its reset modifiers stay attached.
  4. The two new refusals are TYPED `AppError` cases (never `.apiError`, whose action is
     `.retry`), neither is an auth error (the session is never cleared), and the chat brings
     the consent sheet back for `AI_CONSENT_REQUIRED` only while this build's consent is not
     held (no loop when the server needs a newer text than this build can show). A refused
     session start says why (server text), never "Failed to start conversation".
  5. The chip reads "Grounded on Portfolio" (no portfolio name), and the history panel maps the
     PORTFOLIO session type.
  6. A send held for the consent sheet never survives an identity change in ANY chat host
     (`resetForIdentityChange`), or "Allow" would replay one account's text under the next.

Every scan is comment-stripped and brace-bounded; each was mutation-checked IN MEMORY (see
`test_the_scans_are_not_vacuous` — the mutations are applied to the source string, never to a
Swift file).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.services.portfolio_chat_context import PORTFOLIO_STARTER_QUESTIONS

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend" / "ios" / "ios"

_ENTRY = _IOS / "Views" / "Organisms" / "PortfolioAskCayAIEntry.swift"
_CHAT_SCREEN = _IOS / "Views" / "Screens" / "AIChatScreen.swift"
_CHAT_VM = _IOS / "ViewModels" / "ChatViewModel.swift"
_CONV_MODELS = _IOS / "Models" / "ChatConversationModels.swift"
_CHAT_MODELS = _IOS / "Models" / "ChatModels.swift"
_APP_ERROR = _IOS / "Core" / "Utilities" / "AppError.swift"

_NEW_CODES = ("AI_CONSENT_REQUIRED", "PORTFOLIO_CHAT_UNAVAILABLE")


# ── helpers ─────────────────────────────────────────────────────────────────────────────────

def _read(path: Path) -> str:
    if not path.exists():
        pytest.fail(f"expected file is missing: {path}")
    return path.read_text(encoding="utf-8")


def _strip_comments(src: str) -> str:
    r"""Blank `//` lines and trailing `\s//` tails (a bare `//` would mangle URL literals),
    and drop `/* … */` blocks. Line numbers are preserved."""
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
    out = []
    for line in src.splitlines():
        out.append("" if line.strip().startswith("//") else re.sub(r"\s//.*$", "", line))
    return "\n".join(out)


def _code(path: Path) -> str:
    return _strip_comments(_read(path))


def _block(src: str, header: str, open_ch: str = "{", close_ch: str = "}") -> str:
    """The balanced body after `header` (brace-bound, testing.md rule 2)."""
    start = src.find(header)
    assert start != -1, f"{header!r} not found — this scan has drifted"
    # Searched AFTER the header, so a bracket inside it (`[String]`) is never the opener.
    open_at = src.index(open_ch, start + len(header))
    depth = 0
    for i in range(open_at, len(src)):
        if src[i] == open_ch:
            depth += 1
        elif src[i] == close_ch:
            depth -= 1
            if depth == 0:
                return src[open_at : i + 1]
    pytest.fail(f"unbalanced {open_ch}{close_ch} after {header!r}")


def _mutate_in_block(src: str, header: str, old: str, new: str) -> str:
    """Replace `old` ONLY inside the brace-bound body after `header` (a mutation that lands
    in another declaration would prove nothing). Applied to a string, never to a file."""
    blk = _block(src, header)
    assert old in blk, f"{old!r} is not inside {header!r} — this mutation has drifted"
    at = src.index(blk, src.find(header))
    return src[:at] + blk.replace(old, new, 1) + src[at + len(blk):]


# ── the checks, as functions of the source, so the mutation test can re-run them ────────────

def _check_starters(entry: str) -> None:
    lit = _block(entry, "static let starterQuestions: [String] =", "[", "]")
    swift = re.findall(r'"((?:[^"\\]|\\.)*)"', lit)
    assert tuple(swift) == tuple(PORTFOLIO_STARTER_QUESTIONS), (
        "PortfolioAskCayAIEntry.starterQuestions drifted from the server's "
        f"PORTFOLIO_STARTER_QUESTIONS.\n  iOS:    {swift}\n  server: {list(PORTFOLIO_STARTER_QUESTIONS)}"
    )
    chips = _block(entry, "static var starterChips: [SuggestionChip]")
    assert "starterQuestions.map" in chips and "type: .question" in chips


def _check_opener(entry: str) -> None:
    body = _block(entry, "private func openChat()")
    prep = _block(body, "chat.prepareGroundedConversation", "(", ")")
    assert "contextType: .portfolio" in prep, "the entry no longer grounds the chat on PORTFOLIO"
    assert re.search(r"referenceId:\s*portfolioId\b", prep), "reference_id must be the portfolio id"
    # NOTHING else is sent: no client-side context text, no stock id.
    assert re.search(r"context:\s*nil\b", prep), "the entry must send NO context text"
    assert re.search(r"stockId:\s*nil\b", prep), "a portfolio chat carries no stock id"
    assert "starterChips: Self.starterChips" in prep
    assert body.index("prepareGroundedConversation(") < body.index("showChat = true"), (
        "the chat must be prepared BEFORE it is presented"
    )


def _check_presentation(entry: str) -> None:
    body = _block(entry, "var body: some View")
    assert re.search(r"\.aiChatCover\(isPresented:\s*\$showChat,\s*viewModel:\s*chat\)", body)
    # The cover and every reset modifier hang off `entryControl`, OUTSIDE its if/else.
    assert re.match(r"\{\s*entryControl\s*\.aiChatCover\(", body), (
        "the presentation must be attached outside the pill/placeholder branch"
    )
    control = _block(entry, "private var entryControl: some View")
    assert 'AskCayAIPill(title: "Ask Cay AI about this portfolio"' in control
    struct = _block(entry, "struct PortfolioAskCayAIEntry: View")
    assert "@StateObject private var chat = ChatViewModel()" in struct


def _check_steps_aside_after_unavailable(entry: str, vm: str) -> None:
    """PORTFOLIO_CHAT_UNAVAILABLE: the entry steps aside for THAT portfolio once the chat is
    closed (batch-2 contract: "show the server message, no retry, hide or close the entry")."""
    control = _block(entry, "private var entryControl: some View")
    cond = re.search(r"if\s+(.+?)\s*\{", control)
    assert cond, "entryControl lost its branch"
    terms = {t.strip() for t in cond.group(1).split("&&")}
    assert terms == {"!showChat", "chat.portfolioChatRefusedId == portfolioId"}, (
        "the entry may hide only for the REFUSED portfolio id, and never while the chat is open: "
        f"{cond.group(1)!r}"
    )
    placeholder = control[: control.index("} else {")]
    # EmptyView would detach `.onChange(of: portfolioId)` / `.reloadOnIdentityChange`: a real,
    # zero-size view keeps them alive, so a switch or a sign-out still resets the chat.
    assert "Color.clear.frame(width: 0, height: 0)" in placeholder
    assert "EmptyView" not in control
    assert "AskCayAIPill(" in control[control.index("} else {"):]

    note = _block(vm, "private func notePortfolioChatRefusal(")
    assert "guard case .portfolioChatUnavailable = appError," in note, (
        "only the switched-off refusal hides the entry"
    )
    assert "currentContextType == .portfolio" in note
    assert "let portfolioId = currentReferenceId" in note
    assert "portfolioChatRefusedId = portfolioId" in note
    report = _block(vm, "private func reportTurnFailure(")
    assert "notePortfolioChatRefusal(appError)" in report
    assert "@Published private(set) var portfolioChatRefusedId: String?" in vm
    # Keyed AND reset: never outlives its conversation (a switch, an identity change, a new
    # subject all clear it).
    for header in ("func resetConversation()", "func prepareGroundedConversation("):
        assert "portfolioChatRefusedId = nil" in _block(vm, header), (
            f"{header} no longer clears the refused portfolio id"
        )


def _check_identity_reset_drops_held_send(vm: str) -> None:
    """Pre-existing leak, reached more often since consent v4 re-asks everyone once: a send
    held for the consent sheet survived `resetForIdentityChange`, so the next account saw the
    stale sheet and "Allow" replayed the previous account's text (`grantAIConsentAndResume`)."""
    reset = _block(vm, "func resetForIdentityChange()")
    assert "resetConversation()" in reset
    assert "needsAIConsent = false" in reset, "the stale consent sheet outlives the account"
    assert "pendingConsentSend = nil" in reset, (
        "a send held for consent would be replayed under the NEXT account"
    )


def _check_isolation(entry: str) -> None:
    body = _block(entry, "var body: some View")
    switch = _block(body, ".onChange(of: portfolioId)")
    assert "dropConversation()" in switch, "a portfolio switch no longer drops the chat"
    drop = _block(entry, "private func dropConversation()")
    for token in ("showChat = false", "chat.resetConversation()", "chat.declineAIConsent()"):
        assert token in drop, f"dropConversation lost {token!r}"
    ident = _block(body, ".reloadOnIdentityChange")
    for token in ("showChat = false", "chat.resetForIdentityChange()", "chat.declineAIConsent()"):
        assert token in ident, f"the identity reset lost {token!r}"


def _check_no_visibility_logic(entry: str) -> None:
    # The CALLER shows it only from a LIVE insights answer for the active portfolio; the entry
    # must not second-guess that (a second rule here would drift from the server's).
    for banned in ("askCayAI", "isSignedIn", "hasConsented", "Snapshot", "UserDefaults"):
        assert banned not in entry, f"the entry reads {banned!r} — visibility is the caller's"


def _check_app_error(src: str) -> None:
    mapper = _block(src, "private static func mapAPIError(")
    for code, case in (("AI_CONSENT_REQUIRED", ".aiConsentRequired(message: message)"),
                       ("PORTFOLIO_CHAT_UNAVAILABLE", ".portfolioChatUnavailable(message: message)")):
        branch = _block(mapper, f'if code == "{code}"')
        assert f"return {case}" in branch, f"{code} is no longer mapped to its typed case"
    action = _block(src, "var suggestedAction: ErrorAction")
    m = re.search(r"case \.aiConsentRequired:\s*return \.(\w+)", action)
    assert m and m.group(1) == "fixInput", "AI_CONSENT_REQUIRED must not offer a retry"
    m = re.search(r"case \.portfolioChatUnavailable:\s*return \.(\w+)", action)
    assert m and m.group(1) == "goBack", "PORTFOLIO_CHAT_UNAVAILABLE must not offer a retry"
    for flag in ("var isAuthError: Bool", "var isRetryable: Bool", "var triggersTokenRefresh: Bool"):
        blk = _block(src, flag)
        assert ".aiConsentRequired" not in blk and ".portfolioChatUnavailable" not in blk, (
            f"{flag} names a portfolio-chat refusal: it would clear or retry a healthy session"
        )


def _check_chat_vm(vm: str) -> None:
    terminal = _block(vm, "private static let terminalPreflightCodes: Set<String> =", "[", "]")
    for code in _NEW_CODES:
        assert f'"{code}"' in terminal, f"{code} would be re-POSTed on the non-streaming door"
    report = _block(vm, "private func reportTurnFailure(")
    offer_at = report.find("offerConsentAgainAfterServerRefusal(")
    assert offer_at != -1 and offer_at < report.index("appState?.handleError"), (
        "the consent re-ask must run before the global toast"
    )
    # The sheet IS the explanation: when it is shown, no banner and no toast on top of it.
    assert "if offerConsentAgainAfterServerRefusal(appError) { return }" in report, (
        "the consent sheet would be shown TOGETHER with the banner and the global toast"
    )
    # Brace-bind the set and the predicate behind the session-start fix, or emptying either
    # silently brings back "Failed to start conversation. Please try again.".
    refusals = _block(vm, "private static let sessionRefusalCodes: Set<String> =", "[", "]")
    for code in _NEW_CODES:
        assert f'"{code}"' in refusals, f"a refused session start no longer explains {code}"
    predicate = _block(vm, "static func isSessionRefusalToExplain(")
    assert "if case APIError.businessError(let code, _) = error" in predicate
    assert "return sessionRefusalCodes.contains(code)" in predicate
    offer = _block(vm, "private func offerConsentAgainAfterServerRefusal(")
    assert "guard case .aiConsentRequired = appError else { return false }" in offer
    # Only while this build's consent is NOT held — otherwise the sheet would loop forever
    # against a server that needs a newer text than this build can show.
    assert "guard !AIConsentStore.shared.hasConsented else { return false }" in offer
    assert "needsAIConsent = true" in offer and "pendingConsentSend = nil" in offer
    seed = _block(vm, "func startNewConversation(")
    catch = seed[seed.index("} catch {"):]
    assert re.search(r"if Self\.isSessionRefusalToExplain\(error\)\s*\{\s*reportTurnFailure\(error\)", catch), (
        "a refused portfolio session start must say why, not 'Failed to start conversation'"
    )


def _check_models(conv: str, chat_models: str, screen: str) -> None:
    enum = _block(conv, "enum ChatContextType")
    assert 'case portfolio = "PORTFOLIO"' in enum
    assert re.search(r'case \.portfolio:\s*return "Portfolio"', _block(enum, "var groundingLabel")), (
        'the chip must read "Grounded on Portfolio"'
    )
    assert re.search(r"case \.portfolio:\s*return \"[\w.]+\"", _block(enum, "var groundingIcon"))
    ref = _block(screen, "private var groundingReferenceLabel")
    assert re.search(r"case \.portfolio:\s*return nil", ref), (
        "the chip must never name the portfolio (the name is not sent to the AI)"
    )
    hist = _block(conv, "var historyItemType: ChatHistoryItemType")
    assert re.search(r'case "PORTFOLIO":\s*return \.portfolio', hist)
    items = _block(chat_models, "enum ChatHistoryItemType")
    assert 'case portfolio = "PORTFOLIO"' in items
    color = re.search(r"case \.portfolio:\s*return AppColors\.(\w+)", _block(items, "var textColor"))
    assert color, "the history badge lost its PORTFOLIO colour"
    assert not re.search(r"(Graphic|Fill)$", color.group(1)), (
        "the badge is TEXT: a *Graphic / *Fill token fails 4.5:1 (ios-swiftui.md colour roles)"
    )


# ── the tests ───────────────────────────────────────────────────────────────────────────────

def test_starter_chips_are_the_servers_four_questions_in_order():
    assert len(PORTFOLIO_STARTER_QUESTIONS) == 4
    _check_starters(_code(_ENTRY))


def test_the_entry_grounds_on_portfolio_with_the_id_and_nothing_else():
    _check_opener(_code(_ENTRY))


def test_the_entry_is_presented_like_the_updates_grounded_chat():
    _check_presentation(_code(_ENTRY))
    # `.aiChatCover` is what re-injects `\.appState` across the presentation (ios-swiftui.md).
    cover = _block(_code(_CHAT_SCREEN), "private struct AIChatCoverModifier: ViewModifier")
    assert ".environment(\\.appState, appState)" in cover
    assert ".errorPresentationHost()" in cover


def test_a_portfolio_switch_or_identity_change_drops_the_chat():
    _check_isolation(_code(_ENTRY))


def test_the_entry_never_decides_its_own_visibility():
    _check_no_visibility_logic(_code(_ENTRY))


def test_the_two_refusals_are_typed_and_never_touch_the_session():
    _check_app_error(_code(_APP_ERROR))


def test_the_chat_re_asks_consent_without_looping():
    _check_chat_vm(_code(_CHAT_VM))


def test_chip_label_history_mapping_and_badge_colour():
    _check_models(_code(_CONV_MODELS), _code(_CHAT_MODELS), _code(_CHAT_SCREEN))


def test_the_entry_steps_aside_for_a_switched_off_portfolio_chat():
    _check_steps_aside_after_unavailable(_code(_ENTRY), _code(_CHAT_VM))


def test_an_identity_change_drops_a_send_held_for_consent_in_every_chat_host():
    _check_identity_reset_drops_held_send(_code(_CHAT_VM))


def test_every_starter_is_descriptive_not_advice():
    from app.services.chat_intent import is_trade_intent
    from app.services.portfolio_ai_compliance import find_portfolio_advice

    for q in PORTFOLIO_STARTER_QUESTIONS:
        assert find_portfolio_advice(q, mode="chat") == []
        assert not is_trade_intent(q)
        assert not re.search(r"\b(should|consider|rebalance|trim|too concentrated)\b", q, re.I)


# ── anti-vacuity: each check must FAIL on a realistic regression (applied in memory) ────────

def _drop_offer_consent_guard(vm: str) -> str:
    """The re-ask's consent guard removed — only in that function (holdForConsent has the same
    line and must stay)."""
    at = vm.index("private func offerConsentAgainAfterServerRefusal(")
    guard = "guard !AIConsentStore.shared.hasConsented else { return false }"
    return vm[:at] + vm[at:].replace(guard, "", 1)


def _mutations():
    """(name, check, original args, mutated args). Mutations touch a STRING, never a file."""
    entry = _code(_ENTRY)
    app_error = _code(_APP_ERROR)
    vm = _code(_CHAT_VM)
    models = (_code(_CONV_MODELS), _code(_CHAT_MODELS), _code(_CHAT_SCREEN))
    conv, chat_models, screen = models
    q0, q1 = PORTFOLIO_STARTER_QUESTIONS[0], PORTFOLIO_STARTER_QUESTIONS[1]
    swapped = entry.replace(f'"{q0}"', "@@A").replace(f'"{q1}"', f'"{q0}"').replace("@@A", f'"{q1}"')
    return [
        ("starter reworded", _check_starters, (entry,),
         (entry.replace(q0, q0.replace("most", "the most")),)),
        ("starters reordered", _check_starters, (entry,), (swapped,)),
        ("context text sent", _check_opener, (entry,),
         (entry.replace("context: nil,", 'context: "x",'),)),
        ("wrong context type", _check_opener, (entry,),
         (entry.replace("contextType: .portfolio", "contextType: .updatesScope"),)),
        ("no reference id", _check_opener, (entry,),
         (entry.replace("referenceId: portfolioId", "referenceId: nil"),)),
        ("plain sheet", _check_presentation, (entry,), (entry.replace(".aiChatCover(", ".sheetCover("),)),
        ("switch keeps the chat", _check_isolation, (entry,),
         (entry.replace("chat.resetConversation()", "chat.objectWillChange.send()"),)),
        ("identity keeps the chat", _check_isolation, (entry,),
         (entry.replace("chat.resetForIdentityChange()", "chat.objectWillChange.send()"),)),
        ("entry gates itself", _check_no_visibility_logic, (entry,),
         (entry.replace("var body: some View {", "var body: some View { let _ = askCayAI"),)),
        ("consent -> generic", _check_app_error, (app_error,),
         (app_error.replace("return .aiConsentRequired(message: message)",
                            "return .apiError(code: code, message: message)"),)),
        ("unavailable -> retry", _check_app_error, (app_error,),
         (re.sub(r"(case \.portfolioChatUnavailable:\s*return )\.goBack", r"\1.retry", app_error),)),
        ("consent is auth", _check_app_error, (app_error,),
         (app_error.replace("case .unauthorized, .tokenExpired, .sessionEnded:",
                            "case .unauthorized, .tokenExpired, .sessionEnded, .aiConsentRequired:"),)),
        ("not terminal", _check_chat_vm, (vm,),
         (re.sub(r'"PORTFOLIO_CHAT_UNAVAILABLE",(\s*\])', r"\1", vm, count=1),)),
        ("re-ask loops", _check_chat_vm, (vm,), (_drop_offer_consent_guard(vm),)),
        ("generic start failure", _check_chat_vm, (vm,),
         (vm.replace("if Self.isSessionRefusalToExplain(error) {", "if false {"),)),
        # The skeptic's three (2026-12-10): each passed the first version of this guard.
        ("session refusal set emptied", _check_chat_vm, (vm,),
         (re.sub(r"(sessionRefusalCodes: Set<String> = \[)[^\]]*(\])", r"\1\2", vm, count=1),)),
        ("session refusal predicate stubbed", _check_chat_vm, (vm,),
         (_mutate_in_block(vm, "static func isSessionRefusalToExplain(",
                           "return sessionRefusalCodes.contains(code)", "return false"),)),
        ("sheet plus banner plus toast", _check_chat_vm, (vm,),
         (_mutate_in_block(vm, "private func reportTurnFailure(",
                           "if offerConsentAgainAfterServerRefusal(appError) { return }",
                           "_ = offerConsentAgainAfterServerRefusal(appError)"),)),
        ("held send survives sign-out", _check_identity_reset_drops_held_send, (vm,),
         (_mutate_in_block(vm, "func resetForIdentityChange()", "pendingConsentSend = nil", ""),)),
        ("stale sheet survives sign-out", _check_identity_reset_drops_held_send, (vm,),
         (_mutate_in_block(vm, "func resetForIdentityChange()", "needsAIConsent = false", ""),)),
        ("placeholder detaches modifiers", _check_steps_aside_after_unavailable, (entry, vm),
         (entry.replace("Color.clear.frame(width: 0, height: 0)", "EmptyView()"), vm)),
        ("hides while the chat is open", _check_steps_aside_after_unavailable, (entry, vm),
         (entry.replace("if !showChat && chat.portfolioChatRefusedId",
                        "if chat.portfolioChatRefusedId"), vm)),
        ("hides for any portfolio", _check_steps_aside_after_unavailable, (entry, vm),
         (entry.replace("chat.portfolioChatRefusedId == portfolioId",
                        "chat.portfolioChatRefusedId != nil"), vm)),
        ("any refusal hides", _check_steps_aside_after_unavailable, (entry, vm),
         (entry, _mutate_in_block(vm, "private func notePortfolioChatRefusal(",
                                  "guard case .portfolioChatUnavailable = appError,",
                                  "guard case .aiConsentRequired = appError,"))),
        ("refusal never recorded", _check_steps_aside_after_unavailable, (entry, vm),
         (entry, _mutate_in_block(vm, "private func reportTurnFailure(",
                                  "notePortfolioChatRefusal(appError)", ""))),
        ("reset keeps the refusal", _check_steps_aside_after_unavailable, (entry, vm),
         (entry, _mutate_in_block(vm, "func resetConversation()", "portfolioChatRefusedId = nil", ""))),
        ("new subject keeps the refusal", _check_steps_aside_after_unavailable, (entry, vm),
         (entry, _mutate_in_block(vm, "func prepareGroundedConversation(",
                                  "portfolioChatRefusedId = nil", ""))),
        ("chip names portfolio", _check_models, models,
         (conv, chat_models, re.sub(r"(case \.portfolio:\s*)return nil", r'\1return "My portfolio"', screen))),
        ("history unmapped", _check_models, models,
         (conv.replace('case "PORTFOLIO": return .portfolio', ""), chat_models, screen)),
        ("badge graphic token", _check_models, models,
         (conv, chat_models.replace("AppColors.accentCyan", "AppColors.accentGraphic"), screen)),
    ]


_MUTATIONS = _mutations()


@pytest.mark.parametrize("name,check,original,mutated", _MUTATIONS, ids=[m[0] for m in _MUTATIONS])
def test_the_scans_are_not_vacuous(name, check, original, mutated):
    assert mutated != original, f"{name}: the mutation did not change the source — fix the test"
    check(*original)  # the real source passes …
    with pytest.raises(AssertionError):
        check(*mutated)  # … and the regression fails
