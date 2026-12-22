"""Live steps in Cay AI's thinking card — the iOS half, pinned from the Swift source.

Owner decision (2026-12-10, "Live steps in thinking card"): while an answer is produced the card's
header names what runs now — "Checking company financials…" → "Searching the web…" → "Reading 3
sources…" → "Writing the answer…" — so the user knows to wait, and the finished card is today's
"Done in Ns · [Web search] · N sources", unchanged.

Wire contract (the server side is `endpoints/chat.py`, `_STATUS_PHASES`), additive — a shipped
build ignores the frame through the SSE switch's `default: continue`:

* SSE `status {"phase":"caydex_data","tool":<registered chat tool>}` when a Caydex data tool starts;
* SSE `status {"phase":"web_reading","count":1...20}` after web results reached the answer;
* SSE `status {"phase":"none"}` clears the line (the stream fell back to the non-stream path);
* any other phase or malformed data is ignored. `tool_start {"name":"web_search"}` stays THE
  "Searching the web…" signal (pinned by test_ios_chat_web_sources.py).

What regresses silently on iOS, and what each block pins:

* `liveStatus` is LIVE ONLY — no wire key, never encoded, every decoded row nil — so a stored row
  can never reopen on a spinner line, and decoding history stays exactly as it was;
* the decode of the frame is TOTAL and CLOSED (an unknown phase is ignored, never guessed at);
* every `ChatThinking` rebuild carries the live step (one frame must not clobber another's field);
* the step is cleared where it stops being true (a web search starting, the matching Caydex step
  landing, `reset`, `error`, and `done`, whose decoded thinking carries none);
* the header ranks "Searching the web…" first, then the live step, and only then the reasoning /
  stage fallback — streaming reasoning must not hide the step;
* VoiceOver hears the web search start and finish only, and the crossfade is an instant swap
  under Reduce Motion.

testing.md §3: comments stripped string-aware (the shared stripper of
test_ios_chat_web_sources.py), every scan brace-bound to its declaration, and each guard
mutation-tested once by hand on the real tree (then restored).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from test_ios_chat_web_sources import _call_args, _decl_block, _matching, _norm, _strip_comments

_REPO = Path(__file__).resolve().parents[2]
_IOS = _REPO / "frontend/ios/ios"
_MODELS = _IOS / "Models/ChatConversationModels.swift"
_VM = _IOS / "ViewModels/ChatViewModel.swift"
_CARD = _IOS / "Views/Molecules/ThinkingProcessCard.swift"

_PHASES = {"caydex_data", "web_reading", "none"}
_SWIFT_LITERAL = re.compile(r'"((?:[^"\\\n]|\\.)*)"')


def _code(path: Path) -> str:
    assert path.exists(), f"{path} moved — update this guard, do not delete it"
    return _strip_comments(path.read_text(encoding="utf-8"))


def _thinking() -> str:
    return _decl_block(_code(_MODELS), "struct ChatThinking")


def _vm() -> str:
    return _code(_VM)


def _arm(vm: str, case: str, end: str) -> str:
    """One arm of the SSE switch: from `case "<case>":` up to `end` (the next arm's label)."""
    start = vm.index(f'case "{case}":')
    return vm[start:vm.index(end, start)]


def _card() -> str:
    return _decl_block(_code(_CARD), "struct ThinkingProcessCard")


# ── 1. the model: live only, never on the wire ───────────────────────────────

def test_live_status_is_a_closed_enum_with_the_owner_words():
    src = _thinking()
    assert re.search(r"\blet liveStatus: LiveStatus\?", src), "an optional, immutable field"
    enum = _decl_block(src, "enum LiveStatus")
    head = _norm(src[src.index("enum LiveStatus"):src.index("{", src.index("enum LiveStatus"))])
    assert head == "enum LiveStatus: Sendable, Equatable", head
    cases = re.findall(r"^\s*case (\w+(?:\([^)]*\))?)\s*$", enum, re.M)
    assert cases == ["caydexData(label: String)", "readingSources(count: Int)", "writing"], cases

    words = _norm(_decl_block(enum, "var headerText: String"))
    assert 'case .caydexData(let label): return "\\(label)…"' in words
    assert 'case .readingSources(let count): return "Reading \\(count) source\\(count == 1 ? "" : "s")…"' in words
    assert 'case .writing: return "Writing the answer…"' in words


def test_live_status_never_reaches_the_wire_or_a_stored_row():
    src = _thinking()
    keys = _decl_block(src, "enum CodingKeys")
    assert "live" not in keys.lower(), "liveStatus must have no wire key"

    encode = _decl_block(src, "func encode(to encoder: Encoder) throws")
    assert "liveStatus" not in encode, "the live step must never be encoded (stored, sent)"

    init = _decl_block(src, "init(from decoder: Decoder) throws")
    assigns = re.findall(r"self\.liveStatus\s*=\s*([^\n;]+)", init)
    assert assigns and all(a.strip() == "nil" for a in assigns), (
        f"every decoded row carries NO live step, on every path: {assigns}"
    )
    # Set before the non-object branch returns, so that path assigns it too.
    assert init.index("self.liveStatus = nil") < init.index("return")
    assert "try c." not in init, "the decode stays total"

    memberwise = _norm(_decl_block(src, "init(stages: [String] = []"))
    assert "self.liveStatus = liveStatus" in memberwise
    sig = _norm(src[src.index("init(stages: [String] = []"):src.index("{", src.index("init(stages: [String] = []"))])
    assert sig.endswith("webSearchState: WebSearchState? = nil, liveStatus: LiveStatus? = nil)"), (
        "defaulted, so every existing call site is unchanged"
    )


# ── 2. the ViewModel: the frame, the decoder, every rebuild ──────────────────

def test_every_thinking_rebuild_carries_the_live_step():
    """Each frame patches ONE field by rebuilding `ChatThinking`; a rebuild that forgets
    `liveStatus:` silently drops the step (the reasoning paragraph was lost this way once)."""
    vm = _vm()
    calls = [_call_args(vm, m.start(), "ChatThinking(") for m in re.finditer(r"\bChatThinking\(", vm)]
    rebuilds = [c for c in calls if "reasoning:" in c]
    assert len(rebuilds) >= 5, f"expected ≥5 rebuilds (4 + setLiveStatus), found {len(rebuilds)}"
    missing = [_norm(c) for c in rebuilds if "liveStatus:" not in c]
    assert not missing, f"these rebuilds drop the live step: {missing}"
    setters = [c for c in rebuilds if "liveStatus: status" in c]
    assert len(setters) == 1, "exactly one rebuild (setLiveStatus) may change the step"
    carried = [c for c in rebuilds if "liveStatus: t?.liveStatus" in c]
    assert len(carried) == len(rebuilds) - 1, "every other rebuild carries the current step"


def test_set_live_status_patches_only_the_step():
    vm = _vm()
    body = _norm(_decl_block(vm, "private func setLiveStatus(id: UUID, status: ChatThinking.LiveStatus?)"))
    assert "guard t?.liveStatus != status else { return }" in body, "the per-token .writing is a no-op"
    assert "webSearchState: t?.webSearchState, liveStatus: status" in body
    assert "reasoning: t?.reasoning" in body and "stages: t?.stages ?? []" in body


def test_the_status_arm_sits_before_default_and_is_total():
    vm = _vm()
    credits = vm.index('case "credits":')
    status = vm.index('case "status":')
    default = vm.index("default:", status)
    assert credits < status < default, "the arm goes after `credits`, before `default:`"
    assert vm.count('case "status":') == 1
    arm = _norm(vm[status:default])
    assert "guard let frame = Self.decodeLiveStatus(event.data) else { continue }" in arm
    assert "case .show(let status): setLiveStatus(id: ensureBubble(), status: status)" in arm
    clear = arm[arm.index("case .clear:"):]
    assert clear.startswith("case .clear: if let id = liveId { setLiveStatus(id: id, status: nil) }")
    assert "ensureBubble" not in clear, "`none` clears a line — it never creates a bubble"


def test_the_decoder_is_closed_and_total():
    vm = _vm()
    body = _decl_block(vm, "private static func decodeLiveStatus(_ json: String) -> LiveStatusFrame?")
    flat = _norm(body)
    payload = _norm(_decl_block(body, "init(from decoder: Decoder) throws"))
    for field, typ in (("phase", "String"), ("tool", "String"), ("count", "Int")):
        assert f"{field} = try? c.decode({typ}.self, forKey: .{field})" in payload, (
            f"a wrong-typed {field} degrades to nil — never a throw that aborts the stream"
        )
    assert "try c." not in payload

    switch = _decl_block(body, "switch frame.phase")
    phases = set(re.findall(r'case "([^"]+)":', switch))
    assert phases == _PHASES, f"the iOS vocabulary drifted: {phases}"
    assert "default: return nil" in _norm(switch), "an unknown phase is ignored, never guessed at"
    assert ('guard let tool = frame.tool, let label = liveDataLabel(forTool: tool) else { return nil } '
            "return .show(.caydexData(label: label))") in flat
    assert ("guard let count = frame.count, (1...20).contains(count) else { return nil } "
            "return .show(.readingSources(count: count))") in flat
    assert 'case "none": return .clear' in flat

    frames = _norm(_decl_block(vm, "private enum LiveStatusFrame"))
    assert frames == "{ case show(ChatThinking.LiveStatus) case clear }"


def test_the_caydex_label_reuses_thinking_label_and_never_claims_the_web():
    vm = _vm()
    body = _norm(_decl_block(vm, "static func liveDataLabel(forTool name: String) -> String?"))
    assert 'guard !name.isEmpty, name != "web_search" else { return nil }' in body
    assert "let label = thinkingLabel(forTool: name)" in body
    assert 'return label == unlabelled ? "Reading Caydex data" : label' in body
    # The replayed fallback must be thinkingLabel's `default:` arm, byte for byte.
    thinking_label = _decl_block(vm, "static func thinkingLabel(forTool name: String)")
    default = _norm(thinking_label[thinking_label.index("default:"):])
    assert 'let words = name.replacingOccurrences(of: "_", with: " ")' in default
    assert "return words.prefix(1).uppercased() + words.dropFirst()" in default
    assert 'let words = name.replacingOccurrences(of: "_", with: " ")' in body
    assert "let unlabelled = words.prefix(1).uppercased() + words.dropFirst()" in body


def test_every_tool_the_server_announces_has_a_written_caydex_label():
    """DERIVED from the backend: every tool `_status_tool_name` lets through renders a written
    label (never the de-snake fallback) that does not claim the web, and the phase vocabulary
    and the count cap agree with the server's."""
    from app.api.v1.endpoints.chat import _STATUS_PHASES, _status_tool_name
    from app.services.agents.chat_tools import TOOL_DESCRIPTIONS, WEB_SEARCH_TOOL
    from app.services.chat_web_search_service import MAX_WEB_PILLS

    assert set(_STATUS_PHASES) == _PHASES, f"server vocabulary {_STATUS_PHASES} ≠ iOS {_PHASES}"
    assert 1 <= MAX_WEB_PILLS <= 20, "the server's count must fit iOS's 1...20 or every frame is dropped"
    assert _status_tool_name(WEB_SEARCH_TOOL) is None

    body = _decl_block(_vm(), "static func thinkingLabel(forTool name: String)")
    announced = sorted(t for t in TOOL_DESCRIPTIONS if _status_tool_name(t) is not None)
    assert announced, "no Caydex tool is announced — this check went vacuous"
    for tool in announced:
        lines = [l for l in body.splitlines() if f'case "{tool}":' in l]
        assert len(lines) == 1, f"{tool} has no written label — it would read 'Reading Caydex data…'"
        label = re.search(r'return "([^"]+)"', lines[0]).group(1)
        assert "web" not in label.lower() and "search" not in label.lower(), (
            f"{tool}'s live line {label!r} claims the web"
        )


def test_the_frames_set_and_clear_the_step_where_it_stops_being_true():
    vm = _vm()
    start = _norm(_arm(vm, "tool_start", 'case "tool_step":'))
    searching = start.index("setWebSearchState(id: ensureBubble(), state: .searching)")
    assert start.index("setLiveStatus(id: ensureBubble(), status: nil)") > searching, (
        "a web search starting clears the step, so a stale 'Checking …' never returns after it"
    )

    step = _norm(_arm(vm, "tool_step", 'case "grounding":'))
    web = step.index('if step.name == "web_search" {')
    other = step.index("} else { clearLiveDataStatus(id: ensureBubble(), tool: step.name) }")
    assert web < other < step.index("if step.skipped { continue }"), (
        "a Caydex step clears its line, skipped or not, and the web step never does"
    )
    clear = _norm(_decl_block(vm, "private func clearLiveDataStatus(id: UUID, tool: String)"))
    assert "current == .caydexData(label: label)" in clear, "only THAT tool's line is cleared"
    assert clear.index("current == .caydexData") < clear.index("setLiveStatus(id: id, status: nil)")

    token = _norm(_arm(vm, "token", 'case "reset":'))
    assert token.index("if webSearchState(id: id) == .searching") < token.index(
        "setLiveStatus(id: id, status: .writing)"
    ) < token.index("if streamingMessageId == nil"), "text on screen → 'Writing the answer…'"

    reset = _norm(_arm(vm, "reset", 'case "done":'))
    assert "if let id = liveId {" in reset and "setLiveStatus(id: id, status: nil)" in reset

    error = _norm(_arm(vm, "error", 'case "meta":'))
    assert error.index("if let id = liveId { setLiveStatus(id: id, status: nil) }") < error.index("throw")

    done = _arm(vm, "done", 'case "error":')
    assert "let base = dto.toRichChatMessage()" in done
    at = re.search(r"\bRichChatMessage\(", done).start()   # not `toRichChatMessage(`
    assert "thinking: base.thinking" in _norm(_call_args(done, at, "RichChatMessage(")), (
        "done replaces thinking with the DECODED one, whose liveStatus is nil"
    )


def test_only_the_status_arm_and_the_token_arm_name_a_step():
    vm = _vm()
    args = [_norm(_call_args(vm, m.start(), "setLiveStatus(")) for m in re.finditer(r"\bsetLiveStatus\(", vm)]
    values = {re.search(r"status: (.+)\)$", a).group(1) for a in args if "status:" in a}
    assert values == {"nil", "status", ".writing", "ChatThinking.LiveStatus?"}, values
    assert vm.count("status: .writing") == 1
    assert "status: .writing" in _arm(vm, "token", 'case "reset":')
    assert ".caydexData(" not in vm.replace(".caydexData(label: label)", ""), (
        "a Caydex step is named only from the decoded frame"
    )


# ── 3. the card ──────────────────────────────────────────────────────────────

def test_the_header_ranks_search_then_step_then_reasoning():
    """Owner 2026-12-21 ("just change the title only, so, title 1 to title 2 to title n"): after
    the search and the live step, the header names the model's LATEST reasoning title — never
    the reasoning itself — and only then the last stage / "Thinking…"."""
    header = _decl_block(_card(), "private var headerText: String")
    active = _norm(_decl_block(header, "if thinking.isActive"))
    search = active.index('if isSearchingWeb { return "Searching the web…" }')
    step = active.index("if let step = thinking.liveStatus { return step.headerText }")
    title = active.index('if let title = currentTitle { return title.hasSuffix("…") ? title : "\\(title)…" }')
    fallback = active.index('return thinking.stages.last ?? "Thinking…"')
    assert search < step < title < fallback, "search, then the live step, then the title, then stages"
    assert "reasoningText" not in active, "the header reads the reasoning body again"

    active_block = _decl_block(header, "if thinking.isActive")
    finished = _norm(header[header.index(active_block) + len(active_block):])
    assert "liveStatus" not in finished, "the finished card names no live step"
    assert 'let done = "Done in \\(thinking.elapsedSeconds)s"' in finished
    assert "if showsWebSearchBadge { return done }" in finished
    assert 'return sourcesText.map { "\\(done) · \\($0)" } ?? done' in finished


def test_voiceover_hears_the_web_search_start_and_finish_only():
    card = _card()
    assert card.count("AccessibilityNotification.Announcement(") == 2
    assert ".onChange(of: thinking.webSearchState) { old, new in" in _norm(card)
    assert ".onChange(of: thinking.liveStatus" not in card, "a spoken line per step talks over the answer"

    announce = _decl_block(card, "private static func webSearchAnnouncement(")
    assert set(_SWIFT_LITERAL.findall(announce)) == {
        "Searching the web", "Web search finished", "Web search didn't run",
    }
    flat = _norm(announce)
    assert 'case (let before, .searching?) where before != .searching: return "Searching the web"' in flat
    assert 'case (.searching?, .done?): return "Web search finished"' in flat
    assert 'case (.searching?, .skipped?): return "Web search didn\'t run"' in flat
    assert "default: return nil" in flat

    on_change = _norm(card[card.index(".onChange(of: thinking.webSearchState)"):])
    assert on_change.startswith(
        ".onChange(of: thinking.webSearchState) { old, new in if let line = "
        "Self.webSearchAnnouncement(from: old, to: new) { AccessibilityNotification.Announcement(line).post() } }"
    )
    appear = _norm(card[card.index(".onAppear {"):card.index(".onChange(of: thinking.webSearchState)")])
    assert ".onChange(of: thinking.elapsedMs)" not in card, "the card re-opens / re-closes on finish again"
    assert 'if isSearchingWeb { AccessibilityNotification.Announcement("Searching the web").post() }' in appear


def test_the_header_crossfades_and_swaps_instantly_under_reduce_motion():
    card = _card()
    assert "@Environment(\\.accessibilityReduceMotion) private var reduceMotion" in card
    assert _norm(_decl_block(card, "private var headerTransition: ContentTransition")) == (
        "{ reduceMotion ? .identity : .opacity }"
    )
    assert _norm(_decl_block(card, "private var headerAnimation: Animation?")) == (
        "{ reduceMotion ? nil : .easeInOut(duration: 0.2) }"
    )
    header = _decl_block(card, "private var header: some View")
    text = _norm(header[header.index("Text(headerText)"):header.index("if showsWebSearchBadge")])
    assert ".contentTransition(headerTransition)" in text
    assert ".animation(headerAnimation, value: headerText)" in text


def test_the_preview_shows_every_live_step():
    raw = _code(_CARD)
    preview = _matching(raw, raw.index("{", raw.index("#Preview")), "{", "}", "#Preview")
    for state in (".caydexData(label:", ".readingSources(count:", "liveStatus: .writing"):
        assert state in preview, f"#Preview lost the {state} state"


# ── 4. anti-vacuity ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("path,prefix,minimum", [
    (_MODELS, "enum LiveStatus", 300),
    (_VM, "private static func decodeLiveStatus(_ json: String) -> LiveStatusFrame?", 700),
    (_VM, "static func liveDataLabel(forTool name: String) -> String?", 200),
    (_VM, "private func setLiveStatus(id: UUID, status: ChatThinking.LiveStatus?)", 250),
    (_CARD, "private var headerText: String", 300),
    (_CARD, "private static func webSearchAnnouncement(", 250),
])
def test_the_scanned_blocks_are_real_code(path, prefix, minimum):
    block = _decl_block(_code(path), prefix)
    assert len(block) > minimum, f"{prefix!r} is only {len(block)} chars — the scan found a stub"
    assert "//" not in block.replace("://", ""), "comments must be stripped before asserting"
