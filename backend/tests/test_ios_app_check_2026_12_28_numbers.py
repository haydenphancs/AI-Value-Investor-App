"""Two "a number that is not true any more" defects of the whole-app check (2026-12-27), app half.

U1  A card from Thursday said "Updated 3 days ago · up to date" above fifty newer stories. The
    server now counts them (`newer_stories`, test_app_check_2026_12_28_numbers.py): with one or
    two the line under the card is the age alone, from three on it says "newer stories below".
H2  A member's Amazon buy of March 5, 2020, disclosed on Dec 22, 2026, read "Traded Mar 5 ·
    Disclosed Dec 22" under "Members buying". The dates carry their year, the line is never cut,
    and the words are about what was disclosed.

Source scans, because there is no XCTest target. Comments are removed first by a scanner that
knows strings (the comments beside each fix name the same words), every check is bounded by the
braces of its declaration, and each one is shown to fail on the old code — in memory only.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Optional, get_type_hints

import pytest

from app.schemas.updates import AIInsightCardResponse

_IOS = Path(__file__).resolve().parents[2] / "frontend/ios/ios"
_PATHS = {
    "models": _IOS / "Models/UpdatesModels.swift",
    "card": _IOS / "Views/Organisms/InsightsSummaryCard.swift",
    "feed": _IOS / "ViewModels/UpdatesViewModel.swift",
    "signal": _IOS / "Models/SignalDetailModels.swift",
    "row": _IOS / "Views/Molecules/SignalHolderRow.swift",
}


def _source(key: str) -> str:
    return _PATHS[key].read_text(encoding="utf-8")


# ── Swift, without its comments ──────────────────────────────────────────────


def _string_end(src: str, i: int) -> int:
    """The index after the string that starts at ``i``. An interpolation holds code, so a quote
    inside it does not end the string."""
    quote = '"""' if src.startswith('"""', i) else '"'
    i += len(quote)
    while not src.startswith(quote, i):
        assert i < len(src), "a string that never ends"
        if src.startswith("\\(", i):
            depth, i = 1, i + 2
            while depth:
                if src[i] == '"':
                    i = _string_end(src, i)
                    continue
                depth += (src[i] == "(") - (src[i] == ")")
                i += 1
        else:
            i += 2 if src[i] == "\\" else 1
    return i + len(quote)


def _code(src: str) -> str:
    """The source without comments; the text of every string is kept."""
    out, i = [], 0
    while i < len(src):
        if src.startswith("//", i):
            end = src.find("\n", i)
            i = len(src) if end < 0 else end
        elif src.startswith("/*", i):
            i = src.index("*/", i) + 2
        elif src[i] == '"':
            end = _string_end(src, i)
            out.append(src[i:end])
            i = end
        else:
            out.append(src[i])
            i += 1
    return "".join(out)


def _block(code: str, header: str) -> str:
    """The text between the braces that follow the ONE occurrence of ``header``."""
    assert code.count(header) == 1, f"`{header}` occurs {code.count(header)}x: re-derive this scan"
    start = i = code.index("{", code.index(header) + len(header) - header.endswith("{")) + 1
    depth = 1
    while depth:
        if code[i] == '"':
            i = _string_end(code, i)
            continue
        depth += (code[i] == "{") - (code[i] == "}")
        i += 1
    return code[start:i - 1]


def _lines(block: str) -> list[str]:
    return [line.strip() for line in block.splitlines() if line.strip()]


# ── U1 — the line under an Insights card ─────────────────────────────────────


def _footer_names_the_newer_stories(src: str) -> None:
    code = _code(src)
    age = r"\(summary.timeAgo)"
    assert _lines(_block(code, "private var footerText: String")) == [
        "if checkIsDue { return summary.timeAgo }",
        f'if summary.isRefreshing {{ return "{age} · catching up" }}',
        f'if summary.isStale {{ return "{age} · checking for updates" }}',
        f'if summary.hasNewerStoriesBelow {{ return "{age} · newer stories below" }}',
        "if summary.hasNewerStories { return summary.timeAgo }",
        f'return "{age} · up to date"',
    ]
    assert _block(code, "var body: some View").count("Text(footerText)") == 1


def _three_newer_stories_count(src: str) -> None:
    summary = _block(_code(src), "struct NewsInsightSummary: Identifiable")
    # Optional: an older server, the headline list and an undated card send nothing.
    assert "var newerStories: Int? = nil" in _lines(summary)
    assert _lines(_block(summary, "var hasNewerStories: Bool")) == ["(newerStories ?? 0) > 0"]
    assert _lines(_block(summary, "var hasNewerStoriesBelow: Bool")) == ["(newerStories ?? 0) >= 3"]


def _the_answer_decodes_with_and_without_the_count(src: str) -> None:
    dto = _block(_code(src), "struct AIInsightCardDTO: nonisolated Codable, Sendable")
    assert "let newerStories: Int?" in _lines(dto)
    keys = _lines(_block(dto, "enum CodingKeys: String, CodingKey"))
    (name,) = re.findall(r'case newerStories = "(\w+)"', "\n".join(keys))
    field = AIInsightCardResponse.model_fields[name]
    assert field.default is None
    assert get_type_hints(AIInsightCardResponse)[name] == Optional[int]


def _the_card_gets_the_count(src: str) -> None:
    mapping = _block(_code(src), "init?(dto: AIInsightCardDTO)")
    assert "self.newerStories = dto.newerStories" in _lines(mapping)


def _a_refresh_updates_the_count(src: str) -> None:
    """The card on screen is kept when its text did not change, so the count has to be copied."""
    kept = _block(_block(_code(src), "private func applyInsight("), "== fresh.isAIGenerated {")
    lines = _lines(kept)
    assert lines.index("shown.newerStories = fresh.newerStories") < lines.index("insightSummary = shown")


# ── H2 — the dates and words of a disclosed trade ────────────────────────────


def _every_date_shows_its_year(src: str) -> None:
    formats = _block(_code(src), "enum SignalDetailFormat")
    shown = _block(formats, "private static let shortDisplay: DateFormatter =")
    (pattern,) = re.findall(r'f\.dateFormat = "([^"]*)"', shown)
    assert pattern.replace(r"\u{00A0}", " ") == "MMM d, yyyy"
    assert " " not in pattern, "a line that wraps would leave the year alone on the next one"
    assert "return shortDisplay.string(from: d)" in _block(
        formats, "private static func shortDate(_ iso: String?) -> String?")
    for name, words in (("insiderDate", ("Traded", "Filed")), ("congressDate", ("Traded", "Disclosed"))):
        parts = re.findall(r'if let (\w) = shortDate\(\w+\) \{ parts\.append\("(\w+) \\\((\w)\)"\) \}',
                           _block(formats, f"static func {name}("))
        assert [word for _, word, _ in parts] == list(words)
        assert all(bound == printed for bound, _, printed in parts)


def _congress_words_are_about_what_was_disclosed(src: str) -> None:
    detail = _block(_code(src), "struct SignalTickerDetail {")
    for name in ("subtitleLine", "emptyText"):
        arms = _block(detail, f"var {name}: String")
        (congress,) = re.findall(r'default: return "([^\n]*)"', arms)
        assert "disclosed" in congress, congress
        assert not re.search(r"\bbought\b|^members buying", congress, re.I), congress


def _the_date_line_is_never_cut(src: str) -> None:
    date = _block(_block(_code(src), "private func rowContent("), "if !holder.dateText.isEmpty")
    assert _lines(date)[0] == "Text(holder.dateText)"
    assert ".lineLimit(" not in date and ".truncationMode(" not in date


_CHECKS: dict[str, tuple[str, Callable[[str], None]]] = {
    "footer": ("card", _footer_names_the_newer_stories),
    "threshold": ("models", _three_newer_stories_count),
    "dto": ("models", _the_answer_decodes_with_and_without_the_count),
    "mapping": ("models", _the_card_gets_the_count),
    "refresh": ("feed", _a_refresh_updates_the_count),
    "year": ("signal", _every_date_shows_its_year),
    "words": ("signal", _congress_words_are_about_what_was_disclosed),
    "uncut": ("row", _the_date_line_is_never_cut),
}

# (check, the fixed text, what stood there before or a slip that would undo it)
_MUTANTS = [
    ("footer", r'        if summary.hasNewerStoriesBelow { return "\(summary.timeAgo) · newer stories below" }' + "\n",
     ""),
    ("footer", 'if summary.isStale { return "\\(summary.timeAgo) · checking for updates" }\n'
               '        if summary.hasNewerStoriesBelow { return "\\(summary.timeAgo) · newer stories below" }',
     'if summary.hasNewerStoriesBelow { return "\\(summary.timeAgo) · newer stories below" }\n'
     '        if summary.isStale { return "\\(summary.timeAgo) · checking for updates" }'),
    ("footer", "        if summary.hasNewerStories { return summary.timeAgo }\n", ""),
    ("threshold", "(newerStories ?? 0) > 0", "(newerStories ?? 0) > 1"),
    ("threshold", "(newerStories ?? 0) >= 3", "(newerStories ?? 0) >= 300"),
    ("threshold", "(newerStories ?? 0) >= 3", "(newerStories ?? 3) >= 3"),
    ("dto", "    let newerStories: Int?\n", "    let newerStories: Int\n"),
    ("dto", 'case newerStories = "newer_stories"', 'case newerStories = "newerStories"'),
    ("mapping", "        self.newerStories = dto.newerStories\n", ""),
    ("refresh", "            shown.newerStories = fresh.newerStories\n", ""),
    ("year", r'f.dateFormat = "MMM\u{00A0}d,\u{00A0}yyyy"', 'f.dateFormat = "MMM d"'),
    ("year", r'f.dateFormat = "MMM\u{00A0}d,\u{00A0}yyyy"', 'f.dateFormat = "MMM d, yyyy"'),
    ("words", 'default: return "Members who disclosed buys"', 'default: return "Members buying"'),
    ("words", r'default: return "No member of Congress disclosed buying \(symbol) in the last 30 days."',
     r'default: return "No congress members bought \(symbol) in the last 30 days."'),
    ("uncut", "Text(holder.dateText)\n                        .font(AppTypography.caption)",
     "Text(holder.dateText)\n                        .lineLimit(1)\n"
     "                        .font(AppTypography.caption)"),
]


@pytest.mark.parametrize("name", list(_CHECKS))
def test_the_fix_is_in_the_app(name):
    key, check = _CHECKS[name]
    check(_source(key))


@pytest.mark.parametrize("name, fixed, broken", _MUTANTS)
def test_the_scan_fails_on_the_old_code(name, fixed, broken):
    key, check = _CHECKS[name]
    src = _source(key)
    assert src.count(fixed) == 1, f"{fixed!r} occurs {src.count(fixed)}x: re-derive this mutant"
    with pytest.raises((AssertionError, KeyError, ValueError)):
        check(src.replace(fixed, broken))


def test_the_checks_read_code_and_not_the_comments_beside_it():
    raw = _source("card")
    assert raw.count("up to date") > 1 and _code(raw).count("up to date") == 1
    raw = _source("signal")
    assert '"Traded Mar 5"' in raw and '"Traded Mar 5"' not in _code(raw)


@pytest.mark.parametrize("swift, code", [
    ('let a = "// not a comment" // a comment', 'let a = "// not a comment" '),
    ('let a = "\\(b ?? "//") · c" /* d */ + e', 'let a = "\\(b ?? "//") · c"  + e'),
    ('"a \\" // b" // c', '"a \\" // b" '),
    ('"""\n// text\n""" // c\nx', '"""\n// text\n""" \nx'),
])
def test_the_scanner_knows_a_comment_from_a_string(swift, code):
    assert _code(swift) == code


def test_a_block_ends_at_its_own_brace():
    code = 'func a() { let s = "}" ; if x { y } }\nfunc b() { z }'
    assert _block(code, "func a()") == ' let s = "}" ; if x { y } '
    assert _block(code, "func b()") == " z "
    with pytest.raises(AssertionError):
        _block(code, "func c()")


def test_home_says_what_was_disclosed_and_counts_members():
    """A disclosed buy can be years old, and the number under "Congressional Buys" is members."""
    home = _code((_IOS / "Core/Repositories/HomeRepository.swift").read_text(encoding="utf-8"))
    assert 'headline: { "\\(Self.wholeCount($0.value)) members disclosed buys" },' in home
    assert ('leaderStat: { $0.value == 1 ? "1 member" : "\\(Self.wholeCount($0.value)) members" }') in home
    row = _code((_IOS / "Views/Molecules/SignalDisclosureRow.swift").read_text(encoding="utf-8"))
    stat = row[row.index("Text(signal.topStat)"):]
    assert ".multilineTextAlignment(.trailing)" in stat[:stat.index("}")], "it can take two lines now"
    swift = [p for p in _IOS.rglob("*.swift") if "members buying" in p.read_text(encoding="utf-8")]
    assert swift == []


def test_a_card_without_levels_says_why():
    """A stock on its first trading day has a high and a low, just no finished day."""
    note = _code((_IOS / "Views/Molecules/TechnicalDetailSections.swift").read_text(encoding="utf-8"))
    assert ('var reason: String = "Needs a finished day\\u{2019}s high and low price, which we '
            'don\\u{2019}t have for this asset."') in note
