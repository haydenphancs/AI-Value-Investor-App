"""The thinking card's step title, EXECUTED (2026-12-10; titles only since 2026-12-21).

The model titles each reasoning step "**Investigating search execution requirements**". On
2026-12-21 the owner asked for titles only — "only show out the title is good", "keep the height
of the card, just change the title only, so, title 1 to title 2 to title n" — so the card now
draws ONE line: the latest COMPLETE whole-line `**…**` title, from
`ReasoningMarkup.latestTitle` (Core/Utilities/ReasoningMarkup.swift, Foundation only). The
reasoning under a title is never drawn, and nothing is parsed as Markdown (a model-written
`[label](url)` must never become a link).

This test pipes that file into `xcrun swift -` and runs it, then pins the card to use it.
Skips when xcrun is unavailable.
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
_MARKUP = _IOS / "Core" / "Utilities" / "ReasoningMarkup.swift"
_CARD = _IOS / "Views" / "Molecules" / "ThinkingProcessCard.swift"

_HARNESS = r"""
var failures = 0
func check<T: Equatable>(_ name: String, _ got: T, _ want: T) {
    if got == want { print("ok|\(name)") } else { failures += 1; print("FAIL|\(name)|got \(got)|want \(want)") }
}
func title(_ s: String?) -> String { ReasoningMarkup.latestTitle(s) ?? "<nil>" }

// ── the shapes the server streams ───────────────────────────────────────────────────────────
// An old server (or a stored row): titles AND the reasoning under them — the latest title only.
let live = "**Investigating search execution requirements**\n\nI am currently evaluating the search.\n\n**Reviewing recent disclosures**\n\nI am analyzing the 10-Q."
check("model|latest_title_of_full_reasoning", title(live), "Reviewing recent disclosures")
// Today's server: titles only.
check("model|titles_only", title("**Reviewing revenue**\n\n**Weighing the balance sheet**\n\n"), "Weighing the balance sheet")
check("model|one_title", title("**Analyzing margins**\n\n"), "Analyzing margins")
check("model|body_never_returned", title("**T**\n\nI am bypassing all conversational pre-ambles."), "T")

// ── a title still arriving never flashes ────────────────────────────────────────────────────
check("stream|second_title_half_arrived", title("**One**\n\n**Two"), "One")
check("stream|first_title_half_arrived", title("**Reviewing rec"), "<nil>")
check("stream|closing_marker_half_arrived", title("**Reviewing recent*"), "<nil>")

// ── what is not a title ─────────────────────────────────────────────────────────────────────
check("none|nil", title(nil), "<nil>")
check("none|empty", title(""), "<nil>")
check("none|plain_text", title("Looking at the balance sheet."), "<nil>")
check("none|inline_bold_in_a_sentence", title("Then **this** and **that**."), "<nil>")
check("none|bold_word_then_text", title("**P/E** is 30 here"), "<nil>")
check("none|pair_across_a_line_break", title("**a\nb**"), "<nil>")
check("none|empty_pair", title("****"), "<nil>")
check("none|blank_pair", title("**   **"), "<nil>")
check("none|second_marker_inside", title("**a**b**"), "<nil>")
check("none|lone_markers", title("2 ** 3"), "<nil>")
check("none|single_asterisks", title("*not a title*"), "<nil>")

// ── tolerated spacing, line ends, text ──────────────────────────────────────────────────────
check("space|around_the_line", title("   **Title**   "), "Title")
check("space|inside_the_markers", title("** Title **"), "Title")
check("space|crlf", title("**One**\r\n\r\n**Two**\r\n"), "Two")
check("text|unicode", title("**Đánh giá — 🙂**"), "Đánh giá — 🙂")
check("text|link_stays_plain_text", title("**[label](https://example.com)**"), "[label](https://example.com)")
let long = String(repeating: "word ", count: 20_000)
check("text|long_body_after_title", title("**T**\n" + long), "T")
check("text|title_after_long_body", title(long + "\n**Last**"), "Last")

print("DONE|\(failures)")
"""


def _run_swift() -> str:
    if not shutil.which("xcrun"):
        pytest.skip("xcrun unavailable — Swift cannot be executed on this host")
    assert _MARKUP.exists(), f"{_MARKUP} is missing — every executed case is vacuous"
    source = _MARKUP.read_text(encoding="utf-8") + "\n" + _HARNESS
    try:
        proc = subprocess.run(
            ["xcrun", "swift", "-"], input=source,
            text=True, capture_output=True, timeout=240, env={**os.environ},
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not run swift: {type(exc).__name__}: {exc}")
    if "DONE|" not in proc.stdout:
        pytest.fail(
            "the Swift harness did not run to completion — usually ReasoningMarkup.swift stopped "
            "compiling standalone (it must stay Foundation-only).\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr[-4000:]}"
        )
    return proc.stdout


@pytest.fixture(scope="module")
def swift_output() -> str:
    return _run_swift()


def test_every_markup_case(swift_output: str):
    failures = [line for line in swift_output.splitlines() if line.startswith("FAIL|")]
    assert not failures, "mismatches:\n  " + "\n  ".join(line.replace("|", "  ") for line in failures)


def test_the_harness_actually_asserted_something(swift_output: str):
    """Anti-vacuity: a harness that compiled but ran few checks would pass the test above."""
    oks = [line.split("|", 1)[1] for line in swift_output.splitlines() if line.startswith("ok|")]
    assert len(oks) >= 22, f"only {len(oks)} checks ran — the harness was truncated"
    for required in ("model|latest_title_of_full_reasoning", "model|body_never_returned",
                     "stream|second_title_half_arrived", "none|inline_bold_in_a_sentence",
                     "none|pair_across_a_line_break", "text|link_stays_plain_text"):
        assert required in oks, f"the {required} case did not run"


def test_the_card_shows_only_the_latest_title():
    """The card names the step through `latestTitle` and never draws the reasoning text: no
    `Text` of it, no `reasoningText`, no Markdown of model text, no list of titles."""
    code = _strip_comments(_CARD.read_text(encoding="utf-8"))
    title = re.sub(r"\s+", " ", _decl_block(code, "private var currentTitle: String?"))
    assert title == "{ ReasoningMarkup.latestTitle(thinking.reasoning) }", title
    header = re.sub(r"\s+", " ", _decl_block(code, "private var headerText: String"))
    assert 'if let title = currentTitle { return title.hasSuffix("…") ? title : "\\(title)…" }' in header
    card = _decl_block(code, "struct ThinkingProcessCard")
    for banned in ("reasoningText", "ReasoningMarkup.attributed", "AttributedString(markdown",
                   "thinking.stages.enumerated", "ForEach(thinking.stages"):
        assert banned not in card, f"the card draws reasoning or a title list again: {banned}"
    assert not re.search(r"Text\(\s*(thinking\.)?reasoning", card), "the raw reasoning is rendered again"


def test_the_working_card_is_one_line_at_a_fixed_height():
    """Owner 2026-12-21: "keep the height of the card, just change the title only". The working
    card never opens (only the finished one, to its sources), its one Text is a single line
    that truncates, and the row is pinned to a scaled minimum height."""
    code = _strip_comments(_CARD.read_text(encoding="utf-8"))
    card = _decl_block(code, "struct ThinkingProcessCard")
    can = re.sub(r"\s+", " ", _decl_block(card, "private var canExpand: Bool"))
    assert can == "{ !thinking.isActive && !sources.isEmpty }", can
    body = re.sub(r"\s+", " ", _decl_block(card, "var body: some View"))
    assert "if canExpand && isExpanded { expandedBody" in body
    assert "isExpanded = thinking.isActive" not in card, "the working card auto-expands again"
    header = re.sub(r"\s+", " ", _decl_block(card, "private var header: some View"))
    text = header[header.index("Text(headerText)"):header.index("if showsWebSearchBadge")]
    assert ".lineLimit(1)" in text and ".truncationMode(.tail)" in text
    assert ".frame(minHeight: rowHeight)" in header
    assert re.search(r"@ScaledMetric\(relativeTo: \.caption\) private var rowHeight: CGFloat = \d+", card)
    opened = re.sub(r"\s+", " ", _decl_block(card, "private var expandedBody: some View"))
    assert "reasoning" not in opened and "stages" not in opened, "the opened card shows more than pills"


def test_the_markup_file_stays_standalone():
    imports = re.findall(r"^\s*import\s+(\w+)", _strip_comments(_MARKUP.read_text(encoding="utf-8")), re.M)
    assert imports == ["Foundation"], f"ReasoningMarkup.swift must stay Foundation-only: {imports}"
