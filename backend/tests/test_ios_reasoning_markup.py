"""The thinking card's reasoning markup, EXECUTED (2026-12-10).

Once the chat stream rendered live (test_ios_sse_frame_parser.py), the card's reasoning showed the
model's step titles as raw "**Investigating search execution requirements**": it was a plain
`Text(String)`. `ReasoningMarkup.attributed` (Core/Utilities/ReasoningMarkup.swift, Foundation
only) bolds a CLOSED, single-line `**…**` span and parses nothing else — full Markdown would make
a model-written `[label](url)` a tappable link in the card.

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

/// The rendered text, with each bold run wrapped in [ ] so one string shows both.
func show(_ s: String) -> String {
    let a = ReasoningMarkup.attributed(s)
    var out = ""
    for run in a.runs {
        let piece = String(a[run.range].characters)
        out += run.inlinePresentationIntent == .stronglyEmphasized ? "[\(piece)]" : piece
    }
    return out
}

// ── the shape the model streams ─────────────────────────────────────────────────────────────
let live = "**Investigating search execution requirements**\n\nI am currently evaluating the search.\n\n**Reviewing recent disclosures**\n\nI am analyzing the 10-Q."
check("model|titles_bold_markers_gone", show(live),
      "[Investigating search execution requirements]\n\nI am currently evaluating the search.\n\n[Reviewing recent disclosures]\n\nI am analyzing the 10-Q.")
check("model|no_asterisk_left", String(ReasoningMarkup.attributed(live).characters).contains("*"), false)

// ── what stays literal ──────────────────────────────────────────────────────────────────────
check("literal|plain_text_untouched", show("Looking at the balance sheet."), "Looking at the balance sheet.")
check("literal|empty", show(""), "")
check("literal|title_still_streaming", show("Done.\n\n**Reviewing rec"), "Done.\n\n**Reviewing rec")
check("literal|lone_marker", show("2 ** 3 is eight"), "2 ** 3 is eight")
check("literal|empty_pair", show("a **** b"), "a **** b")
check("literal|pair_across_a_line_break", show("**a\nb** c"), "**a\nb** c")
check("literal|line_break_then_real_title", show("**a\n**Title** end"), "**a\n[Title] end")
check("literal|link_not_parsed", show("[label](https://example.com)"), "[label](https://example.com)")
check("literal|single_asterisks_not_italic", show("*not italic*"), "*not italic*")
check("literal|underscores_not_parsed", show("__x__"), "__x__")

// ── several titles, positions ───────────────────────────────────────────────────────────────
check("pos|inline_title", show("Then **this** and **that**."), "Then [this] and [that].")
// Two bold runs side by side merge into one run (same attributes): all bold, markers gone.
check("pos|adjacent_titles", show("**a****b**"), "[ab]")
check("pos|title_at_end", show("end **Last**"), "end [Last]")
check("pos|unicode_title", show("**Đánh giá — 🙂**"), "[Đánh giá — 🙂]")
check("pos|title_then_unclosed", show("**One** and **two"), "[One] and **two")
let long = String(repeating: "word ", count: 20_000)
check("pos|long_text_intact", String(ReasoningMarkup.attributed("**T**" + long).characters).count, 1 + long.count)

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
    assert len(oks) >= 18, f"only {len(oks)} checks ran — the harness was truncated"
    for required in ("model|titles_bold_markers_gone", "literal|title_still_streaming",
                     "literal|link_not_parsed", "literal|pair_across_a_line_break"):
        assert required in oks, f"the {required} case did not run"


def test_the_card_renders_reasoning_through_it():
    code = _strip_comments(_CARD.read_text(encoding="utf-8"))
    body = re.sub(r"\s+", " ", _decl_block(code, "private var expandedBody: some View"))
    assert "if let reasoning = thinking.reasoningText { Text(ReasoningMarkup.attributed(reasoning))" in body
    assert not re.search(r"Text\(\s*reasoning\s*\)", body), "the raw reasoning string is rendered again"


def test_the_markup_file_stays_standalone():
    imports = re.findall(r"^\s*import\s+(\w+)", _strip_comments(_MARKUP.read_text(encoding="utf-8")), re.M)
    assert imports == ["Foundation"], f"ReasoningMarkup.swift must stay Foundation-only: {imports}"
