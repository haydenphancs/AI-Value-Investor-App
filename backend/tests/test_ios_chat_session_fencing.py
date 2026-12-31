"""Source-scan guards: one conversation on screen, one subject, and no question lost.

Deep check of 2026-12-19. The chat view model outlives its cover (that is what makes "resume"
work), so anything still in flight can land on a conversation the user has already left:

  1. A slow history load painted its transcript AND its grounding over whichever chat was open
     when it arrived; the next paid question then went out about the wrong subject.
  2. A question typed on a reading screen while the last answer was still running was erased:
     the bar cleared, the seed was refused, and the chat opened on the earlier question.
  3. "Not now" on the AI permission sheet dropped the question and its book or stock.
  4. After a sign-out, a history walk still in flight published the old account's chat titles.
  5. A conversation that arrives whole opened on its oldest message.

Every scan is comment-stripped and bounded to one declaration (testing.md §3), and was
mutation-checked by hand when written.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_VM = _IOS / "ViewModels/ChatViewModel.swift"
_SCREEN = _IOS / "Views/Screens/AIChatScreen.swift"
_LIST = _IOS / "Views/Organisms/ChatMessagesList.swift"


def _code(path: Path) -> str:
    assert path.exists(), f"{path} moved — update this guard, do not delete it"
    src = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
    return "\n".join(
        "" if line.strip().startswith("//") else re.sub(r"\s//.*$", "", line)
        for line in src.splitlines()
    )


def _block(src: str, header: str) -> str:
    """The brace-balanced body of the one declaration starting with `header`."""
    assert src.count(header) == 1, f"{header!r} found {src.count(header)}x — this scan has drifted"
    at = src.index("{", src.index(header))
    depth = 0
    for i in range(at, len(src)):
        depth += {"{": 1, "}": -1}.get(src[i], 0)
        if depth == 0:
            return src[at:i + 1]
    pytest.fail(f"unbalanced braces after {header!r}")


def _fn_in(src: str, name: str) -> str:
    return _block(src, f"func {name}(")


def _fn(name: str) -> str:
    return _fn_in(_code(_VM), name)


# ── 1. a superseded history load writes nothing ──────────────────────────────

_FENCE = re.compile(r"guard load == seedGeneration else \{[^{}]*\breturn\b[^{}]*\}")


def test_a_history_load_takes_its_own_ticket():
    body = _fn("loadConversation")
    ticket = re.search(r"seedGeneration &\+= 1\s+let load = seedGeneration\b", body)
    assert ticket, "the ticket must be read right AFTER this load bumps the counter"
    assert ticket.end() < body.index("Task {")


def test_both_ends_of_a_history_load_are_fenced_before_any_write():
    task = _fn("loadConversation").split("Task {", 1)[1]
    ok, failed = task.split("} catch {", 1)
    after_await = ok[ok.index("ChatHistoryDTO.self"):]
    for arm, first_write in ((after_await, "messages ="), (failed, "isLoadingSession =")):
        fence = _FENCE.search(arm)
        assert fence, "a superseded load must return before it touches anything"
        writes = [m.start() for m in re.finditer(
            r"\b(?:messages|current\w+|contextGrounded|isLoadingSession|errorMessage)\s*=(?!=)", arm)]
        assert first_write in arm and writes and fence.start() < min(writes)
        # A newer load may own the flag: the stale one must leave it alone.
        assert "isLoadingSession" not in fence.group(0)


@pytest.mark.parametrize("name", ["startNewConversation", "prepareGroundedConversation",
                                  "resetConversation"])
def test_whatever_supersedes_a_load_releases_its_flag(name):
    """The stale load returns without clearing `isLoadingSession`, so its successor must, or
    every later send is refused behind a spinner."""
    body = _fn(name)
    assert "seedGeneration &+=" in body
    assert re.search(r"\bisLoadingSession = false\b", body)


def test_a_refused_or_held_question_leaves_a_running_load_alone():
    body = _fn("startNewConversation")
    assert body.index("holdForConsent(") < body.index("isLoadingSession = false")
    prepare = _fn("prepareGroundedConversation")
    resume = prepare[:prepare.index("return")]
    assert "isLoadingSession" not in resume, "the same-subject resume is not a reset"


def test_a_failed_new_chat_is_not_retried_into_the_previous_one():
    """`sendMessage` posts to `currentSessionId` when there is one. Keeping the previous id until
    the create returned meant a failed create sent the retry into the OLD conversation."""
    body = _fn("startNewConversation")
    cleared = body.index("currentSessionId = nil")
    assert body.index("holdForConsent(") < cleared < body.index("respondTask = Task")


def test_a_superseded_reconcile_does_not_unlock_the_next_question():
    """Its successor has already set `isAITyping`; clearing it from the dead turn enabled a
    second concurrent send."""
    body = _fn("reconcileAfterStreamFailure")
    exits = re.findall(r"refreshCreditsAfterAbandonedTurn\(\)([^{}]*)\}", body)
    assert len(exits) == 3
    assert all(e.strip(" ;\n") == "return" for e in exits), exits


# ── 2. a question typed while an answer is running ───────────────────────────


def test_a_refused_question_is_kept_with_its_subject():
    refuse = _block(_fn("startNewConversation"), "guard !isAITyping else")
    call = refuse[refuse.index("keepRefusedSeed(PendingChatSend("):]
    for field in ("message: firstMessage", "stockId: stockId", "context: context",
                  "contextType: contextType", "referenceId: referenceId"):
        assert field in call
    assert "return false" in refuse


def test_a_double_tap_does_not_leave_the_running_question_as_a_draft():
    body = _fn("keepRefusedSeed")
    assert re.search(r"messages\.last\(where: \{ \$0\.role == \.user \}\)\?\.plainText", body)
    assert body.index("guard inFlight != seed.message || !isSameSubject else { return }") < body.index(
        "refusedSeed = seed")
    # The same words one core later, or on another article, are another question.
    for part in ("seed.contextType == currentContextType", "seed.referenceId == currentReferenceId",
                 "seed.context == currentContext"):
        assert part in body, part


def test_the_chat_input_offers_the_refused_question_until_it_is_sent_or_erased():
    screen = _code(_SCREEN)
    fill = _block(_block(screen, ".onAppear {"),
                  "if inputText.isEmpty, let draft = viewModel.refusedQuestion")
    assert "inputText = draft" in fill and "inputIsRefusedQuestion = true" in fill
    # Reading it must not consume it: the chat can be closed while the first answer still runs.
    assert "var refusedQuestion: String? { refusedSeed?.message }" in _code(_VM)
    erased = _block(screen, ".onChange(of: inputText)")
    assert (erased.index("guard text.isEmpty, inputIsRefusedQuestion else { return }")
            < erased.index("viewModel.dropRefusedSeed()"))


def test_an_edited_refused_question_keeps_its_subject():
    screen = _code(_SCREEN)
    send = _fn_in(screen, "handleSend")
    assert (send.index("let fromRefusedQuestion = inputIsRefusedQuestion")
            < send.index("inputIsRefusedQuestion = false") < send.index('inputText = ""')
            < send.index("sendMessage(message, fromRefusedQuestion: fromRefusedQuestion)")), (
        "cleared after the field, the `.onChange` above drops the subject before it is used")
    for name in ("handleSuggestionTap", "handleNewChat"):
        assert "inputIsRefusedQuestion = false" in _fn_in(screen, name), name
    assert "fromRefusedQuestion" not in _fn_in(screen, "handleFollowUpTap"), (
        "a follow-up chip is about the conversation on screen")
    # Held for the AI permission, it must come back as the same question, allowed or declined.
    assert re.search(
        r"holdForConsent\(PendingChatSend\([^{]*fromRefusedQuestion: fromRefusedQuestion",
        _fn("sendMessage"))
    assert ("sendMessage(pending.message, fromRefusedQuestion: pending.fromRefusedQuestion)"
            in _fn("grantAIConsentAndResume"))


def test_the_refused_question_is_sent_about_the_screen_it_was_typed_on():
    body = _fn("sendMessage")
    # Only the draft itself: a follow-up chip with the same words is about the chat on screen. A
    # FAILED question typed again by hand is that question too (`isTypedAgain`, 2026-12-28).
    held = _block(body, "if let held = refusedSeed, fromRefusedQuestion || held.isTypedAgain(as: text) {")
    assert "held.contextType == currentContextType, held.referenceId == currentReferenceId" in held
    assert "currentContext = held.context" in held, "same book, but the core on screen moved on"
    other = held[held.index("startNewConversation("):]
    for field in ("stockId: held.stockId", "context: held.context",
                  "contextType: held.contextType", "referenceId: held.referenceId"):
        assert field in other
    assert "return" in other
    # After both guards: a send that is refused again must not consume the subject.
    assert (body.index("holdForConsent(") < body.index("!isLoadingSession else")
            < body.index("if let held = refusedSeed") < body.index("messages.append(userMessage)"))


@pytest.mark.parametrize("name", ["startNewConversation", "prepareGroundedConversation",
                                  "loadConversation", "resetConversation"])
def test_a_refused_question_never_follows_the_user_into_another_chat(name):
    assert "dropRefusedSeed()" in _fn(name)


def test_a_draft_leaves_the_input_with_its_subject():
    """Opening another chat drops the subject; the words left behind were answered, and charged,
    about whatever was on screen."""
    screen = _code(_SCREEN)
    hook = _block(screen, ".onChange(of: viewModel.refusedQuestion)")
    flat = " ".join(hook.split())
    assert "guard question == nil, inputIsRefusedQuestion else { return }" in flat
    assert "{ dropped, question in" in flat
    assert flat.index("inputIsRefusedQuestion = false") < flat.index(
        'if inputText == dropped { inputText = "" }'), "text typed over the draft is the user's own"
    assert flat.count('inputText = ""') == 1
    assert "@Published private var refusedSeed" in _code(_VM), "the hook needs a change it can see"


def test_no_second_send_path_bypasses_the_refusal_rule():
    vm = _code(_VM)
    assert vm.count("refusedSeed = seed") == 1
    assert vm.count("keepRefusedSeed(") == 2, "the declaration and the one refusal"


# ── 3. "Not now" on the permission sheet ─────────────────────────────────────


def test_declining_keeps_the_subject_and_returns_the_question():
    vm = _code(_VM)
    assert re.search(r"@discardableResult\s+func declineAIConsent\(\) -> String\? \{", vm)
    body = _fn("declineAIConsent")
    keep = _block(body, "if pending.startsNewConversation")
    assert "prepareGroundedConversation(" in keep
    for field in ("stockId: pending.stockId", "context: pending.context",
                  "contextType: pending.contextType", "referenceId: pending.referenceId"):
        assert field in keep
    assert body.index("pendingConsentSend = nil") < body.index("if pending.startsNewConversation")
    assert "return pending.message" in body
    for sends in ("startNewConversation(", "sendMessage(", "Task", "APIClient"):
        assert sends not in body, "nothing may be sent or created on a decline"


def test_the_screen_puts_the_declined_question_back():
    layer = _block(_code(_SCREEN), "if viewModel.needsAIConsent")
    assert re.search(r"let held: String\? = viewModel\.declineAIConsent\(\)", layer)
    back = _block(layer, "if let held, inputText.isEmpty")
    assert "inputText = held" in back
    assert "inputIsRefusedQuestion = viewModel.refusedQuestion != nil" in back


# ── 4. the account boundary ──────────────────────────────────────────────────


def test_an_ended_session_stops_its_history_walk():
    body = _fn("resetForIdentityChange")
    cancel = body.index("historyLoadTask?.cancel()")
    assert cancel < body.index("historySessions = []")
    assert "historyLoadTask = nil" in body
    assert "isLoadingHistory = false" in body, "a cancelled walk returns before clearing it"
    # The other half: the walk really does publish nothing once cancelled.
    walk = _fn("loadHistory")
    assert walk.count("if Task.isCancelled { return }") == 3


def test_an_ended_session_never_hands_text_to_the_next_account():
    body = _fn("resetForIdentityChange")
    assert "declineAIConsent" not in body, "that returns the held text and prepares its subject"
    assert "resetConversation()" in body and "pendingConsentSend = nil" in body


# ── 5. a conversation opens on its newest message ────────────────────────────


def test_a_conversation_that_arrives_whole_opens_at_the_bottom():
    body = _block(_code(_LIST), "struct ChatMessagesList: View")
    anchors = re.findall(r"\.defaultScrollAnchor\(([^)]*)\)", body)
    assert anchors == [".bottom, for: .initialOffset"], (
        "exactly one, and only the initial-offset role: the bare form also pins a short chat to "
        "the bottom and shifts the text when a card expands"
    )
    assert body.index(".defaultScrollAnchor(") < body.index(".onChange(of: scrollKey)")
    assert "proxy.scrollTo(lastMessage.id, anchor: .bottom)" in body, "streaming must still follow"
    assert ".scrollPosition(" not in body
