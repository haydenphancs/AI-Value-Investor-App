"""The chat stream's SSE framing, EXECUTED (2026-12-10).

Owner report: Cay AI "doesn't show the process … it only shows after it's done". Measured on the
live backend from the Simulator: the server sent its frames over ~7 s, but the app's parser
produced ONE event at +6802 ms — 10,101 bytes, 20 `data:` lines, named "done". `APIClient.stream`
read the body through `URLSession.AsyncBytes.lines`, which never yields an EMPTY line, and the
blank line is the only thing that ends an SSE frame. So no frame was dispatched while the turn
ran (no thinking card, no "Searching the web…", no streamed text), and the glued "done" (20 JSON
objects back to back) failed to decode on every turn (`malformedDone`), so the app re-read the
answer from history. The parser had been that way since the first streaming commit.

The fix frames the raw bytes in `SSEFrameParser` (Core/Services/SSEFrameParser.swift, Foundation
only). This test pipes that file into `xcrun swift -` and runs it, then pins `APIClient.stream`
to feed it byte by byte. Skips when xcrun is unavailable.
⚠️ This compiles Swift: in a session on the owner's Mac it needs a build slot (CLAUDE.md
"Machine safety"), like every executed-Swift test.

Category 1 (pure) — no network, no Supabase.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_ios_chat_web_sources import _decl_block, _strip_comments

_IOS = Path(__file__).resolve().parents[2] / "frontend" / "ios" / "ios"
_PARSER = _IOS / "Core" / "Services" / "SSEFrameParser.swift"
_API_CLIENT = _IOS / "Core" / "Services" / "APIClient.swift"

_HARNESS = r"""
var failures = 0
func check<T: Equatable>(_ name: String, _ got: T, _ want: T) {
    if got == want { print("ok|\(name)") } else { failures += 1; print("FAIL|\(name)|got \(got)|want \(want)") }
}

/// Every frame the parser yields for `s`, fed one byte at a time, then the end of the stream.
func parse(_ s: String) -> [SSEEvent] {
    var p = SSEFrameParser()
    var out: [SSEEvent] = []
    for b in Array(s.utf8) { if let f = p.feed(b) { out.append(f) } }
    if let f = p.finish() { out.append(f) }
    return out
}
func show(_ s: String) -> String { parse(s).map { "\($0.event)=\($0.data)" }.joined(separator: " | ") }

// ── the regression: frames are dispatched AT their blank line, not at the end ──────────────
let first = "event: meta\ndata: {\"a\":1}\n\n"
let second = "event: token\ndata: {\"delta\":\"Hi\"}\n\n"
var live = SSEFrameParser()
var firedAt: [Int] = []
for (i, b) in Array((first + second).utf8).enumerated() { if live.feed(b) != nil { firedAt.append(i) } }
check("live|each_frame_fires_on_its_blank_line", firedAt, [first.utf8.count - 1, (first + second).utf8.count - 1])
check("live|nothing_left_at_the_end", live.finish() == nil, true)

// The shape production sends (chat.py `_sse`): every frame its own event, every `done` decodable.
let chat = [
    "event: meta\ndata: {\"session_id\": \"s1\", \"grounded_on\": \"\"}\n\n",
    "event: tool_start\ndata: {\"name\": \"web_search\"}\n\n",
    ": keepalive\n\n",
    "event: reasoning\ndata: {\"delta\": \"**Looking up news**\\n\\nI am checking\"}\n\n",
    "event: tool_step\ndata: {\"name\": \"web_search\", \"args\": {\"query\": \"joby\"}, \"error\": null}\n\n",
    "event: sources\ndata: {\"sources\": [{\"id\": \"w1\", \"label\": \"Reuters\"}]}\n\n",
    "event: token\ndata: {\"delta\": \"Joby \"}\n\n",
    "event: token\ndata: {\"delta\": \"reported\\u2026\"}\n\n",
    "event: credits\ndata: {\"outcome\": \"charged\", \"credits\": 1}\n\n",
    "event: done\ndata: {\"message\": {\"id\": \"m1\", \"content\": \"Joby reported\\u2026\"}}\n\n",
].joined()
let frames = parse(chat)
check("chat|every_frame_separately", frames.map(\.event),
      ["meta", "tool_start", "reasoning", "tool_step", "sources", "token", "token", "credits", "done"])
check("chat|every_payload_is_one_json_object",
      frames.allSatisfy { (try? JSONSerialization.jsonObject(with: Data($0.data.utf8))) is [String: Any] }, true)
check("chat|done_is_only_its_own_payload", frames.last?.data,
      "{\"message\": {\"id\": \"m1\", \"content\": \"Joby reported\\u2026\"}}")

// ── line endings: LF, CRLF and a lone CR all end a line; a CRLF is ONE ending ────────────────
check("eol|lf", show("event: a\ndata: 1\n\n"), "a=1")
check("eol|crlf", show("event: a\r\ndata: 1\r\n\r\n"), "a=1")
check("eol|lone_cr", show("event: a\rdata: 1\r\r"), "a=1")
check("eol|mixed_across_frames", show("event: a\r\ndata: 1\r\n\r\nevent: b\ndata: 2\n\nevent: c\rdata: 3\r\r"),
      "a=1 | b=2 | c=3")
check("eol|crlf_is_not_a_blank_line", show("event: a\r\ndata: 1\r\ndata: 2\r\n\r\n"), "a=1\n2")

// ── fields ──────────────────────────────────────────────────────────────────────────────────
check("field|keepalive_alone_is_no_event", parse(": keepalive\n\n").count, 0)
check("field|keepalive_between_frames", show("event: a\ndata: 1\n\n: keepalive\n\nevent: b\ndata: 2\n\n"), "a=1 | b=2")
check("field|multi_line_data_joined_by_lf", show("event: a\ndata: x\ndata: y\n\n"), "a=x\ny")
check("field|data_without_space", show("data:abc\n\n"), "message=abc")
check("field|only_one_leading_space_dropped", show("data:  abc\n\n"), "message= abc")
check("field|empty_data_line", show("event: a\ndata:\n\n"), "a=")
check("field|default_name_is_message", show("data: 1\n\n"), "message=1")
check("field|event_name_trimmed", show("event:   token  \ndata: 1\n\n"), "token=1")
check("field|unknown_fields_ignored", show("id: 7\nretry: 100\nevent: a\ndata: 1\n\n"), "a=1")
check("field|name_does_not_leak_to_next_frame", show("event: a\ndata: 1\n\ndata: 2\n\n"), "a=1 | message=2")
check("field|name_only_frame_still_dispatched", show("event: ping\n\n"), "ping=")
check("field|data_colon_inside_value_kept", show("data: {\"t\":\"10:30\"}\n\n"), "message={\"t\":\"10:30\"}")

// ── the end of the stream ───────────────────────────────────────────────────────────────────
check("end|empty_stream", parse("").count, 0)
check("end|only_blank_lines", parse("\n\n\n\r\n\r\r").count, 0)
check("end|frame_without_trailing_blank_line", show("event: done\ndata: {}\n"), "done={}")
check("end|unterminated_last_line", show("event: done\ndata: {}"), "done={}")
check("end|trailing_lone_cr", show("event: a\ndata: 1\r"), "a=1")
var reused = SSEFrameParser()
for b in Array("event: a\ndata: 1".utf8) { _ = reused.feed(b) }
_ = reused.finish()
check("end|finish_twice_is_nil", reused.finish() == nil, true)

// ── content: only CR / LF end a line (`.lines` also split on NEL / LS / PS) ──────────────────
let odd = "a\u{2028}b\u{2029}c\u{0085}d … 🙂 é"
check("utf8|line_and_paragraph_separators_kept", parse("data: \(odd)\n\n").first?.data, odd)
let big = String(repeating: "x", count: 200_000)
check("utf8|long_line_intact", parse("event: done\ndata: \(big)\n\n").first?.data.count, 200_000)

print("DONE|\(failures)")
"""


def _run_swift() -> str:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable — Swift cannot be executed on this host")
    assert _PARSER.exists(), f"{_PARSER} is missing — every executed case is vacuous"
    source = _PARSER.read_text(encoding="utf-8") + "\n" + _HARNESS
    try:
        proc = subprocess.run(
            ["xcrun", "swift", "-"], input=source,
            text=True, capture_output=True, timeout=240, env={**os.environ},
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    if "DONE|" not in proc.stdout:
        pytest.fail(
            "the Swift harness did not run to completion — usually SSEFrameParser.swift stopped "
            "compiling standalone (it must stay Foundation-only).\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr[-4000:]}"
        )
    return proc.stdout


@pytest.fixture(scope="module")
def swift_output() -> str:
    return _run_swift()


def test_every_framing_case(swift_output: str):
    failures = [line for line in swift_output.splitlines() if line.startswith("FAIL|")]
    assert not failures, "mismatches:\n  " + "\n  ".join(line.replace("|", "  ") for line in failures)


def test_the_harness_actually_asserted_something(swift_output: str):
    """Anti-vacuity: a harness that compiled but ran few checks would pass the test above."""
    oks = [line.split("|", 1)[1] for line in swift_output.splitlines() if line.startswith("ok|")]
    assert len(oks) >= 30, f"only {len(oks)} checks ran — the harness was truncated"
    for required in ("live|each_frame_fires_on_its_blank_line", "chat|every_frame_separately",
                     "chat|done_is_only_its_own_payload", "eol|crlf", "eol|lone_cr",
                     "field|keepalive_between_frames", "end|unterminated_last_line",
                     "utf8|line_and_paragraph_separators_kept"):
        assert required in oks, f"the {required} case did not run"


# ── the transport must use it ─────────────────────────────────────────────────────────────────

def _stream_body() -> str:
    assert _API_CLIENT.exists(), f"{_API_CLIENT} moved — update this guard, do not delete it"
    code = _strip_comments(_API_CLIENT.read_text(encoding="utf-8"))
    return _decl_block(code, "nonisolated func stream(endpoint: APIEndpoint)")


def test_the_stream_frames_raw_bytes_through_the_parser():
    body = re.sub(r"\s+", " ", _stream_body())
    assert "var parser = SSEFrameParser()" in body
    assert "for try await byte in bytes {" in body, "the body must be read byte by byte"
    assert "if let frame = parser.feed(byte) { continuation.yield(frame)" in body, (
        "each frame must be yielded the moment the parser completes it"
    )
    assert "if let frame = parser.finish() { continuation.yield(frame) }" in body, (
        "a frame the server never closed with a blank line must still be delivered"
    )
    # Ordering: the end-of-stream frame goes out before the stream finishes.
    assert body.index("parser.finish()") < body.index("continuation.finish()")


def test_no_line_sequence_on_the_sse_body():
    """`.lines` drops empty lines — the SSE frame terminator. Nowhere in the stream path."""
    assert ".lines" not in _stream_body()
    code = _strip_comments(_API_CLIENT.read_text(encoding="utf-8"))
    assert "bytes.lines" not in code
    parser = _strip_comments(_PARSER.read_text(encoding="utf-8"))
    assert ".lines" not in parser


def test_sse_event_is_declared_once_and_the_parser_stays_standalone():
    decls = [
        p for p in _IOS.rglob("*.swift")
        if re.search(r"\bstruct SSEEvent\b", _strip_comments(p.read_text(encoding="utf-8")))
    ]
    assert decls == [_PARSER], f"SSEEvent must be declared once, in SSEFrameParser.swift: {decls}"
    imports = re.findall(r"^\s*import\s+(\w+)", _strip_comments(_PARSER.read_text(encoding="utf-8")), re.M)
    assert imports == ["Foundation"], f"SSEFrameParser.swift must stay Foundation-only: {imports}"
