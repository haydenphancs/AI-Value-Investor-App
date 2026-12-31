"""The search in the chat history (C1 of the whole-app check of 2026-12-27), run for real.

"Oracle" found four of seven chats about Oracle; the first repair found all seven, and still nothing
for "coca cola", "mcdonalds" or "google"; the second one nothing for "sp500" or "BRK.B" (2026-12-31).
What decides is cut out of `AIChatScreen.swift` and `TypedSearch.swift` and run under `xcrun swift -`,
then once more for every mistake it must not make.

That compiles Swift, so the run is GATED behind CAYDEX_SWIFT_HARNESS=1 (main session only, CLAUDE.md
Machine safety). The source scans are in `test_ios_app_check_2026_12_28_chat.py`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_SCREEN = _IOS / "Views/Screens/AIChatScreen.swift"
_TYPED = _IOS / "Core/Utilities/TypedSearch.swift"
_ROW = "    private static func historyItem(_ item: ChatHistoryItem, matches query: String) -> Bool {"

_PROGRAM = r'''
import Foundation

struct ChatHistoryItem {
    var title = "What could go wrong?"
    var subject: String?
    var subjectName: String?
    var subjectAliases: [String] = []
    var preview = ""
}

__TYPED__

enum Screen {
__ROW__
    static func finds(_ typed: String, _ item: ChatHistoryItem) -> Bool {
        historyItem(item, matches: TypedSearch.key(typed.trimmingCharacters(in: .whitespacesAndNewlines)))
    }
}

func check(_ typed: String, _ item: ChatHistoryItem, _ want: Bool) {
    if Screen.finds(typed, item) != want { print("FAIL|\(typed)|\(item.subjectName ?? item.title)|want \(want)") }
}

let coke = ChatHistoryItem(subject: "KO", subjectName: "The Coca-Cola Company", subjectAliases: ["coke"])
let google = ChatHistoryItem(subject: "GOOGL", subjectName: "Alphabet Inc.", subjectAliases: ["google", "youtube"])
let procter = ChatHistoryItem(subject: "PG", subjectName: "The Procter & Gamble Company", subjectAliases: ["p&g"])
let bank = ChatHistoryItem(subject: "BAC", subjectName: "Bank of America Corporation", subjectAliases: ["bofa"])
let general = ChatHistoryItem(title: "What's a moat?", preview: "How wide is Coca-Cola's?")

for typed in ["coca cola", "Coca-Cola", "cocacola", "coke", "Cok", "KO", "ko", "coca", " could go wrong "] { check(typed, coke, true) }
for typed in ["google", "Goog", "youtube", "you tube", "alphabet", "GOOGL"] { check(typed, google, true) }
for typed in ["p&g", "P & G", "p and g", "procter gamble", "procter & gamble", "Procter and Gamble"] { check(typed, procter, true) }
for (typed, name) in [("mcdonalds", "McDonald's Corporation"), ("mcdonald\u{2019}s", "McDonald's Corporation"),
                      ("jp morgan", "JPMorgan Chase & Co."), ("t mobile", "T-Mobile US, Inc."),
                      ("exxonmobil", "Exxon Mobil Corporation"), ("lowes", "Lowe's Companies, Inc."),
                      ("nestle", "Nestl\u{e9} S.A."), ("Oracle", "Oracle Corporation"),
                      ("johnson and johnson", "Johnson & Johnson"), ("johnson & johnson", "Johnson & Johnson"),
                      ("johnson and", "Johnson & Johnson"), ("sandisk", "Sandisk Corporation"),
                      ("bed bath & beyond", "Bed Bath and Beyond Inc.")] {
    check(typed, ChatHistoryItem(subject: "X", subjectName: name), true)
}
// Two letters must not reach across the spaces of a name: "ban[k o]f".
for typed in ["ko", "KO", "fam", "kofa"] { check(typed, bank, false) }
for typed in ["oogle", "gle", "tube", "gogle", "!!", "\u{2026}", "?", "and", "and and"] { check(typed, google, typed == "?") }
for typed in ["whats a moat", "coca cola"] { check(typed, general, false) }
// The keyboard types the curly apostrophe; the question holds a straight one.
for typed in ["what's a moat", "What\u{2019}s a moat", "coca-cola", "MOAT"] { check(typed, general, true) }
// A ticker or an index as people type it. A chat on an index has no company name and no everyday name.
let index = ChatHistoryItem(subject: "S&P 500"), berkshire = ChatHistoryItem(subject: "BRK-B")
for typed in ["sp500", "SP 500", "S&P500", "s&p 500", "sp5", "500"] { check(typed, index, true) }
for typed in ["BRK.B", "brk b", "brkb", "BRK/B", "brk-b", "brk"] { check(typed, berkshire, true) }
// Two letters are no ticker yet: "p&g" is not Progressive, "s&p" not every fund that starts with SP.
for typed in ["p&g", "P & G"] { check(typed, ChatHistoryItem(subject: "PGR"), false) }
check("s&p", ChatHistoryItem(subject: "SPYM"), false)
print("DONE")
'''


def _cut(src: str, header: str) -> str:
    assert src.count(header) == 1, f"`{header.strip()}` occurs {src.count(header)}x: re-derive this harness"
    start, depth = src.index(header), 0
    for i in range(start + len(header) - 1, len(src)):
        depth += (src[i] == "{") - (src[i] == "}")
        if depth == 0:
            return src[start:i + 1]
    raise AssertionError(f"unbalanced braces after `{header.strip()}`")


def _program(old: str = "", new: str = "") -> str:
    program = _PROGRAM.replace("__TYPED__", _cut(_TYPED.read_text(encoding="utf-8"), "enum TypedSearch {"))
    program = program.replace("__ROW__", _cut(_SCREEN.read_text(encoding="utf-8"), _ROW))
    if old:
        assert program.count(old) == 1, f"`{old}` occurs {program.count(old)}x: re-derive this mutation"
        program = program.replace(old, new)
    return program


_BUGS = {
    "any-length-crosses-the-spaces": ("if typed.count >= 5, let company", "if let company"),
    "two-letters-are-a-ticker": ("guard typed.count >= 3, let ticker", "guard let ticker"),
    "the-ticker-only-as-it-is-stored": ("return lettersAndDigits(key(ticker)).hasPrefix(typed)", "return false"),
    "only-as-typed": ("guard !saysIt, !typed.isEmpty else { return saysIt }", "guard false else { return saysIt }"),
    "signs-alone-match-everything": ("guard !saysIt, !typed.isEmpty else { return saysIt }",
                                     "guard !saysIt else { return true }"),
    "and-is-part-of-the-name": ('.filter { $0 != "and" }', ""),
    "an-everyday-name-found-in-its-middle": ("TypedSearch.key($0)).hasPrefix(typed)",
                                             "TypedSearch.key($0)).contains(typed)"),
    "the-everyday-names-forgotten": (
        "return item.subjectAliases.contains {\n"
        "            TypedSearch.lettersAndDigits(TypedSearch.key($0)).hasPrefix(typed)\n        }", "return false"),
    "the-curly-apostrophe-kept": ('text.replacingOccurrences(of: "\\u{2018}", with: "\'")\n'
                                  '            .replacingOccurrences(of: "\\u{2019}", with: "\'")', "text"),
}


def test_the_pieces_can_be_cut_out_and_broken():
    whole = _program()
    for old, new in _BUGS.values():
        assert _program(old, new) != whole


_SWIFT_ONLY = pytest.mark.skipif(
    os.environ.get("CAYDEX_SWIFT_HARNESS") != "1",
    reason="Swift compile, main session only (CLAUDE.md Machine safety); set CAYDEX_SWIFT_HARNESS=1",
)


def _run_swift(program: str) -> str:
    if shutil.which("xcrun") is None:
        pytest.skip("no Swift toolchain here")
    run = subprocess.run(["xcrun", "swift", "-"], input=program, capture_output=True, text=True, timeout=240)
    assert run.returncode == 0, run.stderr[-3000:]
    assert run.stdout.rstrip().endswith("DONE"), run.stdout[-1000:]
    return run.stdout


@_SWIFT_ONLY
def test_the_search_finds_a_company_the_way_people_type_it():
    assert _run_swift(_program()).strip() == "DONE"


@_SWIFT_ONLY
@pytest.mark.parametrize("bug", _BUGS)
def test_the_run_notices_each_mistake(bug):
    assert "FAIL|" in _run_swift(_program(*_BUGS[bug]))
