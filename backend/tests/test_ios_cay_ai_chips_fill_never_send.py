"""A Cay AI question chip FILLS the Ask bar; it never sends — pinned from the Swift source.

Owner, 2026-12-21: "the suggest question, sometime i have to touch twice to open. so, if users
hit on a question, it will fill out the Cay AI bar, then user can hit enter or send icon to ask."
"make sure to improve CAY AI on everywhere."

Every surface that shows question chips goes through ONE bar, `CaydexAIChatBar`: the five detail
screens (stock, ETF, crypto, index, commodity) through their `*DetailAIBar` wrappers, and the Cay
AI chat screen directly. So:

* the bar's chip tap is `fill(with:)` — the text goes into the field and the field takes focus
  (the keyboard opens with "send" one tap away); the hook it then calls is an after-fill hook;
* each detail ViewModel's `handleSuggestionTap` only copies the text into `aiInputText` (it used
  to call `handleAISend()` — the auto-send this decision removes);
* the chat screen's starter chips and its follow-up questions under an answer fill the same
  field; the follow-up path focuses it through `focusRequest`. The ONE chip that still sends at
  once is a cut answer's "Continue your answer" — it is the answer's repair action, not a
  question to edit (the server sends it as the only chip of a `truncated` answer);
* the user's question never goes to the console from these paths (`print` of the text was in
  three detail ViewModels, two detail screens and the chat ViewModel's send path).

testing.md §3: comments stripped string-aware (the shared stripper of
test_ios_chat_web_sources.py), every scan brace-bound to its declaration, each guard
mutation-tested once by hand (then restored).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from test_ios_chat_web_sources import _call_args, _decl_block, _matching, _norm, _strip_comments

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_BAR = _IOS / "Views/Molecules/CaydexAIChatBar.swift"
_CHAT_SCREEN = _IOS / "Views/Screens/AIChatScreen.swift"
_CHAT_VM = _IOS / "ViewModels/ChatViewModel.swift"

# (ViewModel, its suggestion type, the detail screen, the bar wrapper)
_DETAILS = [
    ("TickerDetailViewModel", "TickerAISuggestion", "TickerDetailView", "TickerDetailAIBar"),
    ("ETFDetailViewModel", "ETFAISuggestion", "ETFDetailView", "ETFDetailAIBar"),
    ("CryptoDetailViewModel", "CryptoAISuggestion", "CryptoDetailView", "CryptoDetailAIBar"),
    ("IndexDetailViewModel", "IndexAISuggestion", "IndexDetailView", "IndexDetailAIBar"),
    ("CommodityDetailViewModel", "CommodityAISuggestion", "CommodityDetailView", "CommodityDetailAIBar"),
]


def _code(path: Path) -> str:
    assert path.exists(), f"{path} moved — update this guard, do not delete it"
    return _strip_comments(path.read_text(encoding="utf-8"))


def _bar() -> str:
    return _decl_block(_code(_BAR), "struct CaydexAIChatBar")


# ── 1. the one bar ───────────────────────────────────────────────────────────

def test_a_chip_fills_and_focuses_the_bar_and_never_sends():
    bar = _bar()
    fill = _norm(_decl_block(bar, "private func fill(with question: String)"))
    assert fill == "{ inputText = question isInputFocused = true onSuggestionTap?(question) }", fill

    row = _call_args(bar, bar.index("MarqueeChipRow("), "MarqueeChipRow(")
    assert "onTap: { fill(with: $0) }" in _norm(row), "the chip row no longer goes through fill(with:)"
    assert "onSend" not in row, "a chip tap sends again"

    assert "@FocusState private var isInputFocused: Bool" in bar
    field = _norm(bar[bar.index("TextField(placeholder, text: $inputText)"):bar.index("Button(action:")])
    assert ".focused($isInputFocused)" in field, "the field no longer takes the chip's focus"
    assert ".onChange(of: focusRequest) { _, _ in isInputFocused = true }" in _norm(bar)

    # The only two sends: return in the field and the arrow button, both behind `canSend`.
    assert bar.count("onSend?()") == 2, "a new path calls onSend"
    assert _norm(bar).count("if canSend { onSend?() }") == 2


def test_the_new_bar_parameter_is_declared_last():
    """Swift's memberwise init is positional: `focusRequest` must stay the LAST stored
    property so every call site that omits it still compiles unchanged."""
    bar = _bar()
    # Stored properties only: a computed one (`var body: some View {`) opens a brace on its line.
    stored = re.findall(
        r"^    (?:@\w+(?:\([^)]*\))? )*(?:private )?(?:let|var) (\w+)[^{\n]*$", bar, re.M)
    public = [name for name in stored if name not in {"inputHeight", "isInputFocused"}]
    assert len(public) >= 8 and public[0] == "inputText", public
    assert public[-1] == "focusRequest", public


# ── 2. the five detail screens ───────────────────────────────────────────────

@pytest.mark.parametrize("vm,suggestion,screen,wrapper", _DETAILS)
def test_a_detail_screen_chip_only_fills_the_bar(vm, suggestion, screen, wrapper):
    code = _code(_IOS / "ViewModels" / f"{vm}.swift")
    tap = _norm(_decl_block(code, f"func handleSuggestionTap(_ suggestion: {suggestion})"))
    assert tap == "{ aiInputText = suggestion.text }", f"{vm}.handleSuggestionTap sends again: {tap}"

    bar = _decl_block(_code(_IOS / "Views/Molecules" / f"{wrapper}.swift"), f"struct {wrapper}")
    closure = _matching(bar, bar.index("{", bar.index("onSuggestionTap: { text in")), "{", "}", wrapper)
    assert "onSend" not in closure and "send" not in closure.lower(), f"{wrapper}'s chip closure sends"
    assert "onSend: onSend" in _norm(bar)

    view = _code(_IOS / "Views/Screens" / f"{screen}.swift")
    assert "onSuggestionTap: viewModel.handleSuggestionTap," in view, f"{screen} rewired its chips"


# ── 3. the chat screen ───────────────────────────────────────────────────────

def test_the_chat_screen_chips_fill_and_only_the_continue_chip_sends():
    screen = _code(_CHAT_SCREEN)
    starter = _norm(_decl_block(screen, "private func handleSuggestionTap(_ chip: SuggestionChip)"))
    assert starter == "{ inputIsRefusedQuestion = false inputText = chip.text }", starter

    follow = _norm(_decl_block(screen, "private func handleFollowUpTap(_ question: String)"))
    assert follow == (
        "{ if viewModel.messages.last?.truncated == true { viewModel.sendMessage(question) return } "
        "inputIsRefusedQuestion = false inputText = question inputFocusRequest &+= 1 }"
    ), follow

    call = _norm(_call_args(screen, screen.index("CaydexAIChatBar("), "CaydexAIChatBar("))
    assert call.endswith("focusRequest: inputFocusRequest )"), "the follow-up focus is not wired"
    assert "onSend: handleSend," in call
    assert "@State private var inputFocusRequest = 0" in screen


# ── 4. the question never reaches the console ────────────────────────────────

# An interpolation of the user's words: the question variables themselves, or any expression on
# them except their length.
_QUESTION_INTERP = re.compile(
    r"\\\(\s*(?:message|query|question|text|inputText|aiInputText|pendingAIQuery|suggestion|chip"
    r"|viewModel\.pendingAIQuery|viewModel\.aiInputText)\b(?!\.count\b)"
)


def _prints(code: str) -> list[str]:
    return [_call_args(code, m.start(), "print(") for m in re.finditer(r"\bprint\(", code)]


def _console_paths() -> list[Path]:
    paths = [_BAR, _CHAT_SCREEN, _CHAT_VM]
    for vm, _s, screen, wrapper in _DETAILS:
        paths += [_IOS / "ViewModels" / f"{vm}.swift", _IOS / "Views/Screens" / f"{screen}.swift",
                  _IOS / "Views/Molecules" / f"{wrapper}.swift"]
    return paths


@pytest.mark.parametrize("path", _console_paths(), ids=lambda p: p.name)
def test_no_question_is_printed(path):
    offenders = [p for p in _prints(_code(path)) if _QUESTION_INTERP.search(p)]
    assert not offenders, f"{path.name} prints the user's question: {offenders}"


def test_the_print_scan_is_not_vacuous():
    found = _prints(_code(_CHAT_VM))
    assert len(found) >= 10, f"the print scan found only {len(found)} calls in ChatViewModel"
    assert any("Sending message to session" in p for p in found), "the send-path print moved"
    assert _QUESTION_INTERP.search(r'print("x \(message.prefix(50))")')
    assert _QUESTION_INTERP.search(r'print("x \(query)")')
    assert not _QUESTION_INTERP.search(r'print("x \(message.count) chars")')
    assert not _QUESTION_INTERP.search(r'print("x \(appError.message)")')
